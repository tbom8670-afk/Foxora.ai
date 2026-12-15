"""Owner-only active-group bans: exact identity, replay safety and bounded RPCs."""
import asyncio
import sqlite3
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from splusthon.tl import types, functions
from modules import owner_global_kick as kick, group_storage, group_expiry, admin_tools
from modules.group_id import normalize_group_id

OWNER, BOT, TARGET = 91001, 92002, 93003
CHAT = -1000000000001


def user(uid=TARGET, username='target_user', **kwargs):
    return types.User(id=uid, user_type=None, access_hash=uid * 7,
                      username=username, first_name='کاربر', **kwargs)


class UserNotParticipantError(Exception):
    pass


class FloodWaitError(Exception):
    seconds = 30


class Client:
    def __init__(self):
        self.entity = user()
        self.roles = {}
        self.lookups = []
        self.requests = []
        self.on_membership = None
        self.get_me = AsyncMock(return_value=NS(id=BOT))
        self.send_message = AsyncMock(return_value=NS(id=100))

    async def get_entity(self, token):
        self.lookups.append(token)
        if isinstance(self.entity, Exception):
            raise self.entity
        return self.entity

    async def get_input_entity(self, entity):
        if isinstance(entity, types.User):
            return types.InputPeerUser(entity.id, entity.access_hash)
        if isinstance(entity, int) and entity < 0:
            return types.InputPeerChannel(int(normalize_group_id(entity)), 900)
        raise ValueError('unsupported peer')

    async def __call__(self, request):
        assert isinstance(request, functions.channels.GetParticipantRequest)
        self.requests.append(request)
        gid = request.channel.channel_id
        role = self.roles.get(gid, types.ChannelParticipant(TARGET, None))
        if self.on_membership:
            self.on_membership(gid)
        if isinstance(role, Exception):
            raise role
        return NS(participant=role)


class Event:
    def __init__(self, text='کیک @target_user', *, actor=OWNER, mid=12, private=True):
        self.chat_id = OWNER if private else CHAT
        self.sender_id = actor
        self.sender = NS(id=actor)
        self.is_private = private
        self.is_group = not private
        self.out = False
        self.message = NS(id=mid, message=text, caption='', edit_date=None, fwd_from=None)
        self.replies = []

    async def reply(self, text, **kwargs):
        self.replies.append(text)
        return NS(id=100)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(kick, 'DB_PATH', tmp_path / 'kick.sqlite3')
    monkeypatch.setattr(kick, 'GROUP_DELAY', 0)
    monkeypatch.setattr(kick, 'deliver_failure', AsyncMock(return_value=False))
    authority = NS(uid=OWNER)
    monkeypatch.setattr(kick, 'is_global_owner', lambda uid: str(uid) == str(authority.uid))
    monkeypatch.setattr(kick, 'known_bot_id', lambda **kwargs: BOT)
    def self_target(value, **kwargs):
        return (getattr(value, 'id', None) or getattr(value, 'user_id', None) or value) == BOT
    monkeypatch.setattr(kick, 'is_self_target', self_target)
    monkeypatch.setattr(group_storage, 'FILE', tmp_path / 'groups.json')
    monkeypatch.setattr(group_storage, '_cache', None)
    monkeypatch.setattr(group_storage, '_cache_mtime', None)
    monkeypatch.setattr(group_expiry, 'is_expired', lambda gid: False)
    group_storage.save_groups({'1': {'active': True}, '2': {'active': True}, '3': {'active': False}})
    client = Client()
    bot = NS(client=client, bot_account_id=BOT,
             admin_actions=NS(force_ban_user=AsyncMock(return_value=True), ban_user=AsyncMock()),
             logger=NS(log_error=lambda text: None), reply_input_peer_cache={})
    return NS(bot=bot, client=client, authority=authority)


async def execute(env, event=None):
    event = Event() if event is None else event
    assert await kick.handle(env.bot, event)
    task = env.bot._owner_global_kick.task
    if task is not None:
        await task
    return event


