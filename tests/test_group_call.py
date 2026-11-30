"""No-network tests for group meet invitation and server-confirmed termination."""
import asyncio
import sys
import types
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from handlers import group_call as call


class Request:
    def __init__(self, **kwargs):
        self.params = kwargs


class Create(Request): pass
class Resolve(Request): pass
class Discard(Request): pass
class InputCall(Request): pass


class Client:
    def __init__(self, discard=True, resolve=True):
        self.rpcs = []
        self.discard = discard
        self.resolve = resolve

    async def __call__(self, request):
        self.rpcs.append(request)
        if isinstance(request, Create):
            return SimpleNamespace(slug=f"call-{len(self.rpcs)}")
        if isinstance(request, Resolve):
            if not self.resolve:
                raise RuntimeError("server could not resolve")
            return SimpleNamespace(conference=SimpleNamespace(
                id=31, access_hash=91, name='گروه یک'))
        if isinstance(request, Discard):
            return self.discard
        raise AssertionError('unexpected RPC')


def fake_splusthon():
    root = types.ModuleType('splusthon')
    root.types = SimpleNamespace(InputConferenceCall=InputCall)
    tl = types.ModuleType('splusthon.tl')
    tl.functions = SimpleNamespace(conference=SimpleNamespace(
        CreateConferenceCallRequest=Create,
        ResolveConferenceCallRequest=Resolve,
        DiscardConferenceCallRequest=Discard))
    return {'splusthon': root, 'splusthon.tl': tl}


class Event:
    def __init__(self, title='گروه یک', username='alice'):
        self.replies = []
        self.chat = SimpleNamespace(title=title)
        self.sender = SimpleNamespace(username=username, first_name='Alice')
        self.message = SimpleNamespace(edit_date=None)
        self.is_private = False

    async def reply(self, text):
        self.replies.append(text)


def bot(client):
    return SimpleNamespace(client=client,
                           logger=SimpleNamespace(log_error=lambda msg: None))


def run(scenario):
    stored = {}
    def put(ns, key, val): stored[(ns, str(key))] = val
    def get(ns, key, default=None): return stored.get((ns, str(key)), default)
    def delete(ns, key): stored.pop((ns, str(key)), None)
    with (patch.dict(sys.modules, fake_splusthon()),
          patch.object(call.runtime_db, 'kv_set', side_effect=put),
          patch.object(call.runtime_db, 'kv_get', side_effect=get),
          patch.object(call.runtime_db, 'kv_delete', side_effect=delete),
          patch.object(call, '_creation_date', return_value='دوشنبه ۹ آذر ۱۴۰۵'),
          patch.object(call, 'is_global_owner', side_effect=lambda uid: uid == 1),
          patch.object(call, 'get_group_owner', side_effect=lambda gid: {'77': 3, '88': 4}.get(str(gid))),
          patch.object(call.admin_storage, 'is_admin',
                       side_effect=lambda gid, uid: str(gid) == '77' and uid == 5)):
        asyncio.run(scenario(stored))


def test_creates_per_group_only_for_owner_with_dynamic_invite():
    async def scenario(stored):
        client = Client()
        b = bot(client)
        denied = Event()
        assert await call.handle(b, denied, 77, 2, call.CREATE)
        assert not client.rpcs
        assert 'مالک سراسری' in denied.replies[0]
        first = Event()
        await call.handle(b, first, 77, 1, call.CREATE)
        second = Event(title='گروه دو', username='bob')
        await call.handle(b, second, 88, 1, call.CREATE)
        assert [x.params['name'] for x in client.rpcs] == ['گروه یک', 'گروه دو']
        assert stored[(call.CALLS_NS, '77')]['slug'] == 'call-1'
        assert stored[(call.CALLS_NS, '88')]['slug'] == 'call-2'
        text = first.replies[0]
        assert text.startswith('شما به یک تماس گروهی دعوت شدید.')
        assert 'نام تماس: «گروه یک»' in text
        assert 'سازنده تماس: @alice' in text
        assert 'زمان ساخت: دوشنبه ۹ آذر ۱۴۰۵' in text
        assert 'لینک عمومی' in text
        assert text.endswith('https://splus.ir/meet/call-1')
        assert second.replies[0].endswith('https://splus.ir/meet/call-2')
    run(scenario)


def test_existing_link_is_resolved_and_not_duplicated():
    async def scenario(stored):
        client = Client()
        b = bot(client)
        await call.handle(b, Event(), 77, 1, call.CREATE)
        again = Event()
        await call.handle(b, again, 77, 1, call.CREATE)
        assert [type(x) for x in client.rpcs] == [Create, Resolve]
        assert again.replies[0].endswith('https://splus.ir/meet/call-1')
    run(scenario)


def test_cut_call_discards_only_own_group_on_server_confirmation():
    async def scenario(stored):
        stored[(call.CALLS_NS, '77')] = {'slug': 'call-1'}
        stored[(call.CALLS_NS, '88')] = {'slug': 'call-2'}
        client = Client()
        event = Event()
        await call.handle(bot(client), event, 77, 1, call.END)
        assert event.replies == ['✅ کال این گروه قطع شد.']
        assert (call.CALLS_NS, '77') not in stored
        assert stored[(call.CALLS_NS, '88')]['slug'] == 'call-2'
        assert [type(x) for x in client.rpcs] == [Resolve, Discard]
        assert client.rpcs[-1].params['conference'].params == {'id': 31, 'access_hash': 91}
    run(scenario)


