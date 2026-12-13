"""Offline numeric reports: Unicode, all roles, field privacy and links."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from splusthon.tl.types import PeerChannel
from modules import numeric_marker_report as report, owner_topic_report as routing
from modules import owner_private, bio_link_service, user_profile_cache

OWNER = 9876
CHAT = -1000025372045


@pytest.mark.parametrize('text', [
    '18', '19', '۱۸', '۱۹', '١٨', '١٩', '𝟏𝟖᪹', '𝟙𝟡', '𝟷𝟾',
    '𝟣𝟫', '𝟭𝟴', '¹⁸', '₁₉', '①⑨', '⑱', '⑲', '１８', '１９',
    'نام18', 'سلام ۱۹!', '1\u200d8', '۱ـ۹', '1̶8̶', '𝟏᪹𝟗᪹',
])
def test_matching_digit_styles(text):
    assert report.contains_marker(text)


@pytest.mark.parametrize('text', [
    '', None, 'سلام', '2018', '۲۰۱۹', '١٩٠', '118', '180', '2190',
    '𝟐𝟎𝟏𝟖᪹', '2¹⁸', '1 8', '1الف8', 'هجده', '۱۷',
])
def test_no_partial_number_or_fuzzy_guess(text):
    assert not report.contains_marker(text)


def event(text='سلام', name='سارا', last='', *, sid=44, out=False, mid=841, group=True):
    return NS(is_group=group, out=out, sender_id=sid, chat_id=CHAT,
              sender=NS(id=sid, username='member', first_name=name, last_name=last),
              chat=NS(id=25372045),
              message=NS(id=mid, message=text, caption='', peer_id=PeerChannel(25372045)))


def bot():
    return NS(client=NS(send_message=AsyncMock(return_value=NS(id=9101))),
              logger=NS(log_error=lambda x: None, log_info=lambda x: None))


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(routing, 'DB_PATH', tmp_path / 'reports.sqlite3')
    monkeypatch.setattr(report, 'get_owner', lambda: {'user_id': OWNER})
    monkeypatch.setattr(report, 'is_global_owner', lambda uid: uid == OWNER)
    monkeypatch.setattr(owner_private, 'resolve_private_owner_peer', AsyncMock(return_value='private-owner-peer'))
    user_profile_cache.clear()


async def drain(b):
    await asyncio.gather(*tuple(b._numeric_marker_service.tasks))


@pytest.mark.parametrize('name,bio,text,expected', [
    ('𝟏𝟖᪹', 'عادی', 'سلام', ['نام']),
    ('سارا', '𝗯𝗶𝗼 𝟣𝟫', 'سلام', ['بیوگرافی']),
    ('سارا', 'عادی', '۱۸', ['پیامش']),
    ('۱۹', '۱۸', '19', ['نام', 'بیوگرافی', 'پیامش']),
    ('سارا', '', 'سلام', []),
])
def test_only_matching_fields_and_current_source_link(name, bio, text, expected, monkeypatch):
    async def scenario():
        b = bot()
        ev = event(text, name)
        monkeypatch.setattr(report.Service, 'biography', AsyncMock(return_value=bio))
        assert report.observe(b, ev)
        await drain(b)
        calls = b.client.send_message.call_args_list
        assert len(calls) == bool(expected)
        if not expected:
            return
        target, content = calls[0].args
        assert target == 'private-owner-peer'
        assert content.startswith('کاربر : @member\n')
        assert 'لینک پیامش : https://splus.ir/c/25372045/841' in content
        for field in ['نام', 'بیوگرافی', 'پیامش']:
            assert (f'\n{field} : ' in content) == (field in expected)
        assert calls[0].kwargs['parse_mode'] is None
        assert routing.find_mapping(OWNER, 9101) == (CHAT, 841)
    asyncio.run(scenario())


@pytest.mark.parametrize('sid,out', [(44, False), (OWNER, False), (OWNER, True), (999, True)])
def test_no_admin_owner_self_or_outgoing_exemptions(sid, out, monkeypatch):
    async def scenario():
        b = bot()
        b.bot_account_id = sid
        ev = event('18', sid=sid, out=out)
        monkeypatch.setattr(report.Service, 'biography', AsyncMock(return_value=''))
        report.observe(b, ev)
        await drain(b)
        b.client.send_message.assert_awaited_once()
    asyncio.run(scenario())


def test_last_name_caption_fallback_identity_and_replay(monkeypatch):
    async def scenario():
        b = bot()
        ev = event('', last='۱۹')
        ev.message.caption = '𝟏𝟖᪹'
        ev.sender.username = None
        monkeypatch.setattr(report.Service, 'biography', AsyncMock(return_value=''))
        assert report.observe(b, ev)
        assert not report.observe(b, ev)
        await drain(b)
        assert not report.observe(b, ev)
        content = b.client.send_message.call_args.args[1]
        assert content.startswith('کاربر : 44\n')
        assert 'نام : سارا ۱۹' in content and 'پیامش : 𝟏𝟖᪹' in content
        ev.message.caption = '19'
        assert report.observe(b, ev)
        await drain(b)
        assert b.client.send_message.await_count == 2
    asyncio.run(scenario())


def test_bio_failure_keeps_name_and_message(monkeypatch):
    async def scenario():
        b = bot()
        monkeypatch.setattr(report.Service, 'biography', AsyncMock(side_effect=TimeoutError))
        report.observe(b, event('19', name='18'))
        await drain(b)
        content = b.client.send_message.call_args.args[1]
        assert 'نام : 18' in content and 'پیامش : 19' in content
        assert 'بیوگرافی' not in content
    asyncio.run(scenario())


def test_shared_cache_and_fetch(monkeypatch):
    async def scenario():
        service = report.Service(bot())
        cached = ('ok', '۱۸')
        monkeypatch.setattr(user_profile_cache, 'get_cached', lambda uid: cached)
        fetch = AsyncMock(return_value=('ok', '19'))
        monkeypatch.setattr(bio_link_service, 'fetch_about', fetch)
        assert await service.biography(NS(id=44)) == '۱۸'
        fetch.assert_not_awaited()
        cached = None
        assert await service.biography(NS(id=44)) == '19'
        fetch.assert_awaited_once()
    asyncio.run(scenario())


def test_owner_changed_before_send_never_leaks(monkeypatch):
    async def scenario():
        b = bot()
        async def resolve(*args, **kwargs):
            monkeypatch.setattr(report, 'is_global_owner', lambda uid: False)
            return 'stale-owner-peer'
        monkeypatch.setattr(report.Service, 'biography', AsyncMock(return_value=''))
        monkeypatch.setattr(owner_private, 'resolve_private_owner_peer', resolve)
        report.observe(b, event('18'))
        await drain(b)
        b.client.send_message.assert_not_awaited()
    asyncio.run(scenario())


def test_private_channel_and_missing_owner_not_reported(monkeypatch):
    async def scenario():
        b = bot()
        assert not report.observe(b, event('18', group=False))
        assert not report.observe(b, event('18', sid=-123))
        monkeypatch.setattr(report, 'get_owner', lambda: {})
        assert not report.observe(b, event('18'))
        b.client.send_message.assert_not_awaited()
    asyncio.run(scenario())


def test_missing_cached_sender_resolved_asynchronously(monkeypatch):
    async def scenario():
        b = bot()
        ev = event()
        sender = ev.sender
        sender.first_name = '۱۹'
        ev.sender = None
        ev.get_sender = AsyncMock(return_value=sender)
        monkeypatch.setattr(report.Service, 'biography', AsyncMock(return_value=''))
        report.observe(b, ev)
        ev.get_sender.assert_not_awaited()
        await drain(b)
        assert 'نام : ۱۹' in b.client.send_message.call_args.args[1]
    asyncio.run(scenario())


def test_backpressure_is_bounded(monkeypatch):
    async def scenario():
        b = bot()
        service = b._numeric_marker_service = report.Service(b)
        service.tasks = set(range(1024))
        assert not report.observe(b, event('18'))
        assert not service.seen
    asyncio.run(scenario())


def test_long_emoji_fields_preserve_match_under_message_limit():
    value = '😀' * 3000 + '𝟏𝟖᪹' + '😀' * 3000
    result = report.payload(NS(username='member'), 44, value, value, value, 'https://splus.ir/c/1/2')
    assert result.count('𝟏𝟖᪹') == 3
    assert len(result.encode('utf-16-le')) // 2 < 4096
    assert 'متن کوتاه شده' in result


def test_flood_wait_backs_off_all_uncached_profiles_without_losing_text(monkeypatch):
    async def scenario():
        b = bot()
        service = report.Service(b)
        fetch = AsyncMock(return_value=('flood_wait', None))
        monkeypatch.setattr(bio_link_service, 'fetch_about', fetch)
        monkeypatch.setattr(user_profile_cache, 'get_cached', lambda uid: None)
        assert await service.biography(NS(id=44)) == ''
        assert await service.biography(NS(id=45)) == ''
        assert fetch.await_count == 1
        assert service.profile_flood_until > report.time.monotonic()
        # Cached biographies remain usable during service backoff.
        monkeypatch.setattr(user_profile_cache, 'get_cached', lambda uid: ('ok', '19'))
        assert await service.biography(NS(id=45)) == '19'
    asyncio.run(scenario())


def test_no_access_backoff_is_per_user_not_role(monkeypatch):
    async def scenario():
        service = report.Service(bot())
        fetch = AsyncMock(return_value=('no_access', None))
        monkeypatch.setattr(bio_link_service, 'fetch_about', fetch)
        monkeypatch.setattr(user_profile_cache, 'get_cached', lambda uid: None)
        assert await service.biography(NS(id=44)) == ''
        assert await service.biography(NS(id=44)) == ''
        assert fetch.await_count == 1
    asyncio.run(scenario())