@pytest.mark.parametrize('text,expected', [
    ('کیک 12345', 12345), ('کیک ۱۲۳۴۵', 12345), ('كیك ١٢٣٤٥', 12345),
    ('کیک @target_user', '@target_user'), ('کیک target_user', '@target_user'),
    ('  کیک\n@target_user  ', '@target_user'),
])
def test_exact_command_and_target_parsing(text, expected):
    assert kick.command(text)
    assert kick.target_token(text) == expected


@pytest.mark.parametrize('text', ['کیک', 'کیک 0', 'کیک -123', 'کیک 1 2', 'کیک @a',
                                  'کیک https://splus.ir/u', 'کیک نام نمایشی', 'کیک 999999999999999999999999'])
def test_no_ambiguous_or_non_user_target(text):
    with pytest.raises(ValueError):
        kick.target_token(text)


@pytest.mark.parametrize('actor', [None, 4, TARGET, BOT])
def test_only_global_owner_no_target_lookup_or_group_action(env, actor):
    async def run():
        event = Event(actor=actor)
        assert not await kick.handle(env.bot, event)
        assert not env.client.lookups and not env.client.requests
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert not kick.DB_PATH.exists()
    asyncio.run(run())


@pytest.mark.parametrize('private,out', [(True, False), (True, True), (False, False), (False, True)])
def test_private_group_and_owner_outgoing_routes_work(env, private, out):
    async def run():
        event = Event(private=private)
        event.out = out
        await execute(env, event)
        calls = env.bot.admin_actions.force_ban_user.call_args_list
        assert [c.args[:2] for c in calls] == [(-1000000000001, TARGET), (-1000000000002, TARGET)]
        env.bot.admin_actions.ban_user.assert_not_awaited()
        assert all(isinstance(c.kwargs['chat'], types.InputPeerChannel) for c in calls)
        assert all(c.kwargs['user'].id == TARGET for c in calls)
        assert 'بن دائمی موفق: 2' in event.replies[-1]
        assert 'بررسی‌نشده: 0' in event.replies[-1]
        assert env.client.lookups == ['@target_user']
        assert len(env.client.requests) == 2
    asyncio.run(run())


def test_expired_inactive_groups_and_duplicate_keys(env, monkeypatch):
    async def run():
        group_storage.save_groups({'1': {'active': True}, str(CHAT): {'active': True},
                                   '2': {'active': True}, '3': {'active': False}, 'bad': {'active': True}})
        monkeypatch.setattr(group_expiry, 'is_expired', lambda gid: normalize_group_id(gid) == '2')
        event = await execute(env)
        assert env.bot.admin_actions.force_ban_user.await_count == 1
        assert 'گروه‌های فعال انتخاب‌شده: 1' in event.replies[-1]
    asyncio.run(run())


def test_legacy_negative_registered_key_is_still_active(env):
    async def run():
        group_storage.save_groups({str(CHAT): {'active': True}})
        await execute(env)
        env.bot.admin_actions.force_ban_user.assert_awaited_once()
    asyncio.run(run())


@pytest.mark.parametrize('uid', [OWNER, BOT])
@pytest.mark.parametrize('numeric', [True, False])
def test_global_owner_and_bot_are_always_protected(env, uid, numeric):
    async def run():
        env.client.entity = user(uid)
        event = Event(f'کیک {uid}' if numeric else 'کیک @target_user')
        await execute(env, event)
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert not env.client.requests
        assert any('قابل کیک نیستند' in text for text in event.replies)
    asyncio.run(run())


