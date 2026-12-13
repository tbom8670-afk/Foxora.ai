"""No-network regression tests for the rebuilt bounded display-name ban flow."""
import asyncio
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from splusthon.tl import types
from modules import name_kick as nk

CHAT = -1000000024711
OWNER = 1


def member(uid, name='علی بیو چک', **kw):
    return NS(id=uid, first_name=name, last_name='', username=None, **kw)


def role(uid):
    return types.ChannelParticipant(user_id=uid, date=None)


class Event:
    is_private = False
    def __init__(self, chat_id=CHAT):
        self.chat_id = chat_id
        self.message = NS(id=11, edit_date=None)
        self.sent = []
    async def reply(self, text, **kwargs):
        self.sent.append((text, kwargs))
        return NS(id=12)


class Client:
    def __init__(self, members, roles=None):
        self.members = members
        self.roles = roles or [role(u.id) for u in members]
        self.calls = []
        self.timeline = []
    async def __call__(self, request):
        assert type(request).__name__ == 'GetParticipantsRequest'
        assert request.limit <= 100
        assert request.hash == 0
        self.calls.append(request)
        self.timeline.append('read')
        await asyncio.sleep(0)
        rows = self.roles[request.offset:request.offset + request.limit]
        ids = {nk._role_id(r) for r in rows}
        # TL users are deliberately reversed, not zipped with role records.
        return NS(count=len(self.roles), participants=rows,
                  users=list(reversed([u for u in self.members if u.id in ids])))
    async def get_input_entity(self, peer):
        assert not isinstance(peer, int) or peer < 0
        return types.InputPeerChannel(24711, 22)


@pytest.fixture(autouse=True)
def safe_environment(monkeypatch):
    monkeypatch.setattr(nk, 'get_group_owner', lambda chat: OWNER)
    monkeypatch.setattr(nk, 'is_admin', lambda chat, uid, username=None: uid == 2)
    monkeypatch.setattr(nk, 'is_global_owner', lambda uid: uid == 900)
    monkeypatch.setattr(nk, 'is_vip', lambda chat, uid: uid == 3)
    monkeypatch.setattr(nk, 'is_active', lambda chat: True)
    monkeypatch.setattr(nk, 'restricted', lambda *a: False)
    monkeypatch.setattr(nk, 'known_bot_id', lambda **kw: 999)
    monkeypatch.setattr(nk, 'is_self_target', lambda u, **kw: u.id == 999)
    monkeypatch.setattr(nk, 'PAGE_DELAY', 0)
    monkeypatch.setattr(nk, 'BAN_DELAY', 0)
    from modules import group_stats, user_history, banned_storage, admin_tools
    monkeypatch.setattr(banned_storage, 'add_banned', lambda *a, **k: None)
    monkeypatch.setattr(admin_tools, 'log_action', lambda *a, **k: None)
    monkeypatch.setattr(group_stats, 'add_kick', lambda *a: None)
    monkeypatch.setattr(user_history, 'add_kick', lambda *a: None)


def bot_for(members, roles=None):
    client = Client(members, roles)
    async def ban(chat_id, uid, **kw):
        assert kw['chat'].channel_id == 24711
        client.timeline.append('ban')
        return True
    return NS(client=client, bot_account_id=999,
              admin_actions=NS(force_ban_user=AsyncMock(side_effect=ban)))


async def execute(bot, selection='1', actor=OWNER, phrase='بیو چک', chat=CHAT):
    event = Event(chat)
    sender = NS(username=None)
    assert await nk.handle(bot, event, chat, actor, sender, 'اخراج نام ' + phrase)
    assert len(event.sent) == 1
    assert not bot.client.calls
    assert await nk.handle(bot, event, chat, actor, sender, selection)
    task = nk._state(bot)['job']['task']
    result = await task
    return event, result


