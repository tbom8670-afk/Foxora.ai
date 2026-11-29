"""Offline tests: server-backed kicked list, failures, pagination, and commands."""
import asyncio
import sys
import types as pytypes
from types import SimpleNamespace
from unittest.mock import patch

from modules import server_removed_test as subject


class Request:
    def __init__(self, channel, filter, offset, limit, hash):
        self.channel, self.filter, self.offset = channel, filter, offset
        self.limit, self.hash = limit, hash


class Filter:
    def __init__(self, query):
        self.query = query


def _response(ids, count=None, missing=()):
    return SimpleNamespace(participants=[SimpleNamespace(peer=SimpleNamespace(user_id=i))
                                         for i in ids],
                           users=[SimpleNamespace(id=i, username=f'user{i}')
                                  for i in ids if i not in missing], count=count)


class FakeClient:
    def __init__(self, snapshots, fail=()):
        self.snapshots = snapshots
        self.fail = set(fail)
        self.read = 0
        self.edits = []

    async def __call__(self, req):
        self.read += 1
        value = self.snapshots.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    async def edit_permissions(self, peer, user, until_date=None):
        self.edits.append(user.id)
        if user.id in self.fail:
            raise RuntimeError('SERVER_REJECTED')
        return True


class Logger:
    def __init__(self):
        self.errors = []

    def log_error(self, msg):
        self.errors.append(msg)


def _run(coro):
    root = pytypes.ModuleType('splusthon')
    root.types = SimpleNamespace(ChannelParticipantsKicked=Filter)
    root.utils = SimpleNamespace(get_input_peer=lambda c: 'peer')
    tl = pytypes.ModuleType('splusthon.tl')
    tl.functions = SimpleNamespace(channels=SimpleNamespace(GetParticipantsRequest=Request))
    previous = {k: sys.modules.get(k) for k in ('splusthon', 'splusthon.tl')}
    sys.modules.update({'splusthon': root, 'splusthon.tl': tl})
    try:
        return asyncio.run(coro)
    finally:
        for key, value in previous.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value


def test_read_only_count_from_server_with_missing_entity():
    client = FakeClient([_response([1, 2], count=2, missing=(2,))])
    peer, snapshot = _run(subject.fetch_removed(client, 7, resolved_chat=object()))
    assert peer == 'peer'
    assert snapshot.total == 2
    assert list(snapshot.users) == ['1']
    assert snapshot.without_entity == {'2'}
    assert client.edits == []


def test_reset_verifies_every_user_and_reports_failed_one():
    client = FakeClient([_response([1, 2], count=2), _response([2], count=1)], fail={2})
    result = _run(subject.reset_removed(client, 7, Logger(), resolved_chat=object()))
    total, released, failed, error = result
    assert (total, released, error) == (2, {'1'}, None)
    assert failed == ['@user2: توسط سرور انجام نشد']
    assert client.edits == [1, 2]


def test_no_change_when_initial_read_fails():
    client = FakeClient([RuntimeError('not supported')])
    total, released, failed, error = _run(subject.reset_removed(
        client, 7, Logger(), resolved_chat=object()))
    assert total == 0 and not released and not failed
    assert 'توسط سرور انجام نشد' in error and client.edits == []


def test_no_claim_of_success_when_verification_fails():
    client = FakeClient([_response([1], count=1), RuntimeError('timeout')])
    total, released, failed, error = _run(subject.reset_removed(
        client, 7, Logger(), resolved_chat=object()))
    assert total == 1 and released == set() and failed == []
    assert 'نامشخص' in error


def test_count_mismatch_blocks_reset_before_mutations():
    client = FakeClient([_response([1], count=3)])
    total, released, failed, error = _run(subject.reset_removed(
        client, 7, Logger(), resolved_chat=object()))
    assert 'توسط سرور انجام نشد' in error and not client.edits


def test_server_photo_commands_are_owner_guarded_and_in_admin_lane():
    import inspect
    from handlers import message_handler
    from modules.group_dispatch import classify_priority, PRIORITY_ADMIN
    source = inspect.getsource(message_handler.handle_new_message)
    for command in ('برسی اخراجی ها', 'بررسی اخراجی ها', 'ریست اخراجی ها'):
        assert classify_priority(command)[0] == PRIORITY_ADMIN
        assert command in source
    assert source.index('command_photo_token = bind_overlay(overlay)') < source.index(
        'await _removed.start_cleanup(')
    assert source.index('if str(user_id) != str(get_group_owner(chat_id))') < source.index(
        'await _removed.start_cleanup(')


