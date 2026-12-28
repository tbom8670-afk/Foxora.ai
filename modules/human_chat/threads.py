"""ثبتِ شناسهٔ پیام‌های خودِ روباه تا نوبتِ گفتگو («فقط با ریپلای») قابلِ تشخیص باشد.

قاعدهٔ محصول: موتور گفتگو **فقط** وقتی جواب می‌دهد که کاربر روی یکی از
پیام‌های روباه ریپلای زده باشد؛ پیام‌های آزادِ گروه هرگز پاسخ نمی‌گیرند.

تشخیصِ «ریپلای روی روباه» سه لایه دارد و هیچ RPCای انجام نمی‌دهد:

1. ``reply_to.from_id`` اگر کلاینت آن را پر کرده باشد (ارزان و قطعی).
2. رجیستریِ همین ماژول: شناسهٔ پیام‌هایی که روباه فرستاده است.
3. اگر فرستندهٔ پیامِ نقل‌شده نامعلوم باشد (بعضی نسخه‌های کلاینت
   ``from_id`` را پر نمی‌کنند) به‌صورت «باز» پذیرفته می‌شود تا ربات
   بی‌دلیل ساکت نشود؛ با ``FOX_CHAT_REPLY_ONLY_STRICT=1`` این حالت هم رد
   می‌شود.

همه‌چیز در حافظه است (``OrderedDict`` محدود با TTL) و در حلقهٔ asyncio بدون
``await`` اجرا می‌شود؛ پس نه I/O دارد و نه قفل لازم است.
"""
from __future__ import annotations

import time
from collections import OrderedDict

_TTL_SECONDS = 30 * 60
_MAX_ENTRIES = 4000

_store: "OrderedDict[tuple, float]" = OrderedDict()


def _chat_key(chat_id):
    try:
        from modules.group_id import normalize_group_id

        return str(normalize_group_id(chat_id))
    except Exception:  # pragma: no cover - چیدمان عوض شود
        return str(chat_id)


def _int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def register_bot_message(chat_id, message_id, *, now=None):
    """ثبتِ یک پیامِ ارسالیِ روباه (بهترین تلاش، بدون خطا)."""
    number = _int(message_id)
    if number is None or chat_id is None:
        return False
    stamp = time.monotonic() if now is None else now
    _store[(_chat_key(chat_id), number)] = stamp
    _prune(stamp)
    return True


def is_bot_message(chat_id, message_id, *, now=None) -> bool:
    number = _int(message_id)
    if number is None or chat_id is None:
        return False
    key = (_chat_key(chat_id), number)
    stamp = _store.get(key)
    if stamp is None:
        return False
    now = time.monotonic() if now is None else now
    if now - stamp > _TTL_SECONDS:
        _store.pop(key, None)
        return False
    return True


def replied_to_id(event):
    """شناسهٔ پیامی که این پیام روی آن ریپلای شده (بدون RPC)."""
    message = getattr(event, "message", None)
    header = getattr(message, "reply_to", None)
    for candidate in (
        getattr(message, "reply_to_msg_id", None),
        getattr(header, "reply_to_msg_id", None),
        getattr(header, "reply_to_top_id", None),
        getattr(event, "reply_to_msg_id", None),
        getattr(getattr(event, "reply_to", None), "reply_to_msg_id", None),
    ):
        number = _int(candidate)
        if number is not None:
            return number
    return None


def replied_sender_id(event):
    """شناسهٔ فرستندهٔ پیامِ نقل‌شده، اگر کلاینت آن را داده باشد."""
    header = getattr(getattr(event, "message", None), "reply_to", None)
    if header is None:
        header = getattr(event, "reply_to", None)
    if header is None:
        return None
    for attr in ("from_id", "sender_id", "user_id"):
        value = getattr(header, attr, None)
        if value is None:
            continue
        inner = getattr(value, "user_id", getattr(value, "id", value))
        number = _int(inner)
        if number is not None:
            return number
    return None


def bot_id(bot=None, event=None):
    """شناسهٔ عددیِ خودِ ربات از منابعِ موجود (بدون درخواستِ شبکه)."""
    for source, attr in ((bot, "bot_account_id"), (bot, "me_id"),
                         (getattr(bot, "client", None), "_self_id")):
        number = _int(getattr(source, attr, None))
        if number is not None:
            return number
    me = getattr(bot, "me", None)
    for attr in ("id", "user_id"):
        number = _int(getattr(me, attr, None))
        if number is not None:
            return number
    return None


def is_reply_to_bot(event, chat_id=None, *, bot=None, strict=None) -> bool:
    """آیا این پیام ریپلای روی یکی از پیام‌های روباه است؟"""
    if chat_id is None:
        chat_id = getattr(event, "chat_id", None)
    reply_id = replied_to_id(event)
    if reply_id is None:
        return False
    if is_bot_message(chat_id, reply_id):
        return True
    own = bot_id(bot, event)
    sender = replied_sender_id(event)
    if sender is not None and own is not None:
        if sender == own:
            # از این به بعد رایگان شناخته می‌شود.
            register_bot_message(chat_id, reply_id)
            return True
        return False
    if strict is None:
        try:
            from . import config

            strict = config.REPLY_ONLY_STRICT
        except Exception:  # pragma: no cover
            strict = False
    if strict:
        return False
    # فرستنده نامعلوم: کلاینت from_id را پر نکرده؛ به سود تجربهٔ کاربر باز می‌مانیم.
    register_bot_message(chat_id, reply_id)
    return True


def _prune(now=None):
    now = time.monotonic() if now is None else now
    while _store:
        key, stamp = next(iter(_store.items()))
        if len(_store) <= _MAX_ENTRIES and now - stamp <= _TTL_SECONDS:
            break
        _store.pop(key, None)


def stats() -> dict:
    return {"bot_messages": len(_store), "ttl_seconds": _TTL_SECONDS}


def reset_for_tests() -> None:
    _store.clear()