@pytest.mark.parametrize('selection,limit,pages', [('1', 100, 1), ('۲', 200, 2), ('𝟯', 300, 3)])
def test_selected_pages_only_sequential_bans_after_snapshot(selection, limit, pages):
    async def run():
        members = [member(i, 'علی بیو چک' if i % 10 == 0 else 'نام دیگر') for i in range(10, 410)]
        bot = bot_for(members)
        event, result = await execute(bot, selection)
        assert result.scanned == limit
        assert result.banned == limit // 10
        assert result.complete and result.failed == 0
        assert [r.offset for r in bot.client.calls] == [i * 100 for i in range(pages)]
        assert [r.limit for r in bot.client.calls] == [100] * pages
        assert bot.client.timeline[:pages] == ['read'] * pages
        assert 'read' not in bot.client.timeline[pages:]
        assert len(event.sent) == 2
        assert nk.number(limit) in event.sent[-1][0]
        assert nk._state(bot)['job'] is None
    asyncio.run(run())


def test_ban_calls_are_never_concurrent_and_no_mute_fallback():
    async def run():
        bot = bot_for([member(i) for i in range(10, 20)])
        active = peak = 0
        async def ban(*a, **kw):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return True
        bot.admin_actions.force_ban_user.side_effect = ban
        bot.admin_actions.mute_user = AsyncMock()
        _, result = await execute(bot)
        assert peak == 1 and result.banned == 10
        bot.admin_actions.mute_user.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('actor,allowed', [(1, True), (2, True), (5, False), (900, False)])
def test_only_registered_owner_or_group_admin_may_start(actor, allowed):
    async def run():
        bot = bot_for([])
        event = Event()
        assert await nk.handle(bot, event, CHAT, actor, NS(username=None), 'اخراج نام بیو چک')
        assert bool(nk._state(bot)['flows']) is allowed
        assert not bot.client.calls
        if not allowed:
            assert event.sent[0][0] == nk.DENIED
    asyncio.run(run())


def test_role_and_local_exemptions_and_nonmatching_names():
    async def run():
        members = [member(i) for i in (1, 2, 3, 900, 999, 20, 21, 22, 23)]
        members += [member(24, 'نام دیگر')]
        members[-1].username = 'بیو چک'  # Username must not be matched.
        members[-1].about = 'بیو چک'     # Bio must not be matched.
        roles = [role(u.id) for u in members]
        roles[5] = types.ChannelParticipantAdmin(20, 1, None, types.ChatAdminRights())
        roles[6] = types.ChannelParticipantCreator(21, types.ChatAdminRights())
        roles[7] = NS(user_id=22)  # Unknown role is never ban authority.
        bot = bot_for(members, roles)
        _, result = await execute(bot)
        assert result.scanned == 10 and result.banned == 1
        assert bot.admin_actions.force_ban_user.call_args.args[1] == 23
    asyncio.run(run())


def test_permission_rechecked_when_choosing_and_while_banning(monkeypatch):
    async def run():
        bot = bot_for([member(i) for i in range(10, 14)])
        event = Event()
        await nk.handle(bot, event, CHAT, 2, NS(username=None), 'اخراج نام بیو چک')
        monkeypatch.setattr(nk, 'is_admin', lambda *a: False)
        await nk.handle(bot, event, CHAT, 2, NS(username=None), '1')
        assert event.sent[-1][0] == nk.DENIED
        assert not bot.client.calls
        monkeypatch.setattr(nk, 'is_admin', lambda c, uid, username=None: uid == 2)
        async def ban(*a, **kw):
            monkeypatch.setattr(nk, 'is_admin', lambda *a: False)
            return True
        bot.admin_actions.force_ban_user.side_effect = ban
        _, result = await execute(bot, actor=2)
        assert result.banned == 1 and result.stopped and not result.complete
    asyncio.run(run())


