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
        'total, released, failed, error = await reset_removed(')
    assert source.index('if str(user_id) != str(get_group_owner(chat_id))') < source.index(
        'total, released, failed, error = await reset_removed(')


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
