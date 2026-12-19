# -*- coding: utf-8 -*-
"""Two-step, one-message tagging of a bounded number of group members."""
from __future__ import annotations
import asyncio
import re
import time
from modules.group_id import normalize_group_id
from modules.group_storage import get_group_owner, is_active
from modules.admin_storage import is_admin
from modules import support_access
from modules.manage_features.peers import group_peer
try:
    from splusthon.tl import functions, types
    from splusthon import utils
except ImportError:
    functions = types = utils = None

COMMAND = "تگ کاربران"
CHOICES = (100, 200, 300, 400, 500)
SELECTION_TTL = 600
PAGE_SIZE = 100
_BUSY = set()
_LAST = {}
_PENDING = {}
COOLDOWN = 60


def _id(value):
    try:
        value = int(value)
        return value if value > 0 else None
    except (TypeError, ValueError):
        return None


def _authorized(chat_id, actor, sender):
    actor = _id(actor)
    try:
        return bool(actor and (support_access.is_support_group_owner(chat_id, actor)
            or _id(get_group_owner(chat_id)) == actor
            or is_admin(chat_id, actor, getattr(sender, "username", None))))
    except Exception:
        return False


def _u16(text):
    return len(text.encode("utf-16-le")) // 2


def _parse_choice(text):
    normalized = str(text or "").strip().translate(str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    if not normalized.isdigit():
        return None
    value = int(normalized)
    if value in CHOICES:
        return value
    if 1 <= value <= len(CHOICES):
        return CHOICES[value - 1]
    return None


async def _fetch_users(bot, chat_id, limit):
    """Fetch recent members with the protocol filter and map IDs to users."""
    peer = await asyncio.wait_for(
        bot.client.get_input_entity(group_peer(bot, chat_id)), timeout=8)
    if getattr(peer, "channel_id", None) is None:
        return list(await asyncio.wait_for(
            bot.client.get_participants(
                peer, limit=limit, filter=types.ChannelParticipantsRecent()),
            timeout=20))
    channel = utils.get_input_channel(peer)
    found, seen, offset = [], set(), 0
    while len(found) < limit:
        page_limit = min(PAGE_SIZE, limit - len(found))
        response = await asyncio.wait_for(bot.client(functions.channels.GetParticipantsRequest(
            channel=channel, filter=types.ChannelParticipantsRecent(),
            offset=offset, limit=page_limit, hash=0)), timeout=12)
        roles = getattr(response, "participants", None) or []
        users = getattr(response, "users", None) or []
        by_id = {_id(getattr(user, "id", None)): user for user in users
                 if _id(getattr(user, "id", None)) is not None}
        if not roles:
            break
        for role in roles:
            uid = _id(getattr(role, "user_id", None))
            user = by_id.get(uid)
            if uid and user is not None and uid not in seen:
                seen.add(uid)
                found.append(user)
                if len(found) >= limit:
                    break
        offset += len(roles)
        if len(roles) < page_limit:
            break
    return found


def _selection_message():
    title = "👥 برای تگ کردن کاربران بنویسید"
    prompt = "چه تعداد کاربر تگ شوند؟"
    options = [f"◾ {i} - {count} نفر اول" for i, count in enumerate(CHOICES, 1)]
    text = title + "\n\n" + prompt + "\n" + "\n".join(options)
    title_start = 0
    prompt_start = _u16(title + "\n\n")
    options_start = _u16(title + "\n\n" + prompt + "\n")
    options_text = "\n".join(options)
    entities = [
        types.MessageEntityBold(offset=title_start, length=_u16(title)),
        types.MessageEntityBold(offset=prompt_start, length=_u16(prompt)),
        types.MessageEntityBlockquote(offset=options_start, length=_u16(options_text)),
    ]
    return text, entities


async def handle(bot, event, chat_id, actor_id, sender, text, *, edited=False):
    """The command ONLY shows a choice list; it never begins tagging."""
    normalized = " ".join(str(text or "").replace("\u200c", " ").replace("ي", "ی").split())
    if normalized != COMMAND or getattr(event, "is_private", False):
        return False
    if edited:
        return True
    if not _authorized(chat_id, actor_id, sender):
        await event.reply("⛔ فقط مالک ثبت‌شده یا ادمین ثبت‌شدهٔ گروه می‌تواند کاربران را تگ کند.")
        return True
    if not is_active(chat_id) and not support_access.is_support_group_owner(chat_id, actor_id):
        await event.reply("❌ این دستور فقط در گروه فعال قابل استفاده است.")
        return True
    if types is None or functions is None or utils is None:
        await event.reply("❌ کتابخانهٔ سروش‌پلاس برای تگ‌کردن در دسترس نیست.")
        return True
    key = normalize_group_id(chat_id)
    _PENDING[key] = (_id(actor_id), time.monotonic() + SELECTION_TTL)
    message, entities = _selection_message()
    await event.reply(message, formatting_entities=entities)
    return True


async def handle_selection(bot, event, chat_id, actor_id, sender, text):
    """Consume a valid numeric choice only while this chat has an open menu."""
    if getattr(event, "is_private", False):
        return False
    key = normalize_group_id(chat_id)
    pending = _PENDING.get(key)
    if pending is None:
        return False
    owner, deadline = pending
    if time.monotonic() >= deadline:
        _PENDING.pop(key, None)
        return False
    count = _parse_choice(text)
    if count is None:
        return False
    if _id(actor_id) != owner:
        return False
    _PENDING.pop(key, None)
    if not _authorized(chat_id, actor_id, sender):
        await event.reply("⛔ فقط مالک ثبت‌شده یا ادمین ثبت‌شدهٔ گروه می‌تواند کاربران را تگ کند.")
        return True
    if not is_active(chat_id) and not support_access.is_support_group_owner(chat_id, actor_id):
        await event.reply("❌ این دستور فقط در گروه فعال قابل استفاده است.")
        return True
    await _tag_users(bot, event, chat_id, count)
    return True


async def _tag_users(bot, event, chat_id, count):
    key = normalize_group_id(chat_id)
    now = time.monotonic()
    if key in _BUSY:
        await event.reply("⏳ تگ کاربران این گروه در صف سریع در حال انجام است.")
        return
    if now - _LAST.get(key, -9999) < COOLDOWN:
        await event.reply("⏳ لطفاً ۶۰ ثانیه بعد دوباره تلاش کنید.")
        return
    _BUSY.add(key)
    try:
        members = []
        seen = set()
        participants = await _fetch_users(bot, chat_id, count)
        for user in participants:
            uid = _id(getattr(user, "id", None))
            if uid and uid not in seen and not getattr(user, "bot", False):
                seen.add(uid)
                members.append(user)
            if len(members) >= count:
                break
        if not members:
            await event.reply("🦊 کاربری برای تگ‌کردن پیدا نشد.")
            return
        sent_count = 0
        for batch_start in range(0, len(members), 100):
            batch = members[batch_start:batch_start + 100]
            first_no = batch_start + 1
            last_no = batch_start + len(batch)
            prefix = f"👥 کاربران {first_no} تا {last_no}:\n"
            parts = [prefix]
            entities = []
            cursor = _u16(prefix)
            for index, user in enumerate(batch):
                if index:
                    separator = "، "
                    parts.append(separator)
                    cursor += _u16(separator)
                username = str(getattr(user, "username", "") or "").strip().lstrip("@")
                if username and re.fullmatch(r"[A-Za-z0-9_]{3,32}", username):
                    label = "@" + username
                    entity = types.MessageEntityMention(offset=cursor, length=_u16(label))
                else:
                    label = " ".join(str(value) for value in (
                        getattr(user, "first_name", None), getattr(user, "last_name", None))
                        if value).strip() or "کاربر"
                    input_user = utils.get_input_user(user)
                    entity = types.InputMessageEntityMentionName(
                        offset=cursor, length=_u16(label), user_id=input_user)
                parts.append(label)
                entities.append(entity)
                cursor += _u16(label)
            message = "".join(parts)
            if cursor > 3800:
                await event.reply(
                    f"⚠️ بستهٔ {first_no} تا {last_no} در یک پیام جا نمی‌شود؛ ارسال متوقف شد.")
                return
            await asyncio.wait_for(
                event.respond(message, formatting_entities=entities), timeout=20)
            sent_count += len(batch)
        _LAST[key] = time.monotonic()
        await event.reply(
            f"✅ {sent_count} کاربر در {((sent_count + 99) // 100)} پیامِ حداکثر ۱۰۰تایی تگ شدند.")
    except Exception as error:
        try:
            bot.logger.log_error(f"USER TAG failed group={key}: {error!r}")
        except Exception:
            pass
        await event.reply("❌ دریافت فهرست کاربران یا ارسال تگ یکپارچه ناموفق بود؛ هیچ پیام جداگانه‌ای ارسال نشد.")
    finally:
        _BUSY.discard(key)