def test_scope_per_actor_and_group_and_one_job_per_bot():
    async def run():
        bot = bot_for([])
        event = Event()
        sender = NS(username=None)
        await nk.handle(bot, event, CHAT, 1, sender, 'اخراج نام بیو چک')
        assert not await nk.handle(bot, event, CHAT, 2, sender, '1')
        assert not await nk.handle(bot, event, CHAT - 1, 1, sender, '1')
        gate = asyncio.Event()
        async def stall(req):
            await gate.wait()
            return NS(count=0, participants=[], users=[])
        # Override the callable transport with a wrapper object.
        class Stall(Client):
            async def __call__(self, req):
                return await stall(req)
        bot.client = Stall([])
        await nk.handle(bot, event, CHAT, 1, sender, '1')
        task = nk._state(bot)['job']['task']
        await nk.handle(bot, event, CHAT, 2, sender, 'اخراج نام دیگر')
        assert 'در حال اجراست' in event.sent[-1][0]
        gate.set()
        await task
    asyncio.run(run())


def test_mute_name_is_removed_without_network():
    async def run():
        bot = bot_for([])
        event = Event()
        assert await nk.handle(bot, event, CHAT, 1, NS(username=None), 'سکوت نام علی')
        assert 'حذف شده' in event.sent[-1][0]
        assert not bot.client.calls and not nk._state(bot)['flows']
    asyncio.run(run())


@pytest.mark.parametrize('value', ['', 'اخراج نام', 'اخراج نام :', 'اخراج نام ' + 'ع' * 101])
def test_empty_or_oversized_phrase_never_starts_scan(value):
    async def run():
        bot = bot_for([])
        event = Event()
        await nk.handle(bot, event, CHAT, 1, NS(username=None), value)
        assert not bot.client.calls and not nk._state(bot)['flows']
    asyncio.run(run())


def test_private_and_edited_messages_never_start_jobs():
    async def run():
        bot = bot_for([])
        event = Event()
        event.is_private = True
        assert not await nk.handle(bot, event, CHAT, 1, NS(username=None), 'اخراج نام علی')
        event.is_private = False
        event.message.edit_date = 1
        assert await nk.handle(bot, event, CHAT, 1, NS(username=None), 'اخراج نام علی')
        assert not nk._state(bot)['flows']
    asyncio.run(run())


def test_failed_scan_never_claims_success_or_bans_partial_snapshot():
    async def run():
        bot = bot_for([member(i) for i in range(10, 210)])
        class Broken(Client):
            async def __call__(self, req):
                if req.offset:
                    raise RuntimeError('422 NOT_SUPPORTED')
                return await super().__call__(req)
        bot.client = Broken(bot.client.members)
        event, result = await execute(bot, '2')
        assert not result.complete and result.failed == 1
        assert result.banned == 0
        bot.admin_actions.force_ban_user.assert_not_awaited()
        assert 'اسکن کامل نشد' in event.sent[-1][0]
    asyncio.run(run())


def test_early_end_reports_actual_scanned_count():
    async def run():
        bot = bot_for([member(i, 'بی ارتباط') for i in range(10, 48)])
        _, result = await execute(bot, '3')
        assert result.scanned == 38 and result.banned == 0 and result.complete
        assert len(bot.client.calls) == 1
    asyncio.run(run())


def test_duplicate_page_aborts_before_any_ban():
    async def run():
        bot = bot_for([member(i) for i in range(10, 210)])
        class Duplicate(Client):
            async def __call__(self, req):
                req.offset = 0
                return await super().__call__(req)
        bot.client = Duplicate(bot.client.members)
        _, result = await execute(bot, '2')
        assert not result.complete and result.failed == 1
        bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())


def test_failure_counts_only_confirmed_successes():
    async def run():
        bot = bot_for([member(10), member(11), member(12)])
        bot.admin_actions.force_ban_user.side_effect = [True, False, ValueError('error')]
        _, result = await execute(bot)
        assert result.banned == 1 and result.failed == 2
    asyncio.run(run())


def test_cancel_between_bans_waits_for_current_write():
    async def run():
        bot = bot_for([member(10), member(11)])
        async def ban(*a, **k):
            nk._state(bot)['job']['cancel'] = True
            return True
        bot.admin_actions.force_ban_user.side_effect = ban
        _, result = await execute(bot)
        assert result.banned == 1 and result.stopped
        assert bot.admin_actions.force_ban_user.await_count == 1
    asyncio.run(run())


