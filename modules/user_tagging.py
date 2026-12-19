# -*- coding: utf-8 -*-
"""Group-wide member tagging in bounded batches, isolated from admin tagging."""
from __future__ import annotations
import asyncio, re, time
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
_BUSY = set()
_LAST = {}
PAGE_SIZE = 100
MAX_USERS = 300
SEND_CONCURRENCY = 12
SEND_TIMEOUT = 12


def _id(value):
    try:
        value = int(value)
        return value if value > 0 else None
    except (TypeError, ValueError):
        return None


async def _fetch_users(bot, chat_id, limit):
    """Fetch recent members with the protocol filter and map participant IDs to users."""
    peer = await asyncio.wait_for(
        bot.client.get_input_entity(group_peer(bot, chat_id)), timeout=8)
    if getattr(peer, "channel_id", None) is None:
        # Basic chats are handled by the client helper; channels require raw pages.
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


def _authorized(chat_id, actor, sender):
    actor = _id(actor)
    try:
        return bool(actor and (support_access.is_support_group_owner(chat_id, actor)
            or _id(get_group_owner(chat_id)) == actor
            or is_admin(chat_id, actor, getattr(sender, "username", None))))
    except Exception:
        return False

async def handle(bot, event, chat_id, actor_id, sender, text, *, edited=False):
    normalized = " ".join(str(text or "").replace("\u200c", " ").replace("ي", "ی").split())
    match = re.fullmatch(r"تگ کاربران(?:\s+([0-9۰-۹]{1,3}))?", normalized)
    if not match or getattr(event, "is_private", False):
        return False
    if edited: return True
    if not _authorized(chat_id, actor_id, sender):
        await event.reply("⛔ فقط مالک ثبت‌شده یا ادمین ثبت‌شدهٔ گروه می‌تواند کاربران را تگ کند.")
        return True
    if not is_active(chat_id) and not support_access.is_support_group_owner(chat_id, actor_id):
        await event.reply("❌ این دستور فقط در گروه فعال قابل استفاده است.")
        return True
    if types is None or utils is None:
        await event.reply("❌ کتابخانهٔ سروش‌پلاس برای تگ‌کردن در دسترس نیست.")
        return True
    digits = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
    count = int((match.group(1) or "100").translate(digits))
    if count not in (100, 200, 300):
        await event.reply("برای انتخاب تعداد، بنویسید: تگ کاربران ۱۰۰ یا تگ کاربران ۲۰۰ یا تگ کاربران ۳۰۰")
        return True
    key = normalize_group_id(chat_id); now = time.monotonic()
    if key in _BUSY:
        await event.reply("⏳ تگ کاربران این گروه در صف سریع در حال انجام است."); return True
    if now - _LAST.get(key, -9999) < 60:
        await event.reply("⏳ لطفاً ۶۰ ثانیه بعد دوباره تلاش کنید."); return True
    _BUSY.add(key)
    try:
        # Explicitly fetch the member list, not admins or registered members.
        peer = await bot.client.get_input_entity(group_peer(bot, chat_id))
        participants = await _fetch_users(bot, chat_id, count)
        members=[]; seen=set()
        for user in participants:
            uid = _id(getattr(user, "id", None))
            if uid and uid not in seen and not getattr(user, "bot", False):
                seen.add(uid); members.append(user)
            if len(members) >= count: break
        if not members:
            await event.reply("🦊 کاربری برای تگ‌کردن پیدا نشد."); return True
        # همهٔ افراد در یک پیام واحد؛ هر نام entity منشن واقعی خودش را دارد.
        prefix = "👥 کاربران گروه:\n"
        parts = [prefix]
        entities = []
        cursor = len(prefix.encode("utf-16-le")) // 2
        for index, user in enumerate(members):
            if index:
                separator = "، "
                parts.append(separator)
                cursor += len(separator.encode("utf-16-le")) // 2
            username = str(getattr(user, "username", "") or "").strip().lstrip("@")
            if username and re.fullmatch(r"[A-Za-z0-9_]{3,32}", username):
                label = "@" + username
                entity = types.MessageEntityMention(
                    offset=cursor, length=len(label.encode("utf-16-le")) // 2)
            else:
                label = " ".join(str(value) for value in (
                    getattr(user, "first_name", None), getattr(user, "last_name", None))
                    if value).strip() or "کاربر"
                try:
                    input_user = utils.get_input_user(user)
                    entity = types.InputMessageEntityMentionName(
                        offset=cursor, length=len(label.encode("utf-16-le")) // 2,
                        user_id=input_user)
                except Exception as error:
                    raise ValueError("شناسهٔ منشنِ یکی از اعضا در دسترس نیست") from error
            parts.append(label)
            entities.append(entity)
            cursor += len(label.encode("utf-16-le")) // 2
        message = "".join(parts)
        # سقف محافظه‌کارانهٔ متن برای جلوگیری از ردشدن پیام توسط API.
        if cursor > 3800:
            await event.reply("⚠️ فهرست انتخابی در یک پیام جا نمی‌شود. تعداد کمتری مثل «تگ کاربران ۱۰۰» را انتخاب کنید.")
            return True
        try:
            await asyncio.wait_for(
                event.respond(message, formatting_entities=entities), timeout=20)
        except Exception as error:
            try: bot.logger.log_error(f"USER TAG single-message send failed group={key}: {error!r}")
            except Exception: pass
            await event.reply("❌ ارسال پیام یکپارچهٔ تگ‌ها ناموفق بود؛ هیچ پیام جداگانه‌ای ارسال نشد.")
            return True
        sent = len(members)
        _LAST[key] = time.monotonic()
        await event.reply(f"✅ {sent} کاربر در یک پیام تگ شدند.")
        return True
    except Exception as exc:
        try: bot.logger.log_error(f"USER TAG failed group={key}: {exc!r}")
        except Exception: pass
        await event.reply("❌ دریافت فهرست کاربران یا تگ‌کردن ناموفق بود؛ گروه ممکن است فهرست کامل اعضا را ارائه نکند.")
        return True
    finally:
        _BUSY.discard(key)
