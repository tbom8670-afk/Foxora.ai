"""Registered-admin group-scoped Soroush meet links (public outside the group).

This uses the account's conference API, not Telegram's unrelated phone API.
The invitation is ordinary bot text, never a forged native service message.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import re

from modules import admin_storage, runtime_db
from modules.group_id import normalize_group_id
from modules.group_storage import get_group_owner
from modules.owner_check import is_global_owner
from modules import support_access

CREATE = "ایجاد کال"
END = "قطع کال"
COMMANDS = frozenset((CREATE, END))
CALLS_NS = "experimental_group_call_v1"  # keep previously created calls recoverable
_SLUG_RE = re.compile(r"[a-zA-Z0-9-]{3,100}\Z")
_WEEKDAYS = ("دوشنبه", "سه شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه")
_MONTHS = ("فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
           "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند")
_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
# Serialize transitions within a group; calls in other groups remain independent.
_GROUP_LOCKS = {}


def _creation_date(moment=None):
    from modules.group_expiry import _to_jalali
    local = (moment or datetime.now(timezone.utc)).astimezone(
        timezone(timedelta(hours=3, minutes=30)))
    jy, jm, jd = _to_jalali(local.year, local.month, local.day)
    return f"{_WEEKDAYS[local.weekday()]} {jd} {_MONTHS[jm-1]} {jy}".translate(_PERSIAN_DIGITS)


def _invite_text(name, creator, date, slug):
    return ("شما به یک تماس گروهی دعوت شدید.\n\n"
            f"📞 نام تماس: «{name}»\n"
            f"😀 سازنده تماس: {creator}\n"
            f"⏰ زمان ساخت: {date}\n\n"
            "توجه، این یک لینک عمومی است و تمام کاربران سروش+ می‌توانند "
            "با وارد شدن به این لینک به تماس شما بپیوندند. "
            "در به اشتراک گذاشتن آن دقت کنید.\n\n"
            f"🔗 لینک تماس:\nhttps://splus.ir/meet/{slug}")


async def _call_name(event):
    chat = (getattr(event, "_bot_cached_chat", None)
            or getattr(event, "chat", None))
    title = getattr(chat, "title", None)
    if not title and callable(getattr(event, "get_chat", None)):
        title = getattr(await event.get_chat(), "title", None)
    return str(title or "گروه").replace("\n", " ")[:80]


async def _creator_name(event):
    sender = getattr(event, "sender", None)
    if sender is None and callable(getattr(event, "get_sender", None)):
        sender = await event.get_sender()
    username = getattr(sender, "username", None)
    if username:
        return "@" + username.lstrip("@")
    return str(getattr(sender, "first_name", None) or "مالک سراسری").replace("\n", " ")[:80]


def _conference(response):
    obj = getattr(response, "conference", response)
    return getattr(obj, "conference", obj)


async def _resolved(bot, slug):
    from splusthon.tl import functions
    result = await bot.client(functions.conference.ResolveConferenceCallRequest(slug=slug))
    conf = _conference(result)
    if getattr(conf, "id", None) is None or getattr(conf, "access_hash", None) is None:
        raise ValueError("conference missing id/access_hash")
    return conf


async def _create(bot, event, chat_id):
    from splusthon.tl import functions
    key = normalize_group_id(chat_id)
    old = runtime_db.kv_get(CALLS_NS, key) or {}
    name = await _call_name(event)
    creator = await _creator_name(event)
    slug = str(old.get("slug", ""))
    if _SLUG_RE.fullmatch(slug):
        # An existing link belongs to THIS group. Do not spawn duplicate
        # public calls on repeated taps. Check the server so a manually
        # ended/stale call is never announced as active.
        try:
            conf = await _resolved(bot, slug)
        except Exception as exc:
            bot.logger.log_error(f"GROUP CALL EXISTING CHECK FAILED chat={chat_id}: {exc!r}")
            await event.reply("❌ وضعیت کال قبلی مشخص نشد؛ برای تماس تازه ابتدا «قطع کال» را امتحان کنید.")
            return
        if not old.get("date") and getattr(conf, "start_time", None):
            old["date"] = _creation_date(datetime.fromtimestamp(
                conf.start_time, tz=timezone.utc))
        # A link created by the earlier experimental command may have an
        # unrelated title; show the actual server title instead of guessing.
        actual_name = str(old.get("name") or getattr(conf, "name", None) or name)
        if not old.get("date"):
            await event.reply("❌ زمان ساخت کال قبلی مشخص نیست؛ برای تماس تازه ابتدا «قطع کال» را اجرا کنید.")
            return
        await event.reply(_invite_text(actual_name, old.get("creator") or creator,
                                       old["date"], slug))
        return
    try:
        result = await bot.client(functions.conference.CreateConferenceCallRequest(
            version="1.0.0", name=name))
        slug = str(getattr(result, "slug", "") or "")
        if not _SLUG_RE.fullmatch(slug):
            raise RuntimeError("server returned no usable meet slug")
    except Exception as exc:
        bot.logger.log_error(f"GROUP CALL CREATE FAILED chat={chat_id} error={exc!r}")
        await event.reply("❌ سرور سروش کال را ایجاد نکرد.")
        return
    date = _creation_date()
    runtime_db.kv_set(CALLS_NS, key, {
        "slug": slug, "name": name, "creator": creator, "date": date})
    await event.reply(_invite_text(name, creator, date, slug))


async def _end(bot, event, chat_id):
    from splusthon import types
    from splusthon.tl import functions
    key = normalize_group_id(chat_id)
    state = runtime_db.kv_get(CALLS_NS, key) or {}
    slug = str(state.get("slug", ""))
    if not _SLUG_RE.fullmatch(slug):
        await event.reply("❌ در این گروه کالی برای قطع کردن ثبت نشده است.")
        return
    try:
        conf = await _resolved(bot, slug)
        input_call = types.InputConferenceCall(id=conf.id, access_hash=conf.access_hash)
        response = await bot.client(functions.conference.DiscardConferenceCallRequest(
            conference=input_call))
        if response is False or response is None:
            raise RuntimeError("server did not confirm end of call")
    except Exception as exc:
        bot.logger.log_error(f"GROUP CALL END FAILED chat={chat_id} error={exc!r}")
        await event.reply("❌ قطع کال توسط سرور تأیید نشد.")
        return
    runtime_db.kv_delete(CALLS_NS, key)
    await event.reply("✅ کال این گروه قطع شد.")


def _may_manage_call(chat_id, user_id):
    """Only authenticated IDs: global owner or this group's registered roles.

    Username-only legacy admin records are intentionally not accepted: a
    mutable username alone is not sufficient authorization for a public call.
    """
    if user_id is None or isinstance(user_id, bool):
        return False
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    if uid <= 0:
        return False
    if (is_global_owner(uid)
            or support_access.is_support_group_owner(chat_id, uid)):
        return True
    owner = get_group_owner(chat_id)
    if owner is not None and str(owner) == str(uid):
        return True
    return admin_storage.is_admin(chat_id, uid)


async def handle(bot, event, chat_id, user_id, text):
    if text not in COMMANDS or chat_id is None or getattr(event, "is_private", False):
        return False
    if (getattr(event, "is_edit", False)
            or getattr(event, "_is_edited_message", False)
            or getattr(getattr(event, "message", None), "edit_date", None)):
        return False
    if not _may_manage_call(chat_id, user_id):
        await event.reply("❌ این دستور فقط برای مالک سراسری، مالک ثبت‌شده یا ادمین ثبت‌شدهٔ همین گروه است.")
        return True
    key = normalize_group_id(chat_id)
    lock = _GROUP_LOCKS.setdefault(key, asyncio.Lock())
    async with lock:
        if text == CREATE:
            await _create(bot, event, chat_id)
        else:
            await _end(bot, event, chat_id)
    return True
