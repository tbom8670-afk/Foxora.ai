"""One editable status and sequential, immediate stored-list mute release.

No member scan or all-user preflight. Status I/O is independent of releases;
actual failure causes are aggregated once for the current global owner's DM.
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass

from splusthon import utils
from splusthon.tl import types

from modules import list_cleanup as common, manual_mute_storage as storage
from modules import mute_cleanup_diagnostics as diagnostics

WORKERS = 1
SAVE_BATCH = 3
EDIT_INTERVAL = 1.5
STATUS_TIMEOUT = 8
MATH_DIGITS = str.maketrans('0123456789', '𝟬𝟭𝟮𝟯𝟰𝟱𝟲𝟳𝟴𝟵')


def number(value):
    return str(max(0, int(value))).translate(MATH_DIGITS)


def u16(text):
    return len(text.encode('utf-16-le')) // 2


@dataclass
class Counts:
    total: int
    released: int = 0
    checked: int = 0
    active: int = 0
    queued: int = 0
    failed: int = 0
    skipped: int = 0
    terminal: bool = False
    stopped: bool = False
    cancelled: bool = False
    error: bool = False


def render(c):
    """Exactly five adjacent lines, native bold and header/footer quotes."""
    lines = [
        f'● تعداد سکوت شده ها : {number(c.total)}',
        f'☴ آزاد شده: {number(c.released)}',
        f'☴ بـررسی‌شده: {number(c.checked)}/{number(c.total)}',
        f'☴ در حـال آزاد شدن : {number(c.active)}',
        f'☴ تـعداد در صف آزاد شدن : {number(c.queued)}',
    ]
    if c.terminal:
        if c.failed or c.skipped:
            lines.append(f'ناموفق: {number(c.failed)} | محافظت‌شده: {number(c.skipped)}')
        if c.cancelled:
            lines.append('پاکسازی متوقف شد⚠️')
        elif c.stopped:
            lines.append('پاکسازی به‌دلیل محدودیت سرور متوقف شد⚠️')
        elif c.error:
            lines.append('پاکسازی کامل نشد⚠️')
        elif c.failed:
            lines.append('پاکسازی پایان یافت؛ موارد ناموفق باقی ماندند⚠️')
        else:
            lines.append('پاکسازی انجام شد✅')
    text = '\n'.join(lines)
    entities = [types.MessageEntityBold(offset=0, length=u16(text)),
                types.MessageEntityBlockquote(offset=0, length=u16(lines[0]))]
    if c.terminal:
        entities.append(types.MessageEntityBlockquote(
            offset=u16(text[:-len(lines[-1])]), length=u16(lines[-1])))
    return text, entities


class LiveStatus:
    def __init__(self, bot, event, counts, summary=None):
        self.bot, self.event, self.counts = bot, event, counts
        self.done = asyncio.Event()
        self.sent = None
        self.last = None
        self.disabled = False
        self.summary = summary

    async def publish(self, *, first=False):
        if self.disabled:
            return
        text, entities = render(self.counts)
        if text == self.last:
            return
        try:
            if first:
                # Production dispatch replies otherwise enqueue and return
                # None, losing the message ID needed for subsequent edits.
                from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
                token = DISPATCH_ACTIVE_VAR.set(False)
                try:
                    self.sent = await asyncio.wait_for(self.event.reply(
                        text, formatting_entities=entities), STATUS_TIMEOUT)
                finally:
                    DISPATCH_ACTIVE_VAR.reset(token)
                if self.sent is None:
                    raise RuntimeError('status send returned no editable message')
            else:
                if self.sent is None:
                    return  # Do not spam replacement replies.
                editor = getattr(self.bot.client, 'edit_message', None)
                if editor is not None:
                    operation = editor(self.sent, text, formatting_entities=entities, parse_mode=None)
                else:
                    operation = self.sent.edit(text, formatting_entities=entities, parse_mode=None)
                await asyncio.wait_for(operation, STATUS_TIMEOUT)
            self.last = text
        except Exception as exc:
            name = type(exc).__name__.lower()
            if 'notmodified' in name:
                self.last = text
                return
            if 'flood' in name or hasattr(exc, 'seconds'):
                self.disabled = True
            if self.summary is not None:
                self.summary.add('status', exc)
            self.bot.logger.log_error(f'MUTE CLEANUP STATUS FAILED: {exc!r}')

    async def run(self):
        await self.publish(first=True)
        while not self.done.is_set():
            try:
                await asyncio.wait_for(self.done.wait(), EDIT_INTERVAL)
            except asyncio.TimeoutError:
                pass
            await self.publish()
        # The operation may have finished while the initial send was pending.
        await self.publish()


async def resolve_user(client, uid):
    """Resolve just this user, once; no group-ID fallback or full User lookup.

    Passing a typed PeerUser uses SPlusthon's memory/session cache first and
    prevents an ID collision from selecting a channel. Cache misses may need
    one normal user lookup; we never invent an access hash or scan members.
    """
    peer = await client.get_input_entity(types.PeerUser(uid))
    if not isinstance(peer, (types.InputPeerUser, types.InputUser)):
        raise ValueError('release target is not an input user')
    if peer.user_id != uid:
        raise ValueError('release target identity mismatch')
    return peer


async def run(bot, event, chat_id, sender, resolved_chat=None):
    summary = diagnostics.Summary()
    items = storage.get_muted_users(chat_id)
    counts = Counts(total=len(items))
    queue = deque()
    seen = set()
    # Local validation only. No network call or participant preflight here.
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
    counts.queued = len(queue)
    status = LiveStatus(bot, event, counts, summary)
    status_task = asyncio.create_task(status.run(), name='mute-cleanup-status')
    pending = []
    stop = False
    peer = resolved_chat
    cancelled = False

    def flush():
        if not pending:
            return
        storage.remove_manual_mute_ids(chat_id, pending)
        save = getattr(bot.tracker, 'save', None)
        if save is not None:
            save()
        pending.clear()

    async def release(uid):
        if common.is_self_target(uid, bot=bot) or common._limit_muted(chat_id, uid):
            return 'skip'
        detailed = False
        stage = 'resolve_user'
        def capture(where, error=None):
            nonlocal detailed
            detailed = True
            summary.add(where, error)
        token = diagnostics.FAILURE_SINK.set(capture)
        try:
            user = None
            if hasattr(bot.client, 'get_input_entity'):
                user = await resolve_user(bot.client, uid)
            stage = 'unmute_rpc'
            result = await bot.admin_actions.unmute_user(
                chat_id, uid, user=user, chat=peer, strict_ack=True)
            if result is not True and not detailed:
                summary.add('unmute_false')
            return 'ok' if result is True else 'fail'
        except Exception as exc:
            if not detailed:
                summary.add(stage, exc)
            bot.logger.log_error(f'MUTE LIST RELEASE FAILED {chat_id}/{uid}: {exc!r}')
            if 'flood' in type(exc).__name__.lower() or hasattr(exc, 'seconds'):
                return 'flood'
            return 'fail'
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
                    outcome = await asyncio.wait_for(release(uid), common.ACTION_TIMEOUT)
                except asyncio.TimeoutError:
                    summary.add('target_timeout')
                    outcome = 'fail'
                counts.checked += 1
                if outcome == 'ok':
                    pending.append(uid)
                    counts.released += 1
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
                bot.logger.log_error(f'MUTE CLEANUP COMMIT FAILED {chat_id}/{uid}: {exc!r}')
            finally:
                counts.active -= 1
            # Fast completions cannot starve status or normal moderation.
            await asyncio.sleep(0)

    try:
        if queue:
            # Already-resolved event peers need no extra RPC or queue admission.
            if resolved_chat is not None:
                try:
                    peer = utils.get_input_peer(resolved_chat)
                except (TypeError, ValueError):
                    peer = resolved_chat
            if hasattr(bot.client, 'get_input_entity') and not isinstance(
                    peer, (types.InputPeerChannel, types.InputChannel, types.InputPeerChat)):
                from modules.manage_features.peers import group_peer
                peer = await asyncio.wait_for(bot.client.get_input_entity(
                    peer if peer is not None else group_peer(bot, chat_id)), 12)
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
        bot.logger.log_error(f'MUTE CLEANUP FAILED {chat_id}: {exc!r}')
    finally:
        try:
            flush()
        except Exception as exc:
            counts.error = True
            summary.add('commit', exc)
            bot.logger.log_error(f'MUTE CLEANUP FINAL COMMIT FAILED: {exc!r}')
        counts.terminal = True
        status.done.set()
        await status_task
        await diagnostics.deliver(bot, chat_id, counts, summary)
    if cancelled:
        raise asyncio.CancelledError
    common.admin_tools.log_action(chat_id, sender, 'پاک لیست سکوت')
    return {'released': counts.released, 'failed': counts.failed, 'skipped': counts.skipped}
