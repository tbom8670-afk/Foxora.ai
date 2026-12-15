"""Runtime regression: real dispatch wrappers plus adversarial paginated history."""
import asyncio
from types import SimpleNamespace

import pytest
from test_full_purge import FakeBot, FakeChat, FakeEvent, FakeMessage
from modules.full_purge import core, service


@pytest.fixture(autouse=True)
def isolated():
    core.reset_all()
    service.reset_all()
    yield
    core.reset_all()
    service.reset_all()


def test_protected_only_page_is_not_end_of_history():
    chat = FakeChat(-1001, 120, page_cap=2)
    result = asyncio.run(core.run(FakeBot(chat), -1001, protect_ids={119, 120}))
    assert chat.alive == {119, 120}
    assert result['deleted'] == 118 and result['reason'] is None


def test_transient_read_retries_same_cursor_instead_of_truncating_history():
    chat = FakeChat(-1001, 1500)
    original = chat.get_messages
    cursors = []
    async def flaky(entity, **kw):
        cursors.append(kw.get('max_id', 0))
        if len(cursors) == 2:
            raise ConnectionError('temporary')
        return await original(entity, **kw)
    chat.get_messages = flaky
    result = asyncio.run(core.run(FakeBot(chat), -1001, verify=False))
    assert not chat.alive
    assert cursors[1] == cursors[2]
    assert result['reason'] is None


def test_failed_verification_is_not_reported_as_done():
    chat = FakeChat(-1001, 10)
    original = chat.get_messages
    async def unreadable(entity, **kw):
        if not chat.alive:
            raise ValueError('history denied')
        return await original(entity, **kw)
    chat.get_messages = unreadable
    result = asyncio.run(core.run(FakeBot(chat), -1001))
    assert result['reason'] is not None


def test_final_status_exception_cannot_leak_active_slot():
    class BrokenStatus:
        async def maybe_update(self, **kw):
            if kw.get('state') in {'done', 'failed', 'partial'}:
                raise RuntimeError('edit transport failed')
    async def scenario():
        result = await core.run(FakeBot(FakeChat(-1001, 10)), -1001, status=BrokenStatus())
        assert not core.is_running(-1001)
        return result
    asyncio.run(scenario())


@pytest.mark.parametrize('ack', [None, False, [], 0])
def test_missing_delete_ack_is_not_success(ack):
    chat = FakeChat(-1001, 10)
    async def empty(*args, **kwargs):
        return ack
    chat.delete_messages = empty
    result = asyncio.run(core.run(FakeBot(chat), -1001, verify=False))
    assert result['deleted'] == 0
    assert result['failed'] == 10


def test_read_cursor_must_advance_and_failure_not_be_success(monkeypatch):
    chat = FakeChat(-1001, 10)
    async def repeated(entity, **kwargs):
        return [FakeMessage(10)]
    chat.get_messages = repeated
    monkeypatch.setattr(core, 'MAX_PAGES', 4)
    result = asyncio.run(core.run(FakeBot(chat), -1001, verify=False))
    assert result['reason'] is not None
    assert chat.delete_calls == 1


def test_confirmation_rechecks_current_permission(monkeypatch):
    bot = FakeBot(FakeChat(-1001, 10))
    sender = SimpleNamespace(id=22, username='registered')
    permission = [True]
    monkeypatch.setattr(service, 'start_allowed', lambda *a: permission[0])
    async def scenario():
        await service.handle(bot, FakeEvent(-1001), -1001, 22, sender, 'پاکسازی کامل')
        permission[0] = False
        await service.handle(bot, FakeEvent(-1001), -1001, 22, sender, 'تایید')
        tasks = list(service._TASKS.values())
        if tasks:
            await asyncio.gather(*tasks)
        assert bot.client.delete_calls == 0
    asyncio.run(scenario())


