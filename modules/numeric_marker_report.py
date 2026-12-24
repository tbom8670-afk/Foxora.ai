"""Passive 18/19 profile/message reports, privately to the current global owner.

No role exemptions, group replies or moderation. Profile RPCs stay off the
message hot path and reuse the existing shared 45-second biography cache.
"""
from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from collections import OrderedDict

from modules.owner_check import get_owner, is_global_owner
from modules import owner_topic_report as routing


def marker_span(text):
    folded, positions = [], []
    for index, original in enumerate(str(text or '')):
        for char in unicodedata.normalize('NFKC', original):
            if unicodedata.category(char) in ('Mn', 'Mc', 'Me', 'Cf') or char == '\u0640':
                continue
            try:
                folded.append(str(unicodedata.digit(char)))
            except (ValueError, TypeError):
                folded.append(char)
            positions.append(index)
    found = re.search(r'(?<!\d)(?:18|19)(?!\d)', ''.join(folded))
    if found:
        return positions[found.start()], positions[found.end() - 1] + 1
    return None


def contains_marker(text):
    return marker_span(text) is not None


def excerpt(value):
    # At most 900 UTF-16 units per field, retaining the actual matched digits.
    value = str(value)
    if len(value.encode('utf-16-le')) <= 900 * 2:
        return value
    start, end = marker_span(value)
    left, right = max(0, start - 150), min(len(value), end + 150)
    cut = value[left:right]
    if len(cut.encode('utf-16-le')) > 850 * 2:
        # Extremely long runs of combining decorations between the digits.
        cut = value[max(0, start - 50):start + 100] + '…' + value[max(start + 100, end - 100):end + 50]
    return ('… [متن کوتاه شده است] … ' if left else '') + cut + (' …' if right < len(value) else '')


def payload(sender, sender_id, name, bio, text, link):
    username = getattr(sender, 'username', None)
    identity = '@' + str(username).lstrip('@') if username else str(sender_id)
    lines = [f'کاربر : {identity}']
    # Bound the combined payload, reserving room for identity and source link.
    for label, value in (('نام', name), ('بیوگرافی', bio), ('پیامش', text)):
        if contains_marker(value):
            value = excerpt(value)
            lines.append(f'{label} : {value}')
    if len(lines) == 1:
        return None
    lines.append(f'لینک پیامش : {link}')
    return '\n'.join(lines)


