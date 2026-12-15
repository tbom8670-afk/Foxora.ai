"""Scoped list release with a shared per-bot guard.

The router launches sequential mute cleanup as an owned background task;
ban cleanup retains its bounded three-request batches and awaited result.
"""
from __future__ import annotations

import asyncio
import time

from modules import admin_tools, banned_storage, manual_mute_storage
from modules.self_admin_shield import is_self_target

CONCURRENCY = 3
ACTION_TIMEOUT = 22
DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')


def number(value):
    return str(value).translate(DIGITS)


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
    """Router uses background=True for mute jobs after all original gates.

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

    if kind == 'mute' and background:
        task = asyncio.create_task(execute(), name='mute-list-cleanup')
        bot._mute_cleanup_task = task
        def finished(done):
            if getattr(bot, '_mute_cleanup_task', None) is done:
                bot._mute_cleanup_task = None
                if getattr(bot, '_list_cleanup_claim', None) is claim:
                    bot._list_cleanup_running = False
            if not done.cancelled():
                done.exception()  # consume an unexpected task exception
        task.add_done_callback(finished)
        return task
    return await execute()


async def _run(bot, event, chat_id, sender, kind, resolved_chat):
    if kind == 'mute':
        from modules.mute_list_cleanup import run
        return await run(bot, event, chat_id, sender, resolved_chat)
    items = (manual_mute_storage.get_muted_users(chat_id) if kind == 'mute'
             else banned_storage.get_banned_list(chat_id))
    if not items:
        await _reply(event, 'پاکسازی انجام شد تعداد = ( ۰ نفر ) ✓')
        return {'released': 0, 'failed': 0, 'skipped': 0}
    await _reply(event, f'⏳ پاکسازی {number(len(items))} مورد شروع شد…')
    peer = resolved_chat
    # Resolve the chat once, not once per target. Older embedders may expose
    # only the edit_permissions helper; AdminActions retains its safe fallback.
    if hasattr(bot.client, 'get_input_entity'):
        from modules.manage_features.peers import group_peer
        peer = await asyncio.wait_for(bot.client.get_input_entity(
            peer if peer is not None else group_peer(bot, chat_id)), 12)
    ids = []
    failed = 0
    seen = set()
    for item in items:
        try:
            uid = int(item.get('user_id'))
            if uid <= 0 or isinstance(item.get('user_id'), bool):
                raise ValueError('invalid user')
        except (ValueError, TypeError, AttributeError):
            failed += 1
            continue
        if uid not in seen:
            ids.append(uid)
            seen.add(uid)
    released = skipped = 0
    last_progress = time.monotonic()
    stopped = False

    async def release(uid):
        if is_self_target(uid, bot=bot):
            return uid, 'skip', False
        limit_muted = _limit_muted(chat_id, uid)
        if kind == 'mute' and limit_muted:
            return uid, 'skip', False
        keep_muted = kind == 'ban' and (limit_muted or _manual_muted(chat_id, uid))
        try:
            if kind == 'mute':
                action = bot.admin_actions.unmute_user(
                    chat_id, uid, chat=peer, strict_ack=True)
            else:
                action = bot.admin_actions.unban_user(
                    chat_id, uid, chat=peer, update_storage=False,
                    keep_muted=keep_muted)
            result = await asyncio.wait_for(action, ACTION_TIMEOUT)
            return uid, ('ok' if result is True else 'fail'), keep_muted
        except Exception as exc:
            bot.logger.log_error(f'LIST RELEASE FAILED {chat_id}/{uid}: {exc!r}')
            flood = 'flood' in type(exc).__name__.lower() or hasattr(exc, 'seconds')
            return uid, ('flood' if flood else 'fail'), keep_muted

    for offset in range(0, len(ids), CONCURRENCY):
        # No task per list entry: at most three live workers and no unbounded
        # queue. FloodWait finishes the current batch then stops, never retries.
        batch = asyncio.gather(*(release(uid) for uid in ids[offset:offset + CONCURRENCY]))
        cancelled = False
        try:
            results = await asyncio.shield(batch)
        except asyncio.CancelledError:
            # Let only this bounded, timed batch finish and persist confirmed
            # releases; never start another batch after router cancellation.
            cancelled = True
            results = await batch
        successes = [uid for uid, status, _keep in results if status == 'ok']
        if kind == 'mute':
            manual_mute_storage.remove_manual_mute_ids(chat_id, successes)
        else:
            banned_storage.remove_group_banned_ids(chat_id, successes)
        for uid, status, keep_muted in results:
            if status == 'ok':
                released += 1
                if not keep_muted:
                    _release_runtime(bot, chat_id, uid)
            elif status == 'skip':
                skipped += 1
            else:
                failed += 1
                stopped |= status == 'flood'
        save = getattr(bot.tracker, 'save', None)
        if successes and save is not None:
            save()
        if cancelled:
            raise asyncio.CancelledError
        if stopped:
            failed += len(ids) - offset - len(results)
            break
        if time.monotonic() - last_progress >= 5:
            await _reply(event, f'⏳ آزادشده: {number(released)} | بررسی‌شده: {number(offset + len(results))} از {number(len(ids))}')
            last_progress = time.monotonic()
        await asyncio.sleep(0)
    admin_tools.log_action(chat_id, sender, 'پاک لیست سکوت' if kind == 'mute' else 'پاک لیست اخراج')
    text = f'پاکسازی انجام شد تعداد = ( {number(released)} نفر ) ✓'
    if failed or skipped:
        text += f'\nناموفق/بررسی‌نشده: {number(failed)} | محافظت‌شده: {number(skipped)}'
    if stopped:
        text += '\n⚠️ به‌دلیل محدودیت سرور متوقف شد؛ موارد باقی‌مانده حذف نشدند.'
    await _reply(event, text)
    return {'released': released, 'failed': failed, 'skipped': skipped}
