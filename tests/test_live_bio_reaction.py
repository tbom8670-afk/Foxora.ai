"""Live bio regressions: recheck clean users and act on the triggering message."""
import asyncio
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from modules import bio_link_service as bio, bio_link_storage as store
from modules import user_profile_cache, full_user_shared, native_admin_exemption, live_profile_checks as live
from modules.profile_guard import service, guard
from handlers import message_handler as handler
from test_bio_link_guard import _setup_group, _make_bot, FakeEvent, FakeClient


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    from modules import message_dedup
    message_dedup.reset()
    live.clear()
    bio.reset_runtime_state()
    service.clear()
    user_profile_cache.clear()
    monkeypatch.setattr(service, '_semaphore', None)
    monkeypatch.setattr(service, '_locks', {})
    monkeypatch.setattr(service, 'rpc_min_interval', lambda: 0)
    monkeypatch.setattr(bio, 'rpc_delay', lambda: 0)
    monkeypatch.setattr(bio, 'fetch_native_role', AsyncMock(return_value=None))
    monkeypatch.setattr(native_admin_exemption, 'exempt', AsyncMock(return_value=False))
    monkeypatch.setattr(handler, '_is_native_group_admin', AsyncMock(return_value=False))
    yield
    from modules import message_dedup
    message_dedup.reset()
    live.clear()
    bio.reset_runtime_state()
    service.clear()
    user_profile_cache.clear()


def test_clean_link_record_rechecked_promptly_not_after_six_hours(tmp_path, monkeypatch):
    _setup_group(tmp_path, monkeypatch, -100123)
    store.set_user(-100123, 234, link=False, status='ok')
    record = store.get_user(-100123, 234)
    now = time.time()
    monkeypatch.setattr(bio.time, 'time', lambda: now + 16)
    assert bio.needs_check(-100123, 234)


def test_bio_about_cache_does_not_hide_added_link_for_45_seconds():
    client = FakeClient(about='سلام')
    bot = NS(client=client, logger=None)
    user = NS(id=234, access_hash=55)
    async def scenario():
        assert await bio.fetch_about(bot, user) == ('ok', 'سلام')
        for key, (_, value) in list(user_profile_cache._CACHE.items()):
            user_profile_cache._CACHE[key] = (time.monotonic() - 20, value)
        full_user_shared.clear()
        client.about = 'https://example.com'
        assert await bio.fetch_about(bot, user) == ('ok', 'https://example.com')
    asyncio.run(scenario())


def test_clean_word_snapshot_is_not_reused_for_a_minute(monkeypatch):
    monkeypatch.setenv('PROFILE_GUARD_AWAIT_TIMEOUT', '0')
    service._cache['234'] = {'status': 'ok', 'about': 'سلام', 'ts': time.time() - 16}
    monkeypatch.setattr(service, '_fetch', AsyncMock(return_value={
        'status': 'ok', 'about': 'واژه ممنوع', 'ts': time.time()}))
    async def scenario():
        assert await service.snapshot_waited(None, NS(id=234)) is None
        for _ in range(20):
            await asyncio.sleep(0)
        assert service._cache['234']['about'] == 'واژه ممنوع'
    asyncio.run(scenario())


def test_first_link_message_is_moderated_after_fetch_without_second_message(tmp_path, monkeypatch):
    chat = -100123
    _setup_group(tmp_path, monkeypatch, chat)
    monkeypatch.setenv('BIO_LINK_CHECK_ON_MESSAGE', '1')
    monkeypatch.setenv('BIO_LINK_AWAIT_FIRST_CHECK', '0')
    monkeypatch.setenv('PROFILE_GUARD_AWAIT_TIMEOUT', '0')
    bot, deleted, tracker, actions = _make_bot(tmp_path, monkeypatch)
    bot.client = FakeClient(about='https://example.com')
    sender = NS(id=234, username='ordinary_user', first_name='عضو', access_hash=55)
    async def scenario():
        await handler.handle_new_message(bot, FakeEvent(chat, sender, 'سلام دوستان', msg_id=881))
        for _ in range(150):
            await asyncio.sleep(0.002)
            if actions.warnings:
                break
        assert len(actions.warnings) == 1
        assert any(881 in ids for _, ids in deleted)
    asyncio.run(scenario())


