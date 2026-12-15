"""Owner-requested silence for both performance-only message types."""
import asyncio
from types import SimpleNamespace as NS

from modules import performance_monitor as pm


def monitor(monkeypatch, **kw):
    attempts = []
    async def forbidden(*a, **k):
        attempts.append((a, k))
        raise AssertionError('slow monitoring must not resolve owner or send RPCs')
    monkeypatch.setattr(pm, 'resolve_private_owner_peer', forbidden)
    result = pm.SlowProcessMonitor(NS(send_message=forbidden), NS(), **kw)
    result.unexpected_attempts = attempts
    return result


def test_defaults_aggregate_severe_events_without_queue_or_report_tasks(monkeypatch):
    async def run():
        m = monitor(monkeypatch)
        assert m.start() is False
        for i in range(10):
            assert m.record(total_ms=3000, chat_id=1, message_id=i, handler='receive') is False
        assert m._batch['receive|1']['count'] == 10
        assert m.queue.empty() and m._alert_task is None and m._batch_task is None
        assert not await m.flush_batch()
        await m.close()
        assert m.unexpected_attempts == []
    asyncio.run(run())


def test_direct_severe_or_summary_delivery_is_also_blocked(monkeypatch):
    async def run():
        m = monitor(monkeypatch)
        for context in ('SLOW_PROCESS_ALERT', 'SLOW_PROCESS_BATCH'):
            assert not await m._send('old queued performance message', context)
        await m.close()
        assert m.unexpected_attempts == []
    asyncio.run(run())


def test_legacy_environment_cannot_restore_unwanted_owner_messages(monkeypatch):
    for name in ('WATCHDOG_SLOW_ALERT_INTERVAL_SECONDS', 'WATCHDOG_SLOW_OWNER_COOLDOWN_SECONDS',
                 'WATCHDOG_SLOW_ALERT_THRESHOLD_MS'):
        monkeypatch.setenv(name, '0')
    async def run():
        m = monitor(monkeypatch, alert_interval_seconds=0, cooldown_seconds=0,
                    owner_notify_threshold_ms=150, batch_interval_seconds=.01)
        for i in range(4):
            assert not m.record(total_ms=5000, chat_id=1, message_id=i, handler='severe')
        await asyncio.sleep(.02)
        assert not await m.flush_batch()
        assert m.queue.empty() and m._last_owner_send == 0
        await m.close()
        assert m.unexpected_attempts == []
    asyncio.run(run())


def test_disabled_aggregation_stays_bounded_without_worker(monkeypatch):
    m = monitor(monkeypatch)
    for i in range(pm.MAX_BATCH_KEYS + 50):
        m.record(total_ms=5000, chat_id=i, message_id=i, handler='slow')
    assert len(m._batch) <= pm.MAX_BATCH_KEYS
    assert m._alert_task is None and m._batch_task is None
    m.update_client(NS())
    assert not m.owner_notifications
    assert m.unexpected_attempts == []


def test_disabling_an_opted_in_instance_blocks_pending_deliveries(monkeypatch):
    async def run():
        m = monitor(monkeypatch, owner_notifications=True)
        assert m.start()
        assert m.record(total_ms=3000, chat_id=1, message_id=1, handler='slow')
        m.owner_notifications = False
        await m.queue.join()
        assert not await m.flush_batch()
        await m.close()
        assert m.unexpected_attempts == []
    asyncio.run(run())