@pytest.mark.parametrize('role', [
    types.ChannelParticipantAdmin(TARGET, OWNER, None, types.ChatAdminRights()),
    types.ChannelParticipantCreator(TARGET, types.ChatAdminRights()),
    types.ChannelParticipantBanned(types.PeerUser(TARGET), OWNER, None,
                                  types.ChatBannedRights(until_date=None, send_messages=True), left=False),
])
def test_native_roles_and_currently_muted_targets_are_attempted_without_local_exemptions(env, role, monkeypatch):
    async def run():
        group_storage.set_group_owner('1', TARGET)
        def not_allowed_to_gate(*args, **kwargs):
            raise AssertionError('local registered admin / VIP gate must not apply here')
        monkeypatch.setattr(admin_tools, 'has_admin_permission', not_allowed_to_gate)
        env.client.roles = {1: role, 2: role}
        await execute(env)
        assert env.bot.admin_actions.force_ban_user.await_count == 2
    asyncio.run(run())


def test_absent_and_already_banned_are_not_counted_as_new_bans(env):
    async def run():
        env.client.roles = {
            1: types.ChannelParticipantLeft(types.PeerUser(TARGET)),
            2: types.ChannelParticipantBanned(types.PeerUser(TARGET), OWNER, None,
                 types.ChatBannedRights(until_date=None, view_messages=True), left=True)}
        event = await execute(env)
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert 'عضو نبود: 1' in event.replies[-1]
        assert 'از قبل بن شده: 1' in event.replies[-1]
        assert 'بن دائمی موفق: 0' in event.replies[-1]
    asyncio.run(run())


def test_not_participant_error_is_absent_not_success(env):
    async def run():
        env.client.roles = {1: UserNotParticipantError(), 2: UserNotParticipantError()}
        event = await execute(env)
        assert 'عضو نبود: 2' in event.replies[-1]
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('bad_role', [
    types.ChannelParticipant(TARGET + 1, None), NS(user_id=TARGET),
    types.ChannelParticipantBanned(types.PeerUser(TARGET), OWNER, None,
                                  types.ChatBannedRights(until_date=None, send_messages=True), left=None),
])
def test_unknown_or_mismatched_membership_is_fail_closed(env, bad_role):
    async def run():
        env.client.roles = {1: bad_role, 2: bad_role}
        event = await execute(env)
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert 'خطا یا نتیجهٔ نامشخص: 2' in event.replies[-1]
    asyncio.run(run())


@pytest.mark.parametrize('entity,text', [
    (NS(id=TARGET, title='not a user'), 'کیک 93003'),
    (user(TARGET + 1), 'کیک 93003'),
    (user(username='different'), 'کیک @target_user'),
    (user(deleted=True), 'کیک @target_user'),
    (ValueError('unresolvable numeric ID'), 'کیک 93003'),
])
def test_identity_resolution_never_guesses_or_uses_raw_zero_hash_id(env, entity, text):
    async def run():
        env.client.entity = entity
        await execute(env, Event(text))
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert not env.client.requests
    asyncio.run(run())


def test_group_peer_mismatch_does_not_act_on_wrong_group(env, monkeypatch):
    async def run():
        original = env.client.get_input_entity
        async def wrong(entity):
            if isinstance(entity, int):
                return types.InputPeerChannel(999, 900)
            return await original(entity)
        monkeypatch.setattr(env.client, 'get_input_entity', wrong)
        await execute(env)
        assert not env.client.requests
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())


def test_owner_change_during_membership_read_stops_before_ban(env):
    async def run():
        env.client.on_membership = lambda gid: setattr(env.authority, 'uid', 555)
        await execute(env)
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert len(env.client.requests) == 1
    asyncio.run(run())


def test_group_deactivated_during_read_is_skipped(env):
    async def run():
        env.client.on_membership = lambda gid: group_storage.deactivate_group(gid, 'test')
        event = await execute(env)
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert 'به‌علت تغییر وضعیت گروه رد شد: 2' in event.replies[-1]
    asyncio.run(run())


