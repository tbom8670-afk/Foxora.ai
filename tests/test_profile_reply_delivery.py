"""Real outgoing queues, fake transport: profile cleanup must not silence replies."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modules import outgoing_sender as outgoing
from modules.moderation_queue import ModerationQueue
from modules.profile_guard import cleanup, guard

CHAT = 24711306


async def drain(sender):
    for _ in range(20):
        workers = [t for group in sender._workers.values() for t in group]
        if not workers:
            return
        await asyncio.gather(*workers)
    raise AssertionError("outgoing worker failed to drain")


@pytest.mark.parametrize("notice", [False, True])
def test_profile_queues_real_send_and_cleanup_only_after_delivery(monkeypatch, notice):
    async def run():
        release = asyncio.Event()
        started = asyncio.Event()
        sent = SimpleNamespace(id=42)
        async def send(target, text, **kwargs):
            assert target < 0
            assert outgoing.DISPATCH_ACTIVE_VAR.get() is False
            started.set()
            await release.wait()
            return sent
        client = SimpleNamespace(send_message=send)
        sender = outgoing.OutgoingSender(client, None)
        outgoing._wrap_send_message(client, sender)
        bot = SimpleNamespace(client=client, outgoing_sender=sender)
        event = SimpleNamespace(reply=AsyncMock())
        registered = []
        monkeypatch.setattr(guard, "_schedule_cleanup", lambda *args: registered.append(args))
        token = outgoing.DISPATCH_ACTIVE_VAR.set(0)
        try:
            await guard._send(bot, event, CHAT, "warning", notice=notice)
            assert not registered
            await started.wait()
            assert not registered
            release.set()
            await drain(sender)
            assert registered == ([(bot, CHAT, sent, "warning")] if notice else [])
            event.reply.assert_not_awaited()
            assert sender.stats["sent"] == 1
        finally:
            outgoing.DISPATCH_ACTIVE_VAR.reset(token)
            await sender.close()
    asyncio.run(run())


def test_failed_profile_send_does_not_register_phantom_notice(monkeypatch):
    async def run():
        client = SimpleNamespace(send_message=AsyncMock(side_effect=ValueError("transport")))
        sender = outgoing.OutgoingSender(client, None)
        bot = SimpleNamespace(client=client, outgoing_sender=sender)
        event = SimpleNamespace(reply=AsyncMock(side_effect=ValueError("transport")))
        registered = []
        monkeypatch.setattr(guard, "_schedule_cleanup", lambda *a: registered.append(a))
        await guard._send(bot, event, CHAT, "warning", notice=True)
        await drain(sender)
        assert not registered
        assert sender.stats["failed"] == 1
        await sender.close()
    asyncio.run(run())


def test_send_fallback_never_uses_positive_group_id(monkeypatch):
    async def run():
        client = SimpleNamespace(send_message=AsyncMock(side_effect=ValueError("no peer")))
        event = SimpleNamespace(reply=AsyncMock(return_value=SimpleNamespace(id=7)))
        bot = SimpleNamespace(client=client)
        monkeypatch.setattr(guard, "_schedule_cleanup", lambda *a: None)
        await guard._send(bot, event, CHAT, "warning", notice=True)
        assert client.send_message.await_count == 1
        assert client.send_message.call_args.args[0] < 0
        event.reply.assert_awaited_once()
    asyncio.run(run())


def test_cleanup_targets_are_group_safe_and_prefer_cached_peer():
    bot = SimpleNamespace()
    assert cleanup._targets(bot, CHAT) == [-(1_000_000_000_000 + CHAT)]
    peer = SimpleNamespace(channel_id=CHAT, access_hash=1)
    bot.reply_input_peer_cache = {CHAT: peer}
    assert cleanup._targets(bot, CHAT) == [peer]


def test_history_scans_serialized_and_clear_admin_context():
    async def run():
        active = peak = 0
        async def history(target, limit):
            nonlocal active, peak
            assert target < 0
            assert outgoing.DISPATCH_ACTIVE_VAR.get() is False
            assert outgoing._SEND_PRIORITY.get() == 2
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return [SimpleNamespace(id=99, message="warning")]
        bot = SimpleNamespace(client=SimpleNamespace(get_messages=history))
        token = outgoing.DISPATCH_ACTIVE_VAR.set(0)
        try:
            found = await asyncio.gather(*(cleanup._locate_by_text(bot, CHAT, "warning") for _ in range(12)))
            assert found == [99] * 12
            assert peak == 1
            assert outgoing.DISPATCH_ACTIVE_VAR.get() == 0
        finally:
            outgoing.DISPATCH_ACTIVE_VAR.reset(token)
    asyncio.run(run())


def test_cleanup_recovery_caps_fanout_and_deduplicates(monkeypatch, tmp_path):
    monkeypatch.setattr(cleanup, "FILE", tmp_path / "cleanup.json")
    monkeypatch.setattr(cleanup, "start_sweeper", lambda bot: None)
    async def run():
        gate = asyncio.Event()
        async def pending(*a, **k):
            await gate.wait()
        monkeypatch.setattr(cleanup, "_delete_after", pending)
        rows = [{"chat_id": CHAT, "message_id": i + 1, "due": 1} for i in range(50)]
        # Fresh due values ensure rows aren't intentionally expired.
        import time
        for row in rows:
            row["due"] = time.time() - 1
        cleanup._save(rows)
        bot = SimpleNamespace()
        cleanup.recover(bot)
        first = dict(cleanup._pending_tasks(bot))
        cleanup.recover(bot)
        assert cleanup._pending_tasks(bot) == first
        assert len(first) == cleanup.MAX_ACTIVE_CLEANUPS
        assert len(cleanup._load()) == 50
        gate.set()
        await asyncio.gather(*first.values())
    asyncio.run(run())


def test_sweeper_budget_rotates_failures_without_losing_rows(monkeypatch, tmp_path):
    monkeypatch.setattr(cleanup, "FILE", tmp_path / "cleanup.json")
    async def run():
        import time
        rows = [{"chat_id": CHAT, "message_id": i + 1, "due": time.time() - 100} for i in range(12)]
        cleanup._save(rows)
        delete = AsyncMock(return_value=False)
        monkeypatch.setattr(cleanup, "_delete_now", delete)
        bot = SimpleNamespace()
        assert await cleanup.sweep(bot) == 0
        assert delete.await_count == cleanup.MAX_ACTIVE_CLEANUPS
        remaining = cleanup._load()
        assert len(remaining) == 12
        assert remaining[0]["message_id"] == cleanup.MAX_ACTIVE_CLEANUPS + 1
    asyncio.run(run())


def test_sweeper_does_not_duplicate_active_timer(monkeypatch, tmp_path):
    monkeypatch.setattr(cleanup, "FILE", tmp_path / "cleanup.json")
    async def run():
        import time
        cleanup._save([{"chat_id": CHAT, "message_id": 1, "due": time.time() - 100}])
        bot = SimpleNamespace()
        task = cleanup._start_cleanup(bot, CHAT, 1, 100, "warning")
        delete = AsyncMock(return_value=True)
        monkeypatch.setattr(cleanup, "_delete_now", delete)
        assert await cleanup.sweep(bot) == 0
        delete.assert_not_awaited()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())


@pytest.mark.parametrize("action", ["lock", "unlock"])
def test_command_confirmation_not_shed_as_background_under_load(action):
    async def run():
        release = asyncio.Event()
        client = SimpleNamespace()
        sender = outgoing.OutgoingSender(client, None)
        sender.max_normal_pending = 1
        async def block():
            await release.wait()
        # Fill both active background workers and leave one pending item.
        sender.enqueue(CHAT, block, priority=2)
        await asyncio.sleep(0)
        sender.enqueue(CHAT, block, priority=2)
        await asyncio.sleep(0)
        sender.enqueue(CHAT, block, priority=2)
        assert sender._normal_pending() == 1
        delivered = []
        async def reply(text):
            delivered.append(text)
        event = SimpleNamespace(chat_id=CHAT, reply=reply)
        outgoing.install_event_wrapper(event, sender)
        queue = ModerationQueue(logger=None)
        async def confirm(_):
            await event.reply("group action done")
        try:
            await queue._run_callback(confirm, True, CHAT, action)
            await asyncio.sleep(0)
            assert delivered == ["group action done"]
            assert sender.stats["dropped"] == 0
        finally:
            release.set()
            await drain(sender)
            await sender.close()
            await queue.close()
    asyncio.run(run())


def test_history_404_never_falls_back_to_user_lookup():
    async def run():
        client = SimpleNamespace(get_messages=AsyncMock(side_effect=ValueError("404")))
        bot = SimpleNamespace(client=client)
        assert await cleanup._locate_by_text(bot, CHAT, "old warning") is None
        assert client.get_messages.await_count == len(cleanup.LOCATE_LIMITS)
        assert all(call.args[0] < 0 for call in client.get_messages.call_args_list)
    asyncio.run(run())


def test_history_deadline_releases_lock_and_restores_context(monkeypatch):
    monkeypatch.setattr(cleanup, "HISTORY_TIMEOUT_SECONDS", .01)
    async def run():
        async def stall(*a, **k):
            await asyncio.Event().wait()
        bot = SimpleNamespace(client=SimpleNamespace(get_messages=stall))
        token = outgoing.DISPATCH_ACTIVE_VAR.set(0)
        try:
            assert await cleanup._locate_by_text(bot, CHAT, "old") is None
            assert not bot._profile_cleanup_lookup_lock.locked()
            assert outgoing.DISPATCH_ACTIVE_VAR.get() == 0
        finally:
            outgoing.DISPATCH_ACTIVE_VAR.reset(token)
    asyncio.run(run())


def test_cancelled_history_releases_lock(monkeypatch):
    async def run():
        started = asyncio.Event()
        async def stall(*a, **k):
            started.set()
            await asyncio.Event().wait()
        bot = SimpleNamespace(client=SimpleNamespace(get_messages=stall))
        task = asyncio.create_task(cleanup._locate_by_text(bot, CHAT, "old"))
        await started.wait()
        task.cancel()
        result = await asyncio.gather(task, return_exceptions=True)
        assert isinstance(result[0], asyncio.CancelledError)
        assert not bot._profile_cleanup_lookup_lock.locked()
    asyncio.run(run())


def test_noncommand_callbacks_still_use_background_priority():
    async def run():
        observed = []
        async def callback(_):
            observed.append(outgoing.DISPATCH_ACTIVE_VAR.get())
        queue = ModerationQueue(logger=None)
        await queue._run_callback(callback, True, CHAT, "auto_mute")
        assert observed == [2]
        await queue.close()
    asyncio.run(run())
