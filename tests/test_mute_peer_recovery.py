"""Reproduce numeric NOT_FOUND with actual fork resolver + TL wire requests."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from splusthon import utils
from splusthon.client.users import UserMethods
from splusthon.errors import NotFoundError
from splusthon.tl import types

from modules import list_cleanup as lc, mute_peer_recovery as recovery
from modules.admin_actions import AdminActions
from test_list_cleanup import setup, seed, remaining


def user(uid, **kw):
    return types.User(id=uid, user_type=None, access_hash=uid + 9000, **kw)


def page(ids, *, count=None):
    return NS(count=len(ids) if count is None else count,
              participants=[NS(peer=types.PeerUser(uid)) for uid in ids],
              users=[user(uid) for uid in ids])


class ColdSession:
    def get_input_entity(self, peer):
        raise ValueError('not in session cache')


class ColdClient(UserMethods):
    """No network: the fork's real get_input_entity and real TL .resolve run."""
    def __init__(self, restricted_ids):
        self.session = ColdSession()
        self._mb_entity_cache = NS(get=lambda uid: None)
        self.restricted = set(restricted_ids)
        self.calls = []
        self.mutations = []
        self.edits = []
        self.failure_ids = set()
        self.flood_ids = set()
        self.recovery_error = None
        self.active = 0
        self.maximum = 0

    async def __call__(self, request):
        # Resolving/serializing actual request objects catches bugs that mocks
        # accepting raw numeric targets/guessed peers would otherwise hide.
        await request.resolve(self, utils)
        bytes(request)
        name = type(request).__name__
        self.calls.append((name, getattr(request, 'offset', None)))
        if name == 'GetUsersRequest':
            raise NotFoundError(request, 'NOT_FOUND', code=404)
        if name == 'GetParticipantsRequest':
            assert type(request.filter).__name__ == 'ChannelParticipantsBanned'
            assert request.channel.channel_id == 1
            assert request.limit == 200
            if self.recovery_error is not None:
                raise self.recovery_error
            ids = sorted(self.restricted)[request.offset:request.offset + request.limit]
            return page(ids, count=len(self.restricted))
        assert name == 'EditBannedRequest', 'no member scans / participant preflights'
        uid = request.participant.user_id
        assert request.participant.access_hash == uid + 9000
        assert not request.banned_rights.send_messages
        assert not request.banned_rights.view_messages
        self.active += 1
        self.maximum = max(self.maximum, self.active)
        try:
            await asyncio.sleep(0)
            if uid in self.flood_ids:
                class FloodWaitError(Exception):
                    seconds = 20
                raise FloodWaitError()
            if uid in self.failure_ids:
                raise NotFoundError(request, 'NOT_FOUND', code=404)
            self.mutations.append(uid)
            self.restricted.discard(uid)
            return NS(updates=[])
        finally:
            self.active -= 1

    async def edit_message(self, sent, text, **kw):
        self.edits.append(text)


def wire_actions(bot, client):
    bot.client = client
    bot.admin_actions = AdminActions(client, bot.logger, NS(), bot_account_id=999,
        circuit_breaker=NS(can_execute=lambda *a: True, record_success=lambda *a: None,
                           record_failure=lambda *a: None))


def test_368_numeric_404_targets_actually_reach_368_unmute_requests(setup):
    bot, event, s = setup
    seed('mute', range(1, 369))
    client = ColdClient(range(1, 369)); wire_actions(bot, client)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result == dict(released=368, failed=0, skipped=0)
    assert client.calls[:3] == [('GetUsersRequest', None), ('GetParticipantsRequest', 0), ('GetParticipantsRequest', 200)]
    assert len([x for x in client.calls if x[0] == 'GetUsersRequest']) == 1
    assert len([x for x in client.calls if x[0] == 'GetParticipantsRequest']) == 2
    assert client.mutations == list(range(1, 369)) and client.maximum == 1
    assert not client.restricted and remaining('mute') == set()
    assert len(s.replies) == 1 and client.edits[-1].endswith('پاکسازی انجام شد✅')
    assert not s.reports


def test_never_operates_on_other_group_members_not_in_local_list(setup):
    bot, event, s = setup
    seed('mute', [1, 3]); seed('mute', [1, 3], chat=2)
    client = ColdClient([1, 2, 3, 4]); wire_actions(bot, client)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result['released'] == 2 and client.mutations == [1, 3]
    assert client.restricted == {2, 4} and remaining('mute', 2) == {1, 3}


def test_404_recovery_does_not_turn_failed_unmute_rpc_into_success(setup):
    bot, event, s = setup
    seed('mute', [1, 2, 3])
    client = ColdClient([1, 2, 3]); client.failure_ids = {2}; wire_actions(bot, client)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result == dict(released=2, failed=1, skipped=0)
    assert remaining('mute') == {2} and client.mutations == [1, 3]
    assert len(s.reports) == 1 and 'NOT_FOUND' in s.reports[0]
    assert 'پاکسازی انجام شد✅' not in client.edits[-1]