def test_clean_word_profile_does_not_fetch_native_role_on_every_message(monkeypatch):
    monkeypatch.setattr(guard.storage, 'is_enabled', lambda *a: True)
    monkeypatch.setattr(guard.filters, 'is_empty', lambda: False)
    monkeypatch.setattr(guard.filters, 'channel_names', lambda: [])
    monkeypatch.setattr(guard.filters, 'bio_sentences', lambda: ['ممنوع'])
    monkeypatch.setattr(guard, '_is_exempt', lambda *a: False)
    monkeypatch.setattr(guard.penalties, 'is_permanent', lambda *a: False)
    monkeypatch.setattr(guard.penalties, 'is_watched', lambda *a: False)
    monkeypatch.setattr(service, 'snapshot_waited', AsyncMock(return_value={
        'status': 'ok', 'about': 'سلام دوستان', 'ts': time.time()}))
    asyncio.run(guard.guard_message(NS(bot_account_id=999), NS(is_private=False),
                                    -100123, 234, NS(id=234), 881))
    native_admin_exemption.exempt.assert_not_awaited()


def profile_setup(tmp_path, monkeypatch, *, text='عبارت اختصاصی ممنوع'):
    chat = -100123
    _setup_group(tmp_path, monkeypatch, chat)
    monkeypatch.setenv('PROFILE_GUARD_AWAIT_TIMEOUT', '0')
    monkeypatch.setattr(guard.storage, 'is_enabled', lambda *a: True)
    monkeypatch.setattr(guard.filters, 'is_empty', lambda: False)
    monkeypatch.setattr(guard.filters, 'channel_names', lambda: [])
    monkeypatch.setattr(guard.filters, 'bio_sentences', lambda: ['عبارت اختصاصی ممنوع'])
    monkeypatch.setattr(guard.penalties, 'is_permanent', lambda *a: False)
    monkeypatch.setattr(guard.penalties, 'is_watched', lambda *a: False)
    monkeypatch.setattr(guard.penalties, 'record', lambda *a: None)
    bot, deleted, tracker, actions = _make_bot(tmp_path, monkeypatch)
    bot.client.delete_messages = AsyncMock(return_value=[True])
    bot.client.send_message = AsyncMock(return_value=NS(id=2000))
    sender = NS(id=234, username='ordinary_user', first_name='عضو', access_hash=55)
    monkeypatch.setattr(service, '_fetch', AsyncMock(side_effect=lambda *a, **kw: {
        'status': 'ok', 'about': text, 'ts': time.time(), 'channel_id': None}))
    return chat, bot, sender, actions


async def settle():
    for _ in range(5):
        tasks = list(live._TASKS.values())
        if not tasks:
            break
        await asyncio.gather(*(asyncio.shield(t) for t in tasks))
        await asyncio.sleep(0)


def test_custom_bio_word_moderates_triggering_message_without_second_message(tmp_path, monkeypatch):
    chat, bot, sender, actions = profile_setup(tmp_path, monkeypatch)
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        async def slow(*a, **kw):
            started.set()
            await release.wait()
            return {'status': 'ok', 'about': 'عبارت اختصاصی ممنوع', 'ts': time.time()}
        monkeypatch.setattr(service, '_fetch', slow)
        event = FakeEvent(chat, sender, 'سلام', msg_id=881)
        assert not await guard.guard_message(bot, event, chat, sender.id, sender, 881)
        await started.wait()
        assert not actions.mutes
        release.set()
        await settle()
        assert actions.mutes == [(chat, sender.id)]
        assert bot.client.delete_messages.await_args.args[1] == [881]
    asyncio.run(scenario())