def test_pagination_retrieves_more_than_one_page_before_reset():
    first = list(range(1, 201))
    second = [201, 202]
    client = FakeClient([_response(first, count=202), _response(second, count=202)])
    _peer, snapshot = _run(subject.fetch_removed(client, 7, resolved_chat=object()))
    assert snapshot.total == 202 and len(snapshot.users) == 202
    assert client.read == 2 and client.edits == []


def test_server_reject_result_does_not_count_as_success_even_if_list_changes():
    client = FakeClient([_response([1], count=1), _response([], count=0)])

    async def rejected(*args, **kwargs):
        return False

    client.edit_permissions = rejected
    total, released, failed, error = _run(subject.reset_removed(
        client, 7, Logger(), resolved_chat=object()))
    assert total == 1 and released == set() and error is None
    assert failed == ['@user1: توسط سرور انجام نشد']


def test_exact_rendered_templates_and_real_entities():
    from modules.admin_help_builder import MessageEntityBold, MessageEntityBlockquote
    text, entities = subject.count_text(subject.Snapshot({'1': object()}, 329, set()))
    assert text == ('فهرست اخراجی های گروه شما\n\n'
                    '⟲ تعداد دریافت شده : 𝟯𝟮𝟵\n'
                    '⟲ تعداد قابل ریست : 𝟭\n'
                    '⟲ بدون اطلاعات لازم : 𝟬')
    assert isinstance(entities[0], MessageEntityBlockquote)
    assert isinstance(entities[1], MessageEntityBold)
    assert entities[0].length == subject._u16('فهرست اخراجی های گروه شما')
    progress, styles = subject.progress_text(321, 3, 1, 9, running=True)
    assert progress == ('در حال پاکسازی اخراج شده ها\n\n'
                        '❏ تعداد در حال خارج شدن : 𝟯𝟮𝟭\n'
                        '❏ تعداد دریافت نشده : 𝟯\n'
                        '❏ تعداد انجام نشد : 𝟭\n'
                        '❏ زمان پاکسازی : 𝟵 ثانیه\n'
                        '🔺 تا زمان اتمام هیچ دستور ربات کار نخواهد کرد')
    assert len(styles) == 6 and styles[0].offset == 0
    assert progress.splitlines()[2].startswith('❏')
    done, final_entities = subject.progress_text(
        0, 3, 1, 10, running=False, released=325)
    assert done == ('پاکسازی پایان یافت 🦊✌️\n\n'
                    '❏ تعداد در حال خارج شدن : 𝟬\n'
                    '❏ تعداد دریافت نشده : 𝟯\n'
                    '❏ تعداد انجام نشد : 𝟭\n'
                    '❏ زمان پاکسازی : 𝟭𝟬 ثانیه\n'
                    '❏ کاربران خارج شده : 𝟯𝟮𝟱')
    assert final_entities[0].offset == 0
    assert final_entities[0].length == subject._u16('پاکسازی پایان یافت 🦊✌️')
    assert final_entities[1].offset == 0
    assert final_entities[1].length == subject._u16('پاکسازی پایان یافت 🦊✌️')
    released_number = '𝟯𝟮𝟱'
    assert any(e.offset == subject._u16(done[:done.index(released_number)])
               and e.length == subject._u16(released_number)
               for e in final_entities)
    assert '🔺' not in done


