"""Immediate local roles and durable shutdown recovery after worker failures."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from test_group_shutdown import (
    env, CHAT_1, CHAT_2, GROUP_OWNER_ID, NORMAL_USER_ID, REG_ADMIN_ID,
    GLOBAL_OWNER_ID, text_is_banned,
)
from handlers import message_handler as handler
from modules import admin_storage, group_storage
from modules.manage_features import group_shutdown as shutdown


@pytest.fixture(autouse=True)
def clear_permissions():
    handler.ADMIN_PERMISSION_CACHE.clear()
    yield
    handler.ADMIN_PERMISSION_CACHE.clear()


def allowed(env, uid=NORMAL_USER_ID, chat=CHAT_1, username='normal_member'):
    return handler._has_group_management_permission(env.bot, chat, uid, username)


def test_registration_is_effective_on_the_very_next_command(env):
    async def run():
        assert not allowed(env)
        assert admin_storage.add_admin(CHAT_1, NORMAL_USER_ID, 'normal_member')
        assert allowed(env)
    asyncio.run(run())


def test_already_registered_reply_cannot_leave_stale_denial(env):
    async def run():
        assert not allowed(env)
        admin_storage.add_admin(CHAT_1, NORMAL_USER_ID, 'normal_member')
        assert not admin_storage.add_admin(CHAT_1, NORMAL_USER_ID, 'normal_member')
        assert allowed(env)
    asyncio.run(run())


def test_admin_revocation_is_immediate_even_with_warm_positive_cache(env):
    async def run():
        assert allowed(env, REG_ADMIN_ID, username='reg_admin_user')
        assert admin_storage.remove_admin(CHAT_1, REG_ADMIN_ID)
        assert not allowed(env, REG_ADMIN_ID, username='reg_admin_user')
    asyncio.run(run())


def test_owner_changes_are_immediate_and_do_not_grant_other_groups(env):
    async def run():
        assert allowed(env, GROUP_OWNER_ID, username=None)
        assert not allowed(env)
        group_storage.set_group_owner(CHAT_1, NORMAL_USER_ID)
        assert allowed(env)
        assert not allowed(env, GROUP_OWNER_ID, username=None)
        assert not allowed(env, NORMAL_USER_ID, CHAT_2)
        group_storage.remove_group_owner(CHAT_1)
        assert not allowed(env)
    asyncio.run(run())


def test_mixed_group_id_forms_and_username_changes_have_no_wait(env):
    async def run():
        assert not allowed(env)
        admin_storage.add_admin(str(CHAT_1), NORMAL_USER_ID)
        short = int(shutdown._gkey(CHAT_1))
        assert allowed(env, chat=short, username='changed_name')
        admin_storage.remove_admin(short, NORMAL_USER_ID)
        assert not allowed(env)
        assert not allowed(env, chat=short, username='changed_name')
    asyncio.run(run())


async def prepare_due(env):
    clock = [1000.0]
    shutdown.set_clock_for_tests(lambda: clock[0])
    await shutdown.schedule_shutdown(env.bot, CHAT_1, GLOBAL_OWNER_ID, '1 ثانیه')
    await shutdown.stop_scheduler()
    clock[0] += 1.0
    return clock


def test_outer_queue_timeout_does_not_strand_schedule_executing(env, monkeypatch):
    async def run():
        clock = await prepare_due(env)
        monkeypatch.setattr(shutdown.QUEUE, 'task_timeout', 0.03)
        lock = env.bot.group_actions.lock_group
        async def slow_lock(*args):
            await asyncio.sleep(10)
        monkeypatch.setattr(env.bot.group_actions, 'lock_group', slow_lock)
        assert await shutdown.run_due_once(env.bot) == 1
        rec = shutdown.get_schedule(CHAT_1)
        assert rec['status'] == shutdown.STATUS_RETRY_PENDING
        assert rec['attempts'] == 1
        assert rec['next_attempt_ts'] > clock[0]
        # An ambiguous timeout retries by re-reading actual server rights.
        monkeypatch.setattr(env.bot.group_actions, 'lock_group', lock)
        monkeypatch.setattr(shutdown.QUEUE, 'task_timeout', 2)
        clock[0] = rec['next_attempt_ts']
        assert await shutdown.run_due_once(env.bot) == 1
        assert shutdown.get_schedule(CHAT_1)['status'] == shutdown.STATUS_EXECUTED
        assert text_is_banned(env.client.current_rights(CHAT_1))
    asyncio.run(run())


def test_unexpected_worker_error_gets_terminal_state_not_infinite_executing(env, monkeypatch):
    async def run():
        await prepare_due(env)
        def broken(*args):
            raise TypeError('broken worker setup')
        monkeypatch.setattr(shutdown, '_get_group_actions', broken)
        assert await shutdown.run_due_once(env.bot) == 1
        rec = shutdown.get_schedule(CHAT_1)
        assert rec['status'] == shutdown.STATUS_FAILED
        assert rec['attempts'] == 1
        assert 'TypeError' in rec['last_error']
    asyncio.run(run())


def test_repeated_worker_timeouts_stop_after_bounded_retries(env, monkeypatch):
    async def run():
        clock = await prepare_due(env)
        monkeypatch.setattr(shutdown.QUEUE, 'task_timeout', 0.02)
        async def slow_lock(*args):
            await asyncio.sleep(10)
        monkeypatch.setattr(env.bot.group_actions, 'lock_group', slow_lock)
        for attempt in range(1, shutdown.MAX_EXEC_RETRIES + 1):
            await shutdown.run_due_once(env.bot)
            rec = shutdown.get_schedule(CHAT_1)
            assert rec['attempts'] == attempt
            if attempt < shutdown.MAX_EXEC_RETRIES:
                assert rec['status'] == shutdown.STATUS_RETRY_PENDING
                clock[0] = rec['next_attempt_ts']
            else:
                assert rec['status'] == shutdown.STATUS_FAILED
        assert await shutdown.run_due_once(env.bot) == 0
    asyncio.run(run())


def test_queue_timeout_after_server_applied_lock_does_not_lock_twice(env, monkeypatch):
    async def run():
        clock = await prepare_due(env)
        original = env.bot.group_actions.lock_group
        async def applied_then_stalled(*args):
            await original(*args)
            await asyncio.sleep(10)
        monkeypatch.setattr(env.bot.group_actions, 'lock_group', applied_then_stalled)
        monkeypatch.setattr(shutdown.QUEUE, 'task_timeout', 0.04)
        await shutdown.run_due_once(env.bot)
        rec = shutdown.get_schedule(CHAT_1)
        assert rec['status'] == shutdown.STATUS_RETRY_PENDING
        assert len(env.client.edit_default_rights_calls) == 1
        clock[0] = rec['next_attempt_ts']
        await shutdown.run_due_once(env.bot)
        rec = shutdown.get_schedule(CHAT_1)
        assert rec['status'] == shutdown.STATUS_EXECUTED
        assert rec['lock_status'] == shutdown.LOCK_ALREADY_LOCKED
        assert len(env.client.edit_default_rights_calls) == 1
    asyncio.run(run())


@pytest.mark.parametrize('change', ['cancelled', 'replaced', 'completed'])
def test_late_worker_failure_does_not_revive_or_overwrite_new_state(env, change):
    async def run():
        await prepare_due(env)
        due, _ = shutdown._collect_due_and_next_wake(shutdown.now_timestamp())
        key, sid = due[0]
        if change == 'cancelled':
            assert shutdown.cancel_shutdown(CHAT_1, owner_id=GLOBAL_OWNER_ID)
        elif change == 'replaced':
            await shutdown.schedule_shutdown(env.bot, CHAT_1, GLOBAL_OWNER_ID, '10 دقیقه')
            await shutdown.stop_scheduler()
        else:
            await shutdown._execute_group_shutdown(env.bot, key, sid)
        before = shutdown.get_schedule(CHAT_1)
        await shutdown._queue_execution_failed(env.bot, key, sid, TimeoutError('late timeout'))
        assert shutdown.get_schedule(CHAT_1) == before
    asyncio.run(run())


def test_autonomous_scheduler_recovers_worker_timeout_without_new_messages(env, monkeypatch):
    async def until(predicate):
        deadline = asyncio.get_running_loop().time() + 2
        while not predicate():
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.005)
    async def run():
        clock = [1000.0]
        shutdown.set_clock_for_tests(lambda: clock[0])
        monkeypatch.setattr(shutdown.QUEUE, 'task_timeout', 0.025)
        original = env.bot.group_actions.lock_group
        async def stalled(*args):
            await asyncio.sleep(10)
        monkeypatch.setattr(env.bot.group_actions, 'lock_group', stalled)
        await shutdown.schedule_shutdown(env.bot, CHAT_1, GLOBAL_OWNER_ID, '1 ثانیه')
        clock[0] += 1
        shutdown._wake_scheduler()
        await until(lambda: shutdown.get_schedule(CHAT_1)['status'] == shutdown.STATUS_RETRY_PENDING)
        rec = shutdown.get_schedule(CHAT_1)
        assert any('QUEUE EXECUTION FAILED' in line for line in env.logger.errors)
        monkeypatch.setattr(env.bot.group_actions, 'lock_group', original)
        monkeypatch.setattr(shutdown.QUEUE, 'task_timeout', 2)
        clock[0] = rec['next_attempt_ts']
        shutdown._wake_scheduler()
        await until(lambda: shutdown.get_schedule(CHAT_1)['status'] == shutdown.STATUS_EXECUTED)
        assert text_is_banned(env.client.current_rights(CHAT_1))
        await shutdown.stop_scheduler()
    asyncio.run(run())


def test_native_role_cache_does_not_grant_registered_admin_commands(env):
    async def run():
        import time
        env.bot.native_group_admin_cache[(shutdown._gkey(CHAT_1), str(NORMAL_USER_ID))] = (True, time.monotonic() + 1000)
        assert not allowed(env)
        assert allowed(env, GLOBAL_OWNER_ID, username='main_owner')
    asyncio.run(run())


def test_real_register_duplicate_and_demote_routes_update_permissions_immediately(env, monkeypatch):
    from types import SimpleNamespace
    from test_group_shutdown import FakeEvent
    async def run():
        user = env.users['normal']
        owner = env.users['global_owner']
        monkeypatch.setattr(env.bot, 'spam_burst_users', set(), raising=False)
        monkeypatch.setattr(env.bot.tracker, 'get_count', lambda *args: 0, raising=False)
        reply_message = SimpleNamespace(get_sender=AsyncMock(return_value=user))
        monkeypatch.setattr(env.client, 'get_messages', AsyncMock(return_value=reply_message), raising=False)
        async def command(text):
            event = FakeEvent(client=env.client, sender=owner, text=text)
            event.reply_to = SimpleNamespace(reply_to_msg_id=12)
            await handler.handle_new_message(env.bot, event)
            return event
        assert not allowed(env)
        registered = await command('ثبت ادمین')
        assert admin_storage.is_admin(CHAT_1, NORMAL_USER_ID)
        assert any('ادم' in reply['text'] for reply in registered.replies)
        assert allowed(env)
        duplicate = await command('ثبت ادمین')
        assert any('قبلا' in reply['text'] for reply in duplicate.replies)
        assert allowed(env)
        removed = await command('لغو ادمین')
        assert removed.replies
        assert not admin_storage.is_admin(CHAT_1, NORMAL_USER_ID)
        assert not allowed(env)
    asyncio.run(run())