def test_real_dispatch_wrapper_yields_editable_protected_status(monkeypatch):
    from modules.outgoing_sender import DISPATCH_ACTIVE_VAR, install_event_wrapper
    bot = FakeBot(FakeChat(-1001, 25))
    sender = SimpleNamespace(id=22, username='registered')
    enqueued = []
    queue = SimpleNamespace(enqueue=lambda *a, **k: enqueued.append(a) or True)
    monkeypatch.setattr(service, 'start_allowed', lambda *a: True)
    async def scenario():
        token = DISPATCH_ACTIVE_VAR.set(1)
        try:
            event = FakeEvent(-1001)
            install_event_wrapper(event, queue)
            await service.handle(bot, event, -1001, 22, sender, 'پاکسازی کامل')
            confirm = FakeEvent(-1001)
            install_event_wrapper(confirm, queue)
            await service.handle(bot, confirm, -1001, 22, sender, 'تایید')
            await asyncio.gather(*list(service._TASKS.values()))
            assert DISPATCH_ACTIVE_VAR.get() == 1
            assert len(event.replies) == len(confirm.replies) == 1
            assert getattr(bot.client, 'edits', [])
            assert not enqueued
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
    asyncio.run(scenario())


def test_canonical_cache_key_prevents_positive_group_user_resolution():
    from splusthon.tl.types import InputPeerChannel
    from modules.group_id import CHANNEL_ID_OFFSET
    bot = FakeBot(FakeChat(4321, 10))
    peer = InputPeerChannel(4321, 9988)
    bot.reply_input_peer_cache[-(CHANNEL_ID_OFFSET + 4321)] = peer
    assert core._peer(bot, 4321) is peer
    bot.reply_input_peer_cache.clear()
    assert core._peer(bot, 4321) == -(CHANNEL_ID_OFFSET + 4321)


@pytest.mark.parametrize('wrong', ['user', 'other_group'])
def test_wrong_cached_peer_fails_closed(wrong):
    from splusthon.tl.types import InputPeerChannel, InputPeerUser
    bot = FakeBot(FakeChat(4321, 10))
    bot.reply_input_peer_cache[4321] = (InputPeerUser(4321, 1) if wrong == 'user'
                                      else InputPeerChannel(9876, 1))
    with pytest.raises(ValueError):
        core._peer(bot, 4321)
    result = asyncio.run(core.run(bot, 4321))
    assert result['reason'] and not bot.client.delete_calls


def test_verification_error_after_completed_sweep_remains_unknown():
    chat = FakeChat(-1001, 10)
    original = chat.get_messages
    async def denied_after_end(entity, **kw):
        if chat.get_calls >= 2:
            raise ValueError('denied')
        return await original(entity, **kw)
    chat.get_messages = denied_after_end
    result = asyncio.run(core.run(FakeBot(chat), -1001))
    assert result['reason'] == 'verification_error:ValueError'
    assert not result['verified']


def test_failed_read_job_releases_slot_for_next_command():
    chat = FakeChat(-1001, 25, history_error=ValueError('denied'))
    bot = FakeBot(chat)
    async def scenario():
        first = await core.run(bot, -1001)
        assert first['reason'] and not core.is_running(-1001)
        chat.history_error = None
        second = await core.run(bot, -1001)
        assert not second['reason'] and second['verified'] and not chat.alive
    asyncio.run(scenario())


