"""Experimental, server-backed kicked list for the two owner-only commands.

No local list is used to discover targets. A failure never masquerades as an
empty list; successful RPCs are rechecked against a fresh server snapshot.
"""
from dataclasses import dataclass
import asyncio
import time

from modules.group_id import normalize_group_id

MAX_PAGES = 60  # 12,000 entries; cover groups with 8,000 kicked users
PAGE_SIZE = 200


class ServerListError(Exception):
    pass


@dataclass
class Snapshot:
    users: dict
    total: int
    without_entity: set


async def fetch_removed(client, chat_id, *, resolved_chat=None):
    from splusthon import types, utils
    from splusthon.tl import functions

    peer = (utils.get_input_peer(resolved_chat) if resolved_chat is not None
            else await client.get_input_entity(chat_id))
    if peer is None:
        raise ServerListError('گروه برای سرور قابل شناسایی نیست')
    users = {}
    missing = set()
    offset = 0
    total = None
    for _ in range(MAX_PAGES):
        response = await client(functions.channels.GetParticipantsRequest(
            channel=peer, filter=types.ChannelParticipantsKicked(''),
            offset=offset, limit=PAGE_SIZE, hash=0))
        participants = getattr(response, 'participants', None)
        if participants is None:
            raise ServerListError('سرور فهرست اخراجی‌ها را برنگرداند')
        participants = list(participants)
        count = getattr(response, 'count', None)
        if isinstance(count, int) and count >= 0:
            total = count
        entities = {str(u.id): u for u in (getattr(response, 'users', ()) or ())
                    if getattr(u, 'id', None) is not None}
        for part in participants:
            uid = getattr(part, 'user_id', None)
            if uid is None:
                uid = getattr(getattr(part, 'peer', None), 'user_id', None)
            if uid is None:
                raise ServerListError('شناسهٔ یک اخراجی در پاسخ سرور موجود نیست')
            key = str(uid)
            if key in entities:
                users[key] = entities[key]
            else:
                missing.add(key)
        offset += len(participants)
        if not participants or len(participants) < PAGE_SIZE or (total is not None and offset >= total):
            if total is not None and offset < total:
                raise ServerListError('سرور فهرست اخراجی‌ها را ناقص برگرداند')
            if total is not None and len(users) + len(missing) < total:
                raise ServerListError('سرور فهرست اخراجی‌ها را ناقص برگرداند')
            return peer, Snapshot(users, total if total is not None else offset,
                                  missing - users.keys())
    raise ServerListError('فهرست اخراجی‌ها بیش از سقف ایمن صفحه‌بندی است')


def _name(uid, user):
    username = getattr(user, 'username', None)
    return '@' + username.lstrip('@') if username else uid


async def reset_removed(client, chat_id, logger, *, resolved_chat=None):
    """Returns (initial count, verified released IDs, failed labels, error).

    If the server cannot be checked, successes are intentionally unconfirmed.
    """
    try:
        peer, before = await fetch_removed(client, chat_id, resolved_chat=resolved_chat)
    except Exception as exc:
        logger.log_error(f'SERVER REMOVED LIST FAILED {chat_id}: {exc!r}')
        return 0, set(), [], 'توسط سرور انجام نشد: دریافت فهرست اخراجی‌ها ممکن نشد'

    errors = {}
    for uid, user in before.users.items():
        try:
            result = await client.edit_permissions(peer, user, until_date=None)
            if result is False or result is None:
                errors[uid] = 'توسط سرور انجام نشد'
        except Exception as exc:
            logger.log_error(f'SERVER REMOVED RELEASE FAILED {chat_id}/{uid}: {exc!r}')
            errors[uid] = 'توسط سرور انجام نشد'
    try:
        _peer, after = await fetch_removed(client, chat_id, resolved_chat=resolved_chat)
    except Exception as exc:
        logger.log_error(f'SERVER REMOVED VERIFY FAILED {chat_id}: {exc!r}')
        return before.total, set(), [], 'توسط سرور انجام نشد: تأیید نتیجه از سرور ممکن نشد؛ وضعیت رفع اخراج نامشخص است'
    released = (set(before.users) - set(after.users) - after.without_entity) - set(errors)
    # A request error is not a verified success, even if a concurrent admin changed the list.
    # A missing user entity cannot be operated on, even if server returns its ID.
    failed = [f'{_name(uid, before.users[uid])}: توسط سرور انجام نشد'
              for uid in before.users if uid not in released]
    failed += [f'{uid}: توسط سرور انجام نشد' for uid in sorted(before.without_entity)]
    return before.total, released, failed, None


