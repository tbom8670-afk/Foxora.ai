"""Experimental, server-backed kicked list for the two owner-only commands.

No local list is used to discover targets. A failure never masquerades as an
empty list; successful RPCs are rechecked against a fresh server snapshot.
"""
from dataclasses import dataclass

MAX_PAGES = 30  # fail closed before making changes if a response cannot be paged safely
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