def test_unexpected_worker_error_is_not_silently_discarded(monkeypatch):
    calls = []
    async def broken(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError('unexpected worker error')
        return 0, a[2]
    monkeypatch.setattr(core, 'delete_batch', broken)
    result = asyncio.run(core.run(FakeBot(FakeChat(-1001, 10)), -1001, verify=False))
    assert result['failed'] == 10 and len(calls) > 1


def test_status_send_failure_preserves_confirmation_without_deleting(monkeypatch):
    from unittest.mock import AsyncMock
    from modules.full_purge import diagnostics
    bot = FakeBot(FakeChat(-1001, 10))
    sender = SimpleNamespace(id=22, username='registered')
    monkeypatch.setattr(service, 'start_allowed', lambda *a: True)
    deliver = AsyncMock(return_value=False)
    monkeypatch.setattr(diagnostics, 'deliver', deliver)
    async def scenario():
        await service.handle(bot, FakeEvent(-1001), -1001, 22, sender, 'پاکسازی کامل')
        event = FakeEvent(-1001)
        event.reply = AsyncMock(return_value=None)
        await service.handle(bot, event, -1001, 22, sender, 'تایید')
        assert service.pending_for(-1001)
        assert not service._TASKS and not service._STARTING
        assert not bot.client.delete_calls
        assert deliver.await_count == 1
        await service.handle(bot, FakeEvent(-1001), -1001, 22, sender, 'تایید')
        await asyncio.gather(*list(service._TASKS.values()))
        assert not bot.client.alive
    asyncio.run(scenario())


def test_concurrent_confirmation_reserves_slot_before_status_send(monkeypatch):
    bot = FakeBot(FakeChat(-1001, 10))
    sender = SimpleNamespace(id=22, username='registered')
    monkeypatch.setattr(service, 'start_allowed', lambda *a: True)
    async def scenario():
        await service.handle(bot, FakeEvent(-1001), -1001, 22, sender, 'پاکسازی کامل')
        entered, release = asyncio.Event(), asyncio.Event()
        event = FakeEvent(-1001)
        original = event.reply
        async def slow(*a, **kw):
            entered.set()
            await release.wait()
            return await original(*a, **kw)
        event.reply = slow
        one = asyncio.create_task(service.handle(bot, event, -1001, 22, sender, 'تایید'))
        await entered.wait()
        second = FakeEvent(-1001)
        await service.handle(bot, second, -1001, 22, sender, 'تایید')
        assert any('هنوز تمام نشده' in text for text, _ in second.replies)
        release.set()
        await one
        await asyncio.gather(*list(service._TASKS.values()))
        assert bot.client.deleted_total == 10
        assert len(bot.group_actions.calls) == 2
    asyncio.run(scenario())


def test_cancellation_releases_active_slot_and_unlocks():
    bot = FakeBot(FakeChat(-1001, 10))
    async def scenario():
        entered = asyncio.Event()
        async def blocked(*a, **kw):
            entered.set()
            await asyncio.Event().wait()
        bot.client.get_messages = blocked
        lock, unlock = service._lock_hooks(bot, -1001)
        task = asyncio.create_task(core.run(bot, -1001, on_lock=lock, on_unlock=unlock))
        await entered.wait()
        task.cancel()
        result = await task
        assert result['cancelled'] and result['reason'] == 'cancelled'
        assert not core.is_running(-1001)
        assert [kind for kind, _ in bot.group_actions.calls] == ['lock', 'unlock']
    asyncio.run(scenario())


def test_status_failure_budget_still_allows_final_edit(monkeypatch):
    from unittest.mock import AsyncMock
    from modules.full_purge import diagnostics
    bot = FakeBot(FakeChat(-1001, 350))
    original = bot.client.edit_message
    calls = []
    async def first_three_fail(*a, **kw):
        calls.append(1)
        if len(calls) <= core.MAX_STATUS_FAILURES:
            raise RuntimeError('temporary edit failure')
        return await original(*a, **kw)
    bot.client.edit_message = first_three_fail
    monkeypatch.setattr(diagnostics, 'deliver', AsyncMock())
    result = asyncio.run(service.run_purge(bot, -1001, status_message=FakeMessage(10000)))
    assert not result['reason']
    assert 'پاکسازی کامل انجام شد' in bot.client.edits[-1][0]
    diagnostics.deliver.assert_not_awaited()


def test_missing_edit_ack_reports_once_privately(monkeypatch):
    from unittest.mock import AsyncMock
    from modules.full_purge import diagnostics
    bot = FakeBot(FakeChat(-1001, 10))
    bot.client.edit_message = AsyncMock(return_value=None)
    monkeypatch.setattr(diagnostics, 'deliver', AsyncMock(return_value=False))
    result = asyncio.run(service.run_purge(bot, -1001, status_message=FakeMessage(10000)))
    assert result['verified'] and result['deleted'] == 10
    assert diagnostics.deliver.await_count == 1
    assert not core.is_running(-1001)


def test_sanitized_failure_report_no_raw_exception_body():
    from modules.full_purge.diagnostics import Report
    report = Report()
    for stage in ('get_messages', 'delete_messages', 'status'):
        error = RuntimeError('PRIVATE_ACCESS_HASH_TOKEN_SESSION_BODY')
        error.code = 404
        report.add(stage, error)
    text = report.text(-1001, {'reason': 'read_error:RuntimeError', 'deleted': 3})
    assert 'PRIVATE_ACCESS' not in text and 'RuntimeError' in text and '404' in text
    assert 'قطعی نیست' in text and len(text) < 3200


@pytest.mark.parametrize('mode', ['correct', 'wrong_peer', 'owner_changed', 'send_fail'])
def test_failure_dm_only_to_current_owner_no_group_fallback(monkeypatch, mode):
    from unittest.mock import AsyncMock
    from splusthon.tl.types import InputPeerUser, InputPeerChannel
    from modules.full_purge import diagnostics
    owner = 10101
    checks = []
    def allowed(uid):
        checks.append(uid)
        return uid == owner and not (mode == 'owner_changed' and len(checks) > 1)
    monkeypatch.setattr(diagnostics, 'get_owner', lambda: {'user_id': owner})
    monkeypatch.setattr(diagnostics, 'is_global_owner', allowed)
    peer = InputPeerChannel(10101, 55) if mode == 'wrong_peer' else InputPeerUser(owner, 55)
    monkeypatch.setattr(diagnostics, 'resolve_private_owner_peer', AsyncMock(return_value=peer))
    send = AsyncMock(side_effect=RuntimeError('send failed') if mode == 'send_fail' else None,
                     return_value=FakeMessage(1))
    bot = SimpleNamespace(client=SimpleNamespace(send_message=send))
    result = asyncio.run(diagnostics.deliver(bot, -1001, {'reason': 'cancelled'}, diagnostics.Report()))
    assert result is (mode == 'correct')
    assert send.await_count == (1 if mode in {'correct', 'send_fail'} else 0)
    if send.await_count:
        assert send.await_args.args[0] is peer


def test_legacy_assertions_are_actually_checked():
    # Legacy tests use a counter rather than assertions. Run their entire driver
    # and assert its result so pytest cannot accidentally report false green.
    import test_full_purge as legacy
    legacy.PASSED = legacy.FAILED = 0
    legacy.FAILURES.clear()
    assert legacy.main() == 0, legacy.FAILURES


def test_cancel_during_start_status_send_prevents_destruction(monkeypatch):
    bot = FakeBot(FakeChat(-1001, 25))
    sender = SimpleNamespace(id=22, username='registered')
    monkeypatch.setattr(service, 'start_allowed', lambda *a: True)
    async def scenario():
        await service.handle(bot, FakeEvent(-1001), -1001, 22, sender, 'پاکسازی کامل')
        entered, release = asyncio.Event(), asyncio.Event()
        confirm = FakeEvent(-1001)
        original = confirm.reply
        async def slow(*a, **kw):
            entered.set()
            await release.wait()
            return await original(*a, **kw)
        confirm.reply = slow
        task = asyncio.create_task(service.handle(bot, confirm, -1001, 22, sender, 'تایید'))
        await entered.wait()
        await service.handle(bot, FakeEvent(-1001), -1001, 22, sender, 'لغو')
        release.set()
        await task
        assert not service._TASKS and not service._STARTING
        assert bot.client.deleted_total == 0
    asyncio.run(scenario())


def test_reply_fallback_uses_validated_group_not_positive_user_id():
    from unittest.mock import AsyncMock
    from splusthon.tl.types import InputPeerChannel
    bot = FakeBot(FakeChat(4321, 10))
    peer = InputPeerChannel(4321, 123456)
    bot.reply_input_peer_cache[4321] = peer
    bot.client.send_message = AsyncMock(return_value=FakeMessage(123))
    event = FakeEvent(4321)
    event.reply = AsyncMock(side_effect=ValueError('invalid reply reference'))
    asyncio.run(service._reply(bot, event, 4321, 'test', []))
    assert bot.client.send_message.await_args.args[0] is peer


def test_malformed_history_ack_is_not_end_of_history():
    chat = FakeChat(-1001, 10)
    async def invalid(*a, **kw):
        return True
    chat.get_messages = invalid
    result = asyncio.run(core.run(FakeBot(chat), -1001))
    assert result['reason'] and not result['verified'] and result['deleted'] == 0
