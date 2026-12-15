"""Offline use of installed SPlusthon's real history iterator/delete requests."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from splusthon import utils
from splusthon.client.messages import MessageMethods
from splusthon.client.users import UserMethods
from splusthon.tl import types

from modules.full_purge import core
from modules.group_id import CHANNEL_ID_OFFSET


class Session:
    def get_input_entity(self, peer):
        raise ValueError('cold')


class WireClient(MessageMethods, UserMethods):
    def __init__(self, ids):
        self.alive = set(ids)
        self._mb_entity_cache = SimpleNamespace(self_id=10, get=lambda key: None)
        self.session = Session()
        self.requests = []
        self.history = []
        self.deleted = []
        self.fail_offset = None
        self.failed_once = False
        self.negative_ack = False

    async def __call__(self, request):
        if isinstance(request, (list, tuple)):
            return [await self(r) for r in request]
        await request.resolve(self, utils)
        bytes(request)
        name = type(request).__name__
        self.requests.append(name)
        if name == 'GetHistoryRequest':
            assert request.peer.channel_id == 4321
            assert request.peer.access_hash == 987654
            assert request.max_id == 0  # SDK translates max_id into offset_id
            self.history.append(request.offset_id)
            if request.offset_id == self.fail_offset and not self.failed_once:
                self.failed_once = True
                raise ConnectionError('temporary history failure')
            ids = sorted((i for i in self.alive if not request.offset_id
                          or i < request.offset_id), reverse=True)[:request.limit]
            rows = [types.Message(id=i, peer_id=types.PeerChannel(4321),
                                  date=datetime.now(timezone.utc), message='offline') for i in ids]
            return types.messages.MessagesSlice(count=len(self.alive), messages=rows,
                                                 chats=[], users=[])
        assert name == 'DeleteMessagesRequest'
        assert hasattr(request, 'channel'), 'must use channel delete, never messages/user delete'
        assert request.channel.channel_id == 4321
        assert request.channel.access_hash == 987654
        assert 0 < len(request.id) <= 100
        if self.negative_ack:
            return False
        self.deleted.extend(request.id)
        self.alive.difference_update(request.id)
        return types.messages.AffectedMessages(pts=len(request.id), pts_count=len(request.id))


def bot(client):
    # Handler stores the full-negative event key, while service receives the
    # positive Chat.id. Both must address the same access-hash-bearing channel.
    return SimpleNamespace(client=client, reply_input_peer_cache={
        -(CHANNEL_ID_OFFSET + 4321): types.InputPeerChannel(4321, 987654)})


def test_real_sdk_reads_and_deletes_2300_sparse_ids_with_protected_status():
    ids = [100000 + 7 * i for i in range(2300)]
    client = WireClient(ids)
    protected = set(ids[-4:])
    result = asyncio.run(core.run(bot(client), 4321, protect_ids=protected))
    assert client.alive == protected
    assert len(set(client.deleted)) == result['deleted'] == 2296
    assert result['verified'] and not result['reason']
    assert set(client.requests) == {'GetHistoryRequest', 'DeleteMessagesRequest'}
    assert not core.is_running(4321)


def test_real_sdk_mid_history_network_failure_retries_same_wire_offset():
    client = WireClient(range(10000, 11600))
    client.fail_offset = 11500
    result = asyncio.run(core.run(bot(client), 4321))
    assert client.failed_once
    index = client.history.index(11500)
    assert client.history[index + 1] == 11500
    assert not client.alive and result['deleted'] == 1600
    assert result['verified'] and result['reason'] is None


def test_real_sdk_false_delete_ack_never_counts_as_deleted():
    client = WireClient(range(1, 21))
    client.negative_ack = True
    result = asyncio.run(core.run(bot(client), 4321))
    assert result['deleted'] == 0
    assert result['verified'] and result['remaining'] == 20
    assert len(client.alive) == 20


def test_status_deadline_is_not_used_for_sdk_network_calls(monkeypatch):
    captured = []
    original = asyncio.wait_for
    async def tracked(coro, timeout):
        captured.append(timeout)
        return await original(coro, timeout=timeout)
    monkeypatch.setattr(core.asyncio, 'wait_for', tracked)
    client = WireClient(range(1, 5))
    result = asyncio.run(core.run(bot(client), 4321))
    assert result['deleted'] == 4
    assert captured and set(captured) == {core.IO_RPC_TIMEOUT}
    assert core.IO_RPC_TIMEOUT > 60