def test_same_message_is_not_replayed_even_after_service_restart(env):
    async def run():
        event = await execute(env)
        assert env.bot.admin_actions.force_ban_user.await_count == 2
        del env.bot._owner_global_kick
        assert await kick.handle(env.bot, event)
        assert env.bot._owner_global_kick.task is None
        assert env.bot.admin_actions.force_ban_user.await_count == 2
        assert 'قبلاً ثبت شده' in event.replies[-1]
        with sqlite3.connect(str(kick.DB_PATH)) as db:
            row = db.execute('SELECT status,target_id,result FROM requests').fetchone()
        assert row[0] == 'done' and row[1] == TARGET
        assert 'banned' in row[2]
    asyncio.run(run())


@pytest.mark.parametrize('field', ['is_edit', 'forward', 'fwd_from'])
def test_edited_and_forwarded_commands_do_not_execute(env, field):
    async def run():
        event = Event()
        setattr(event, field, True)
        assert await kick.handle(env.bot, event)
        assert not env.client.lookups and not kick.DB_PATH.exists()
    asyncio.run(run())


def test_conflicting_sender_identity_is_rejected(env):
    async def run():
        event = Event()
        event.sender = NS(id=TARGET)
        assert await kick.handle(env.bot, event)
        assert not env.client.lookups and not kick.DB_PATH.exists()
    asyncio.run(run())


@pytest.mark.parametrize('error', [FloodWaitError(), TimeoutError()])
def test_flood_or_ambiguous_ban_timeout_stops_without_retry(env, error):
    async def run():
        env.bot.admin_actions.force_ban_user.side_effect = error
        event = await execute(env)
        assert env.bot.admin_actions.force_ban_user.await_count == 1
        assert 'خطا یا نتیجهٔ نامشخص: 1' in event.replies[-1]
        assert 'بررسی‌نشده: 1' in event.replies[-1]
        assert 'متوقف شد' in event.replies[-1]
    asyncio.run(run())


def test_native_permission_failure_is_truthful_and_does_not_demote(env):
    async def run():
        env.bot.admin_actions.force_ban_user.return_value = False
        event = await execute(env)
        assert env.bot.admin_actions.force_ban_user.await_count == 2
        assert 'بن دائمی موفق: 0' in event.replies[-1]
        assert 'خطا یا نتیجهٔ نامشخص: 2' in event.replies[-1]
    asyncio.run(run())


def test_only_one_job_can_be_active(env, monkeypatch):
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        original = env.client.get_entity
        async def slow(token):
            entered.set()
            await release.wait()
            return await original(token)
        monkeypatch.setattr(env.client, 'get_entity', slow)
        first, second = Event(mid=1), Event(mid=2)
        assert await kick.handle(env.bot, first)
        await entered.wait()
        assert await kick.handle(env.bot, second)
        assert any('در حال اجراست' in text for text in second.replies)
        release.set()
        await env.bot._owner_global_kick.task
        assert env.bot.admin_actions.force_ban_user.await_count == 2
    asyncio.run(run())


def test_missing_source_id_and_bad_argument_have_no_action(env):
    async def run():
        for event in [Event(mid=None), Event('کیک'), Event('کیک -1')]:
            assert await kick.handle(env.bot, event)
        assert not env.client.lookups and not kick.DB_PATH.exists()
    asyncio.run(run())


def test_unknown_bot_identity_fails_closed(env, monkeypatch):
    async def run():
        monkeypatch.setattr(kick, 'known_bot_id', lambda **kwargs: None)
        env.client.get_me.return_value = NS(id=None)
        await execute(env)
        assert not env.client.lookups
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('text', [f'کیک {TARGET}', 'کیک ۹۳۰۰۳', 'کیک @TARGET_USER'])
def test_id_and_username_inputs_execute_against_same_resolved_user(env, text):
    async def run():
        await execute(env, Event(text))
        assert env.bot.admin_actions.force_ban_user.await_count == 2
        assert all(call.args[1] == TARGET for call in env.bot.admin_actions.force_ban_user.call_args_list)
    asyncio.run(run())