@pytest.mark.parametrize('change', ['disabled', 'inactive', 'expired', 'vip', 'admin', 'unknown_role'])
def test_deferred_word_rechecks_settings_and_protection(tmp_path, monkeypatch, change):
    from modules import group_storage, group_expiry
    chat, bot, sender, actions = profile_setup(tmp_path, monkeypatch)
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        async def slow(*a, **kw):
            started.set()
            await release.wait()
            return {'status': 'ok', 'about': 'عبارت اختصاصی ممنوع', 'ts': time.time()}
        monkeypatch.setattr(service, '_fetch', slow)
        await guard.guard_message(bot, FakeEvent(chat, sender, 'سلام'), chat, sender.id, sender, 881)
        await started.wait()
        if change == 'disabled':
            monkeypatch.setattr(guard.storage, 'is_enabled', lambda *a: False)
        elif change == 'inactive':
            monkeypatch.setattr(group_storage, 'is_active', lambda *a: False)
        elif change == 'expired':
            monkeypatch.setattr(group_expiry, 'is_expired', lambda *a: True)
        elif change == 'vip':
            monkeypatch.setattr(bio, 'local_exemption', lambda *a: 'vip')
        elif change == 'admin':
            monkeypatch.setattr(native_admin_exemption, 'exempt', AsyncMock(return_value=True))
        else:
            monkeypatch.setattr(native_admin_exemption, 'exempt', AsyncMock(side_effect=RuntimeError('unknown')))
        release.set()
        await settle()
        assert not actions.mutes
        bot.client.delete_messages.assert_not_awaited()
    asyncio.run(scenario())


def test_one_slow_profile_does_not_block_another_user(monkeypatch):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        async def fetch(bot, user, **kw):
            if user.id == 234:
                entered.set()
                await release.wait()
            return {'status': 'ok', 'about': 'ok', 'ts': time.time()}
        monkeypatch.setattr(service, '_fetch', fetch)
        slow = asyncio.create_task(service.snapshot(None, NS(id=234)))
        await entered.wait()
        fast = await asyncio.wait_for(service.snapshot(None, NS(id=235)), .2)
        assert fast['status'] == 'ok'
        release.set()
        await slow
    asyncio.run(scenario())


def test_five_groups_one_live_getfulluser_rpc(tmp_path, monkeypatch):
    _setup_group(tmp_path, monkeypatch, -100123)
    monkeypatch.setenv('BIO_LINK_CHECK_ON_MESSAGE', '1')
    client = FakeClient(about='https://example.com')
    bot = NS(client=client, logger=None)
    user = NS(id=234, access_hash=55)
    async def scenario():
        await asyncio.gather(*(bio.wait_for_check(bot, group, user)
                               for group in range(-100130, -100125)))
        assert client.calls == 1
        assert all(store.get_user(group, user.id)['link']
                   for group in range(-100130, -100125))
    asyncio.run(scenario())


def test_two_clients_same_user_id_never_share_another_accounts_bio():
    one, two = FakeClient(about='https://example.com'), FakeClient(about='سلام')
    user = NS(id=234, access_hash=55)
    async def scenario():
        assert await bio.fetch_about(NS(client=one), user) == ('ok', 'https://example.com')
        assert await bio.fetch_about(NS(client=two), user) == ('ok', 'سلام')
        assert one.calls == two.calls == 1
    asyncio.run(scenario())


def test_removed_link_clears_old_positive_before_deferred_warning(tmp_path, monkeypatch):
    chat = -100123
    _setup_group(tmp_path, monkeypatch, chat)
    monkeypatch.setenv('BIO_LINK_CHECK_ON_MESSAGE', '1')
    store.set_user(chat, 234, link=True, label='دامنه', checked_at=time.time() - 100)
    bot, deleted, tracker, actions = _make_bot(tmp_path, monkeypatch)
    bot.client = FakeClient(about='سلام')
    sender = NS(id=234, username='ordinary_user', access_hash=55)
    async def scenario():
        await handler.handle_new_message(bot, FakeEvent(chat, sender, 'سلام', msg_id=881))
        await settle()
        assert store.get_user(chat, sender.id)['link'] is False
        assert not actions.warnings and not actions.punishes and not deleted
    asyncio.run(scenario())


def test_failed_read_is_unknown_then_same_user_can_recover(tmp_path, monkeypatch):
    chat = -100123
    _setup_group(tmp_path, monkeypatch, chat)
    monkeypatch.setenv('BIO_LINK_CHECK_ON_MESSAGE', '1')
    bot, deleted, tracker, actions = _make_bot(tmp_path, monkeypatch)
    bot.client = FakeClient(error=RuntimeError('temporary API error'))
    sender = NS(id=234, username='ordinary_user', access_hash=55)
    async def scenario():
        await handler.handle_new_message(bot, FakeEvent(chat, sender, 'سلام', msg_id=881))
        await settle()
        assert not actions.warnings and not deleted
        bot.client.error = None
        bot.client.about = 'https://example.com'
        bio._retry_after[(str(chat), str(sender.id))] = time.time() - 1
        await handler.handle_new_message(bot, FakeEvent(chat, sender, 'دوباره سلام', msg_id=882))
        await settle()
        await asyncio.sleep(.01)
        assert len(actions.warnings) == 1
        assert any(882 in ids for _, ids in deleted)
    asyncio.run(scenario())


