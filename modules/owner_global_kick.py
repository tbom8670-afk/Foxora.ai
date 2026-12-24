"""Explicit global-owner-only permanent bans across currently active groups.

One target, one narrow participant read per group, no member-list scan. This
command alone overrides local registered owner/admin/VIP exemptions. Existing
moderation policy and the global owner / bot self protections are unchanged.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
import unicodedata
from contextlib import closing

from splusthon.tl import functions, types
from modules import group_expiry, group_storage
from modules.group_id import CHANNEL_ID_OFFSET, normalize_group_id
from modules.manage_features.peers import group_peer
from modules.owner_kick_support import GroupPeers, Failures, deliver_failure, not_found
from modules.mute_cleanup_diagnostics import FAILURE_SINK
from modules.owner_check import is_global_owner
from modules.runtime_paths import runtime_db_file
from modules.self_admin_shield import is_self_target, known_bot_id

DB_PATH = runtime_db_file('owner_global_kick.sqlite3')
READ_TIMEOUT = 12.0
BAN_TIMEOUT = 50.0
GROUP_DELAY = 0.3
USAGE = 'دستور مخصوص مالک سراسری:\nکیک @username\nکیک 123456789'


class ProtectedTargetError(ValueError):
    """The resolved identity is the global owner or the bot itself."""


def command(text):
    parts = str(text or '').strip().split(maxsplit=1)
    return bool(parts and parts[0].translate(str.maketrans('كي', 'کی')) == 'کیک')


def target_token(text):
    parts = str(text or '').strip().split()
    if len(parts) != 2 or not command(text):
        raise ValueError('one explicit target required')
    value = parts[1]
    try:
        digits = ''.join(str(unicodedata.decimal(c)) for c in value)
    except (ValueError, TypeError):
        digits = ''
    if digits and 0 < int(digits) < 2 ** 63:
        return int(digits)
    if re.fullmatch(r'@?[A-Za-z][A-Za-z0-9_]{2,63}', value):
        return '@' + value.lstrip('@')
    raise ValueError('not a positive user ID or username')


def eligible(group_id):
    # Fail closed on malformed/unreadable settings or an expiry error.
    full_id = -(CHANNEL_ID_OFFSET + int(normalize_group_id(group_id)))
    return bool(group_storage.is_active(full_id)) and not group_expiry.is_expired(full_id)


def active_groups():
    data = group_storage.load_groups()
    if not isinstance(data, dict):
        raise ValueError('group registry unavailable')
    groups = set()
    for key, record in data.items():
        normalized = normalize_group_id(key)
        if (isinstance(record, dict) and record.get('active')
                and normalized.isdecimal() and int(normalized) > 0
                and eligible(normalized)):
            groups.add(normalized)
    return sorted(groups)


def claim(owner, chat_id, message_id):
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(DB_PATH), timeout=5)) as db:
        with db:
            db.execute('''CREATE TABLE IF NOT EXISTS requests (
                owner_id INTEGER, chat_id TEXT, message_id INTEGER,
                created_at REAL NOT NULL, status TEXT NOT NULL,
                target_id INTEGER, result TEXT,
                PRIMARY KEY(owner_id, chat_id, message_id))''')
            return db.execute('INSERT OR IGNORE INTO requests VALUES (?, ?, ?, ?, ?, NULL, NULL)',
                              (owner, str(chat_id), message_id, time.time(), 'running')).rowcount == 1


def finish(owner, chat_id, message_id, target_id, result):
    with closing(sqlite3.connect(str(DB_PATH), timeout=5)) as db:
        with db:
            db.execute('''UPDATE requests SET status=?, target_id=?, result=?
                          WHERE owner_id=? AND chat_id=? AND message_id=?''',
                       ('stopped' if result.get('stopped') else 'done', target_id,
                        json.dumps(result, ensure_ascii=True), owner, str(chat_id), message_id))


def log(bot, text):
    logger = getattr(bot, 'logger', None)
    if logger is not None:
        logger.log_error('OWNER GLOBAL KICK ' + text)


async def reply(bot, event, actor, text):
    if not is_global_owner(actor):
        return
    try:
        from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
        token = DISPATCH_ACTIVE_VAR.set(False)
        try:
            await asyncio.wait_for(event.reply(text, parse_mode=None), timeout=15)
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
    except Exception as error:
        log(bot, f'reply failed error={type(error).__name__}')
        # No arbitrary peer fallback: only the current owner's validated DM.
        try:
            from modules.owner_private import resolve_private_owner_peer
            peer = await asyncio.wait_for(resolve_private_owner_peer(
                bot.client, logger=getattr(bot, 'logger', None), context='OWNER_GLOBAL_KICK'), timeout=20)
            if peer is not None and is_global_owner(actor):
                await asyncio.wait_for(bot.client.send_message(peer, text, parse_mode=None), timeout=15)
            from modules import support_access as _support_access
            if _support_access.is_support(actor):
                from modules.owner_private import (
                    resolve_private_support_peer)
                support_peer = await asyncio.wait_for(
                    resolve_private_support_peer(
                        bot.client, logger=getattr(bot, 'logger', None),
                        context='OWNER_GLOBAL_KICK'), timeout=20)
                if support_peer is not None:
                    await asyncio.wait_for(bot.client.send_message(
                        support_peer, text, parse_mode=None), timeout=15)
        except Exception as fallback:
            log(bot, f'private reply failed error={type(fallback).__name__}')


async def resolve_target(bot, token):
    user = await asyncio.wait_for(bot.client.get_entity(token), READ_TIMEOUT)
    if not isinstance(user, types.User) or user.deleted or type(user.id) is not int or user.id <= 0:
        raise ValueError('not a live user')
    if isinstance(token, int) and user.id != token:
        raise ValueError('resolved ID mismatch')
    if isinstance(token, str):
        names = {str(getattr(user, 'username', '') or '').lower()}
        names.update(str(getattr(u, 'username', '') or '').lower()
                     for u in (getattr(user, 'usernames', None) or []) if getattr(u, 'active', False))
        if token.lstrip('@').lower() not in names:
            raise ValueError('resolved username mismatch')
    if is_global_owner(user.id) or user.is_self or is_self_target(user, bot=bot):
        raise ProtectedTargetError('protected owner/self identity')
    peer = await asyncio.wait_for(bot.client.get_input_entity(user), READ_TIMEOUT)
    if not isinstance(peer, types.InputPeerUser) or peer.user_id != user.id:
        raise ValueError('not a concrete matching private-user peer')
    return user, peer


async def membership(bot, group_id, user_peer, uid, *, resolved_peer=None):
    peer = resolved_peer if resolved_peer is not None else group_peer(bot, group_id)
    if not isinstance(peer, types.InputPeerChannel):
        peer = await asyncio.wait_for(bot.client.get_input_entity(peer), READ_TIMEOUT)
    if not isinstance(peer, types.InputPeerChannel):
        raise ValueError('narrow membership lookup requires a channel group')
    if peer.channel_id != int(normalize_group_id(group_id)):
        raise ValueError('resolved group identity mismatch')
    response = await asyncio.wait_for(bot.client(functions.channels.GetParticipantRequest(
        channel=types.InputChannel(peer.channel_id, peer.access_hash), participant=user_peer)), READ_TIMEOUT)
    role = getattr(response, 'participant', None)
    role_id = getattr(role, 'user_id', None) or getattr(getattr(role, 'peer', None), 'user_id', None)
    if role_id != uid:
        raise ValueError('participant identity mismatch')
    if isinstance(role, types.ChannelParticipantLeft):
        return peer, 'absent'
    if isinstance(role, types.ChannelParticipantBanned):
        rights = getattr(role, 'banned_rights', None)
        if getattr(rights, 'view_messages', None) is True:
            return peer, 'already'
        if role.left is True:
            return peer, 'absent'
        if (role.left is False and isinstance(rights, types.ChatBannedRights)
                and rights.view_messages in (None, False)):
            return peer, 'present'  # currently muted/restricted, not departed
        raise ValueError('unverified restricted membership')
    if isinstance(role, (types.ChannelParticipant, types.ChannelParticipantAdmin, types.ChannelParticipantCreator)):
        return peer, 'present'
    raise ValueError('unverified participant type')


def summary(uid, result):
    return (f'نتیجهٔ کیک سراسری کاربر {uid or "نامشخص"}:\n'
            f'گروه‌های فعال انتخاب‌شده: {result["total"]}\n'
            f'بن دائمی موفق: {result["banned"]}\n'
            f'از قبل بن شده: {result["already"]}\n'
            f'عضو نبود: {result["absent"]}\n'
            f'به‌علت تغییر وضعیت گروه رد شد: {result["skipped"]}\n'
            f'خطا یا نتیجهٔ نامشخص: {result["failed"]}\n'
            f'بررسی‌نشده: {result["remaining"]}'
            + (f'\nبررسی عضویت در دسترس نبود؛ بن با هویت معتبر درخواست شد: {result["membership_unavailable"]}'
               if result.get('membership_unavailable') else '')
            + ('\n⚠️ اجرا متوقف شد؛ همهٔ گروه‌ها انجام نشده‌اند.' if result['stopped'] else ''))


class Service:
    def __init__(self, bot):
        self.bot = bot
        self.task = None
        self.control = asyncio.Lock()

    async def handle(self, event):
        message = getattr(event, 'message', None)
        text = getattr(message, 'message', None) or getattr(message, 'caption', None) or ''
        if not command(text):
            return False
        # Never reinterpret an outgoing message as coming from get_me().
        actor = getattr(event, 'sender_id', None)
        sender = getattr(event, 'sender', None) or getattr(event, '_bot_cached_sender', None)
        if actor is None:
            actor = getattr(sender, 'id', None)
        if not is_global_owner(actor):
            return False  # ordinary users still pass through normal moderation
        if sender is not None and getattr(sender, 'id', actor) != actor:
            return True
        if (getattr(event, 'is_edit', False) or getattr(event, '_is_edited_message', False)
                or getattr(message, 'edit_date', None) or getattr(message, 'fwd_from', None)
                or getattr(event, 'fwd_from', None) or getattr(event, 'forward', None)):
            return True
        try:
            token = target_token(text)
        except ValueError:
            await reply(self.bot, event, actor, USAGE)
            return True
        chat_id, mid = getattr(event, 'chat_id', None), getattr(message, 'id', None)
        if chat_id is None or type(mid) is not int or mid <= 0:
            await reply(self.bot, event, actor, '❌ شناسهٔ معتبر پیام مبدأ موجود نیست؛ اجرا نشد.')
            return True
        async with self.control:
            if self.task is not None and not self.task.done():
                await reply(self.bot, event, actor, '⏳ یک کیک سراسری در حال اجراست؛ تا پایان آن صبر کنید.')
                return True
            if not is_global_owner(actor):
                return True
            try:
                fresh = await asyncio.to_thread(claim, int(actor), chat_id, mid)
            except Exception as error:
                log(self.bot, f'claim failed error={type(error).__name__}')
                await reply(self.bot, event, actor, '❌ ثبت امن درخواست ممکن نشد؛ هیچ بنی اجرا نشد.')
                return True
            if not fresh:
                await reply(self.bot, event, actor, 'ℹ️ این پیام قبلاً ثبت شده؛ برای جلوگیری از تکرار خودکار دوباره اجرا نمی‌شود.')
                return True
            # A failed acknowledgement cannot prevent starting a claimed job.
            self.task = asyncio.create_task(self.run(event, int(actor), token, chat_id, mid))
        return True

    async def run(self, event, actor, token, source_chat, mid):
        result = dict(total=0, banned=0, already=0, absent=0, skipped=0, failed=0, remaining=0, stopped=False)
        uid = None
        failures = Failures()
        try:
            if not is_global_owner(actor):
                result['stopped'] = True
                return
            if isinstance(token, int) and (is_global_owner(token) or is_self_target(token, bot=self.bot)):
                await reply(self.bot, event, actor, '⛔️ مالک سراسری و خود ربات قابل کیک نیستند.')
                return
            await reply(self.bot, event, actor, '⏳ در حال بررسی هویت کاربر برای کیک در گروه‌های فعال…')
            own_id = known_bot_id(bot=self.bot)
            if own_id is None:
                me = await asyncio.wait_for(self.bot.client.get_me(), READ_TIMEOUT)
                own_id = getattr(me, 'id', None)
            if type(own_id) is not int or own_id <= 0:
                raise ValueError('bot identity unavailable')
            user, user_peer = await resolve_target(self.bot, token)
            uid = user.id
            if is_global_owner(uid) or uid == own_id or is_self_target(user, bot=self.bot):
                await reply(self.bot, event, actor, '⛔️ مالک سراسری و خود ربات قابل کیک نیستند.')
                return
            groups = active_groups()
            result['total'] = result['remaining'] = len(groups)
            group_peers = GroupPeers(self.bot, groups)
            await reply(self.bot, event, actor, f'⏳ کیک کاربر {uid} در {len(groups)} گروه فعال شروع شد.')
            for group_id in groups:
                if not is_global_owner(actor) or is_global_owner(uid) or is_self_target(uid, bot=self.bot):
                    result['stopped'] = True
                    break
                stage = 'resolve_group'
                detailed = False
                def capture(where, error=None):
                    nonlocal detailed
                    detailed = True
                    failures.add(group_id, where, error)
                try:
                    if not eligible(group_id):
                        result['skipped'] += 1
                        continue
                    peer = await group_peers.resolve(group_id)
                    stage = 'membership'
                    try:
                        peer, state = await membership(self.bot, group_id, user_peer, uid, resolved_peer=peer)
                    except Exception as read_error:
                        if not not_found(read_error):
                            raise
                        # A 404 from this read is NOT proof of absence. The
                        # current global owner explicitly requested this exact
                        # user's permanent ban across these active groups.
                        # Both identities are validated; let the ban API decide.
                        state = 'lookup_unavailable'
                        result['membership_unavailable'] = result.get('membership_unavailable', 0) + 1
                    if state in ('absent', 'already'):
                        result[state] += 1
                        continue
                    # Recheck authority/settings after awaited reads, before the
                    # destructive call. Deliberately no local admin/VIP exemption.
                    if not is_global_owner(actor) or is_global_owner(uid) or is_self_target(uid, bot=self.bot):
                        result['stopped'] = True
                        break
                    if not eligible(group_id):
                        result['skipped'] += 1
                        continue
                    actions = getattr(self.bot, 'admin_actions', None)
                    if actions is None:
                        raise ValueError('admin action service unavailable')
                    stage = 'ban_rpc'
                    sink = FAILURE_SINK.set(capture)
                    try:
                        ok = await asyncio.wait_for(actions.force_ban_user(
                            -(CHANNEL_ID_OFFSET + int(group_id)), uid,
                            reason='کیک سراسری به دستور مالک ربات', user=user, chat=peer,
                            strict_ack=True, resolved_user_peer=user_peer), BAN_TIMEOUT)
                    finally:
                        FAILURE_SINK.reset(sink)
                    if ok is not True and not detailed:
                        failures.add(group_id, 'ban_false')
                    result['banned' if ok is True else 'failed'] += 1
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    if type(error).__name__ == 'UserNotParticipantError':
                        result['absent'] += 1
                    else:
                        result['failed'] += 1
                        if not detailed:
                            failures.add(group_id, stage, error)
                        log(self.bot, f'group={group_id} target={uid} stage={stage} error={type(error).__name__}')
                    if 'flood' in type(error).__name__.lower() or isinstance(error, asyncio.TimeoutError):
                        # No automatic retry after an ambiguous destructive send.
                        result['stopped'] = True
                        break
                finally:
                    result['remaining'] = result['total'] - sum(result[k] for k in ('banned', 'already', 'absent', 'skipped', 'failed'))
                    await asyncio.sleep(GROUP_DELAY)
            await reply(self.bot, event, actor, summary(uid, result))
        except ProtectedTargetError:
            await reply(self.bot, event, actor, '⛔️ مالک سراسری و خود ربات قابل کیک نیستند.')
        except asyncio.CancelledError:
            result['stopped'] = True
            raise
        except Exception as error:
            result['stopped'] = True
            failures.add(None, 'job', error)
            log(self.bot, f'job failed error={type(error).__name__}')
            await reply(self.bot, event, actor, '❌ اجرا کامل نشد؛ هویت کاربر، دسترسی یا ارتباط قابل تأیید نبود.\n' + summary(uid, result))
        finally:
            await deliver_failure(self.bot, actor, uid, result, failures)
            try:
                await asyncio.to_thread(finish, actor, source_chat, mid, uid, result)
            except Exception as error:
                log(self.bot, f'finish failed error={type(error).__name__}')


async def handle(bot, event):
    service = getattr(bot, '_owner_global_kick', None)
    if service is None:
        service = bot._owner_global_kick = Service(bot)
    return await service.handle(event)
