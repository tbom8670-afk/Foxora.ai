"""Bounded continuations for bio evidence; never replay the message handler."""
from __future__ import annotations

import asyncio
import os
import time
from collections import OrderedDict

from modules.group_id import normalize_group_id

MAX_JOBS = 400
JOB_TIMEOUT = 45.0
MAX_CLAIMS = 8000
_TASKS = {}
_CLAIMS = OrderedDict()


def recheck_seconds():
    try:
        return min(15.0, max(2.0, float(os.getenv('BIO_LIVE_RECHECK_SECONDS', '10'))))
    except (TypeError, ValueError):
        return 10.0


def key(bot, chat_id, user_id):
    return id(bot), normalize_group_id(chat_id), str(user_id)


def allowed(bot, chat_id, user_id, sender):
    """Revalidate mutable group settings and local protection after delayed I/O."""
    try:
        from modules import group_storage, group_expiry, bot_detector
        from modules.bio_link_service import local_exemption
        from modules.owner_check import is_global_owner
        if (not group_storage.is_active(chat_id) or group_expiry.is_expired(chat_id)
                or bot_detector.is_disabled(chat_id)):
            return False
        if str(user_id) == str(getattr(bot, 'bot_account_id', None)):
            return False
        if str(getattr(sender, 'id', '')) != str(user_id):
            return False
        return not is_global_owner(user_id) and not local_exemption(
            chat_id, user_id, getattr(sender, 'username', None))
    except Exception:
        return False


def claimed(bot, chat_id, user_id, message_id):
    value = _CLAIMS.get((*key(bot, chat_id, user_id), message_id))
    return value is not None and time.monotonic() - value < 120.0


def claim(bot, chat_id, user_id, message_id):
    if claimed(bot, chat_id, user_id, message_id):
        return False
    k = (*key(bot, chat_id, user_id), message_id)
    _CLAIMS[k] = time.monotonic()
    _CLAIMS.move_to_end(k)
    while len(_CLAIMS) > MAX_CLAIMS:
        _CLAIMS.popitem(last=False)
    return True


def release(bot, chat_id, user_id, message_id):
    _CLAIMS.pop((*key(bot, chat_id, user_id), message_id), None)


def pending(kind, bot, chat_id, user_id):
    task = _TASKS.get((kind, *key(bot, chat_id, user_id)))
    return task if task is not None and not task.done() else None


async def wait(kind, bot, chat_id, user_id):
    task = pending(kind, bot, chat_id, user_id)
    if task is not None and task is not asyncio.current_task():
        await asyncio.shield(task)


def schedule(kind, bot, chat_id, user_id, operation):
    """One pending source message per kind/group/user, bounded total lifetime."""
    if pending(kind, bot, chat_id, user_id) is not None or len(_TASKS) >= MAX_JOBS:
        return False
    k = (kind, *key(bot, chat_id, user_id))
    async def run():
        from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
        token = DISPATCH_ACTIVE_VAR.set(False)
        try:
            await asyncio.wait_for(operation(), JOB_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger = getattr(bot, 'logger', None)
            if logger is not None:
                try:
                    logger.log_error('LIVE BIO CHECK kind=' + kind + ' error=' + type(error).__name__)
                except Exception:
                    pass
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
            if _TASKS.get(k) is asyncio.current_task():
                _TASKS.pop(k, None)
    try:
        task = asyncio.get_running_loop().create_task(run(), name='live-bio:' + kind)
    except RuntimeError:
        return False
    _TASKS[k] = task
    return True


def clear():
    for task in list(_TASKS.values()):
        if not task.done() and task.get_loop().is_running():
            task.cancel()
    _TASKS.clear()
    _CLAIMS.clear()