def test_live_scheduler_deduplicates_bounds_and_releases_on_error(monkeypatch):
    monkeypatch.setattr(live, 'MAX_JOBS', 1)
    async def scenario():
        bot = NS()
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked():
            entered.set()
            await release.wait()
            raise RuntimeError('failure')
        assert live.schedule('profile', bot, 1, 2, blocked)
        assert not live.schedule('profile', bot, 1, 2, blocked)
        assert not live.schedule('profile', bot, 1, 3, blocked)
        await entered.wait()
        release.set()
        await settle()
        assert not live._TASKS
        assert live.schedule('profile', bot, 1, 2, blocked)
        await settle()
    asyncio.run(scenario())


def test_same_event_claim_is_shared_across_word_and_link_paths():
    bot = NS()
    assert live.claim(bot, -100123, 234, 881)
    assert not live.claim(bot, -100123, 234, 881)
    assert live.claim(bot, -100124, 234, 881)
    assert live.claim(bot, -100123, 235, 881)


def test_profile_words_take_priority_over_link_for_the_same_first_message(tmp_path, monkeypatch):
    chat, bot, sender, actions = profile_setup(tmp_path, monkeypatch)
    monkeypatch.setenv('BIO_LINK_CHECK_ON_MESSAGE', '1')
    monkeypatch.setattr(bio, 'fetch_about', AsyncMock(return_value=('ok', 'https://example.com')))
    async def scenario():
        await handler.handle_new_message(bot, FakeEvent(chat, sender, 'سلام', msg_id=881))
        await settle()
        await asyncio.sleep(.01)
        assert actions.mutes == [(chat, sender.id)]
        assert not actions.warnings
    asyncio.run(scenario())


def test_same_clean_user_is_checked_again_when_they_add_a_link(tmp_path, monkeypatch):
    chat = -100123
    _setup_group(tmp_path, monkeypatch, chat)
    monkeypatch.setenv('BIO_LINK_CHECK_ON_MESSAGE', '1')
    bot, deleted, tracker, actions = _make_bot(tmp_path, monkeypatch)
    bot.client = FakeClient(about='بدون تبلیغ')
    sender = NS(id=234, username='ordinary_user', access_hash=55)
    async def scenario():
        await handler.handle_new_message(bot, FakeEvent(chat, sender, 'سلام دوستان', msg_id=881))
        await settle()
        assert not actions.warnings
        assert store.get_user(chat, sender.id)['link'] is False
        # Simulate elapsed time in all evidence layers, without sleeping 20s.
        store.get_user(chat, sender.id)['checked_at'] = time.time() - 20
        for k, (_, value) in list(user_profile_cache._CACHE.items()):
            user_profile_cache._CACHE[k] = (time.monotonic() - 20, value)
        full_user_shared.clear()
        bot.client.about = 'https://example.com'
        await handler.handle_new_message(bot, FakeEvent(chat, sender, 'دوباره سلام دوستان', msg_id=882))
        await settle()
        await asyncio.sleep(.01)
        assert store.get_user(chat, sender.id)['link'] is True
        assert len(actions.warnings) == 1
        assert any(882 in ids for _, ids in deleted)
    asyncio.run(scenario())


def test_force_snapshot_requests_coalesce_and_respect_failure_cooldown(monkeypatch):
    async def scenario():
        async def fetch(*a, **kw):
            await asyncio.sleep(.01)
            return {'status': 'ok', 'about': 'new', 'ts': time.time()}
        operation = AsyncMock(side_effect=fetch)
        monkeypatch.setattr(service, '_fetch', operation)
        got = await asyncio.gather(*(service.snapshot(None, NS(id=234), force=True) for _ in range(8)))
        assert operation.await_count == 1 and all(got)
        service._retry_after['234'] = time.time() + 30
        assert await service.snapshot(None, NS(id=234), force=True) is None
        assert operation.await_count == 1
    asyncio.run(scenario())