def test_missing_identity_fails_closed(monkeypatch):
    monkeypatch.setattr(nk, 'known_bot_id', lambda **k: None)
    async def run():
        bot = bot_for([member(10)])
        _, result = await execute(bot)
        assert result.failed == 1 and not result.complete and not bot.client.calls
    asyncio.run(run())


def test_flow_expires_and_other_commands_are_not_swallowed(monkeypatch):
    async def run():
        bot = bot_for([])
        event = Event()
        sender = NS(username=None)
        await nk.handle(bot, event, CHAT, 1, sender, 'اخراج نام علی')
        assert not await nk.handle(bot, event, CHAT, 1, sender, 'قفل')
        nk._state(bot)['flows'][nk._key(CHAT, 1)]['at'] -= nk.FLOW_TTL + 1
        assert not await nk.handle(bot, event, CHAT, 1, sender, '1')
        assert not bot.client.calls
    asyncio.run(run())


def test_inactive_group_no_scan(monkeypatch):
    monkeypatch.setattr(nk, 'is_active', lambda c: False)
    async def run():
        bot = bot_for([])
        event = Event()
        await nk.handle(bot, event, CHAT, 1, NS(username=None), 'اخراج نام علی')
        assert 'فعال نیست' in event.sent[-1][0]
        assert not bot.client.calls
    asyncio.run(run())


def test_screenshot_text_and_utf16_entities():
    text, entities = nk.menu()
    assert text.startswith('⎋ اخراج کردن جمعی\n\n')
    assert '𝟭- ⦄ اسکن 𝟭𝟬𝟬 نفر اول ⦃\n𝟮- ⦄ اسکن 𝟮𝟬𝟬 نفر اول ⦃\n𝟯- ⦄ اسکن 𝟯𝟬𝟬 نفر اول ⦃' in text
    quotes = [e for e in entities if type(e).__name__ == 'MessageEntityBlockquote']
    assert len(quotes) == 4
    raw = text.encode('utf-16-le')
    for e in entities:
        assert 0 <= e.offset < len(raw) // 2
        assert e.offset + e.length <= len(raw) // 2
        raw[e.offset * 2:(e.offset + e.length) * 2].decode('utf-16-le')
    result, ents = nk.summary('بیو چک', nk.Result(100, 38, 0, True))
    assert result == ('✅ انجام شد اسکن تمام و کاربران اخراج شدند\n\n'
                      '〄 - اسکن تعداد : 𝟭𝟬𝟬 نفر\n'
                      '〄 - تعداد موفق اخراج : 𝟯𝟴 نفر\n'
                      '〄 - نام مورد نظر : بیو چک\n'
                      '〄 - اسکن ناموفق : 𝟬')
    assert len([e for e in ents if type(e).__name__ == 'MessageEntityBlockquote']) == 1


def test_handler_removed_old_unbounded_loops_and_integrates_before_games():
    source = (Path(__file__).parents[1] / 'handlers/message_handler.py').read_text()
    assert 'async def _fetch_group_members()' not in source
    assert 'ERROR IN MUTE BY NAME' not in source
    assert 'ERROR IN KICK BY NAME' not in source
    assert source.index('name_kick.handle(') < source.index('if clean_text == "اسم فامیل":')


@pytest.mark.parametrize('value', ['0', '4', '301', '-1'])
def test_invalid_selection_never_scans(value):
    async def run():
        bot = bot_for([])
        event = Event()
        sender = NS(username=None)
        await nk.handle(bot, event, CHAT, OWNER, sender, 'اخراج نام علی')
        await nk.handle(bot, event, CHAT, OWNER, sender, value)
        assert not bot.client.calls and nk._state(bot)['job'] is None
    asyncio.run(run())


def test_bot_instances_do_not_share_pending_flows():
    async def run():
        first, second = bot_for([]), bot_for([])
        event = Event()
        await nk.handle(first, event, CHAT, OWNER, NS(username=None), 'اخراج نام علی')
        assert not nk.interested(second, CHAT, OWNER, '1')
    asyncio.run(run())


