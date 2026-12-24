"""Strict group-peer recovery and private diagnostics for global-owner kick.

Only dialog metadata is read on a cold group cache; never scan group members,
join a chat or manufacture an access hash. Only initial active snapshot IDs
are retained. The caller rechecks eligibility/owner/self before every ban.
"""
from __future__ import annotations

import asyncio
import inspect

from splusthon import utils
from splusthon.tl import types
from modules.group_id import normalize_group_id, CHANNEL_ID_OFFSET
from modules.manage_features.peers import group_peer
from modules.mute_cleanup_diagnostics import Summary, LABELS
from modules.owner_check import is_global_owner
from modules.owner_private import resolve_private_owner_peer, peer_user_id

DIALOG_LIMIT = 2000
DIALOG_TIMEOUT = 20
READ_TIMEOUT = 12


class GroupPeerUnavailable(ValueError):
    pass


def not_found(error):
    return type(error).__name__ == 'NotFoundError' or getattr(error, 'code', None) == 404


def channel_peer(peer, gid):
    if isinstance(peer, types.InputChannel):
        peer = types.InputPeerChannel(peer.channel_id, peer.access_hash)
    if (not isinstance(peer, types.InputPeerChannel)
            or type(peer.channel_id) is not int
            or peer.channel_id != int(normalize_group_id(gid))
            or type(peer.access_hash) is not int):
        raise ValueError('group peer identity/type mismatch')
    return peer


class GroupPeers:
    def __init__(self, bot, group_ids):
        self.bot = bot
        self.wanted = {str(normalize_group_id(gid)) for gid in group_ids}
        self.peers = {}
        self.loaded_dialogs = False
        self.numeric_missing = False

    async def _dialogs(self):
        found = {}
        def accept(dialog):
            entity = getattr(dialog, 'entity', None)
            if not isinstance(entity, types.Channel):
                return
            gid = str(entity.id)
            if gid not in self.wanted:
                return
            try:
                found[gid] = channel_peer(utils.get_input_peer(entity), gid)
            except (TypeError, ValueError):
                return
        iterator = getattr(self.bot.client, 'iter_dialogs', None)
        if callable(iterator):
            rows = iterator(limit=DIALOG_LIMIT)
            if inspect.isawaitable(rows):
                rows = await rows
            count = 0
            async for dialog in rows:
                count += 1
                if count > DIALOG_LIMIT:
                    break
                accept(dialog)
                if self.wanted.issubset(found):
                    break
        else:
            getter = getattr(self.bot.client, 'get_dialogs', None)
            if not callable(getter):
                raise GroupPeerUnavailable('dialog recovery unavailable')
            rows = getter(limit=DIALOG_LIMIT)
            if inspect.isawaitable(rows):
                rows = await rows
            for index, dialog in enumerate(rows):
                if index >= DIALOG_LIMIT:
                    break
                accept(dialog)
        return found

    async def resolve(self, gid):
        gid = str(normalize_group_id(gid))
        if gid not in self.wanted:
            raise ValueError('group outside initial active snapshot')
        if gid in self.peers:
            return channel_peer(self.peers[gid], gid)
        candidate = group_peer(self.bot, gid)
        if isinstance(candidate, (types.InputPeerChannel, types.InputChannel)):
            return channel_peer(candidate, gid)
        # Never reinterpret an unexpected explicit cached peer as a channel.
        if type(candidate) is not int:
            raise ValueError('non-channel cached group peer')
        candidate = -(CHANNEL_ID_OFFSET + int(gid))
        if not self.numeric_missing:
            try:
                resolved = await asyncio.wait_for(self.bot.client.get_input_entity(candidate), READ_TIMEOUT)
            except Exception as exc:
                if not (not_found(exc) or isinstance(exc, ValueError)):
                    raise
                self.numeric_missing = True
            else:
                return channel_peer(resolved, gid)
        if not self.loaded_dialogs:
            self.loaded_dialogs = True
            self.peers = await asyncio.wait_for(self._dialogs(), DIALOG_TIMEOUT)
        if gid not in self.peers:
            raise GroupPeerUnavailable('registered channel absent from bounded dialog snapshot')
        return channel_peer(self.peers[gid], gid)


class Failures:
    def __init__(self):
        self.summary = Summary()
        self.groups = set()

    def add(self, gid, stage, error=None):
        self.summary.add(stage, error)
        if gid is not None and str(gid).isdecimal() and len(self.groups) < 20:
            self.groups.add(str(gid))

    def text(self, uid, result):
        lines = ['⚠️ گزارش خطای کیک سراسری', f'کاربر هدف: {uid or "نامشخص"}',
                 f'گروه فعال: {result["total"]} | بن موفق: {result["banned"]} | ناموفق: {result["failed"]}',
                 f'بررسی‌نشده: {result["remaining"]}']
        if self.groups:
            lines.append('شناسهٔ گروه‌های دارای خطا: ' + '، '.join(sorted(self.groups)))
        for (stage, name, code, rpc), count in self.summary.causes.most_common(12):
            detail = ' / '.join(str(x) for x in (name, code, rpc) if x)
            lines.append(f'• {LABELS[stage]}: {count}' + (f' — {detail}' if detail else ''))
        lines.append('خطا/مهلت تمام‌شده موفقیت محسوب نشده؛ سشن و رمز در این گزارش نیست.')
        return '\n'.join(lines)[:3400]


async def deliver_failure(bot, actor, uid, result, failures):
    if not result['failed'] and not failures.summary.causes:
        return False
    try:
        if not is_global_owner(actor):
            return False
        peer = await asyncio.wait_for(resolve_private_owner_peer(
            bot.client, logger=bot.logger, context='OWNER_GLOBAL_KICK_ERRORS'), 15)
        if peer_user_id(peer) != actor or not is_global_owner(actor):
            return False
        from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
        token = DISPATCH_ACTIVE_VAR.set(False)
        try:
            sent = await asyncio.wait_for(bot.client.send_message(
                peer, failures.text(uid, result), parse_mode=None), 15)
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
        if sent is not None and sent is not False:
            try:
                from modules.owner_private import send_report_to_support
                await send_report_to_support(
                    bot.client, failures.text(uid, result),
                    logger=bot.logger, context='OWNER_GLOBAL_KICK_ERRORS',
                    send_timeout=15)
            except Exception:
                pass
        return sent is not None and sent is not False
    except Exception as exc:
        method = getattr(bot.logger, 'log_error', None)
        if method:
            method('OWNER GLOBAL KICK PRIVATE REPORT FAILED type=' + type(exc).__name__)
        return False
