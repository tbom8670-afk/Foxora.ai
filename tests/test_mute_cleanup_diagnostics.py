"""No-network owner diagnostics, real failure capture and background lifecycle."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from splusthon.tl import types

from modules import list_cleanup as lc, mute_list_cleanup as live
from modules import mute_cleanup_diagnostics as diag
from modules.admin_actions import AdminActions
from modules.group_dispatch import GroupDispatcher, PRIORITY_ADMIN
from test_list_cleanup import setup, seed, remaining

REAL_DELIVER = diag.deliver


def test_background_job_survives_dispatcher_deadline_and_releases_one_by_one(setup):
    bot, event, s = setup
    seed('mute', range(1, 9))
    async def run():
        dispatcher = GroupDispatcher(logger=bot.logger, job_timeout_seconds=.015)
        original = bot.admin_actions.unmute_user
        async def slow(chat_id, uid, **kw):
            await asyncio.sleep(.012)
            return await original(chat_id, uid, **kw)
        bot.admin_actions.unmute_user = slow
        async def command():
            await lc.start(bot, event, 1, 77, None, 'mute', background=True)
        assert dispatcher.submit(1, command, priority=PRIORITY_ADMIN, kind='admin')
        try:
            await dispatcher.join(timeout=.5)
            job = bot._list_cleanup_task
            assert job is not None and not job.done()
            assert dispatcher.stats['timed_out'] == 0
            assert (await job)['released'] == 8
        finally:
            await dispatcher.close()
    asyncio.run(run())
    assert s.maximum == 1 and remaining('mute') == set()
    assert [uid for _, uid, _ in s.calls] == list(range(1, 9))
    assert not bot._list_cleanup_running and not s.reports


def test_background_claim_blocks_duplicate_before_worker_starts(setup):
    bot, event, s = setup
    seed('mute', [1, 2, 3])
    async def run():
        job = await lc.start(bot, event, 1, 77, None, 'mute', background=True)
        assert bot._list_cleanup_running
        assert await lc.start(bot, event, 1, 78, None, 'mute', background=True) is None
        return await job
    assert asyncio.run(run())['released'] == 3
    assert len(s.calls) == 3


def test_old_background_callback_cannot_unlock_new_claim(setup):
    bot, event, s = setup
    seed('mute', [1])
    async def run():
        job = await lc.start(bot, event, 1, 77, None, 'mute', background=True)
        newer = object()
        bot._list_cleanup_claim = newer
        await job
        await asyncio.sleep(0)
        assert bot._list_cleanup_claim is newer and bot._list_cleanup_running
    asyncio.run(run())


def test_background_cancel_before_start_releases_guard(setup):
    bot, event, s = setup
    seed('mute', [1])
    async def run():
        job = await lc.start(bot, event, 1, 77, None, 'mute', background=True)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        await asyncio.sleep(0)
        assert not bot._list_cleanup_running
    asyncio.run(run())
    assert remaining('mute') == {1}


def test_failed_job_produces_one_aggregated_report_not_one_per_user(setup):
    bot, event, s = setup
    seed('mute', range(1, 15)); s.fail = set(range(1, 15))
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))
    assert result['failed'] == 14 and len(s.reports) == 1
    assert 'ناموفق: 14' in s.reports[0]
    assert 'پاسخ ناموفق بدون جزئیات: 14' in s.reports[0]
    assert remaining('mute') == set(range(1, 15))


@pytest.mark.parametrize('mode,expected', [
    ('circuit', 'توقف موقت درخواست'), ('none', 'پاسخ خالی سرور'),
    ('false', 'پاسخ منفی سرور'), ('rpc', 'CHAT_ADMIN_REQUIRED'),
    ('timeout', 'پایان مهلت رفع سکوت'),
])
def test_real_admin_actions_swallowed_false_carries_actual_cause(setup, monkeypatch, mode, expected):
    bot, event, s = setup
    seed('mute', [1])
    class ChatAdminRequiredError(Exception):
        code = 400
        message = 'CHAT_ADMIN_REQUIRED'
    class Client:
        async def get_input_entity(self, peer):
            assert isinstance(peer, types.PeerUser)
            return types.InputPeerUser(peer.user_id, 42)
        async def __call__(self, req):
            if mode == 'rpc':
                raise ChatAdminRequiredError('secret-content-must-not-be-sent')
            return None if mode == 'none' else False
        async def edit_message(self, sent, text, **kw):
            s.edits.append(text)
    bot.client = Client()
    breaker = NS(can_execute=lambda *a: mode != 'circuit', record_success=lambda *a: None,
                 record_failure=lambda *a: None)
    bot.admin_actions = AdminActions(bot.client, bot.logger, NS(), bot_account_id=999, circuit_breaker=breaker)
    if mode == 'timeout':
        async def timeout(*a, **kw):
            raise asyncio.TimeoutError()
        monkeypatch.setattr(bot.admin_actions, '_unmute_user_rpc', timeout)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute', resolved_chat=types.InputPeerChannel(1, 42)))
    assert result['released'] == 0 and result['failed'] == 1
    assert len(s.reports) == 1 and expected in s.reports[0]
    assert 'secret-content' not in s.reports[0]
    assert remaining('mute') == {1}
    assert diag.FAILURE_SINK.get() is None


def test_summary_is_bounded_and_never_embeds_raw_secrets():
    report = diag.Summary()
    class Failure(Exception):
        code = 400
        message = 'UNRECOGNIZED_PRIVATE_SECRET'
    for i in range(100):
        error_type = type('Failure' + str(i), (Failure,), {})
        report.add('resolve_user', error_type('TOKEN=private session access_hash=123'))
    counts = live.Counts(total=100, failed=100)
    text = report.text(1, counts)
    assert len(text) < 3400 and len(report.causes) <= 13
    for forbidden in ['TOKEN=', 'access_hash=', 'UNRECOGNIZED_PRIVATE_SECRET', 'session access']:
        assert forbidden not in text


@pytest.mark.parametrize('mode', ['normal', 'owner_changed', 'wrong_peer', 'group_peer', 'send_failed'])
def test_private_delivery_only_current_global_owner_no_public_fallback(setup, monkeypatch, mode):
    bot, event, s = setup
    current = {'id': 700}
    monkeypatch.setattr(diag, 'get_owner', lambda: {'user_id': current['id']})
    monkeypatch.setattr(diag, 'is_global_owner', lambda uid: uid == current['id'])
    calls = []
    async def resolve(client, **kw):
        if mode == 'owner_changed':
            current['id'] = 701
        if mode == 'group_peer':
            return types.InputPeerChannel(700, 42)
        return types.InputPeerUser(999 if mode == 'wrong_peer' else 700, 42)
    monkeypatch.setattr(diag, 'resolve_private_owner_peer', resolve)
    async def send(peer, text, **kw):
        calls.append((peer, text, kw))
        if mode == 'send_failed':
            raise RuntimeError('cannot DM')
        return NS(id=80)
    bot.client.send_message = send
    summary = diag.Summary(); summary.add('resolve_user', ValueError('private secret'))
    result = asyncio.run(REAL_DELIVER(bot, 1, live.Counts(total=1, failed=1), summary))
    assert result is (mode == 'normal')
    # «normal»: یک ارسال به مالک اصلی + یک کپی به هم‌مالکِ پشتیبانی؛
    # هیچ fallback عمومی وجود ندارد.
    assert len(calls) == (2 if mode == 'normal'
                          else (1 if mode == 'send_failed' else 0))
    if calls:
        assert calls[0][0].user_id == 700 and calls[0][2]['parse_mode'] is None
        assert 'private secret' not in calls[0][1]
    if mode == 'normal':
        from modules.support_access import SUPPORT_USER_ID as _support_id
        assert calls[1][0].user_id == _support_id
        assert 'private secret' not in calls[1][1]
    assert not s.replies


def test_no_owner_report_for_success_or_only_protected_targets(setup):
    bot, event, s = setup
    seed('mute', [1, 999])
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'mute'))
    assert result == dict(released=1, failed=0, skipped=1)
    assert not s.reports
