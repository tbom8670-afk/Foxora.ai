# -*- coding: utf-8 -*-
"""«پاک لیست اخراج»: ادغامِ رکوردِ روباه + بن‌شده‌های خودِ گروه از سروش.

آفلاین: لیستِ بن‌های بومی با یک فیکِ ``GetParticipantsRequest`` خوانده
می‌شود و رفعِ هر بن با همان مسیر اصلی (``admin_actions.unban_user``)
شمارش و اعتبارسنجی می‌شود. قالبِ متن باید مثل «پاک لیست سکوت» باشد.
"""
import asyncio
from types import SimpleNamespace as NS

import pytest
from splusthon.tl import types

from modules import banned_storage as bs, list_cleanup as lc, manual_mute_storage as mms
from modules import ban_list_cleanup as blc


class FakeClient:
    def __init__(self, state):
        self.state = state

    async def get_input_entity(self, peer):
        if isinstance(peer, types.PeerUser):
            return types.InputPeerUser(peer.user_id, 42)
        return types.InputPeerChannel(1, 42)

    async def edit_message(self, sent, text, **kwargs):
        self.state.edits.append(text)

    async def __call__(self, request):
        # سرورِ واقعی offset را روی فهرستِ تختِ ردیف‌ها اعمال می‌کند.
        all_rows = [row for page in self.state.native_pages for row in page]
        rows = all_rows[request.offset:request.offset + request.limit]
        return NS(participants=list(rows), users=[], count=len(all_rows))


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
    log = NS(log_error=lambda *a: None, log_info=lambda *a: None)
    state = NS(calls=[], replies=[], runtime=[], edits=[], saves=0,
               fail=set(), none=set(), flood=set(), native_pages=[])
    bot = NS(client=FakeClient(state), logger=log, tracker=NS(save=save_state(state)),
             clear_released_user_state=lambda chat, uid, **kw: state.runtime.append((chat, uid, kw)))

    async def unban(chat_id, uid, **kwargs):
        state.calls.append((chat_id, uid, kwargs))
        if uid in state.flood:
            class FloodWaitError(Exception):
                seconds = 15
            raise FloodWaitError()
        if uid in state.none:
            return None
        return uid not in state.fail

    bot.admin_actions = NS(unban_user=unban)
    return bot, NS(reply=reply_stub(state)), state


def save_state(state):
    def save():
        state.saves += 1
    return save


def reply_stub(state):
    async def reply(text, **kwargs):
        state.replies.append(text)
        return NS(id=55)
    return reply


def banned_row(uid, *, banned=True):
    return NS(peer=NS(user_id=uid),
              banned_rights=NS(view_messages=banned, send_messages=not banned))


def remaining(chat=1):
    return {int(i['user_id']) for i in bs.get_banned_list(chat)}


def test_native_banned_ids_only_real_bans():
    state = NS(native_pages=[[banned_row(11), banned_row(12, banned=False), banned_row(13)],
                             []])

    class Client:
        async def __call__(self, request):
            all_rows = [row for page in state.native_pages for row in page]
            rows = all_rows[request.offset:request.offset + request.limit]
            return NS(participants=list(rows), users=[], count=len(all_rows))

        async def get_input_entity(self, peer):
            return types.InputPeerChannel(1, 42)

    assert asyncio.run(blc.native_banned_ids(NS(client=Client()), types.InputPeerChannel(1, 42))) == [11, 13]


def test_purge_frees_bot_records_and_group_native_bans(setup):
    bot, event, s = setup
    bs.add_banned(1, 11)
    s.native_pages = [[banned_row(11), banned_row(22), banned_row(33, banned=False)],
                      [banned_row(44)]]
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'ban'))
    # ۱۱ (رکورد+بومی)، ۲۲ و ۴۴ (فقط بومی) آزاد می‌شوند؛ ۳۳ سکوتِ ساده است.
    assert result == dict(released=3, failed=0, skipped=0)
    assert [uid for _, uid, _ in s.calls] == [11, 22, 44]
    assert all(kw.get('update_storage') is False for _, _, kw in s.calls)
    assert remaining() == set()
    assert {uid for _, uid, _ in s.runtime} == {11, 22, 44}
    # قالبِ متن مثل «پاک لیست سکوت»
    assert '● تعداد بن شده ها : 𝟯' in s.replies[0]
    assert '☴ آزاد شده: 𝟯' in s.edits[-1]
    assert s.edits[-1].endswith('پاکسازی انجام شد✅')


def test_native_only_bans_are_freed_without_records(setup):
    bot, event, s = setup
    s.native_pages = [[banned_row(71), banned_row(72)]]
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'ban'))
    assert result == dict(released=2, failed=0, skipped=0)
    assert [uid for _, uid, _ in s.calls] == [71, 72]
    assert '● تعداد بن شده ها : 𝟮' in s.replies[0]


def test_native_read_failure_falls_back_to_records(setup):
    bot, event, s = setup
    bs.add_banned(1, 5)

    async def broken(request):
        raise RuntimeError('group is a basic chat')
    bot.client.__call__ = broken
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'ban'))
    assert result == dict(released=1, failed=0, skipped=0)
    assert [uid for _, uid, _ in s.calls] == [5]
    assert remaining() == set()


def test_manual_muted_unban_keeps_mute_and_skips_self(setup, monkeypatch):
    bot, event, s = setup
    bs.add_banned(1, 1)
    bs.add_banned(1, 999)
    s.native_pages = [[banned_row(2)]]
    monkeypatch.setattr(lc, '_manual_muted', lambda chat, uid: uid == 2)
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'ban'))
    # ۱ آزاد؛ ۲ بن‌گشایی می‌شود ولی سکوتش حفظ می‌شود؛ ۹۹۹ (خودِ ربات) رد می‌شود.
    assert result == dict(released=2, failed=0, skipped=1)
    assert {uid: kw['keep_muted'] for _, uid, kw in s.calls} == {1: False, 2: True}
    assert [uid for _, uid, _ in s.runtime] == [1]
    # رکوردِ خودِ ربات دست‌نخورده می‌ماند.
    assert remaining() == {999}


def test_flood_stops_after_first_native_release_batch(setup):
    bot, event, s = setup
    bs.add_banned(1, 1)
    s.native_pages = [[banned_row(2), banned_row(3)]]
    s.flood = {1}
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'ban'))
    assert result == dict(released=0, failed=1, skipped=0)
    assert [uid for _, uid, _ in s.calls] == [1]
    assert s.edits[-1].endswith('پاکسازی به‌دلیل محدودیت سرور متوقف شد⚠️')


def test_counts_distinguish_freed_and_not_freed(setup):
    bot, event, s = setup
    bs.add_banned(1, 1)
    bs.add_banned(1, 2)
    bs.add_banned(1, 3)
    s.fail = {2}
    s.none = {3}
    result = asyncio.run(lc.start(bot, event, 1, 77, None, 'ban'))
    assert result == dict(released=1, failed=2, skipped=0)
    assert '☴ آزاد شده: 𝟭' in s.edits[-1]
    assert 'ناموفق: 𝟮' in s.edits[-1]
    assert remaining() == {2, 3}
