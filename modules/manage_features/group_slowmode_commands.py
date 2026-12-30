# -*- coding: utf-8 -*-
"""🎛️ روترِ دستورهای «محدودیت پیام گروه» و «لغو محدودیت گروه».

جریان (قالب‌ها عینِ اسکرین‌شات در ``texts``):

* «محدودیت پیام گروه» ⇒ منوی انتخابِ فاصله (۵/۱۰/۲۰/۳۰ ثانیه)؛
* مدیرِ ثبت‌شده عددِ گزینه را می‌فرستد ⇒ اسلومودِ گروه با همان فاصله
  تنظیم و پیامِ «تنظیم شد …» فرستاده می‌شود (اجرا در ``group_slowmode``)؛
* «لغو محدودیت گروه» ⇒ لغوِ اسلومود و آزادشدنِ کاربرانِ در چرخه.

دسترسیِ همهٔ قدم‌ها: فقط مالک/ادمینِ **ثبت‌شده** (``access``). کاربرِ عادی
برای این دستورها پاسخی نمی‌گیرد (مصرف می‌شود و در لاگ ثبت می‌شود).
"""
from __future__ import annotations

from . import access, group_slowmode, storage, texts
from .rpc import call

PENDING_TTL = 300.0

SET_COMMAND = "محدودیت پیام گروه"
CANCEL_COMMAND = "لغو محدودیت گروه"
_COMMANDS = frozenset({SET_COMMAND, CANCEL_COMMAND})

OPTION_SECONDS = texts.GROUP_SLOWMODE_OPTION_SECONDS

_PENDING: dict = {}      # (chat_key, actor_key) -> {"ts": monotonic}
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


# ---------------------------------------------------------------------------
#  نرمال‌سازی و تشخیص
# ---------------------------------------------------------------------------
def normalize(text) -> str:
    value = str(text or "").replace("\u200c", " ").replace("\u200f", "")
    value = value.replace("\u200e", "").replace("\ufeff", "")
    value = value.replace("ي", "ی").replace("ك", "ک")
    value = " ".join(value.split())
    while value[:1] in ("!", "/", "."):
        value = value[1:].lstrip()
    return value


def is_command(text) -> bool:
    return normalize(text) in _COMMANDS


def _parse_choice(text):
    """شمارهٔ گزینهٔ منو (۱ تا ۴) یا ``None``."""
    value = normalize(text).translate(_DIGITS)
    if value.isdigit():
        number = int(value)
        if 1 <= number <= len(OPTION_SECONDS):
            return number
    return None


def _pending(chat_id, actor_id):
    if chat_id is None or actor_id is None:
        return None
    key = (storage.group_key(chat_id), str(actor_id))
    state = _PENDING.get(key)
    if state is None:
        return None
    if storage.monotonic() - float(state.get("ts") or 0) > PENDING_TTL:
        _PENDING.pop(key, None)
        return None
    return state


def _set_pending(chat_id, actor_id):
    _PENDING[(storage.group_key(chat_id), str(actor_id))] = {
        "ts": storage.monotonic(),
    }


def _clear_pending(chat_id, actor_id):
    if chat_id is None or actor_id is None:
        return
    _PENDING.pop((storage.group_key(chat_id), str(actor_id)), None)


def is_awaiting(chat_id, user_id) -> bool:
    """آیا این کاربر انتخابِ معلقی از منوی اسلومود دارد؟ (ارزان، بدون RPC)"""
    return _pending(chat_id, user_id) is not None


def claims(chat_id, user_id, text) -> bool:
    """تشخیصِ ارزانِ روتر: فرمانِ قابلیت یا پاسخِ انتخابِ معلق."""
    if is_command(text):
        return True
    if _pending(chat_id, user_id) is None:
        return False
    return _parse_choice(text) is not None


def reset_all() -> None:
    _PENDING.clear()
    group_slowmode.reset_all()


def _now() -> float:  # برای تست‌پذیریِ سقفِ انتخاب
    return time.time()


async def _send_reply(event, payload, logger=None, what="GROUP_SLOWMODE CMD"):
    if payload is None:
        return None
    text, entities = payload
    try:
        return await call(
            lambda: event.reply(text, formatting_entities=entities),
            logger=logger, timeout=15.0, max_retry=2, what=what)
    except Exception as exc:                         # noqa: BLE001
        if logger is not None and hasattr(logger, "log_error"):
            logger.log_error(f"[GROUP_SLOWMODE] خطا در ارسال پاسخ: {exc!r}")
        return None


# ---------------------------------------------------------------------------
#  روترِ اصلی
# ---------------------------------------------------------------------------
async def handle(bot, event, chat_id, user_id, sender, text, logger=None,
                 *, chat=None) -> bool:
    """``True`` یعنی پیام مصرف شد."""
    if getattr(event, "is_private", False):
        return False
    cleaned = normalize(text)
    is_cmd = cleaned in _COMMANDS
    pending = _pending(chat_id, user_id)
    if not is_cmd and pending is None:
        return False
    if not is_cmd and not claims(chat_id, user_id, text):
        return False

    log = logger or getattr(bot, "logger", None)
    username = getattr(sender, "username", None) if sender is not None else None
    if not access.is_registered_admin(chat_id, user_id, username):
        _clear_pending(chat_id, user_id)
        if log is not None and hasattr(log, "log_info"):
            log.log_info(f"[GROUP_SLOWMODE] دستور رد شد (عدم دسترسی) "
                         f"chat={chat_id} user={user_id}")
        return True

    if is_cmd:
        _clear_pending(chat_id, user_id)
        if cleaned == SET_COMMAND:
            _set_pending(chat_id, user_id)
            await _send_reply(event, texts.group_slowmode_menu(), logger=log)
            return True
        # لغو محدودیت گروه
        was_active = await group_slowmode.cancel_interval(
            bot, chat_id, actor_id=user_id, logger=log)
        if was_active:
            await _send_reply(event, texts.group_slowmode_cancelled(),
                              logger=log)
        elif log is not None and hasattr(log, "log_info"):
            log.log_info(f"[GROUP_SLOWMODE] لغو بدونِ محدودیتِ فعال "
                         f"chat={chat_id} by={user_id}")
        return True

    # انتخابِ عددی از منو
    choice = _parse_choice(text)
    _clear_pending(chat_id, user_id)
    if choice is None:
        return True
    seconds = OPTION_SECONDS[choice - 1]
    try:
        applied = await group_slowmode.set_interval(
            bot, chat_id, seconds, actor_id=user_id, logger=log)
    except Exception as exc:                         # noqa: BLE001
        if log is not None and hasattr(log, "log_error"):
            log.log_error(f"[GROUP_SLOWMODE] تنظیم ناموفق chat={chat_id}: {exc!r}")
        return True
    await _send_reply(
        event, texts.group_slowmode_set(seconds=int(applied)), logger=log)
    return True