# The group-scoped command guard is memory-only and has no effect in other groups.
# Reservation begins immediately after the initial server snapshot, before the
# status message is sent. It is ALWAYS released, even on cancellation/errors.
_active = set()
_running = set()
_tasks = {}


def locked(chat_id):
    return bool(_active) and str(normalize_group_id(chat_id)) in _active


def _digits(value):
    return str(max(0, int(value))).translate(str.maketrans('0123456789', '𝟬𝟭𝟮𝟯𝟰𝟱𝟲𝟳𝟴𝟵'))


def _u16(value):
    return len(value.encode('utf-16-le')) // 2


def _render(title, lines, *, running=False):
    from modules.admin_help_builder import MessageEntityBold, MessageEntityBlockquote
    # No Markdown markers: native Soroush bold + a single quote for the header.
    text = title + '\n\n' + '\n'.join(lines)
    if running:
        text += '\n🔺 تا زمان اتمام هیچ دستور ربات کار نخواهد کرد'
    entities = [MessageEntityBlockquote(offset=0, length=_u16(title)),
                MessageEntityBold(offset=0, length=_u16(title))]
    for line in lines:
        label, _, value = line.partition(':')
        if value:
            number = value.strip().split(' ', 1)[0]
            offset = _u16(text[:text.index(line)] + label + ':' + value[:value.index(number)])
            entities.append(MessageEntityBold(offset=offset, length=_u16(number)))
    return text, entities


def count_text(snapshot):
    return _render('فهرست اخراجی های گروه شما', [
        f'⟲ تعداد دریافت شده : {_digits(snapshot.total)}',
        f'⟲ تعداد قابل ریست : {_digits(len(snapshot.users))}',
        f'⟲ بدون اطلاعات لازم : {_digits(len(snapshot.without_entity))}',
    ])


def progress_text(remaining, missing, failed, seconds, *, running,
                  released=0):
    lines = [
        f'❏ تعداد در حال خارج شدن : {_digits(remaining)}',
        f'❏ تعداد دریافت نشده : {_digits(missing)}',
        f'❏ تعداد انجام نشد : {_digits(failed)}',
        f'❏ زمان پاکسازی : {_digits(seconds)} ثانیه',
    ]
    if not running:
        # Only server-verified releases are shown; a failed verification
        # cannot turn an attempted unban into a claimed success.
        lines.append(f'❏ کاربران خارج شده : {_digits(released)}')
    title = ('در حال پاکسازی اخراج شده ها' if running
             else 'پاکسازی پایان یافت 🦊✌️')
    return _render(title, lines, running=running)