def test_background_deadline_does_not_leave_permanent_pending_keys(monkeypatch):
    monkeypatch.setattr(live, 'JOB_TIMEOUT', .01)
    async def scenario():
        async def blocked():
            await asyncio.Event().wait()
        assert live.schedule('profile', NS(), 1, 2, blocked)
        await settle()
        assert not live._TASKS
    asyncio.run(scenario())


def test_installed_sdk_getfulluser_is_shared_by_link_and_words():
    from splusthon import utils
    from splusthon.client.users import UserMethods
    from splusthon.tl import types
    class Wire(UserMethods):
        def __init__(self):
            self.calls = 0
        async def __call__(self, request):
            await request.resolve(self, utils)
            bytes(request)
            assert type(request).__name__ == 'GetFullUserRequest'
            assert request.id.user_id == 234 and request.id.access_hash == 55
            self.calls += 1
            await asyncio.sleep(.005)
            return types.users.UserFull(
                full_user=types.UserFull(id=234, about='https://example.com',
                    settings=types.PeerSettings(), notify_settings=types.PeerNotifySettings(),
                    common_chats_count=0), chats=[], users=[])
    client = Wire()
    bot = NS(client=client, logger=None)
    user = types.User(id=234, user_type=None, access_hash=55, first_name='عضو')
    async def scenario():
        about, snapshot = await asyncio.gather(bio.fetch_about(bot, user), service.snapshot(bot, user))
        assert about == ('ok', 'https://example.com')
        assert snapshot['about'] == about[1]
        assert client.calls == 1
    asyncio.run(scenario())


@pytest.mark.parametrize('consumer', ['link', 'words'])
def test_mismatched_full_user_identity_is_never_evidence(monkeypatch, consumer):
    async def wrong(*a, **kw):
        return NS(full_user=NS(id=999999, about='https://example.com'), chats=[], users=[])
    bot = NS(client=AsyncMock(side_effect=wrong))
    user = NS(id=234, access_hash=55)
    if consumer == 'link':
        assert asyncio.run(bio.fetch_about(bot, user))[0] == 'error'
    else:
        assert asyncio.run(service.snapshot(bot, user)) is None


@pytest.mark.parametrize('change', ['disabled', 'vip', 'native_admin'])
def test_deferred_link_never_warns_after_protection_changes(tmp_path, monkeypatch, change):
    chat = -100123
    _setup_group(tmp_path, monkeypatch, chat)
    monkeypatch.setenv('BIO_LINK_CHECK_ON_MESSAGE', '1')
    bot, deleted, tracker, actions = _make_bot(tmp_path, monkeypatch)
    bot.client = FakeClient(about='https://example.com')
    sender = NS(id=234, username='ordinary_user', access_hash=55)
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        async def slow(*a, **kw):
            started.set()
            await release.wait()
            return 'ok', 'https://example.com'
        monkeypatch.setattr(bio, 'fetch_about', slow)
        await handler.handle_new_message(bot, FakeEvent(chat, sender, 'سلام', msg_id=881))
        await started.wait()
        if change == 'disabled':
            store.set_enabled(chat, False)
        elif change == 'vip':
            monkeypatch.setattr(bio, 'local_exemption', lambda *a: 'vip')
        else:
            monkeypatch.setattr(handler, '_is_native_group_admin', AsyncMock(return_value=True))
        release.set()
        await settle()
        assert not actions.warnings and not actions.punishes and not deleted
    asyncio.run(scenario())


def test_live_checks_preserve_configured_rpc_pacing(tmp_path, monkeypatch):
    _setup_group(tmp_path, monkeypatch, -100123)
    monkeypatch.setenv('BIO_LINK_CHECK_ON_MESSAGE', '1')
    monkeypatch.setattr(bio, 'rpc_delay', lambda: .01)
    starts = []
    async def fetch(*a, **kw):
        starts.append(time.monotonic())
        return 'ok', 'بدون لینک'
    monkeypatch.setattr(bio, 'check_user', fetch)
    async def scenario():
        bot = NS()
        await asyncio.gather(*(bio.wait_for_check(bot, -100123, NS(id=uid)) for uid in (234,235,236)))
        assert len(starts) == 3
        assert all(b - a >= .009 for a, b in zip(starts, starts[1:]))
    asyncio.run(scenario())
