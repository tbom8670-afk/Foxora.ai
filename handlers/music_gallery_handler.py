"""Global, opt-in music catalogue using existing Soroush document media.

Only the global owner may register a replied-to audio. No file download,
upload, streaming, or external service. Selection is per chat/user; delivery
history is per user across all groups. This pilot is for Foxora.ai only.
"""
from __future__ import annotations

import asyncio
import re
import time

from modules import runtime_db
from modules.owner_check import is_global_owner

COMMAND = "ارسال موسیقی"
MUSIC_CAPTION = (
    "اگر آهنگ خوب و مناسب این سبک دارید از طریق آیدی زیر ارسال به پشتیبانی بفرستید بزاریم"
    "\n\n@aifox_bot"
)
STYLES = ("لری", "ترکی", "رپ", "عاشقانه", "بلوچی", "عربی", "کردی")
CATALOG = "music_gallery_v1"
SEEN = "music_gallery_seen_v1"
TTL = 120
MAX_PENDING = 1024
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_REGISTER = re.compile(r"^(لری|ترکی|رپ|عاشقانه|بلوچی|عربی|کردی)\s+([0-9۰-۹٠-٩]+)$")
_pending = {}  # (chat, user) -> (style, expiry); only populated after command
_locks = {}
_catalog_lock = None


def _norm(text):
    return " ".join(str(text or "").replace("\u200c", " ").replace("ي", "ی")
                    .replace("ك", "ک").split())


def _key(style, number):
    return f"{style}:{number}"


def _audio(message):
    doc = getattr(message, "document", None) or getattr(
        getattr(message, "media", None), "document", None)
    if doc is None:
        return False
    attributes = getattr(doc, "attributes", None) or ()
    # An audio document is not a voice note, video or generic attachment.
    return any(type(attr).__name__ == "DocumentAttributeAudio"
               and not getattr(attr, "voice", False) for attr in attributes)


def _media(message):
    return getattr(message, "media", None) or getattr(message, "document", None)


def _rows(style):
    result = []
    for (item_key,) in runtime_db.query_all(
            "SELECT item_key FROM runtime_kv WHERE namespace=? AND item_key LIKE ?",
            (CATALOG, f"{style}:%")):
        prefix, _, number = str(item_key).partition(":")
        if prefix == style and number.isascii() and number.isdecimal():
            result.append((int(number), item_key))
    return sorted(result)


def _user_lock(uid):
    lock = _locks.get(str(uid))
    if lock is None:
        lock = _locks[str(uid)] = asyncio.Lock()
    return lock


def _pending_key(chat_id, uid):
    return (str(chat_id), str(uid))


def is_pending(chat_id, uid):
    record = _pending.get(_pending_key(chat_id, uid))
    if record and record > time.monotonic():
        return True
    if record:
        _pending.pop(_pending_key(chat_id, uid), None)
    return False


async def _reply(bot, event):
    try:
        getter = getattr(event, "get_reply_message", None)
        if callable(getter):
            return await getter()
        return None
    except Exception:
        return None


async def _save(bot, event, style, number, source):
    """Archive using server-side reuse; fall back to original message ref."""
    ref = {"chat_id": event.chat_id, "message_id": getattr(source, "id", None)}
    if ref["chat_id"] is None or ref["message_id"] is None:
        raise ValueError("source unavailable")
    archived = False
    try:
        copy = await asyncio.wait_for(bot.client.send_file("me", _media(source)), timeout=12)
        if getattr(copy, "id", None) is not None:
            ref = {"chat_id": "me", "message_id": copy.id}
            archived = True
    except Exception:
        pass  # Original message remains usable; owner receives a warning.
    runtime_db.kv_set(CATALOG, _key(style, number), {"source": ref})
    return archived


