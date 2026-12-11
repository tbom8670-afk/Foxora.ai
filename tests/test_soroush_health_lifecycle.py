"""No-network reproductions of live-but-silent failures, using actual bot methods."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modules.soroush_health import (
    FatalAuthError, IdentityUnavailable, connect_identified, identify_self,
    is_permanent_auth_error, loop_problem, safe_error,
)
from modules.connection_guard import ConnectionSupervisor


class Logger:
    def __init__(self):
        self.lines = []
    def log_info(self, line): self.lines.append(line)
    def log_error(self, line): self.lines.append(line)


class Handle:
    def __init__(self, done=False): self.finished = done
    def done(self): return self.finished
    def cancelled(self): return self.finished


class Client:
    def __init__(self):
        self._updates_handle = Handle()
        self._keepalive_handle = Handle()
        self._event_builders = []
        self.connected = True
        self.connect = AsyncMock()
        self.disconnect = AsyncMock()
        self.get_me = AsyncMock(return_value=SimpleNamespace(id=123))
        self.calls = []
    def is_connected(self): return self.connected
    async def __call__(self, request):
        self.calls.append(type(request).__name__)
        return SimpleNamespace(pts=1)


class NotFoundError(Exception):
    code = 404


class AuthKeyUnregisteredError(Exception):
    code = 401


@pytest.mark.parametrize("error", [NotFoundError("secret"), TimeoutError("secret"),
                                   type("AuthKeyNotFound", (Exception,), {})("secret")])
def test_entity_or_transport_failure_is_not_revoked_session(error):
    assert not is_permanent_auth_error(error)
    assert "secret" not in safe_error(error)


def test_get_me_none_is_not_success_and_auth_probe_detects_rejection():
    class Rejected(Client):
        async def __call__(self, request):
            raise AuthKeyUnregisteredError("SECRET_SESSION_SHOULD_NOT_LEAK")
    client = Rejected()
    client.get_me.return_value = None
    with pytest.raises(FatalAuthError) as result:
        asyncio.run(identify_self(client))
    assert "SECRET" not in str(result.value)


def test_get_me_404_with_accepted_auth_is_identity_failure_not_login_reset():
    client = Client()
    client.get_me.side_effect = NotFoundError("SECRET")
    with pytest.raises(IdentityUnavailable, match="authorization probe accepted") as result:
        asyncio.run(identify_self(client))
    assert client.calls == ["GetStateRequest"]
    assert "SECRET" not in str(result.value)


def test_verified_connection_requires_live_update_loop():
    client = Client()
    client._updates_handle = Handle(done=True)
    with pytest.raises(IdentityUnavailable, match="update dispatch loop"):
        asyncio.run(connect_identified(client, delays=(0,)))


def test_get_me_retry_is_bounded_and_does_not_relogin():
    client = Client()
    client.get_me.side_effect = [TimeoutError(), SimpleNamespace(id=123)]
    asyncio.run(connect_identified(client, delays=(0, 0)))
    assert client.connect.await_count == 1
    assert client.get_me.await_count == 2


def test_connect_itself_has_a_deadline():
    client = Client()
    async def hang(): await asyncio.Event().wait()
    client.connect.side_effect = hang
    with pytest.raises(IdentityUnavailable, match="connect failed"):
        asyncio.run(connect_identified(client, connect_timeout=.01, delays=(0,)))


def test_live_socket_with_dead_or_cancelled_dispatch_is_diagnosed():
    client = Client()
    client._updates_handle = Handle(done=True)
    assert "update dispatch loop" in ConnectionSupervisor(client).diagnose()
    assert not asyncio.run(ConnectionSupervisor(client).verify())


def test_get_me_empty_cannot_pass_supervisor_verify():
    client = Client()
    client.get_me.return_value = None
    assert not asyncio.run(ConnectionSupervisor(client).verify())


def test_rebuild_method_preserves_all_handlers_and_managers(monkeypatch):
    import core.bot_working_split_ok as core
    old, new = Client(), Client()
    async def message_handler(event): event.append("message")
    async def admin_handler(event): event.append("admin")
    old._event_builders = [("NewMessage", message_handler), ("ChatAction", admin_handler)]
    bot = core.SoroushAntiSpamBot.__new__(core.SoroushAntiSpamBot)
    bot.client = old
    bot.logger = Logger()
    bot.config_manager = SimpleNamespace(get=lambda *args: None)
    bot.reply_input_peer_cache = {}
    bot.bot_account_id = 123
    bot._make_client = lambda: new
    bot.connection_supervisor = SimpleNamespace(note_rpc_timeout=lambda *a: None)
    bot.message_delete_queue = SimpleNamespace(client=old)
    bot.notice_cleanup = SimpleNamespace(client=old)
    bot.outgoing_sender = None
    monkeypatch.setattr(core, "install_self_admin_shield", lambda *a, **kw: None)
    monkeypatch.setattr(core, "instrument_client", lambda *a, **kw: None)
    monkeypatch.setattr(core.connection_guard, "install_rpc_timeout", lambda *a, **kw: None)
    monkeypatch.setattr(core, "save_persisted_bot_id", lambda *a: None)
    async def run():
        result = await bot._rebuild_client(old, "test")
        assert result is new and bot.client is new
        assert new._event_builders == old._event_builders
        assert new._event_builders is not old._event_builders
        seen = []
        for _, callback in new._event_builders:
            await callback(seen)
        assert seen == ["message", "admin"]
        assert bot.message_delete_queue.client is new
        assert bot.notice_cleanup.client is new
        assert bot.admin_actions.client is new
        assert bot.group_actions.client is new
    asyncio.run(run())


def test_failed_rebuild_does_not_publish_or_leak_candidate(monkeypatch):
    import core.bot_working_split_ok as core
    old, new = Client(), Client()
    bot = core.SoroushAntiSpamBot.__new__(core.SoroushAntiSpamBot)
    bot.client = old; bot.logger = Logger()
    bot._make_client = lambda: new
    bot.connection_supervisor = SimpleNamespace(note_rpc_timeout=lambda *a: None)
    bot._connect_verified_client = AsyncMock(side_effect=IdentityUnavailable("temporary"))
    monkeypatch.setattr(core, "install_self_admin_shield", lambda *a, **kw: None)
    monkeypatch.setattr(core, "instrument_client", lambda *a, **kw: None)
    monkeypatch.setattr(core.connection_guard, "install_rpc_timeout", lambda *a, **kw: None)
    assert asyncio.run(bot._rebuild_client(old, "test")) is None
    assert bot.client is old
    new.disconnect.assert_awaited_once()


@pytest.mark.parametrize("raises", [False, True])
def test_old_disconnection_cannot_rebuild_or_cancel_the_replacement(raises):
    from core.bot_working_split_ok import SoroushAntiSpamBot
    bot = SoroushAntiSpamBot.__new__(SoroushAntiSpamBot)
    old, new = Client(), Client()
    async def old_wait():
        bot.client = new
        if raises: raise ConnectionError("old socket closed")
    old.run_until_disconnected = old_wait
    bot.client = old; bot.logger = Logger()
    assert asyncio.run(bot._wait_for_current_client()) is False
    assert bot.client is new
    new.disconnect.assert_not_awaited()


def test_sender_and_queued_jobs_can_be_reused_across_reconnect():
    from modules.outgoing_sender import install
    class SenderClient(Client):
        async def _call(self, sender, request, **kwargs): return request
        async def send_message(self, entity, text, **kwargs): return text
    bot = SimpleNamespace(logger=None)
    first = SenderClient()
    sender = install(first, bot)
    queues = sender._queues
    second = SenderClient()
    reused = install(second, bot, reuse_existing=True)
    assert reused is sender and sender.client is second
    assert sender._queues is queues
    assert second._outgoing_sender is sender


def test_actual_library_dispatch_calls_new_message_handler_without_network():
    from splusthon import SoroushClient, events
    from splusthon.sessions import StringSession
    from splusthon.tl import types
    async def run():
        client = SoroushClient(StringSession())
        client._mb_entity_cache.set_self_user(123, False, 456)
        got = []
        async def handler(event): got.append(event.message.id)
        client.add_event_handler(handler, events.NewMessage())
        message = types.Message(id=1, peer_id=types.PeerChat(5), from_id=types.PeerUser(9),
                                date=datetime.now(timezone.utc), message="test")
        update = types.UpdateNewMessage(message, pts=1, pts_count=1)
        update._entities = {}
        await client._dispatch_update(update)
        assert got == [1]
    asyncio.run(run())


def test_supervisor_stops_auth_rebuild_loop_and_wakes_main_waiter():
    client = Client()
    client._updates_error = AuthKeyUnregisteredError("SECRET")
    supervisor = ConnectionSupervisor(client, logger=Logger())
    async def no_sleep(*args): pass
    asyncio.run(supervisor.run(sleep=no_sleep))
    assert supervisor.fatal_error is not None
    client.disconnect.assert_awaited_once()
    assert "SECRET" not in " ".join(supervisor.logger.lines)


def test_probe_lock_does_not_modify_pid_and_refuses_running_instance(tmp_path, monkeypatch):
    import fcntl
    from modules import runtime_paths
    from tools.diagnose_foxora_connection import probe_lock
    monkeypatch.setattr(runtime_paths, "CONFIG_DIR", tmp_path)
    path = tmp_path / "bot.pid"
    path.write_text("12345\n")
    with path.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="FOXORA_ALREADY_RUNNING"):
            with probe_lock(): pass
    assert path.read_text() == "12345\n"
    with probe_lock(): pass
    assert path.read_text() == "12345\n"


def test_probe_settings_read_does_not_rewrite_private_env(tmp_path, monkeypatch):
    from tools.diagnose_foxora_connection import load_settings
    path = tmp_path / ".env"
    original = "SOROUSH_SESSION_STRING_FOXORA=secret\nSOROUSH_SESSION_STRING=another_bot\n"
    path.write_text(original)
    monkeypatch.delenv("SOROUSH_SESSION_STRING_FOXORA", raising=False)
    assert load_settings(tmp_path)["SOROUSH_SESSION_STRING_FOXORA"] == "secret"
    assert path.read_text() == original


def test_live_probe_two_connections_observes_handlers_and_reconnect(capsys):
    from tools.diagnose_foxora_connection import run_probe
    clients = []
    class ProbeClient(Client):
        def add_event_handler(self, cb, builder): self.callback = cb
        async def set_receive_updates(self, enabled):
            asyncio.get_running_loop().call_soon(lambda: asyncio.create_task(self.callback(None)))
    def factory():
        client = ProbeClient(); clients.append(client); return client
    assert asyncio.run(run_probe(factory, listen=.1, reconnect=True)) == 0
    assert len(clients) == 2
    assert capsys.readouterr().out.count('verified_handler_called') == 2
    assert all(c.disconnect.await_count == 1 for c in clients)


def test_actual_library_self_lookup_failure_happens_before_bot_handler():
    from splusthon import SoroushClient, events
    from splusthon.sessions import StringSession
    from splusthon.tl import types
    from modules.soroush_health import install_dispatch_observer
    async def run():
        client = SoroushClient(StringSession())
        client.get_me = AsyncMock(side_effect=NotFoundError("PRIVATE"))
        handler = AsyncMock()
        client.add_event_handler(handler, events.NewMessage())
        logger = Logger()
        assert install_dispatch_observer(client, logger)
        assert not install_dispatch_observer(client, logger)
        message = types.Message(id=1, peer_id=types.PeerChat(5), from_id=types.PeerUser(9),
                                date=datetime.now(timezone.utc), message="private message")
        update = types.UpdateNewMessage(message, pts=1, pts_count=1)
        update._entities = {}
        with pytest.raises(NotFoundError):
            await client._dispatch_update(update)
        handler.assert_not_awaited()
        assert client._foxora_dispatch_failures == 1
        assert "SPLUS DISPATCH FAILED" in logger.lines[0]
        assert "PRIVATE" not in logger.lines[0]
        assert "private message" not in logger.lines[0]
    asyncio.run(run())


def test_peer_404_does_not_poison_connection_or_auth():
    client = Client()
    client._updates_error = NotFoundError("peer missing")
    supervisor = ConnectionSupervisor(client)
    assert supervisor.diagnose() is None
    assert asyncio.run(supervisor.verify())
    assert supervisor.fatal_error is None


def test_failure_after_candidate_publication_rolls_managers_back(monkeypatch):
    import core.bot_working_split_ok as core
    old, new = Client(), Client()
    bot = core.SoroushAntiSpamBot.__new__(core.SoroushAntiSpamBot)
    bot.client = old; bot.logger = Logger()
    bot.config_manager = SimpleNamespace(get=lambda *a: None)
    bot.reply_input_peer_cache = {}; bot.bot_account_id = 123
    bot._make_client = lambda: new
    bot.connection_supervisor = SimpleNamespace(note_rpc_timeout=lambda *a: None)
    bot.message_delete_queue = SimpleNamespace(client=old)
    bot.notice_cleanup = SimpleNamespace(client=old)
    bot.outgoing_sender = None
    previous_admin = SimpleNamespace(client=old)
    previous_group = SimpleNamespace(client=old)
    bot.admin_actions = previous_admin; bot.group_actions = previous_group
    monkeypatch.setattr(core, "install_self_admin_shield", lambda *a, **kw: None)
    monkeypatch.setattr(core, "instrument_client", lambda *a, **kw: None)
    monkeypatch.setattr(core.connection_guard, "install_rpc_timeout", lambda *a, **kw: None)
    monkeypatch.setattr(core, "save_persisted_bot_id", lambda *a: None)
    def fail(*a, **kw): raise RuntimeError("local manager init failed")
    monkeypatch.setattr(core, "GroupActions", fail)
    assert asyncio.run(bot._rebuild_client(old, "test")) is None
    assert bot.client is old
    assert bot.admin_actions is previous_admin
    assert bot.group_actions is previous_group
    assert bot.message_delete_queue.client is old
    new.disconnect.assert_awaited_once()