def test_missing_server_user_never_erases_a_local_record(setup):
    bot, event, s = setup
    seed('mute', [1, 2])
    client = ColdClient([1]); wire_actions(bot, client)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result == dict(released=1, failed=1, skipped=0)
    assert remaining('mute') == {2} and client.mutations == [1]
    assert len(s.reports) == 1 and 'MutedUserPeerUnavailable' in s.reports[0]


def test_recovery_endpoint_failure_is_reported_once_not_retried_per_user(setup):
    bot, event, s = setup
    seed('mute', [1, 2, 3])
    client = ColdClient([1, 2, 3])
    client.recovery_error = NotFoundError(None, 'NOT_FOUND', code=404)
    wire_actions(bot, client)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result == dict(released=0, failed=3, skipped=0)
    assert len([x for x in client.calls if x[0] == 'GetUsersRequest']) == 1
    assert len([x for x in client.calls if x[0] == 'GetParticipantsRequest']) == 1
    assert remaining('mute') == {1, 2, 3} and not client.mutations
    assert len(s.reports) == 1 and 'بازیابی شناسه از فهرست محدودشدگان همین گروه' in s.reports[0]


@pytest.mark.parametrize('where', ['snapshot', 'unmute'])
def test_flood_stops_without_more_targets_or_recovery_retry(setup, where):
    bot, event, s = setup
    seed('mute', [1, 2, 3])
    client = ColdClient([1, 2, 3])
    class FloodWaitError(Exception):
        seconds = 15
    if where == 'snapshot':
        client.recovery_error = FloodWaitError()
    else:
        client.flood_ids = {1}
    wire_actions(bot, client)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result == dict(released=0, failed=1, skipped=0)
    assert remaining('mute') == {1, 2, 3} and not client.mutations
    assert len(s.reports) == 1 and 'باقی‌مانده در صف: 2' in s.reports[0]


@pytest.mark.parametrize('bad', ['missing', 'min', 'no_hash', 'wrong_row', 'wrong_type'])
def test_server_entities_need_matching_row_and_full_user_hash(bad):
    response = page([1])
    if bad == 'missing': response.users = []
    if bad == 'min': response.users[0].min = True
    if bad == 'no_hash': response.users[0].access_hash = None
    if bad == 'wrong_row': response.participants = [NS(peer=types.PeerUser(2))]
    if bad == 'wrong_type': response.users = [types.Channel(id=1, title='not a user', photo=None, date=None, access_hash=10)]
    async def client(request): return response
    peers = asyncio.run(recovery.restricted_snapshot(client, types.InputPeerChannel(1, 42), {1}))
    assert peers == {}


@pytest.mark.parametrize('bad', ['no_rows', 'bad_count', 'repeat', 'empty_before_end', 'duplicate_user', 'invalid_peer'])
def test_malformed_or_repeating_pages_fail_closed(bad, monkeypatch):
    monkeypatch.setattr(recovery, 'PAGE_SIZE', 1)
    response = page([1], count=2)
    if bad == 'no_rows': response.participants = None
    if bad == 'bad_count': response.count = -1
    if bad == 'empty_before_end': response.participants = []
    if bad == 'duplicate_user': response.users = [user(1), user(1)]
    if bad == 'invalid_peer': response.participants = [NS(peer=types.PeerChannel(1))]
    async def client(request): return response
    with pytest.raises(recovery.RestrictedPeerRecoveryError):
        asyncio.run(recovery.restricted_snapshot(client, types.InputPeerChannel(1, 42), {1, 2}))


def test_page_bound_is_finite(monkeypatch):
    monkeypatch.setattr(recovery, 'MAX_PAGES', 1)
    async def client(request): return page([1], count=1000)
    with pytest.raises(recovery.RestrictedPeerRecoveryError):
        asyncio.run(recovery.restricted_snapshot(client, types.InputPeerChannel(1, 42), {1, 2}))


def test_recovery_total_deadline_does_not_leak_partial_snapshot(monkeypatch):
    monkeypatch.setattr(recovery, 'RECOVERY_TIMEOUT', .005)
    class Client:
        async def get_input_entity(self, peer):
            raise NotFoundError(None, 'NOT_FOUND', code=404)
        async def __call__(self, request):
            await asyncio.sleep(1)
    errors = []
    resolver = recovery.Resolver(Client(), types.InputPeerChannel(1, 42), {1, 2}, lambda *a: errors.append(a))
    async def run():
        with pytest.raises(NotFoundError): await resolver.resolve(1)
        with pytest.raises(recovery.MutedUserPeerUnavailable): await resolver.resolve(2)
    asyncio.run(run())
    assert not resolver.peers and resolver.attempted and len(errors) == 1


def test_no_recovery_for_generic_value_error_permission_or_auth():
    async def run():
        for error in [ValueError('bad input'), PermissionError(), RuntimeError('auth')]:
            class Client:
                async def get_input_entity(self, peer): raise error
                async def __call__(self, request): pytest.fail('no recovery for this failure')
            resolver = recovery.Resolver(Client(), types.InputPeerChannel(1, 42), {1})
            with pytest.raises(type(error)):
                await resolver.resolve(1)
            assert not resolver.attempted
    asyncio.run(run())
