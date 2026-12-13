"""Durable five-hour channel notices, only in active, non-expired groups.

First delivery is five hours after first seeing an active group. Reserve the
next slot before sending: a crash/ambiguous RPC may skip one slot, never replay
it on restart. State is isolated from existing group/user settings.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import closing

from modules import group_storage, group_expiry
from modules.group_id import normalize_group_id
from modules.manage_features.peers import group_peer
from modules.runtime_paths import runtime_db_file

DB_PATH = runtime_db_file('channel_notices.sqlite3')
INTERVAL = 5 * 60 * 60
TEXT = ('🔸کانال اصلی روباه\n'
        'https://splus.ir/ai_fox\n'
        '🔸کانال های راهنما\n'
        '• https://splus.ir/Plunfox\n'
        '• https://splus.ir/Plunfox2')


def entities():
    from splusthon.tl.types import MessageEntityBold, MessageEntityBlockquote
    result = []
    for title in ('🔸کانال اصلی روباه', '🔸کانال های راهنما'):
        offset = len(TEXT[:TEXT.index(title)].encode('utf-16-le')) // 2
        length = len(title.encode('utf-16-le')) // 2
        result.extend((MessageEntityBold(offset=offset, length=length),
                       MessageEntityBlockquote(offset=offset, length=length)))
    return result


def claim(group_id, now):
    """Atomic durable claim across restarts or overlapping scheduler instances."""
    key = normalize_group_id(group_id)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(DB_PATH), timeout=5)) as db:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS notices (group_id TEXT PRIMARY KEY, next_due REAL NOT NULL)')
            db.execute('INSERT OR IGNORE INTO notices VALUES (?, ?)', (key, now + INTERVAL))
            changed = db.execute('UPDATE notices SET next_due=? WHERE group_id=? AND next_due<=?',
                                 (now + INTERVAL, key, now)).rowcount
    return changed == 1


def eligible(group_id):
    return bool(group_storage.is_active(group_id)) and not group_expiry.is_expired(group_id)


def active_groups():
    data = group_storage.load_groups()
    if not isinstance(data, dict):
        return []
    result = set()
    for key, record in data.items():
        if isinstance(record, dict) and record.get('active'):
            normalized = normalize_group_id(key)
            # Fail closed for malformed IDs, inactive canonical records or expiry.
            if normalized.isdecimal() and int(normalized) > 0 and eligible(normalized):
                result.add(normalized)
    return sorted(result)


def log(bot, message):
    logger = getattr(bot, 'logger', None)
    if logger is not None:
        logger.log_error(message)


async def tick(bot, now=None):
    now = time.time() if now is None else now
    for group_id in active_groups():
        try:
            if not await asyncio.to_thread(claim, group_id, now):
                continue
            # Settings can change while disk work is in progress.
            if not eligible(group_id):
                continue
            sent = await asyncio.wait_for(bot.client.send_message(
                group_peer(bot, group_id), TEXT, parse_mode=None,
                formatting_entities=entities()), timeout=30)
            if sent is None:
                raise RuntimeError('notice send returned no message')
            await asyncio.sleep(1)  # spread delivery across groups
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log(bot, f'CHANNEL NOTICE FAILED group={group_id} error={type(error).__name__}')
            # Never automatically replay a possibly delivered send. A service
            # FloodWait also stops this round instead of hammering other groups.
            if 'flood' in type(error).__name__.lower():
                await asyncio.sleep(max(60, min(86400, float(getattr(error, 'seconds', 60)))))
                break


async def run(bot):
    while True:
        try:
            await tick(bot)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log(bot, f'CHANNEL NOTICE LOOP FAILED error={type(error).__name__}')
        await asyncio.sleep(60)


def start(bot):
    task = getattr(bot, '_channel_notice_task', None)
    if task is None or task.done():
        task = bot._channel_notice_task = asyncio.create_task(run(bot))
    return task