def test_incomplete_users_and_unsupported_group_fail_closed():
    async def run():
        bot = bot_for([member(10)])
        class Incomplete(Client):
            async def __call__(self, request):
                return NS(count=1, users=[], participants=[role(10)])
        bot.client = Incomplete([])
        _, result = await execute(bot)
        assert result.failed == 1 and not result.complete
        bot.admin_actions.force_ban_user.assert_not_awaited()
        bot = bot_for([])
        bot.client.get_input_entity = AsyncMock(return_value=types.InputPeerChat(7))
        _, result = await execute(bot)
        assert result.failed == 1 and not result.complete
        assert not bot.client.calls
    asyncio.run(run())


def test_only_successful_bans_update_manual_storage_and_history(monkeypatch):
    from modules import banned_storage, group_stats, user_history, admin_tools
    records, stats, history, audits = [], [], [], []
    monkeypatch.setattr(banned_storage, 'add_banned', lambda *a, **k: records.append((a, k)))
    monkeypatch.setattr(group_stats, 'add_kick', lambda *a: stats.append(a))
    monkeypatch.setattr(user_history, 'add_kick', lambda *a: history.append(a))
    monkeypatch.setattr(admin_tools, 'log_action', lambda *a, **k: audits.append((a, k)))
    async def run():
        bot = bot_for([member(10), member(11)])
        bot.admin_actions.force_ban_user.side_effect = [True, False]
        event, result = await execute(bot)
        assert result.banned == 1 and result.failed == 1
        assert len(records) == len(stats) == len(history) == len(audits) == 1
        assert records[0][0][1] == 10 and records[0][1]['source'] == 'manual'
        assert 'برخی اخراج‌ها ناموفق' in event.sent[-1][0]
    asyncio.run(run())


def test_server_capping_page_size_does_not_report_selected_limit_as_completed():
    async def run():
        bot = bot_for([member(i) for i in range(10, 410)])
        class Capped(Client):
            async def __call__(self, req):
                req.limit = 50
                return await super().__call__(req)
        bot.client = Capped(bot.client.members)
        _, result = await execute(bot, '3')
        assert len(bot.client.calls) == 3
        assert not result.complete and result.banned == 0
    asyncio.run(run())


def test_summary_uses_bounded_command_queue_not_background_shedding():
    async def run():
        calls = []
        class Queue:
            def enqueue_reply(self, *a, **kw):
                calls.append((a, kw))
                return True
        bot = NS(outgoing_sender=Queue())
        event = Event()
        assert await nk._reply(bot, event, nk.summary('بیو چک', nk.Result(100, 10, 0, True)))
        assert calls[0][1]['priority'] == 1
        assert calls[0][1]['formatting_entities']
        assert not event.sent
    asyncio.run(run())


def test_handler_real_command_and_selection_return_before_background_reads(monkeypatch):
    import handlers.message_handler as mh
    from test_admin_menu_sections import RecordingEvent, _StubBot, _RecordingLogger
    async def run():
        bot = _StubBot(_RecordingLogger())
        transport = bot_for([member(10)])
        bot.client = transport.client
        bot.admin_actions = transport.admin_actions
        command_event = RecordingEvent('اخراج نام بیو چک', CHAT, OWNER)
        await mh.handle_new_message(bot, command_event)
        assert any('اسکن 𝟭𝟬𝟬' in text for text, _kw in command_event.sent)
        assert not bot.client.calls
        selection = RecordingEvent('1', CHAT, OWNER)
        await mh.handle_new_message(bot, selection)
        job = nk._state(bot)['job']
        assert job is not None
        result = await job['task']
        assert result.banned == 1
        assert any('تعداد موفق اخراج : 𝟭' in text for text, _kw in selection.sent)
    asyncio.run(run())


def test_restriction_added_after_menu_prevents_numeric_selection(monkeypatch):
    async def run():
        bot = bot_for([member(10)])
        event = Event()
        await nk.handle(bot, event, CHAT, 2, NS(username=None), 'اخراج نام بیو چک')
        monkeypatch.setattr(nk, 'restricted', lambda *a: True)
        await nk.handle(bot, event, CHAT, 2, NS(username=None), '1')
        assert 'محدود شده' in event.sent[-1][0]
        assert not bot.client.calls
        assert nk._state(bot)['job'] is None
    asyncio.run(run())


