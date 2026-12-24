"""پاک لیست اخراج — همان سبکِ «پاک لیست سکوت» با مسیر اصلی سروش.

منبعِ آزادسازی دو بخش است و یکی می‌شود:

* رکوردهای خودِ روباه (``modules.banned_storage`` — اخراج‌شده‌های روباه)؛
* بن‌شده‌های خودِ گروه که مستقیم از سروش خوانده می‌شود
  (``channels.GetParticipantsRequest`` با ``ChannelParticipantsBanned`` —
  فقط بنِ واقعی؛ سکوتِ ساده بن نیست و دست‌نخورده می‌ماند).

رفعِ هر بن هم با مسیر اصلی سروش انجام می‌شود
(``admin_actions.unban_user`` → ``channels.EditBannedRequest``) و وضعیتِ
زنده با همان قالبِ پنج‌خطیِ «پاک لیست سکوت» ویرایش می‌شود: تعداد،
آزادشده، بررسی‌شده، در حال آزاد شدن و صف + خطِ پایانیِ ناموفق/محافظت‌شده.
"""
from __future__ import annotations

import asyncio
from collections import deque

from splusthon import utils
from splusthon.tl import types

from modules import banned_storage as storage, list_cleanup as common
from modules import mute_cleanup_diagnostics as diagnostics
from modules.mute_list_cleanup import Counts, LiveStatus
from modules.mute_peer_recovery import Resolver

WORKERS = 1
SAVE_BATCH = 3
LABEL = 'بن شده ها'
PAGE_SIZE = 200
MAX_PAGES = 60
PAGE_TIMEOUT = 8


async def native_banned_ids(bot, peer):
    """شناسه‌های بن‌شدهٔ خودِ گروه از مسیر اصلی سروش؛ فقط بنِ واقعی.

    ``ChannelParticipantsBanned`` سکوت‌شده‌های ساده را هم برمی‌گرداند
    (``view_messages`` باز، ``send_messages`` بسته)؛ آن‌ها بن نیستند و
    نباید با «پاک لیست اخراج» آزاد شوند.
    """
    from splusthon.tl import functions

    ids = []
    offset = 0
    for _ in range(MAX_PAGES):
        response = await asyncio.wait_for(
            bot.client(functions.channels.GetParticipantsRequest(
                channel=peer, filter=types.ChannelParticipantsBanned(''),
                offset=offset, limit=PAGE_SIZE, hash=0)), PAGE_TIMEOUT)
        rows = getattr(response, 'participants', None) or ()
        for row in rows:
            uid = getattr(getattr(row, 'peer', None), 'user_id', None)
            rights = getattr(row, 'banned_rights', None)
            if type(uid) is not int or uid <= 0:
                continue
            if rights is None or getattr(rights, 'view_messages', False):
                ids.append(uid)
        offset += len(rows)
        # پایانِ صفحه‌بندی با شمارندهٔ خودِ سرور؛ اگر count نیامد فقط همین صفحه.
        count = getattr(response, 'count', None)
        if not isinstance(count, int) or offset >= count or not rows:
            break
    return ids


