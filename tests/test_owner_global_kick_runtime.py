"""Exercise the installed fork's actual group resolver and ban wire requests."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from splusthon import utils
from splusthon.client.users import UserMethods
from splusthon.client.chats import ChatMethods
from splusthon.errors import NotFoundError, ChatAdminRequiredError
from splusthon.tl import types

from modules import owner_global_kick as kick, owner_kick_support as support
from modules import banned_storage, group_storage
from modules.admin_actions import AdminActions
from test_owner_global_kick import env, Event, execute, user, OWNER, BOT, TARGET


class ColdSession:
    def get_input_entity(self, peer):
        raise ValueError('not cached')


class WireClient(UserMethods, ChatMethods):
    def __init__(self, ids, *, membership_404=False, ack=True):
        self.ids = list(ids)
        self.session = ColdSession()
        self._mb_entity_cache = NS(get=lambda uid: None)
        self.numeric_reads = []
        self.membership_reads = []
        self.dialog_reads = 0
        self.mutations = []
        self.sent = []
        self.membership_404 = membership_404
        self.ack = ack
        self.denied = set()
        self.after_read = None
        self.after_dialog = None
        self.mismatched_role = False
        self.read_error = None

    async def get_entity(self, token):
        return user()

    async def get_me(self, **kwargs):
        return NS(id=BOT)

    async def send_message(self, peer, text, **kw):
        self.sent.append((peer, text))
        return NS(id=70)

    async def iter_dialogs(self, *, limit):
        assert limit == support.DIALOG_LIMIT
        self.dialog_reads += 1
        for gid in [99199, *self.ids]:  # unrelated channel never becomes target
            yield NS(entity=types.Channel(id=gid, title='group', photo=None, date=None,
                                          access_hash=gid + 9000, megagroup=True))
        if self.after_dialog:
            self.after_dialog()

    async def __call__(self, request):
        await request.resolve(self, utils)
        bytes(request)
        name = type(request).__name__
        if name == 'GetChannelsRequest':
            self.numeric_reads.append(request)
            raise NotFoundError(request, 'NOT_FOUND', code=404)
        assert request.channel.channel_id in self.ids
        gid = request.channel.channel_id
        assert request.channel.access_hash == gid + 9000
        assert request.participant.user_id == TARGET
        if name == 'GetParticipantRequest':
            self.membership_reads.append(gid)
            if self.after_read:
                self.after_read(gid)
            if self.read_error is not None:
                raise self.read_error
            if self.membership_404:
                raise NotFoundError(request, 'NOT_FOUND', code=404)
            if self.mismatched_role:
                return NS(participant=types.ChannelParticipant(TARGET + 1, None))
            return NS(participant=types.ChannelParticipant(TARGET, None))
        assert name == 'EditBannedRequest', 'no member scan/demotion/unban/join'
        assert request.banned_rights.view_messages is True
        assert request.banned_rights.until_date is None
        if gid in self.denied:
            raise ChatAdminRequiredError(request)
        self.mutations.append(gid)
        return NS(updates=[]) if self.ack is True else self.ack


def configure(env, monkeypatch, *, ids=range(1, 14), membership_404=False, ack=True):
    ids = list(ids)
    group_storage.save_groups({**{str(g): {'active': True} for g in ids}, '99200': {'active': False}})
    client = WireClient(ids, membership_404=membership_404, ack=ack)
    saved = []
    monkeypatch.setattr(banned_storage, 'add_banned', lambda *a, **kw: saved.append((a, kw)))
    env.bot.logger.log_action = lambda *a, **kw: None
    env.bot.client = client
    env.bot.admin_actions = AdminActions(client, env.bot.logger, {}, bot_account_id=BOT,
        circuit_breaker=NS(can_execute=lambda *a: True, record_success=lambda *a: None,
                           record_failure=lambda *a: None))
    return client, saved


def test_13_cold_groups_recover_from_one_bounded_dialog_read_and_ban_all(env, monkeypatch):
    client, saved = configure(env, monkeypatch)
    event = asyncio.run(execute(env))
    assert len(client.numeric_reads) == 1 and client.dialog_reads == 1
    assert client.membership_reads == client.mutations
    assert sorted(client.mutations) == list(range(1, 14))
    assert len(saved) == 13 and all(a[1] == TARGET for a, _ in saved)
    assert 'بن دائمی موفق: 13' in event.replies[-1]
    assert 'خطا یا نتیجهٔ نامشخص: 0' in event.replies[-1]


def test_membership_404_does_not_block_authorized_ban_with_valid_target_and_group(env, monkeypatch):
    client, saved = configure(env, monkeypatch, membership_404=True)
    event = asyncio.run(execute(env))
    assert sorted(client.mutations) == list(range(1, 14)) and len(saved) == 13
    assert 'بن دائمی موفق: 13' in event.replies[-1]
    assert 'بن با هویت معتبر درخواست شد: 13' in event.replies[-1]


@pytest.mark.parametrize('ack', [None, False])
def test_empty_or_false_ban_ack_never_counts_success_or_creates_ban_record(env, monkeypatch, ack):
    client, saved = configure(env, monkeypatch, ids=[1, 2], ack=ack)
    event = asyncio.run(execute(env))
    assert not saved
    assert 'بن دائمی موفق: 0' in event.replies[-1]
    assert 'خطا یا نتیجهٔ نامشخص: 2' in event.replies[-1]
    args = kick.deliver_failure.await_args.args
    failures = args[-1]
    assert any(key[0] == ('ban_empty_ack' if ack is None else 'ban_false') for key in failures.summary.causes)


def test_native_denial_is_reported_with_stage_rpc_code_and_no_demotion(env, monkeypatch):
    client, saved = configure(env, monkeypatch, ids=[1, 2])
    client.denied = {1, 2}
    event = asyncio.run(execute(env))
    assert not saved and not client.mutations
    assert 'خطا یا نتیجهٔ نامشخص: 2' in event.replies[-1]
    failures = kick.deliver_failure.await_args.args[-1]
    report = failures.text(TARGET, kick.deliver_failure.await_args.args[-2])
    assert 'ChatAdminRequiredError' in report and '400' in report
    assert 'رد درخواست بن دائمی' in report


def test_owner_revocation_during_404_membership_still_prevents_any_ban(env, monkeypatch):
    client, saved = configure(env, monkeypatch, ids=[1, 2], membership_404=True)
    client.after_read = lambda gid: setattr(env.authority, 'uid', OWNER + 1)
    asyncio.run(execute(env))
    assert not client.mutations and not saved


def test_deactivation_during_404_read_is_skipped_not_banned(env, monkeypatch):
    client, saved = configure(env, monkeypatch, ids=[1, 2], membership_404=True)
    def deactivate(gid):
        data = group_storage.load_groups(); data[str(gid)]['active'] = False
        group_storage.save_groups(data)
    client.after_read = deactivate
    event = asyncio.run(execute(env))
    assert not client.mutations and not saved
    assert 'به‌علت تغییر وضعیت گروه رد شد: 2' in event.replies[-1]


def test_successful_membership_with_wrong_identity_is_never_fallback_banned(env, monkeypatch):
    client, saved = configure(env, monkeypatch, ids=[1, 2])
    client.mismatched_role = True
    asyncio.run(execute(env))
    assert not client.mutations and not saved


def test_group_dialog_recovery_rejects_min_and_wrong_peer_types(env, monkeypatch):
    async def run():
        async def bad_dialogs(**kw):
            yield NS(entity=types.User(id=1, user_type=None, access_hash=5))
            yield NS(entity=types.Channel(id=1, title='min', photo=None, date=None, access_hash=10, min=True))
        env.bot.client.get_input_entity = AsyncMock(side_effect=NotFoundError(None, 'NOT_FOUND', code=404))
        env.bot.client.iter_dialogs = bad_dialogs
        peers = support.GroupPeers(env.bot, ['1'])
        with pytest.raises(support.GroupPeerUnavailable):
            await peers.resolve('1')
    asyncio.run(run())


def test_group_dialog_recovery_never_guesses_unseen_groups(env):
    async def run():
        env.bot.client.get_input_entity = AsyncMock(side_effect=NotFoundError(None, 'NOT_FOUND', code=404))
        env.bot.client.get_dialogs = AsyncMock(return_value=[])
        peers = support.GroupPeers(env.bot, ['1', '2'])
        with pytest.raises(support.GroupPeerUnavailable): await peers.resolve('1')
        with pytest.raises(support.GroupPeerUnavailable): await peers.resolve('2')
        assert env.bot.client.get_dialogs.await_count == 1
        assert env.bot.client.get_input_entity.await_count == 1
        with pytest.raises(ValueError): await peers.resolve('3')
    asyncio.run(run())


def test_dialog_scan_is_bounded_and_does_not_use_partial_timeout_results(env, monkeypatch):
    monkeypatch.setattr(support, 'DIALOG_LIMIT', 2)
    async def run():
        yielded = []
        async def dialogs(**kw):
            for gid in range(10, 100):
                yielded.append(gid)
                yield NS(entity=types.Channel(id=gid, title='other', photo=None, date=None, access_hash=gid))
        env.bot.client.get_input_entity = AsyncMock(side_effect=ValueError())
        env.bot.client.iter_dialogs = dialogs
        peers = support.GroupPeers(env.bot, ['1'])
        with pytest.raises(support.GroupPeerUnavailable): await peers.resolve('1')
        assert len(yielded) <= 3
    asyncio.run(run())


@pytest.mark.parametrize('mode', ['ok', 'owner_changed', 'wrong_user', 'group_peer', 'send_error'])
def test_failure_report_private_current_owner_only_no_sensitive_bodies(env, monkeypatch, mode):
    authority = {'id': OWNER}
    monkeypatch.setattr(support, 'is_global_owner', lambda actor: actor == authority['id'])
    async def resolver(*a, **kw):
        if mode == 'owner_changed': authority['id'] += 1
        if mode == 'group_peer': return types.InputPeerChannel(OWNER, 9)
        return types.InputPeerUser(OWNER + 1 if mode == 'wrong_user' else OWNER, 9)
    monkeypatch.setattr(support, 'resolve_private_owner_peer', resolver)
    if mode == 'send_error': env.client.send_message.side_effect = RuntimeError('cannot send')
    failures = support.Failures(); failures.add('1', 'ban_rpc', ValueError('TOKEN=secret access_hash=secret'))
    result = dict(total=1, banned=0, failed=1, remaining=0)
    delivered = asyncio.run(support.deliver_failure(env.bot, OWNER, TARGET, result, failures))
    assert delivered is (mode == 'ok')
    assert env.client.send_message.await_count == (1 if mode in {'ok', 'send_error'} else 0)
    if env.client.send_message.await_count:
        call = env.client.send_message.await_args
        assert call.args[0].user_id == OWNER
        assert 'TOKEN=secret' not in call.args[1] and 'access_hash=' not in call.args[1]
        assert call.kwargs['parse_mode'] is None


@pytest.mark.parametrize('error', [ChatAdminRequiredError(None), RuntimeError('unknown read'), ValueError('bad read')])
def test_non_404_membership_error_never_triggers_fallback_ban(env, monkeypatch, error):
    client, saved = configure(env, monkeypatch, ids=[1, 2])
    client.read_error = error
    event = asyncio.run(execute(env))
    assert not client.mutations and not saved
    assert 'خطا یا نتیجهٔ نامشخص: 2' in event.replies[-1]


def test_target_peer_is_reused_without_resolving_full_user_for_each_group(env, monkeypatch):
    client, saved = configure(env, monkeypatch)
    original = client.get_input_entity
    full_user_reads = []
    async def tracked(entity):
        if isinstance(entity, types.User):
            full_user_reads.append(entity.id)
        return await original(entity)
    client.get_input_entity = tracked
    asyncio.run(execute(env))
    assert full_user_reads == [TARGET]
    assert len(saved) == 13