@pytest.mark.parametrize('phrase,display', [
    ('بیو چک', 'علی بیوچک'),
    ('بیوچک', 'علی بیو چک'),
    ('بیو چک', 'بیو‌چک کن ببین'),
    ('بیو‌چک', 'بیوچک کن ببین'),
    ('بیو چک', '🥵بیو\u200dچک کن ببین چی گذاشتم'),
    ('بیو چک', 'بیو\u200fچک'),
    ('بیو چک', 'بیو\u2060چک'),
    ('بیو چک', 'بیو\u00a0چک'),
    ('بیو چک', 'بیو  چك'),
    ('بیو چک', 'بیو\tچک'),
])
def test_name_spacing_and_join_controls_are_equivalent(phrase, display):
    assert nk.matches(phrase, display)


@pytest.mark.parametrize('phrase,display', [
    ('بیو چک', 'بیو نگاه چک'),
    ('بیو چک', 'نام کاملاً دیگر'),
    ('', 'بیو چک'),
    ('\u200d\u200f', 'بیو چک'),
])
def test_match_does_not_remove_actual_letters_or_match_empty(phrase, display):
    assert not nk.matches(phrase, display)


def test_multiple_spacing_variants_in_same_selected_page_are_all_matched():
    async def run():
        bot = bot_for([member(10, 'بیوچک'), member(11, 'بیو چک'),
                       member(12, 'بیو‌چک'), member(13, 'بیو\u200dچک'),
                       member(14, 'بیو نگاه چک')])
        _, result = await execute(bot)
        assert result.scanned == 5 and result.matched == 4
        assert result.banned == 4 and result.exempt == 0
        assert len(bot.client.calls) == 1 and bot.client.calls[0].offset == 0
    asyncio.run(run())


def test_read_only_preview_shows_actual_role_order_and_does_not_ban():
    async def run():
        members = [member(20, 'بیوچک'), member(10, 'بیو چک'), member(30, 'سوم')]
        bot = bot_for(members)
        event = Event()
        assert await nk.handle(bot, event, CHAT, OWNER, NS(username=None), 'بررسی اخراج نام بیو چک')
        task = nk._state(bot)['job']['task']
        await task
        bot.admin_actions.force_ban_user.assert_not_awaited()
        assert len(bot.client.calls) == 1 and bot.client.calls[0].limit == 100
        assert bot.client.calls[0].offset == 0
        text = event.sent[-1][0]
        assert 'هیچ کاربری بن نشد' in text
        assert 'تطبیق روش قبلی: 𝟭' in text
        assert 'نیم‌فاصله: 𝟮' in text
        assert text.index('𝟭. بیوچک') < text.index('𝟮. بیو چک') < text.index('𝟯. سوم')
        assert 'ترتیب تأییدشدهٔ برنامه' in text
        assert nk._state(bot)['job'] is None
    asyncio.run(run())


def test_preview_has_same_registered_permission_gate():
    async def run():
        bot = bot_for([member(10)])
        event = Event()
        await nk.handle(bot, event, CHAT, 5, NS(username=None), 'بررسی اخراج نام بیو چک')
        assert event.sent[-1][0] == nk.DENIED
        assert not bot.client.calls
        bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())


def test_preview_rejects_failed_page_without_mutation():
    async def run():
        bot = bot_for([])
        class Broken(Client):
            async def __call__(self, request):
                raise RuntimeError('server error')
        bot.client = Broken([])
        event = Event()
        await nk.handle(bot, event, CHAT, OWNER, NS(username=None), 'بررسی اخراج نام بیو چک')
        await nk._state(bot)['job']['task']
        assert 'کامل نشد' in event.sent[-1][0]
        assert 'هیچ کاربری بن نشد' in event.sent[-1][0]
        bot.admin_actions.force_ban_user.assert_not_awaited()
        assert nk._state(bot)['job'] is None
    asyncio.run(run())