async def run_cleanup(client, chat_id, peer, before, logger, update, *,
                      resolved_chat=None, interval=2.0):
    """Update one message periodically; verify server state before counting success.

    `update` receives (text, entities); errors editing never stop cleanup.
    Returns verified IDs and failures; never releases the group lock itself.
    """
    started = time.monotonic()
    last_edit = started
    failed = set()
    attempted = 0
    for uid, user in before.users.items():
        try:
            result = await client.edit_permissions(peer, user, until_date=None)
            if result is None or result is False:
                failed.add(uid)
        except Exception as exc:
            failed.add(uid)
            logger.log_error(f'SERVER REMOVED RELEASE FAILED {chat_id}/{uid}: {exc!r}')
        attempted += 1
        now = time.monotonic()
        if now - last_edit >= interval:
            await update(*progress_text(
                len(before.users) - attempted, len(before.without_entity), len(failed),
                int(now - started), running=before.total > 100))
            last_edit = now
        if attempted % 25 == 0:
            await asyncio.sleep(0)
    try:
        _peer, after = await fetch_removed(client, chat_id, resolved_chat=resolved_chat)
    except Exception as exc:
        logger.log_error(f'SERVER REMOVED VERIFY FAILED {chat_id}: {exc!r}')
        # No unverified success claims. The server may have done some work.
        await update(*progress_text(0, len(before.without_entity),
                                    len(before.users), int(time.monotonic()-started), running=False))
        return set(), set(before.users) | before.without_entity
    verified = (set(before.users) - set(after.users) - after.without_entity) - failed
    failed = (set(before.users) - verified) | before.without_entity
    await update(*progress_text(0, len(before.without_entity), len(failed),
                                int(time.monotonic() - started), running=False,
                                released=len(verified)))
    return verified, failed


async def start_cleanup(bot, event, chat_id, *, resolved_chat=None):
    """Reserve the group immediately and perform *all* server I/O off-lane.

    A 40-page snapshot for 8,000 entries never occupies the admin dispatcher.
    Only this group's commands are skipped while the >100 operation runs.
    """
    key = str(normalize_group_id(chat_id))
    if key in _running:
        return False
    _running.add(key)
    _active.add(key)  # unknown size; fail-closed during the initial snapshot

    async def worker():
        from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
        token = DISPATCH_ACTIVE_VAR.set(False)
        sent = None
        before = None
        try:
            peer, before = await fetch_removed(bot.client, chat_id,
                                               resolved_chat=resolved_chat)
            if before.total <= 100:
                _active.discard(key)
            text, entities = progress_text(
                len(before.users), len(before.without_entity), 0, 0,
                running=before.total > 100)
            # Preserve globally configured command-photo behavior even though
            # the outgoing status is now sent from an independent task.
            from handlers.command_photo_handler import send_command_photo
            sent, photo_sent = await send_command_photo(
                bot, peer, 'ریست اخراجی ها', text, entities, parse_mode=None)
            if not photo_sent:
                sent = await event.reply(text, formatting_entities=entities)
            if sent is None:
                raise RuntimeError('status message has no editable reference')

            async def update(text, entities):
                try:
                    await bot.client.edit_message(sent, text,
                                                  formatting_entities=entities,
                                                  parse_mode=None)
                except Exception as exc:
                    bot.logger.log_error(f'SERVER REMOVED STATUS EDIT FAILED {chat_id}: {exc!r}')
            verified, _failed = await run_cleanup(
                bot.client, chat_id, peer, before, bot.logger, update,
                resolved_chat=resolved_chat)
            # Single, group-scoped write even for 8,000 verified users.
            from modules.banned_storage import remove_group_banned_ids
            try:
                remove_group_banned_ids(chat_id, verified)
            except Exception as exc:
                bot.logger.log_error(f'SERVER REMOVED STORAGE FAILED {chat_id}: {exc!r}')
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            bot.logger.log_error(f'SERVER REMOVED WORKER FAILED {chat_id}: {exc!r}')
            if sent is None:
                try:
                    await event.reply('توسط سرور انجام نشد')
                except Exception:
                    pass
            else:
                count = before.total if before is not None else 0
                text, entities = progress_text(
                    0, len(before.without_entity) if before else 0,
                    count, 0, running=False)
                try:
                    await bot.client.edit_message(
                        sent, text, formatting_entities=entities, parse_mode=None)
                except Exception:
                    pass
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
            _active.discard(key)
            _running.discard(key)
            _tasks.pop(key, None)
    try:
        _tasks[key] = asyncio.create_task(worker(), name=f'reset-removed-{key}')
    except BaseException:
        _active.discard(key)
        _running.discard(key)
        raise
    return True
