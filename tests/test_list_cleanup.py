"""Offline boundedness, persistence, truthful counters and RPC regressions."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from modules import list_cleanup as lc
from modules import manual_mute_storage as mms, banned_storage as bs
from modules.admin_actions import AdminActions
from modules import mute_cleanup_diagnostics as diag
from splusthon.tl import types


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(mms, 'FILE', tmp_path / 'mutes.json')
    monkeypatch.setattr(mms, '_cache', None)
    monkeypatch.setattr(mms, '_cache_mtime', None)
    monkeypatch.setattr(bs, '_USE_SQLITE', False)
    monkeypatch.setattr(bs, '_cache', {})
    monkeypatch.setattr(bs, 'save_banned', lambda data: setattr(bs, '_cache', data))
    monkeypatch.setattr(bs, '_json_load', lambda: bs._cache)
    monkeypatch.setattr(lc, '_limit_muted', lambda chat, uid: False)
    monkeypatch.setattr(lc, 'is_self_target', lambda uid, **kwargs: uid == 999)
    monkeypatch.setattr(lc.admin_tools, 'log_action', lambda *args: None)
    log = NS(log_error=lambda *a: None, log_info=lambda *a: None,
             log_action=lambda *a: None, log_warning=lambda *a: None)
    state = NS(active=0, maximum=0, calls=[], replies=[], runtime=[], saves=0,
               resolutions=0, user_resolutions=0, edits=[], reports=[], fail=set(), none=set(), timeout=set(), flood=set())

    async def delivery(bot, chat_id, counts, summary):
        if counts.failed or counts.error or counts.cancelled or counts.stopped or summary.causes:
            state.reports.append(summary.text(chat_id, counts))
        return True
    monkeypatch.setattr(diag, 'deliver', delivery)

    async def action(chat_id, uid, **kwargs):
        state.calls.append((chat_id, uid, kwargs))
        state.active += 1
        state.maximum = max(state.maximum, state.active)
        try:
            await asyncio.sleep(.002)
            if uid in state.flood:
                class FloodWaitError(Exception):
                    seconds = 15
                raise FloodWaitError()
            if uid in state.timeout:
                raise asyncio.TimeoutError()
            return None if uid in state.none else uid not in state.fail
        finally:
            state.active -= 1

    async def entity(peer):
        if isinstance(peer, types.PeerUser):
            state.user_resolutions += 1
            return types.InputPeerUser(peer.user_id, 42)
        state.resolutions += 1
        return types.InputPeerChannel(1, 42)

    async def reply(text, **kwargs):
        state.replies.append(text)
        return NS(id=55)

    async def edit(sent, text, **kwargs):
        assert sent.id == 55
        state.edits.append(text)

    def save():
        state.saves += 1

    bot = NS(client=NS(get_input_entity=entity, edit_message=edit),
             admin_actions=NS(unmute_user=action, unban_user=action),
             logger=log, tracker=NS(save=save),
             clear_released_user_state=lambda chat, uid, **kw: state.runtime.append((chat, uid, kw)))
    return bot, NS(reply=reply), state


def seed(kind, ids, chat=1):
    for uid in ids:
        if kind == 'mute':
            mms.add_manual_mute(chat, uid)
        else:
            bs.add_banned(chat, uid)


def remaining(kind, chat=1):
    entries = mms.get_muted_users(chat) if kind == 'mute' else bs.get_banned_list(chat)
    return {int(i['user_id']) for i in entries}


@pytest.mark.parametrize('kind', ['mute', 'ban'])
def test_bounded_parallel_single_peer_and_batched_saves(setup, kind):
    bot, event, s = setup
    seed(kind, range(1, 31))
    result = asyncio.run(lc.start(bot, event, 1, 77, None, kind))
    assert result == dict(released=30, failed=0, skipped=0)
    assert s.maximum == (1 if kind == 'mute' else 3) and s.active == 0
    assert s.resolutions == 1 and s.saves == 10
    assert len(s.runtime) == 30
    assert all(kw == {'persist': False} for _, _, kw in s.runtime)
    assert remaining(kind) == set()
    if kind == 'mute':
        assert len(s.replies) == 1
        assert '● تعداد سکوت شده ها : 𝟯𝟬' in s.replies[0]
        assert '☴ آزاد شده: 𝟯𝟬' in s.edits[-1]
        assert s.edits[-1].endswith('پاکسازی انجام شد✅')
    else:
        assert 'شروع' in s.replies[0] and '۳۰ نفر' in s.replies[-1]
    assert not bot._list_cleanup_running
    assert all(c[2].get('strict_ack') is True for c in s.calls) if kind == 'mute' else all(c[2]['update_storage'] is False for c in s.calls)


@pytest.mark.parametrize('kind', ['mute', 'ban'])
def test_failed_none_timeout_and_self_remain(setup, kind):
    bot, event, s = setup
    seed(kind, [1, 2, 3, 4, 999])
    s.fail = {2}; s.none = {3}; s.timeout = {4}
    result = asyncio.run(lc.start(bot, event, 1, 77, None, kind))
    assert result == dict(released=1, failed=3, skipped=1)
    assert remaining(kind) == {2, 3, 4, 999}
    assert [uid for _, uid, _ in s.runtime] == [1]


@pytest.mark.parametrize('kind', ['mute', 'ban'])
def test_other_groups_and_new_entries_preserved(setup, kind):
    bot, event, s = setup
    seed(kind, [1, 2]); seed(kind, [1, 2], chat=2)
    action = getattr(bot.admin_actions, 'unmute_user' if kind == 'mute' else 'unban_user')
    async def add_while_running(chat_id, uid, **kw):
        seed(kind, [333])
        return await action(chat_id, uid, **kw)
    setattr(bot.admin_actions, 'unmute_user' if kind == 'mute' else 'unban_user', add_while_running)
    asyncio.run(lc.start(bot, event, 1, 77, None, kind))
    assert remaining(kind) == {333}
    assert remaining(kind, 2) == {1, 2}


def test_limit_mute_and_ban_release_keeps_other_mute(setup, monkeypatch):
    bot, event, s = setup
    seed('mute', [1, 2]); seed('ban', [1, 2, 3])
    monkeypatch.setattr(lc, '_limit_muted', lambda chat, uid: uid == 1)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))
    assert result == dict(released=1, failed=0, skipped=1)
    assert remaining('mute') == {1}
    s.calls.clear(); s.runtime.clear()
    seed('mute', [2])
    asyncio.run(lc.start(bot, event, 1, 77, None, 'ban'))
    assert {uid: kw['keep_muted'] for _, uid, kw in s.calls} == {1: True, 2: True, 3: False}
    assert [uid for _, uid, _ in s.runtime] == [3]
    assert remaining('mute') == {1, 2}


@pytest.mark.parametrize('kind', ['mute', 'ban'])
def test_flood_stops_without_retry_or_discard(setup, kind):
    bot, event, s = setup
    seed(kind, range(1, 10)); s.flood = {1}
    result = asyncio.run(lc.start(bot, event, 1, 77, None, kind))
    assert result == dict(released=(0 if kind == 'mute' else 2), failed=(1 if kind == 'mute' else 7), skipped=0)
    assert [uid for _, uid, _ in s.calls] == ([1] if kind == 'mute' else [1, 2, 3])
    assert remaining(kind) == (set(range(1, 10)) if kind == 'mute' else {1, 4, 5, 6, 7, 8, 9})


def test_duplicate_lock_and_send_failure_do_not_break_cleanup(setup):
    bot, event, s = setup
    seed('mute', range(1, 7))
    async def broken_reply(text):
        raise RuntimeError('send failed')
    event.reply = broken_reply
    async def run():
        first = asyncio.create_task(lc.start(bot, event, 1, 77, None, 'mute'))
        await asyncio.sleep(0)
        await lc.start(bot, event, 1, 78, None, 'mute')
        return await first
    assert asyncio.run(run())['released'] == 6
    assert len(s.calls) == 6 and not bot._list_cleanup_running


def test_resolution_failure_retains_everything_and_unlocks(setup):
    bot, event, s = setup
    seed('mute', [1])
    async def broken(peer):
        raise RuntimeError('entity 404')
    bot.client.get_input_entity = broken
    asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))
    assert remaining('mute') == {1} and not s.calls
    assert not bot._list_cleanup_running


@pytest.mark.parametrize('value', [True, False])
def test_manual_batch_single_write_scoped(setup, monkeypatch, value):
    seed('mute', [1, 2, 3]); seed('mute', [1], chat=2)
    writes = []
    original = mms._save
    def save(data):
        writes.append(1); return original(data)
    monkeypatch.setattr(mms, '_save', save)
    assert mms.remove_manual_mute_ids(-1000000000001 if value else 1, [1, 3]) == 2
    assert len(writes) == 1 and remaining('mute') == {2}
    assert remaining('mute', 2) == {1}


@pytest.mark.parametrize('kind', ['mute', 'ban'])
@pytest.mark.parametrize('ack', [True, False, None])
def test_real_rpc_strict_ack_no_full_user_fetch_no_global_delete(setup, monkeypatch, kind, ack):
    bot, _, s = setup
    requests = []
    class Client:
        async def get_input_entity(self, peer):
            return types.InputPeerUser(peer, 10) if isinstance(peer, int) else peer
        async def get_entity(self, peer):
            pytest.fail('bulk must not request full user entity')
        async def __call__(self, request):
            requests.append(request)
            return ack
    breaker = NS(can_execute=lambda *a: True, record_success=lambda *a: None)
    actions = AdminActions(Client(), bot.logger, NS(), bot_account_id=999, circuit_breaker=breaker)
    async def not_self(*a, **kw): return False
    monkeypatch.setattr(actions, '_is_self_target_blocked', not_self)
    monkeypatch.setattr(bs, 'remove_banned_everywhere', lambda *a: pytest.fail('cross-group deletion'))
    async def run():
        peer = types.InputPeerChannel(1, 42)
        if kind == 'mute':
            return await actions.unmute_user(1, 123, chat=peer, strict_ack=True)
        return await actions.unban_user(1, 123, chat=peer, update_storage=False, keep_muted=True)
    assert asyncio.run(run()) is (ack is True)
    assert len(requests) == 1
    rights = requests[0].banned_rights
    assert not rights.view_messages
    assert bool(rights.send_messages) == (kind == 'ban')
    if kind == 'ban': assert rights.send_plain


@pytest.mark.parametrize('kind', ['mute', 'ban'])
def test_cancel_commits_inflight_batch_and_unlocks(setup, kind):
    bot, event, s = setup
    seed(kind, range(1, 10))
    async def run():
        job = asyncio.create_task(lc.start(bot, event, 1, 77, None, kind))
        while not s.active:
            await asyncio.sleep(0)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    asyncio.run(run())
    assert remaining(kind) == (set(range(2, 10)) if kind == 'mute' else {4, 5, 6, 7, 8, 9})
    assert len(s.calls) == (1 if kind == 'mute' else 3) and s.active == 0
    assert not bot._list_cleanup_running


def test_empty_no_network_no_runtime(setup):
    bot, event, s = setup
    assert asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))['released'] == 0
    assert not s.calls and not s.resolutions and not s.runtime


def test_duplicate_and_invalid_ids_do_not_inflate_success(setup):
    bot, event, s = setup
    mms._save({'1': [{'user_id': 1}, {'user_id': 1}, {'user_id': 'bad'}, {'user_id': -2}]})
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))
    assert result == dict(released=1, failed=2, skipped=0)
    assert [uid for _, uid, _ in s.calls] == [1]
    assert len(mms.get_muted_users(1)) == 2