async def _send(bot, event, uid, style):
    async with _user_lock(uid):
        numbers = _rows(style)
        if not numbers:
            await event.reply("موسیقی‌های این سبک تموم شدن.")
            return
        seen_raw = runtime_db.kv_get(SEEN, str(uid), [])
        seen = set(seen_raw) if isinstance(seen_raw, list) else set()
        remaining = [(n, key) for n, key in numbers if key not in seen]
        if not remaining:
            await event.reply("موسیقی‌های این سبک تموم شدن.")
            return
        number, key = remaining[0]
        entry = runtime_db.kv_get(CATALOG, key) or {}
        ref = entry.get("source") if isinstance(entry, dict) else None
        if not isinstance(ref, dict) or ref.get("chat_id") is None or ref.get("message_id") is None:
            await event.reply("❌ موسیقی در دسترس نیست؛ به مالک ربات اطلاع دهید.")
            return
        try:
            message = await asyncio.wait_for(bot.client.get_messages(
                ref["chat_id"], ids=ref["message_id"]), timeout=8)
            if not _audio(message):
                raise ValueError("audio source missing")
        except Exception:
            await event.reply("❌ موسیقی در دسترس نیست؛ به مالک ربات اطلاع دهید.")
            return
        # Reserve before RPC, as with backgrounds: a crash cannot duplicate an
        # ambiguously delivered audio. Explicit send errors release the claim.
        runtime_db.kv_set(SEEN, str(uid), sorted(seen | {key}))
        try:
            from splusthon.tl.types import MessageEntityBold
            caption_entities = [MessageEntityBold(
                offset=0, length=len(MUSIC_CAPTION.encode("utf-16-le")) // 2)]
            await asyncio.wait_for(bot.client.send_file(
                event.chat_id, _media(message), caption=MUSIC_CAPTION,
                formatting_entities=caption_entities,
                reply_to=getattr(getattr(event, "message", None), "id", None)), timeout=15)
        except Exception as exc:
            # A transport timeout/disconnect has ambiguous delivery. Keep the
            # reservation to honor the strict at-most-once promise. Only a
            # definite server refusal can safely release it for a retry.
            code = getattr(exc, "code", None)
            if type(code) is int and 400 <= code <= 499:
                runtime_db.kv_set(SEEN, str(uid), sorted(seen))
                await event.reply("❌ سرور ارسال موسیقی را رد کرد؛ دوباره تلاش کنید.")
            else:
                await event.reply("⚠️ ارسال موسیقی تأیید نشد؛ برای جلوگیری از تکرار، این شماره دوباره ارسال نمی‌شود.")


async def handle(bot, event, chat_id, uid, text):
    """Return True only when this gallery owns this group message."""
    if chat_id is None or uid is None or getattr(event, "is_private", False):
        return False
    message = getattr(event, "message", None)
    if (getattr(event, "is_edit", False) or getattr(event, "_is_edited_message", False)
            or getattr(message, "edit_date", None)):
        return False
    value = _norm(text)
    if value == COMMAND:
        # Bound in-memory state even if thousands of users never choose a style.
        if len(_pending) >= MAX_PENDING and _pending_key(chat_id, uid) not in _pending:
            _pending.pop(next(iter(_pending)))
        _pending[_pending_key(chat_id, uid)] = time.monotonic() + TTL
        header = "🎧 چه نوع موسیقی ارسال شود ؟\n\n"
        blocks = [f"{style}" for style in STYLES]
        text = header + "\n".join(blocks)
        try:
            from splusthon.tl.types import MessageEntityBlockquote
            u16 = lambda value: len(value.encode("utf-16-le")) // 2
            offset = u16(header)
            entities = []
            for index, block in enumerate(blocks):
                entities.append(MessageEntityBlockquote(offset=offset, length=u16(block)))
                offset += u16(block) + (1 if index < len(blocks) - 1 else 0)
            await event.reply(text, formatting_entities=entities)
        except ImportError:
            # Only the local fake-library test environment lacks SPlusthon.
            await event.reply(text)
        return True
    if value in STYLES and is_pending(chat_id, uid):
        _pending.pop(_pending_key(chat_id, uid), None)
        await _send(bot, event, uid, value)
        return True
    # No owner/DB lookup for ordinary traffic. Only registration-looking
    # replies need a lookup; a user cannot consume this pattern.
    if value and _REGISTER.fullmatch(value) and getattr(message, "reply_to_msg_id", None):
        if not is_global_owner(uid):
            return False
        match = _REGISTER.fullmatch(value)
        style, number = match.group(1), int(match.group(2).translate(_DIGITS))
        if not (1 <= number <= 10000):
            await event.reply("❌ شمارهٔ موسیقی باید بین ۱ تا ۱۰۰۰۰ باشد.")
            return True
        original = await _reply(bot, event)
        if not _audio(original):
            await event.reply("❌ روی فایل موسیقی (نه ویس یا عکس) ریپلای کنید.")
            return True
        global _catalog_lock
        if _catalog_lock is None:
            _catalog_lock = asyncio.Lock()
        async with _catalog_lock:
            if runtime_db.kv_get(CATALOG, _key(style, number)) is not None:
                await event.reply(f"❌ موسیقی {style} شمارهٔ {number} قبلاً ثبت شده است.")
                return True
            try:
                archived = await _save(bot, event, style, number, original)
            except Exception:
                await event.reply("❌ ثبت موسیقی انجام نشد؛ دوباره تلاش کنید.")
                return True
        await event.reply(f"✅ موسیقی {style} شمارهٔ {number} ثبت شد." +
                          ("" if archived else " ⚠️ پیام اصلی موسیقی را حذف نکنید."))
        return True
    return False