class Service:
    def __init__(self, bot):
        self.bot = bot
        self.tasks = set()
        self.seen = OrderedDict()
        self.slots = asyncio.Semaphore(3)
        self.profile_lock = asyncio.Lock()
        self.next_profile = 0.0
        self.profile_flood_until = 0.0
        self.failed_profiles = OrderedDict()

    async def biography(self, sender):
        from modules import user_profile_cache, bio_link_service
        cached = user_profile_cache.get_cached(sender.id)
        if cached is not None:
            return cached[1] or ''
        if self.profile_flood_until > time.monotonic() or self.failed_profiles.get(sender.id, 0) > time.monotonic():
            return ''
        # At most one uncached biography lookup starts per second. The existing
        # cache coalesces simultaneous consumers (including moderation).
        async with self.profile_lock:
            cached = user_profile_cache.get_cached(sender.id)
            if cached is not None:
                return cached[1] or ''
            if self.profile_flood_until > time.monotonic():
                return ''
            await asyncio.sleep(max(0, self.next_profile - time.monotonic()))
            self.next_profile = time.monotonic() + 1.0
            if self.failed_profiles.get(sender.id, 0) > time.monotonic():
                return ''
            try:
                status, about = await asyncio.wait_for(
                    bio_link_service.fetch_about(self.bot, sender), timeout=20)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.failed_profiles[sender.id] = time.monotonic() + 15
                while len(self.failed_profiles) > 4000:
                    self.failed_profiles.popitem(last=False)
                raise
            if status in ('ok', 'empty'):
                self.failed_profiles.pop(sender.id, None)
                return about or ''
            delay = 60 if status == 'flood_wait' else 15
            self.failed_profiles[sender.id] = time.monotonic() + delay
            self.failed_profiles.move_to_end(sender.id)
            while len(self.failed_profiles) > 4000:
                self.failed_profiles.popitem(last=False)
            if status == 'flood_wait':
                self.profile_flood_until = time.monotonic() + delay
            return ''

    def observe(self, event):
        if not getattr(event, 'is_group', False):
            return False
        message = getattr(event, 'message', None)
        mid = getattr(message, 'id', None)
        sid = getattr(event, 'sender_id', None)
        chat_id = getattr(event, 'chat_id', None)
        owner = get_owner().get('user_id')
        # Channel-authored posts are not user profiles. Outgoing *user* messages
        # are intentionally allowed, including the global owner's own messages.
        if mid is None or sid is None or chat_id is None or owner is None:
            return False
        try:
            if int(sid) <= 0:
                return False
        except (ValueError, TypeError):
            return False
        text = getattr(message, 'message', None) or getattr(message, 'caption', None) or ''
        sender = getattr(event, 'sender', None)
        name = (getattr(sender, 'first_name', ''), getattr(sender, 'last_name', ''))
        key = (str(chat_id), str(mid), str(text), name)
        now = time.monotonic()
        while self.seen:
            oldest, stamp = next(iter(self.seen.items()))
            if len(self.seen) < 4096 and now - stamp < 300:
                break
            self.seen.pop(oldest)
        if key in self.seen:
            return False
        if len(self.tasks) >= 1024:
            routing._log(self.bot, 'numeric report queue full; observation skipped', error=True)
            return False
        self.seen[key] = now
        task = asyncio.create_task(self.deliver(event, int(owner), int(sid), str(text)))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return True

    async def deliver(self, event, owner, sid, text):
        from modules.owner_private import resolve_private_owner_peer
        async with self.slots:
            try:
                if not is_global_owner(owner):
                    return
                sender = getattr(event, 'sender', None)
                if sender is None:
                    sender = await asyncio.wait_for(event.get_sender(), timeout=10)
                if getattr(sender, 'broadcast', False) or getattr(sender, 'megagroup', False):
                    return
                name = ' '.join(str(getattr(sender, p, '') or '') for p in ('first_name', 'last_name')).strip()
                bio = ''
                if sender is not None and getattr(sender, 'id', None) is not None:
                    try:
                        bio = await self.biography(sender)
                    except Exception as error:
                        # A profile failure must not discard a name/text match.
                        routing._log(self.bot, f'numeric bio unavailable error={type(error).__name__}', error=True)
                chat = getattr(event, 'chat', None)
                link, _ = routing._links(event, chat, event.message.id)
                report = payload(sender, sid, name, bio, text, link)
                if report is None:
                    return
                target = await asyncio.wait_for(resolve_private_owner_peer(
                    self.bot.client, logger=getattr(self.bot, 'logger', None),
                    context='OWNER_NUMERIC_REPORT'), timeout=20)
                if target is None or not is_global_owner(owner):
                    return
                sent = await asyncio.wait_for(self.bot.client.send_message(
                    target, report, parse_mode=None), timeout=20)
                report_id = getattr(sent, 'id', None) or getattr(sent, 'message_id', None)
                if report_id:
                    await asyncio.to_thread(routing.save_mapping, owner, report_id,
                                            event.chat_id, event.message.id)
                # کپی برای هم‌مالکِ پشتیبانی + نگاشتِ پاسخِ خودش (بهترین‌تلاش)
                try:
                    from modules.owner_private import (
                        resolve_private_support_peer)
                    from modules.support_access import SUPPORT_USER_ID
                    support_peer = await asyncio.wait_for(
                        resolve_private_support_peer(
                            self.bot.client,
                            logger=getattr(self.bot, 'logger', None),
                            context='OWNER_NUMERIC_REPORT'), timeout=20)
                    if support_peer is not None:
                        support_sent = await asyncio.wait_for(
                            self.bot.client.send_message(
                                support_peer, report, parse_mode=None),
                            timeout=20)
                        support_report_id = (getattr(support_sent, 'id', None)
                                             or getattr(support_sent,
                                                        'message_id', None))
                        if support_report_id:
                            await asyncio.to_thread(
                                routing.save_mapping, SUPPORT_USER_ID,
                                support_report_id, event.chat_id,
                                event.message.id)
                except Exception as support_error:
                    routing._log(self.bot,
                                 'support numeric report copy failed '
                                 f'error={type(support_error).__name__}',
                                 error=True)
            except Exception as error:
                routing._log(self.bot, f'numeric report delivery failed error={type(error).__name__}', error=True)


def observe(bot, event):
    service = getattr(bot, '_numeric_marker_service', None)
    if service is None:
        service = bot._numeric_marker_service = Service(bot)
    return service.observe(event)