def test_cut_call_failed_server_response_keeps_record():
    async def scenario(stored):
        stored[(call.CALLS_NS, '77')] = {'slug': 'call-1'}
        event = Event()
        await call.handle(bot(Client(discard=False)), event, 77, 1, call.END)
        assert event.replies == ['❌ قطع کال توسط سرور تأیید نشد.']
        assert stored[(call.CALLS_NS, '77')]['slug'] == 'call-1'
    run(scenario)


def test_unknown_server_state_does_not_reuse_stale_link():
    async def scenario(stored):
        stored[(call.CALLS_NS, '77')] = {'slug': 'call-1', 'date': 'تاریخ'}
        event = Event()
        client = Client(resolve=False)
        await call.handle(bot(client), event, 77, 1, call.CREATE)
        assert 'وضعیت کال قبلی مشخص نشد' in event.replies[0]
        assert [type(x) for x in client.rpcs] == [Resolve]
    run(scenario)


def test_jalali_invitation_date():
    assert call._creation_date(datetime(2026, 11, 30, 12, tzinfo=timezone.utc)) == 'دوشنبه ۹ آذر ۱۴۰۵'


def test_admin_help_uses_real_bold_and_one_blockquote_for_both_commands():
    from modules.admin_help_builder import ADMIN_HELP_MESSAGES, MessageEntityBold, MessageEntityBlockquote
    assert len(ADMIN_HELP_MESSAGES) == 2
    title = '📞 برای ایجاد تماس صوتی گروهی بنویسید'
    commands = 'ایجاد کال\nقطع کال'
    for text, entities in ADMIN_HELP_MESSAGES:
        if title not in text:
            continue
        def span(e):
            b = text.encode('utf-16-le')
            return b[e.offset*2:(e.offset+e.length)*2].decode('utf-16-le')
        assert title in [span(e) for e in entities if isinstance(e, MessageEntityBold)]
        assert commands in [span(e) for e in entities if isinstance(e, MessageEntityBlockquote)]
        assert all(cmd in [span(e) for e in entities if isinstance(e, MessageEntityBold)]
                   for cmd in commands.splitlines())
        break
    else:
        raise AssertionError('missing call instructions in admin list')


def test_simultaneous_create_in_one_group_starts_only_one_call():
    async def scenario(stored):
        client = Client()
        first, second = Event(), Event()
        await asyncio.gather(call.handle(bot(client), first, 77, 1, call.CREATE),
                             call.handle(bot(client), second, 77, 1, call.CREATE))
        assert [type(x) for x in client.rpcs] == [Create, Resolve]
        assert first.replies[0].endswith('https://splus.ir/meet/call-1')
        assert second.replies[0].endswith('https://splus.ir/meet/call-1')
    run(scenario)


def test_registered_owner_and_registered_admin_manage_only_their_group():
    async def scenario(stored):
        client = Client()
        b = bot(client)
        owner_event = Event(username='owner')
        assert await call.handle(b, owner_event, 77, 3, call.CREATE)
        assert 'سازنده تماس: @owner' in owner_event.replies[0]
        assert len(client.rpcs) == 1
        admin_event = Event(username='admin')
        assert await call.handle(b, admin_event, 77, 5, call.END)
        assert admin_event.replies == ['✅ کال این گروه قطع شد.']
        assert (call.CALLS_NS, '77') not in stored
        assert [type(x) for x in client.rpcs] == [Create, Resolve, Discard]
        other = Event()
        assert await call.handle(b, other, 88, 5, call.CREATE)
        assert 'فقط برای مالک سراسری، مالک ثبت‌شده یا ادمین ثبت‌شدهٔ همین گروه' in other.replies[0]
        assert len(client.rpcs) == 3
        other_owner = Event(title='گروه دو')
        assert await call.handle(b, other_owner, 88, 4, call.CREATE)
        assert stored[(call.CALLS_NS, '88')]['slug'] == 'call-4'
        assert (call.CALLS_NS, '77') not in stored
    run(scenario)


def test_unverified_and_removed_admin_ids_cannot_manage_calls():
    async def scenario(stored):
        client = Client()
        b = bot(client)
        for uid in (None, 0, -1, True, 'fake', 6):
            event = Event()
            assert await call.handle(b, event, 77, uid, call.CREATE)
            assert 'ادمین ثبت‌شدهٔ همین گروه' in event.replies[0]
        assert not client.rpcs
        stored[(call.CALLS_NS, '77')] = {'slug': 'call-1'}
        event = Event()
        assert await call.handle(b, event, 77, 6, call.END)
        assert 'ادمین ثبت‌شدهٔ همین گروه' in event.replies[0]
        assert stored[(call.CALLS_NS, '77')]['slug'] == 'call-1'
        assert not client.rpcs
    run(scenario)