def test_cleanup_background_lock_progress_and_release_per_group():
    async def scenario():
        ids = list(range(1, 102))
        go = asyncio.Event()
        first_edit = asyncio.Event()
        client = FakeClient([_response(ids, count=101), _response([], count=0)])
        edits = []

        async def edit_permissions(peer, user, until_date=None):
            first_edit.set()
            await go.wait()
            client.edits.append(user.id)
            return True

        async def edit_message(sent, text, **kwargs):
            edits.append((sent, text, kwargs))
            return sent

        async def reply(text, **kwargs):
            assert '❏ تعداد در حال خارج شدن : 𝟭𝟬𝟭' in text
            return SimpleNamespace(id=123)

        client.edit_permissions = edit_permissions
        client.edit_message = edit_message
        bot = SimpleNamespace(client=client, logger=Logger())
        event = SimpleNamespace(reply=reply)
        assert await subject.start_cleanup(bot, event, 7, resolved_chat=object())
        await first_edit.wait()
        assert subject.locked(7) and not subject.locked(8)
        assert await subject.start_cleanup(bot, event, 7, resolved_chat=object()) is False
        go.set()
        await subject._tasks['7']
        assert not subject.locked(7)
        assert len(client.edits) == 101
        assert len(edits) == 1
        assert '❏ تعداد در حال خارج شدن : 𝟬' in edits[-1][1]
        assert '❏ کاربران خارج شده : 𝟭𝟬𝟭' in edits[-1][1]
        assert '🔺' not in edits[-1][1]
    _run(scenario())


def test_help_contains_one_shared_two_line_quote_without_third_message():
    from modules.admin_help_builder import ADMIN_HELP_MESSAGES, ADMIN_HELP_TEXT
    assert len(ADMIN_HELP_MESSAGES) == 2
    chunk = '🔰برای پاکسازی کامل افراد اخراج شده گروه\nبرسی اخراجی ها\nریست اخراجی ها'
    assert chunk in ADMIN_HELP_TEXT
    assert sum(chunk in text for text, _entities in ADMIN_HELP_MESSAGES) == 1
    title = '🔰برای پاکسازی کامل افراد اخراج شده گروه'
    cmds = 'برسی اخراجی ها\nریست اخراجی ها'
    for text, entities in ADMIN_HELP_MESSAGES:
        if chunk not in text:
            continue
        from modules.admin_help_builder import MessageEntityBold, MessageEntityBlockquote
        def extract(entity):
            return text.encode('utf-16-le')[2*entity.offset:2*(entity.offset+entity.length)].decode('utf-16-le')
        assert title in [extract(e) for e in entities if isinstance(e, MessageEntityBold)]
        assert cmds in [extract(e) for e in entities if isinstance(e, MessageEntityBlockquote)]
        assert all(line in [extract(e) for e in entities if isinstance(e, MessageEntityBold)] for line in cmds.splitlines())


def test_storage_sync_removes_verified_only_in_one_group_without_global_rewrite():
    from modules import banned_storage
    entries = {'7': [{'user_id': '1'}, {'user_id': '2'}],
               '8': [{'user_id': '1'}]}
    writes = []
    with (patch.object(banned_storage, '_USE_SQLITE', False),
          patch.object(banned_storage, '_json_load', return_value=entries),
          patch.object(banned_storage, 'save_banned', side_effect=lambda data: writes.append(data.copy()))):
        assert banned_storage.remove_group_banned_ids(7, {'1'}) == 1
    assert entries['7'] == [{'user_id': '2'}]
    assert entries['8'] == [{'user_id': '1'}]
    assert len(writes) == 1


def test_eight_thousand_records_are_supported_with_bounded_pages():
    ids = list(range(1, 8001))
    client = FakeClient([_response(ids[i:i + 200], count=8000)
                         for i in range(0, 8000, 200)])
    _peer, snapshot = _run(subject.fetch_removed(client, 7, resolved_chat=object()))
    assert client.read == 40 and snapshot.total == 8000
    assert len(snapshot.users) == 8000


def test_cleanup_edits_same_status_instead_of_sending_more_messages():
    async def scenario():
        client = FakeClient([_response([1, 2], count=2), _response([2], count=1)], fail={2})
        updates = []
        async def update(text, entities):
            updates.append((text, entities))
        peer, before = await subject.fetch_removed(client, 7, resolved_chat=object())
        verified, failed = await subject.run_cleanup(
            client, 7, peer, before, Logger(), update,
            resolved_chat=object(), interval=0)
        assert verified == {'1'} and failed == {'2'}
        assert len(updates) >= 3
        assert updates[-1][0].startswith('پاکسازی پایان یافت 🦊✌️')
        assert '❏ تعداد انجام نشد : 𝟭' in updates[-1][0]
        assert '❏ کاربران خارج شده : 𝟭' in updates[-1][0]
        assert '🔺' not in updates[-1][0]
    _run(scenario())


