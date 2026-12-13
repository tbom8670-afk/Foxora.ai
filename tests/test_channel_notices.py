"""Offline durability, activation, expiry and exact announcement formatting."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from modules import channel_notices as notices
from splusthon.tl.types import MessageEntityBold, MessageEntityBlockquote


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(notices, 'DB_PATH', tmp_path / 'notices.sqlite3')
    monkeypatch.setattr(notices.group_storage, 'load_groups', lambda: {'123': {'active': True}})
    monkeypatch.setattr(notices.group_storage, 'is_active', lambda gid: str(gid) == '123')
    monkeypatch.setattr(notices.group_expiry, 'is_expired', lambda gid: False)
    monkeypatch.setattr(notices.asyncio, 'sleep', AsyncMock())


def bot():
    return NS(client=NS(send_message=AsyncMock(return_value=NS(id=99))),
              logger=NS(log_error=lambda x: None))


def test_durable_initial_delay_five_hour_recurrence_no_replay():
    assert not notices.claim('123', 100)
    assert not notices.claim('123', 100 + notices.INTERVAL - 1)
    assert notices.claim('123', 100 + notices.INTERVAL)
    assert not notices.claim('123', 100 + notices.INTERVAL)
    # Normalize duplicate legacy IDs, including after an ordinary restart.
    assert not notices.claim('-1000000000123', 100 + notices.INTERVAL + 1)
    assert notices.claim('123', 100 + 2 * notices.INTERVAL)


def test_atomic_claim_under_competing_schedulers():
    assert not notices.claim('123', 0)
    with ThreadPoolExecutor(max_workers=6) as pool:
        claimed = list(pool.map(lambda _: notices.claim('123', notices.INTERVAL), range(6)))
    assert sum(claimed) == 1


def test_text_and_both_headings_bold_blockquoted():
    assert notices.TEXT.splitlines() == [
        '🔸کانال اصلی روباه', 'https://splus.ir/ai_fox', '🔸کانال های راهنما',
        '• https://splus.ir/Plunfox', '• https://splus.ir/Plunfox2']
    entities = notices.entities()
    assert len(entities) == 4
    assert [type(e) for e in entities] == [MessageEntityBold, MessageEntityBlockquote] * 2
    encoded = notices.TEXT.encode('utf-16-le')
    assert [encoded[e.offset * 2:(e.offset + e.length) * 2].decode('utf-16-le') for e in entities] == [
        '🔸کانال اصلی روباه', '🔸کانال اصلی روباه', '🔸کانال های راهنما', '🔸کانال های راهنما']


def test_periodic_delivery_correct_group_peer():
    async def scenario():
        b = bot()
        await notices.tick(b, 0)
        b.client.send_message.assert_not_awaited()
        await notices.tick(b, notices.INTERVAL)
        args, kwargs = b.client.send_message.call_args
        assert args == (-1000000000123, notices.TEXT)
        assert kwargs['parse_mode'] is None
        assert len(kwargs['formatting_entities']) == 4
        await notices.tick(b, notices.INTERVAL + 60)
        assert b.client.send_message.await_count == 1
        await notices.tick(b, 2 * notices.INTERVAL)
        assert b.client.send_message.await_count == 2
    asyncio.run(scenario())


@pytest.mark.parametrize('active,expired', [(False, False), (True, True), (False, True)])
def test_inactive_power_off_expired_never_send(active, expired, monkeypatch):
    async def scenario():
        b = bot()
        notices.claim('123', 0)
        monkeypatch.setattr(notices.group_storage, 'is_active', lambda gid: active)
        monkeypatch.setattr(notices.group_expiry, 'is_expired', lambda gid: expired)
        await notices.tick(b, notices.INTERVAL)
        b.client.send_message.assert_not_awaited()
    asyncio.run(scenario())


def test_deactivation_while_claiming_is_rechecked(monkeypatch):
    async def scenario():
        b = bot()
        def claim(*args):
            monkeypatch.setattr(notices.group_storage, 'is_active', lambda gid: False)
            return True
        monkeypatch.setattr(notices, 'claim', claim)
        await notices.tick(b, notices.INTERVAL)
        b.client.send_message.assert_not_awaited()
    asyncio.run(scenario())


def test_ambiguous_send_failure_not_retried_after_restart():
    async def scenario():
        b = bot()
        notices.claim('123', 0)
        b.client.send_message.side_effect = TimeoutError
        await notices.tick(b, notices.INTERVAL)
        second = bot()
        await notices.tick(second, notices.INTERVAL + 60)
        second.client.send_message.assert_not_awaited()
        await notices.tick(second, 2 * notices.INTERVAL)
        second.client.send_message.assert_awaited_once()
    asyncio.run(scenario())


def test_malformed_records_and_duplicate_ids(monkeypatch):
    monkeypatch.setattr(notices.group_storage, 'load_groups', lambda: {
        '123': {'active': True}, '-1000000000123': {'active': True},
        'bad': {'active': True}, '456': {'active': True}, '0': {'active': True},
        '789': None, '999': {'active': False}})
    assert notices.active_groups() == ['123']


def test_start_idempotent_and_cancel_propagates():
    async def scenario():
        b = bot()
        first = notices.start(b)
        assert notices.start(b) is first
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = notices.start(b)
        assert second is not first
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
    asyncio.run(scenario())