def test_real_force_ban_is_permanent_even_when_group_punishment_is_mute(env, monkeypatch):
    from modules.admin_actions import AdminActions
    from modules.cache_manager import PermissionCircuitBreaker
    from modules import punishment_mode, banned_storage
    async def run():
        saved = []
        monkeypatch.setattr(punishment_mode, 'is_mute', lambda gid: True)
        monkeypatch.setattr(banned_storage, 'add_banned', lambda *args, **kwargs: saved.append((args, kwargs)))
        env.client.edit_permissions = AsyncMock(return_value=NS(id=99))
        env.bot.logger.log_action = lambda *args, **kwargs: None
        actions = AdminActions(env.client, env.bot.logger, {}, bot_account_id=BOT,
                               circuit_breaker=PermissionCircuitBreaker())
        actions.mute_user = AsyncMock(side_effect=AssertionError('must ban, never mute'))
        env.bot.admin_actions = actions
        event = await execute(env)
        assert env.client.edit_permissions.await_count == 2
        for call in env.client.edit_permissions.call_args_list:
            assert call.kwargs['view_messages'] is False
            assert call.kwargs['until_date'] is None
        actions.mute_user.assert_not_awaited()
        assert len(saved) == 2
        assert all(args[1] == TARGET for args, kwargs in saved)
        assert 'بن دائمی موفق: 2' in event.replies[-1]
    asyncio.run(run())


def test_claim_disk_failure_does_not_execute_untracked_request(env, monkeypatch):
    async def run():
        def broken(*args):
            raise OSError('disk unavailable')
        monkeypatch.setattr(kick, 'claim', broken)
        event = Event()
        assert await kick.handle(env.bot, event)
        assert env.bot._owner_global_kick.task is None
        assert not env.client.lookups
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())


def test_failed_source_reply_uses_only_validated_owner_dm_without_losing_job(env, monkeypatch):
    from modules import owner_private
    async def run():
        resolver = AsyncMock(return_value=types.InputPeerUser(OWNER, 10))
        monkeypatch.setattr(owner_private, 'resolve_private_owner_peer', resolver)
        event = Event()
        event.reply = AsyncMock(side_effect=RuntimeError('source unavailable'))
        await execute(env, event)
        assert env.bot.admin_actions.force_ban_user.await_count == 2
        assert env.client.send_message.await_count >= 1
        assert all(call.args[0].user_id == OWNER for call in env.client.send_message.call_args_list)
    asyncio.run(run())


def test_new_groups_activated_after_start_are_not_silently_added_to_snapshot(env):
    async def run():
        env.client.on_membership = lambda gid: group_storage.activate_group('3', 'new')
        await execute(env)
        assert [r.channel.channel_id for r in env.client.requests] == [1, 2]
    asyncio.run(run())


def test_no_active_groups_means_no_membership_scan_or_ban(env):
    async def run():
        group_storage.save_groups({})
        event = await execute(env)
        assert not env.client.requests
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert 'گروه‌های فعال انتخاب‌شده: 0' in event.replies[-1]
    asyncio.run(run())


def test_non_command_does_not_claim_or_read_target(env):
    async def run():
        for text in ['سلام', 'کیک‌ها', 'این کیک @target_user', 'بن @target_user']:
            assert not await kick.handle(env.bot, Event(text))
        assert not kick.DB_PATH.exists() and not env.client.lookups
    asyncio.run(run())



def test_username_resolving_to_self_is_protected_before_input_self_peer(env, monkeypatch):
    async def run():
        env.client.entity = user(BOT, is_self=True)
        resolver = AsyncMock(return_value=types.InputPeerSelf())
        monkeypatch.setattr(env.client, 'get_input_entity', resolver)
        event = await execute(env)
        resolver.assert_not_awaited()
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
        assert any('قابل کیک نیستند' in text for text in event.replies)
    asyncio.run(run())


def test_input_peer_resolving_to_different_user_is_rejected(env, monkeypatch):
    async def run():
        monkeypatch.setattr(env.client, 'get_input_entity', AsyncMock(
            return_value=types.InputPeerUser(TARGET + 1, 100)))
        await execute(env)
        assert not env.client.requests
        env.bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())
