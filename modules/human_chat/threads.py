"""ثبتِ شناسهٔ پیام‌های خودِ روباه تا نوبتِ گفتگو («فقط با ریپلای») قابلِ تشخیص باشد.

قاعدهٔ محصول: موتور گفتگو **فقط** وقتی جواب می‌دهد که کاربر روی یکی از
پیام‌های روباه ریپلای زده باشد؛ پیام‌های آزادِ گروه هرگز پاسخ نمی‌گیرند.

تشخیصِ «ریپلای روی روباه» سه لایه دارد و هیچ RPCای انجام نمی‌دهد:

1. ``reply_to.from_id`` اگر کلاینت آن را پر کرده باشد (ارزان و قطعی).
2. رجیستریِ همین ماژول: شناسهٔ پیام‌هایی که روباه فرستاده است.
3. ``out`` روی پیامِ نقل‌شده (برخی کلاینت‌ها پرچمِ «ارسالِ خودم» را می‌دهند).

اگر هیچ‌کدام از این لایه‌ها قطعی نبود — یعنی نمی‌دانیم پیامِ نقل‌شده مالِ
چه کسی است — **پاسخ داده نمی‌شود** (پیش‌فرض). قاعدهٔ محصول: ریپلای روی پیامِ
کاربرِ دیگر هرگز جواب نمی‌گیرد؛ فقط ریپلای روی پیامِ خودِ روباه. برای سازگاری
می‌توان با ``FOX_CHAT_REPLY_ONLY_STRICT=0`` حالتِ «نامعلوم = مجاز» را برگرداند.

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
    number = _sender_of(header)
    if number is not None:
        return number
    return _sender_of(replied_message(event))


#: شناسهٔ خودِ ربات پس از یک‌بار تشخیص، کش می‌شود (بدون RPC).
_own_id = None


def set_bot_id(value):
    """ثبتِ شناسهٔ ربات از هر جای برنامه (اختیاری، برای دقتِ بیشتر)."""
    global _own_id
    number = _int(value)
    if number is not None:
        _own_id = number
    return _own_id


def _id_from(source, *attrs):
    for attr in attrs:
        number = _int(getattr(source, attr, None))
        if number is not None:
            return number
    return None


def bot_id(bot=None, event=None):
    """شناسهٔ عددیِ خودِ ربات از منابعِ موجود (بدون درخواستِ شبکه).

    ترتیب: کشِ ماژول → صفاتِ مستقیمِ کلاینت → ``bot.me`` →
    ``client._self_id`` (در splusthon) → ``event.client``.
    """
    global _own_id
    if _own_id is not None:
        return _own_id
    client = getattr(bot, "client", None) if bot is not None else None
    for source in (bot, client,
                   getattr(event, "client", None),
                   getattr(event, "bot", None)):
        if source is None:
            continue
        number = _id_from(source, "bot_account_id", "me_id", "uid",
                          "_self_id", "_bot_id", "self_id")
        if number is None:
            me = getattr(source, "me", None)
            if me is not None:
                number = _id_from(me, "id", "user_id")
        if number is not None:
            _own_id = number
            return number
    me = getattr(bot, "me", None)
    if me is not None:
        number = _id_from(me, "id", "user_id")
        if number is not None:
            _own_id = number
            return number
    return None


def _sender_of(obj):
    """شناسهٔ فرستنده از هر شکلِ شیءای که کلاینت می‌دهد."""
    if obj is None:
        return None
    number = _int(obj)
    if number is not None:
        return number
    for attr in ("from_id", "sender_id", "user_id", "id"):
        value = getattr(obj, attr, None)
        if value is None:
            continue
        inner = getattr(value, "user_id", getattr(value, "id", value))
        number = _int(inner)
        if number is not None:
            return number
    return None


def replied_message(event):
    """پیامِ نقل‌شده اگر کلاینت آن را همراهِ آپدیت فرستاده باشد (بدون RPC)."""
    for attr in ("reply_to_message", "reply_message"):
        value = getattr(event, attr, None)
        if value is not None:
            return value
    message = getattr(event, "message", None)
    for attr in ("reply_to_message", "reply_message"):
        value = getattr(message, attr, None)
        if value is not None:
            return value
    return None


def is_reply_to_bot(event, chat_id=None, *, bot=None, strict=None) -> bool:
    """آیا این پیام ریپلای روی یکی از پیام‌های **خودِ روباه** است؟

    خروجی ``False`` یعنی یا ریپلای نیست، یا روی پیامِ کاربرِ دیگری است، یا
    نمی‌دانیم مالِ کیست — در هر سه حالت روباه جواب نمی‌دهد.
    """
    if chat_id is None:
        chat_id = getattr(event, "chat_id", None)
    reply_id = replied_to_id(event)
    if reply_id is None:
        return False
    # ۱) رجیستریِ پیام‌های ارسالیِ خودمان (قطعی، بدون RPC)
    if is_bot_message(chat_id, reply_id):
        return True
    # ۲) فرستندهٔ پیامِ نقل‌شده را با شناسهٔ خودمان بسنج
    sender = replied_sender_id(event)
    own = bot_id(bot, event)
    if sender is not None and own is not None:
        if sender == own:
            register_bot_message(chat_id, reply_id)
            return True
        return False  # قطعاً مالِ کسِ دیگری است → هرگز جواب نده
    # ۳) پرچمِ «ارسالِ خودم» روی پیامِ نقل‌شده
    quoted = replied_message(event)
    if quoted is not None and bool(getattr(quoted, "out", False)):
        register_bot_message(chat_id, reply_id)
        return True
    if strict is None:
        try:
            from . import config

            strict = config.REPLY_ONLY_STRICT
        except Exception:  # pragma: no cover
            strict = True
    if strict:
        return False
    # فقط اگر مالک صریحاً خواسته باشد: حالتِ «نامعلوم = مجاز»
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