async def run(bot, event, chat_id, sender, resolved_chat=None):
    """پاکسازی «پاک لیست اخراج» با وضعیتِ زندهٔ قابل ویرایش."""
    summary = diagnostics.Summary()
    counts = Counts(total=0, label=LABEL)
    items = storage.get_banned_list(chat_id)
    queue = deque()
    seen = set()
    for item in items:
        try:
            value = item.get('user_id')
            uid = int(value)
            if isinstance(value, bool) or uid <= 0:
                raise ValueError('invalid ID')
        except (ValueError, TypeError, AttributeError):
            counts.failed += 1
            counts.checked += 1
            summary.add('invalid_record')
            continue
        if uid in seen:
            counts.checked += 1
            continue
        seen.add(uid)
        queue.append(uid)
    counts.total = counts.checked + len(queue)
    counts.queued = len(queue)
    status = LiveStatus(bot, event, counts, summary)
    status_task = asyncio.create_task(status.run(), name='ban-cleanup-status')
    pending = []
    stop = False
    peer = resolved_chat
    cancelled = False
    resolver = None

    def flush():
        if not pending:
            return
        storage.remove_group_banned_ids(chat_id, pending)
        save = getattr(bot.tracker, 'save', None)
        if save is not None:
            save()
        pending.clear()

    async def release(uid):
        if common.is_self_target(uid, bot=bot):
            return 'skip', False
        keep_muted = (common._limit_muted(chat_id, uid)
                      or common._manual_muted(chat_id, uid))
        detailed = False
        stage = 'resolve_user'
        def capture(where, error=None):
            nonlocal detailed
            detailed = True
            summary.add(where, error)
        token = diagnostics.FAILURE_SINK.set(capture)
        try:
            user = None
            if hasattr(bot.client, 'get_input_entity') and resolver is not None:
                user = await resolver.resolve(uid)
            stage = 'unban_rpc'
            result = await bot.admin_actions.unban_user(
                chat_id, uid, user=user, chat=peer, update_storage=False,
                keep_muted=keep_muted)
            if result is not True and not detailed:
                summary.add('unban_false')
            return ('ok' if result is True else 'fail'), keep_muted
        except Exception as exc:
            if not detailed:
                summary.add(stage, exc)
            bot.logger.log_error(f'BAN LIST RELEASE FAILED {chat_id}/{uid}: {exc!r}')
            if 'flood' in type(exc).__name__.lower() or hasattr(exc, 'seconds'):
                return 'flood', keep_muted
            return 'fail', keep_muted
        finally:
            diagnostics.FAILURE_SINK.reset(token)

    async def worker():
        nonlocal stop
        while queue and not stop:
            uid = queue.popleft()
            counts.queued = len(queue)
            counts.active += 1
            try:
                try:
                    outcome, keep_muted = await asyncio.wait_for(
                        release(uid),
                        common.ACTION_TIMEOUT + (resolver.extra_timeout if resolver else 0))
                except asyncio.TimeoutError:
                    summary.add('target_timeout')
                    outcome, keep_muted = 'fail', False
                counts.checked += 1
                if outcome == 'ok':
                    pending.append(uid)
                    counts.released += 1
                    if not keep_muted:
                        common._release_runtime(bot, chat_id, uid)
                    if len(pending) >= SAVE_BATCH:
                        flush()
                elif outcome == 'skip':
                    counts.skipped += 1
                else:
                    counts.failed += 1
                    if outcome == 'flood':
                        counts.stopped = stop = True
            except Exception as exc:
                counts.error = stop = True
                summary.add('commit', exc)
                bot.logger.log_error(f'BAN CLEANUP COMMIT FAILED {chat_id}/{uid}: {exc!r}')
            finally:
                if resolver is not None:
                    resolver.completed(uid)
                counts.active -= 1
            # Fast completions cannot starve status or normal moderation.
            await asyncio.sleep(0)

    try:
        # Already-resolved event peers need no extra RPC or queue admission.
        if resolved_chat is not None:
            try:
                peer = utils.get_input_peer(resolved_chat)
            except (TypeError, ValueError):
                peer = resolved_chat
        if (hasattr(bot.client, 'get_input_entity') and not isinstance(
                peer, (types.InputPeerChannel, types.InputChannel,
                       types.InputPeerChat))):
            from modules.manage_features.peers import group_peer
            peer = await asyncio.wait_for(bot.client.get_input_entity(
                peer if peer is not None else group_peer(bot, chat_id)), 12)
        # بن‌شده‌های خودِ گروه از مسیر اصلی سروش (بهترین‌تلاش؛ فقط بن واقعی).
        try:
            native = await native_banned_ids(bot, peer)
            for uid in native:
                if uid not in seen:
                    seen.add(uid)
                    queue.append(uid)
            if native:
                counts.total = counts.checked + len(queue)
                counts.queued = len(queue)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            summary.add('native_list', exc)
            bot.logger.log_error(f'BAN CLEANUP NATIVE LIST FAILED {chat_id}: {exc!r}')
        if queue:
            resolver = Resolver(bot.client, peer, set(queue), summary.add)
            workers = asyncio.gather(*(worker() for _ in range(min(WORKERS, len(queue)))))
            try:
                await asyncio.shield(workers)
            except asyncio.CancelledError:
                counts.cancelled = stop = cancelled = True
                summary.add('cancelled')
                # Finish only the current timed request; no next dequeue.
                await workers
    except asyncio.CancelledError:
        counts.cancelled = cancelled = True
        summary.add('cancelled')
    except Exception as exc:
        counts.error = True
        summary.add('resolve_chat', exc)
        bot.logger.log_error(f'BAN CLEANUP FAILED {chat_id}: {exc!r}')
    finally:
        try:
            flush()
        except Exception as exc:
            counts.error = True
            summary.add('commit', exc)
            bot.logger.log_error(f'BAN CLEANUP FINAL COMMIT FAILED: {exc!r}')
        counts.terminal = True
        status.done.set()
        await status_task
        if summary.causes:
            try:
                bot.logger.log_error(
                    f'BAN CLEANUP CAUSES {chat_id}: '
                    + ' | '.join(f'{stage}x{count}' for (stage, *_rest), count in
                                 summary.causes.most_common(12)))
            except Exception:
                pass
    if cancelled:
        raise asyncio.CancelledError
    common.admin_tools.log_action(chat_id, sender, 'پاک لیست اخراج')
    return {'released': counts.released, 'failed': counts.failed, 'skipped': counts.skipped}
