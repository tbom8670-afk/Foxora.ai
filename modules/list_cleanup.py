"""Scoped list release with a shared per-bot guard.

«پاک لیست سکوت» and «پاک لیست اخراج» both run as mute-style live-status
cleanups; the router launches them as owned background tasks and direct
callers may await completion.
"""
from __future__ import annotations

import asyncio

from modules import admin_tools, manual_mute_storage
from modules.self_admin_shield import is_self_target

ACTION_TIMEOUT = 22


def _limit_muted(chat_id, uid):
    # Reuse the existing router's lazy engine and its protection semantics.
    from handlers.message_handler import _is_muted_by_message_limit
    return _is_muted_by_message_limit(chat_id, uid)


def _manual_muted(chat_id, uid):
    return manual_mute_storage.is_manual_muted(chat_id, uid)


def _release_runtime(bot, chat_id, uid):
    clear = getattr(bot, 'clear_released_user_state', None)
    if clear is not None:
        clear(chat_id, uid, persist=False)
        return
    # Compatibility for small embedders without the full core lifecycle.
    bot.clear_spam_lock((chat_id, uid))
    bot.punished_users.discard(f'{chat_id}:{uid}')
    bot.tracker.muted_users.pop(f'{chat_id}:{uid}', None)
    bot.tracker.banned_users.pop(f'{chat_id}:{uid}', None)
    bot.tracker.reset_count(chat_id, uid)


async def _reply(event, text):
    # A temporary send failure must not discard successful server results.
    try:
        return await asyncio.wait_for(event.reply(text), timeout=8)
    except Exception:
        return None


async def start(bot, event, chat_id, user_id, sender, kind, *, resolved_chat=None,
                background=False):
    """Router uses background=True for both list jobs after all original gates.

    Direct callers may await completion (default), e.g. offline embedders.
    Claim the shared guard BEFORE spawning, never in a later event-loop turn.
    """
    if kind not in {'mute', 'ban'}:
        raise ValueError('unknown cleanup kind')
    if getattr(bot, '_list_cleanup_running', False):
        await _reply(event, '⏳ یک پاکسازی در حال اجراست؛ تا پایان آن صبر کنید.')
        return
    bot._list_cleanup_running = True
    claim = object()
    bot._list_cleanup_claim = claim

    async def execute():
        try:
            return await _run(bot, event, chat_id, sender, kind, resolved_chat)
        except Exception as exc:
            bot.logger.log_error(f'LIST CLEANUP FAILED {chat_id}/{kind}: {exc!r}')
            await _reply(event, '❌ پاکسازی کامل نشد؛ موارد ناموفق در فهرست باقی مانده‌اند.')
        finally:
            if getattr(bot, '_list_cleanup_claim', None) is claim:
                bot._list_cleanup_running = False

    if background:
        task = asyncio.create_task(execute(), name='list-cleanup')
        bot._list_cleanup_task = task
        def finished(done):
            if getattr(bot, '_list_cleanup_task', None) is done:
                bot._list_cleanup_task = None
                if getattr(bot, '_list_cleanup_claim', None) is claim:
                    bot._list_cleanup_running = False
            if not done.cancelled():
                done.exception()  # consume an unexpected task exception
        task.add_done_callback(finished)
        return task
    return await execute()


async def _run(bot, event, chat_id, sender, kind, resolved_chat):
    if kind == 'mute':
        from modules.mute_list_cleanup import run as mute_run
        return await mute_run(bot, event, chat_id, sender, resolved_chat)
    from modules.ban_list_cleanup import run as ban_run
    return await ban_run(bot, event, chat_id, sender, resolved_chat)
