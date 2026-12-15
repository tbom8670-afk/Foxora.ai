"""Live mute status formatting, continuous scheduling and dispatch integration."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from splusthon.tl import types

from modules import list_cleanup as lc, mute_list_cleanup as live
from modules.admin_actions import AdminActions
from modules.outgoing_sender import DISPATCH_ACTIVE_VAR, install_event_wrapper
from test_list_cleanup import setup, seed, remaining  # shared isolated fixture


def test_exact_five_line_screenshot_typography_and_native_entities():
    counts = live.Counts(total=500, released=200, checked=9, active=170, queued=100)
    text, entities = live.render(counts)
    assert text == (
        '● تعداد سکوت شده ها : 𝟱𝟬𝟬\n'
        '☴ آزاد شده: 𝟮𝟬𝟬\n'
        '☴ بـررسی‌شده: 𝟵/𝟱𝟬𝟬\n'
        '☴ در حـال آزاد شدن : 𝟭𝟳𝟬\n'
        '☴ تـعداد در صف آزاد شدن : 𝟭𝟬𝟬')
    assert '\n\n' not in text and '**' not in text and '>' not in text
    assert isinstance(entities[0], types.MessageEntityBold)
    assert entities[0].length == live.u16(text) > len(text)
    assert isinstance(entities[1], types.MessageEntityBlockquote)
    assert entities[1].offset == 0
    assert entities[1].length == live.u16(text.splitlines()[0])


def test_final_footer_is_adjacent_separate_native_quote():
    text, entities = live.render(live.Counts(total=368, released=368, checked=368, terminal=True))
    assert len(text.splitlines()) == 6
    assert text.endswith('\nپاکسازی انجام شد✅')
    assert '𝟯𝟲𝟴/𝟯𝟲𝟴' in text
    quote = entities[-1]
    encoded = text.encode('utf-16-le')
    assert encoded[quote.offset * 2:(quote.offset + quote.length) * 2].decode('utf-16-le') == 'پاکسازی انجام شد✅'


@pytest.mark.parametrize('flag', ['failed', 'stopped', 'error', 'cancelled'])
def test_non_success_never_claims_complete(flag):
    c = live.Counts(total=5, checked=1, queued=4, terminal=True)
    setattr(c, flag, 1)
    text, entities = live.render(c)
    assert 'پاکسازی انجام شد✅' not in text
    assert text.endswith('⚠️') and '\n\n' not in text
    assert isinstance(entities[-1], types.MessageEntityBlockquote)


def test_single_message_live_edits_while_work_is_running(setup, monkeypatch):
    bot, event, s = setup
    seed('mute', range(1, 13))
    monkeypatch.setattr(live, 'EDIT_INTERVAL', .005)
    original = bot.admin_actions.unmute_user
    async def slow(chat_id, uid, **kwargs):
        await asyncio.sleep(.02)
        return await original(chat_id, uid, **kwargs)
    bot.admin_actions.unmute_user = slow
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))
    assert result['released'] == 12
    assert len(s.replies) == 1 and len(s.edits) >= 3
    assert any('☴ در حـال آزاد شدن : 𝟯' in text for text in s.edits[:-1])
    assert any('☴ آزاد شده: 𝟯' in text for text in s.edits[:-1])
    assert all('\n\n' not in text for text in s.replies + s.edits)
    assert s.edits[-1].endswith('پاکسازی انجام شد✅')
    assert '☴ در حـال آزاد شدن : 𝟬' in s.edits[-1]
    assert '☴ تـعداد در صف آزاد شدن : 𝟬' in s.edits[-1]


def test_slow_first_user_does_not_hold_next_users_in_batch(setup):
    bot, event, s = setup
    seed('mute', range(1, 10))
    async def run():
        held = asyncio.Event()
        next_started = asyncio.Event()
        original = bot.admin_actions.unmute_user
        async def action(chat_id, uid, **kwargs):
            if uid == 1:
                await held.wait()
            if uid == 4:
                next_started.set()
            return await original(chat_id, uid, **kwargs)
        bot.admin_actions.unmute_user = action
        job = asyncio.create_task(lc.start(bot, event, 1, 77, None, 'mute'))
        try:
            await asyncio.wait_for(next_started.wait(), .3)
            assert not held.is_set() and not job.done()
        finally:
            held.set()
            await job
    asyncio.run(run())
    assert remaining('mute') == set()


def test_slow_initial_status_does_not_delay_first_release(setup):
    bot, event, s = setup
    seed('mute', [1, 2, 3])
    async def run():
        sending = asyncio.Event()
        sent = asyncio.Event()
        started = asyncio.Event()
        original_reply = event.reply
        original_action = bot.admin_actions.unmute_user
        async def delayed(text, **kwargs):
            sending.set()
            await sent.wait()
            return await original_reply(text, **kwargs)
        async def action(chat_id, uid, **kwargs):
            started.set()
            return await original_action(chat_id, uid, **kwargs)
        event.reply = delayed
        bot.admin_actions.unmute_user = action
        job = asyncio.create_task(lc.start(bot, event, 1, 77, None, 'mute'))
        try:
            await asyncio.wait_for(sending.wait(), .3)
            await asyncio.wait_for(started.wait(), .3)
            assert not sent.is_set()
        finally:
            sent.set()
            await job
    asyncio.run(run())
    assert len(s.replies) == 1 and s.edits[-1].endswith('پاکسازی انجام شد✅')


def test_real_dispatch_reply_wrapper_returns_editable_reference(setup):
    bot, event, s = setup
    seed('mute', [1, 2, 3])
    event.chat_id = 1
    def forbidden_enqueue(*args, **kwargs):
        pytest.fail('live send must await actual message, not enqueue/return None')
    assert install_event_wrapper(event, NS(enqueue=forbidden_enqueue))
    async def run():
        token = DISPATCH_ACTIVE_VAR.set(0)
        try:
            result = await lc.start(bot, event, 1, 77, None, 'mute')
            assert DISPATCH_ACTIVE_VAR.get() == 0
            return result
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
    assert asyncio.run(run())['released'] == 3
    assert len(s.replies) == 1 and s.edits[-1].endswith('پاکسازی انجام شد✅')


def test_already_resolved_chat_skips_chat_resolver(setup):
    bot, event, s = setup
    seed('mute', [1, 2, 3])
    peer = types.InputPeerChannel(1, 42)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=peer))
    assert result['released'] == 3 and s.resolutions == 0
    assert s.user_resolutions == 3
    assert all(call[2]['chat'] is peer for call in s.calls)
    assert all(isinstance(call[2]['user'], types.InputPeerUser) for call in s.calls)


@pytest.mark.parametrize('result', [types.InputPeerChannel(1, 42), types.InputPeerSelf(), types.InputPeerUser(99, 42), None])
def test_wrong_user_entity_never_unmutes_or_deletes(setup, result):
    bot, event, s = setup
    seed('mute', [1])
    async def resolver(peer):
        assert isinstance(peer, types.PeerUser)
        return result
    bot.client.get_input_entity = resolver
    final = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert final == dict(released=0, failed=1, skipped=0)
    assert not s.calls and remaining('mute') == {1}
    assert 'پاکسازی انجام شد✅' not in s.edits[-1]


def test_failed_user_lookup_is_once_not_group_or_full_user_fallback(setup):
    bot, event, s = setup
    seed('mute', [1])
    attempts = []
    async def resolver(peer):
        attempts.append(peer)
        raise ValueError('unknown user 404')
    bot.client.get_input_entity = resolver
    asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert len(attempts) == 1 and isinstance(attempts[0], types.PeerUser)
    assert remaining('mute') == {1} and not s.calls


def test_protected_targets_need_no_lookup(setup, monkeypatch):
    bot, event, s = setup
    seed('mute', [1, 999])
    monkeypatch.setattr(lc, '_limit_muted', lambda chat, uid: uid == 1)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result == dict(released=0, failed=0, skipped=2)
    assert s.user_resolutions == 0 and not s.calls
    assert remaining('mute') == {1, 999}


def test_real_unmute_request_from_saved_ids_without_member_scan(setup):
    bot, event, s = setup
    seed('mute', range(1, 8))
    requests = []
    resolutions = []
    class Client:
        async def get_input_entity(self, peer):
            assert isinstance(peer, types.PeerUser), 'only per-target typed lookup allowed'
            resolutions.append(peer.user_id)
            return types.InputPeerUser(peer.user_id, 42)
        async def get_entity(self, peer):
            pytest.fail('no full user fetch')
        async def get_participants(self, *a, **kw):
            pytest.fail('no group scan')
        async def __call__(self, request):
            assert type(request).__name__ == 'EditBannedRequest'
            assert request.channel.channel_id == 1
            assert not request.banned_rights.send_messages
            requests.append(request.participant.user_id)
            return NS(updates=[])
        async def edit_message(self, sent, text, **kw):
            s.edits.append(text)
    client = Client()
    bot.client = client
    bot.admin_actions = AdminActions(client, bot.logger, NS(), bot_account_id=999,
        circuit_breaker=NS(can_execute=lambda *a: True, record_success=lambda *a: None))
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result == dict(released=7, failed=0, skipped=0)
    assert resolutions == requests == list(range(1, 8))
    assert remaining('mute') == set() and len(s.replies) == 1


def test_edit_failure_does_not_block_release_or_send_replacement_messages(setup, monkeypatch):
    bot, event, s = setup
    seed('mute', range(1, 10))
    monkeypatch.setattr(live, 'EDIT_INTERVAL', .001)
    attempts = []
    async def broken(sent, text, **kwargs):
        attempts.append(text)
        raise RuntimeError('edit unavailable')
    bot.client.edit_message = broken
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))
    assert result['released'] == 9 and attempts
    assert len(s.replies) == 1 and remaining('mute') == set()


def test_flood_stops_with_honest_queued_and_checked_counts(setup, monkeypatch):
    bot, event, s = setup
    seed('mute', range(1, 10)); s.flood = {1}
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))
    assert result == dict(released=2, failed=1, skipped=0)
    text = s.edits[-1]
    assert '☴ بـررسی‌شده: 𝟯/𝟵' in text
    assert '☴ تـعداد در صف آزاد شدن : 𝟲' in text
    assert 'پاکسازی انجام شد✅' not in text
    assert len(s.calls) == 3 and not bot._list_cleanup_running


def test_cancel_finishes_only_inflight_and_edits_stopped_footer(setup):
    bot, event, s = setup
    seed('mute', range(1, 10))
    async def run():
        job = asyncio.create_task(lc.start(bot, event, 1, 77, None, 'mute'))
        while not s.active:
            await asyncio.sleep(0)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    asyncio.run(run())
    assert s.edits[-1].endswith('پاکسازی متوقف شد⚠️')
    assert remaining('mute') == {4, 5, 6, 7, 8, 9}
    assert s.active == 0 and not bot._list_cleanup_running