def test_preview_drops_stale_destructive_menu_for_same_actor():
    async def run():
        bot = bot_for([])
        event = Event()
        sender = NS(username=None)
        await nk.handle(bot, event, CHAT, OWNER, sender, 'اخراج نام دیگری')
        assert nk._state(bot)['flows']
        await nk.handle(bot, event, CHAT, OWNER, sender, 'بررسی اخراج نام بیو چک')
        await nk._state(bot)['job']['task']
        assert not nk._state(bot)['flows']
        assert not await nk.handle(bot, event, CHAT, OWNER, sender, '1')
        bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())


def restricted_role(uid, *, left=False, cannot_view=False):
    return types.ChannelParticipantBanned(
        peer=types.PeerUser(uid), kicked_by=77, date=None,
        banned_rights=types.ChatBannedRights(until_date=None,
                                           send_messages=True,
                                           view_messages=cannot_view),
        left=left)


def test_present_muted_member_is_not_exempt_just_because_role_says_banned():
    user = member(10)
    role = restricted_role(10)
    bot = bot_for([user], [role])
    assert nk.protection_reason(bot, CHAT, OWNER, user, role) is None
    assert not nk.protected(bot, CHAT, OWNER, user, role)


@pytest.mark.parametrize('left,cannot_view', [(True, False), (False, True), (True, True), (None, False)])
def test_departed_banned_or_unverified_member_stays_protected(left, cannot_view):
    user = member(10)
    role = restricted_role(10, left=left, cannot_view=cannot_view)
    bot = bot_for([user], [role])
    assert nk.protected(bot, CHAT, OWNER, user, role)


@pytest.mark.parametrize('uid,reason', [(1, 'command_actor'), (2, 'registered_admin'),
                                       (3, 'vip'), (900, 'global_owner'), (999, 'bot_self')])
def test_present_restricted_role_never_bypasses_local_protections(uid, reason):
    user = member(uid)
    role = restricted_role(uid)
    assert nk.protection_reason(bot_for([user], [role]), CHAT, OWNER, user, role) == reason


def test_restricted_role_id_must_match_the_actual_user():
    user = member(10)
    role = restricted_role(11)
    assert nk.protection_reason(bot_for([user]), CHAT, OWNER, user, role) == 'role_identity_mismatch'


def test_eighteen_present_restricted_matches_are_processed_sequentially():
    async def run():
        members = [member(i) for i in range(10, 28)]
        roles = [restricted_role(u.id) for u in members]
        bot = bot_for(members, roles)
        _, result = await execute(bot)
        assert result.scanned == result.matched == result.banned == 18
        assert result.exempt == result.failed == 0
        assert bot.admin_actions.force_ban_user.await_count == 18
        assert len(bot.client.calls) == 1
    asyncio.run(run())


def test_preview_explains_real_exemptions_and_counts_sample_separately():
    async def run():
        members = [member(2), member(3), member(10), member(11), member(12), member(13)]
        roles = [role(u.id) for u in members]
        roles[2] = types.ChannelParticipantAdmin(10, 1, None, types.ChatAdminRights())
        roles[3] = types.ChannelParticipantCreator(11, types.ChatAdminRights())
        roles[4] = restricted_role(12)
        roles[5] = NS(user_id=13)
        bot = bot_for(members, roles)
        event = Event()
        await nk.handle(bot, event, CHAT, OWNER, NS(username=None), 'بررسی اخراج نام بیو چک')
        await nk._state(bot)['job']['task']
        text = event.sent[-1][0]
        assert 'ادمین ثبت‌شده: 𝟭' in text
        assert 'VIP: 𝟭' in text
        assert 'ادمین واقعی گروه: 𝟭' in text
        assert 'سازنده گروه: 𝟭' in text
        assert 'نوع نقش ناشناخته: 𝟭' in text
        assert 'مطابقِ قابل اخراج: 𝟭' in text
        assert 'ChannelParticipantBanned: 𝟭' in text
        assert 'تعداد اسکن بالاتر نوشته شده' in text
        assert 'اعضای دریافت‌شده: 𝟲' in text
        bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(run())