def test_smaller_cleanup_does_not_lock_command_lane():
    async def scenario():
        client = FakeClient([_response([1], count=1), _response([], count=0)])
        go = asyncio.Event()
        waiting = asyncio.Event()
        async def edit_permissions(*args, **kwargs):
            waiting.set()
            await go.wait()
            return True
        async def edit_message(*args, **kwargs):
            return True
        async def reply(*args, **kwargs):
            return SimpleNamespace(id=1)
        client.edit_permissions = edit_permissions
        client.edit_message = edit_message
        bot = SimpleNamespace(client=client, logger=Logger())
        assert await subject.start_cleanup(bot, SimpleNamespace(reply=reply), 7,
                                           resolved_chat=object())
        await waiting.wait()
        assert not subject.locked(7)
        go.set()
        await subject._tasks['7']
    _run(scenario())


def test_storage_sqlite_batches_8000_ids_and_never_rewrites_other_groups():
    from contextlib import contextmanager
    from modules import banned_storage
    calls = []
    class Connection:
        def execute(self, sql, params):
            calls.append((sql, params))
            return SimpleNamespace(rowcount=400)
    @contextmanager
    def transaction():
        yield Connection()
    with (patch.object(banned_storage, '_USE_SQLITE', True),
          patch.object(banned_storage, '_import_json_once'),
          patch.object(banned_storage.runtime_db, 'transaction', transaction)):
        assert banned_storage.remove_group_banned_ids(7, range(1, 8001)) == 8000
    assert len(calls) == 40  # 20 batches, alias + primary table
    assert all(params[0] == '7' for _, params in calls)
    assert all('WHERE group_id=?' in sql for sql, _ in calls)


def test_initial_snapshot_runs_outside_dispatch_worker():
    async def scenario():
        gate = asyncio.Event()
        reading = asyncio.Event()
        class SlowClient(FakeClient):
            async def __call__(self, req):
                reading.set()
                await gate.wait()
                return _response([], count=0)
        client = SlowClient([])
        async def edit_message(*args, **kwargs):
            return True
        async def reply(*args, **kwargs):
            return SimpleNamespace(id=111)
        client.edit_message = edit_message
        bot = SimpleNamespace(client=client, logger=Logger())
        assert await subject.start_cleanup(bot, SimpleNamespace(reply=reply), 7,
                                           resolved_chat=object())
        await asyncio.wait_for(reading.wait(), 1)
        assert subject.locked(7) and not subject.locked(8)
        gate.set()
        await asyncio.wait_for(subject._tasks['7'], 2)
        assert not subject.locked(7)
    _run(scenario())


def test_dispatch_drops_busy_group_commands_before_they_queue():
    from modules.group_dispatch import GroupDispatcher, PRIORITY_ADMIN, PRIORITY_COMMAND
    async def scenario():
        dispatcher = GroupDispatcher()
        subject._active.add('7')
        try:
            assert dispatcher.submit(7, lambda: None, priority=PRIORITY_ADMIN,
                                     kind='admin') is False
            assert dispatcher.submit(7, lambda: None, priority=PRIORITY_COMMAND,
                                     kind='command') is False
            assert dispatcher.queue_size(7) == 0
            assert dispatcher.submit(8, lambda: None, priority=PRIORITY_ADMIN,
                                     kind='admin') is True
            await dispatcher.close()
        finally:
            subject._active.discard('7')
    _run(scenario())


def test_final_card_never_claims_unverified_releases():
    async def scenario():
        client = FakeClient([_response([1], count=1), RuntimeError('server timeout')])
        updates = []
        async def update(text, entities):
            updates.append(text)
        peer, before = await subject.fetch_removed(client, 7, resolved_chat=object())
        verified, failed = await subject.run_cleanup(
            client, 7, peer, before, Logger(), update,
            resolved_chat=object(), interval=0)
        assert verified == set() and failed == {'1'}
        assert updates[-1].startswith('پاکسازی پایان یافت 🦊✌️')
        assert '❏ تعداد انجام نشد : 𝟭' in updates[-1]
        assert '❏ کاربران خارج شده : 𝟬' in updates[-1]
    _run(scenario())