def test_ordinary_member_subclass_is_not_mistaken_for_protected_role():
    class Ordinary(types.ChannelParticipant):
        pass
    user = member(10)
    r = Ordinary(10, None)
    assert nk.protection_reason(bot_for([user], [r]), CHAT, OWNER, user, r) is None


def test_zero_bans_header_does_not_claim_members_were_banned():
    text, _entities = nk.summary('بیو چک', nk.Result(100, 0, 0, True))
    assert text.startswith('ℹ️ اسکن تمام شد؛ کاربری اخراج نشد')
    assert 'کاربران اخراج شدند' not in text


@pytest.mark.parametrize('phrase,display', [
    ('بیو چک', 'بـیـو چـک'),
    ('بـیـو چـک', 'بیوچک'),
    ('بیو چک', 'ب̶ی̶و̶ چ̶ک̶'),
    ('بیو چک', 'ب̷ی̷و̷ چ̷ک̷'),
    ('بیو چک', 'ب̲ی̲و̲ چ̲ک̲'),
    ('بیو چک', 'بِیُو چَکْ'),
    ('بیو چک', 'ب.ی.و / چ.ک'),
    ('بیو چک', 'بیو🔥چک'),
    ('بیو چک', 'بیو.چک'),
    ('بیو چک', 'ب💧ی🎀و ـ چ❤️ک'),
    ('بیو چک', 'ب_ی_و_چ_ک'),
    ('بیو چک', 'ﺑﻴﻮ ﭼﮏ'),
    ('علی', 'عـل̶ی̶'),
    ('Ali', '𝓐𝓵𝓲'),
    ('Ali', 'ＡＬＩ'),
    ('Ali', 'Ⓐⓛⓘ'),
    ('Cafe', 'Café'),
    ('123', '۱ـ۲ـ۳'),
    ('۱۲۳', '𝟭.𝟮.𝟯'),
    ('بیو چک', 'علی «بـیـو🔥چـک»'),
])
def test_decorative_unicode_does_not_hide_target_name(phrase, display):
    assert nk.matches(phrase, display)


@pytest.mark.parametrize('phrase,display', [
    ('بیو چک', 'بیو نگاه چک'),
    ('بیو چک', 'بیو123چک'),
    ('بیو چک', 'بیییو چک'),
    ('علی', 'عالی'),
    ('Ali', 'Аli'),  # Cyrillic A is not guessed as a Latin A.
    ('بیو چک', 'هر نام دیگر'),
    ('', 'بـیـو چک'),
    ('\u200d\u200f', 'بـیـو چک'),
])
def test_decorative_folding_preserves_real_letters_digits_and_spelling(phrase, display):
    assert not nk.matches(phrase, display)


@pytest.mark.parametrize('phrase,display,expected', [
    ('❤️', 'علی ❤️', True),
    ('❤️', 'علی 🎀', False),
    ('🔥', '🔥', True),
    ('🔥', 'نام بدون نماد', False),
    ('...', '.', False),
    ('', '🔥', False),
])
def test_symbol_only_phrase_is_literal_not_empty_wildcard(phrase, display, expected):
    assert nk.matches(phrase, display) is expected


def test_muted_decorated_names_are_banned_but_muted_admins_remain_protected():
    async def run():
        members = [member(10, 'بـیـو چـک'), member(11, 'ب̶ی̶و̶ چ̶ک̶'),
                   member(12, 'ب💧ی🎀و چـک'), member(2, 'بـیـو چک')]
        roles = [restricted_role(u.id) for u in members]
        bot = bot_for(members, roles)
        _, result = await execute(bot)
        assert result.scanned == result.matched == 4
        assert result.banned == 3 and result.exempt == 1 and result.failed == 0
        assert {call.args[1] for call in bot.admin_actions.force_ban_user.call_args_list} == {10, 11, 12}
        assert len(bot.client.calls) == 1
    asyncio.run(run())
