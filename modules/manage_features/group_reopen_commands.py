# -*- coding: utf-8 -*-
"""🌕 هندلر دستورات «بازگشایی گروه» — برای مالک و ادمین‌های ثبت‌شدهٔ همان گروه.

رفتار دقیقاً مطابق اسکرین‌شات کارفرما:

1. مدیر مجاز می‌نویسد «بازگشایی گروه»؛ **اول** وضعیت واقعیِ قفل از سرور خوانده
   می‌شود:
   * اگر گروه باز باشد -> همان لحظه «❗ گروه شما در حال حاضر باز است» و هیچ
     زمان‌بندی‌ای ثبت نمی‌شود.
   * اگر گروه واقعاً قفل باشد -> پیامِ درخواست زمان («بازگشایی خودکار گروه چه
     زمانی انجام شود …») با سه نمونهٔ نقل‌قول‌شده فرستاده می‌شود.
2. مدیر زمان را می‌فرستد -> «بازگشایی خودکار تنظیم شد / ✅ 3 ساعت دیگر گروه رو
   به صورت خودکار باز میکنم».
3. در لحظهٔ رسیدن زمان، زمان‌بندِ مرکزی بازگشایی را انجام می‌دهد و پیام
   «بازگشایی خودکار گروه انجام شد / ✅ میتوانید پیام ارسال کنید دوستان من»
   فرستاده می‌شود (باز هم فقط اگر گروه واقعاً قفل باشد).
"""
from __future__ import annotations

import threading
import time
from typing import Dict, Optional, Tuple

from modules.group_id import normalize_group_id
from modules.manage_features import group_reopen, texts

#: مهلت انتظار برای ورود زمان پس از ارسال «بازگشایی گروه» (ثانیه).
AWAITING_TTL_SECONDS = 300.0

_AWAITING_LOCK = threading.RLock()
#: (group_key, owner_id_str) -> expire_monotonic
_AWAITING_INPUT: Dict[Tuple[str, str], float] = {}

#: دستوراتی که اگر مدیر در حین وضعیت انتظار بفرستد، ورودیِ زمان بلعیده نشوند.
#: پیشوندهای همین دستورها (فرمِ چسبیده مثل «خاموشی گروه 3 ساعت»).
_PASSTHROUGH_PREFIXES = (
    "محدودیت پیام",
    "لغو محدودیت",
    "خاموشی گروه",
    "لغو خاموشی",
)

_PASSTHROUGH_OWNER_COMMANDS = frozenset({
    "قفل",
    "باز",
    "لیست ادمینی",
    "لیست ادمین",
    "تگ ادمین ها",
    "راهنما",
    "help",
    "وضعیت ربات",
    "پینگ ربات",
    "آمار گروه",
    "آمار گپ",
    "نمودار",
    "پاکسازی کامل",
    "پیام زماندار",
    "لغو پیام زماندار",
    "خاموشی گروه",
    "لغو خاموشی گروه",
    "لغو خاموشی",
})


def _await_key(chat_id, user_id) -> Tuple[str, str]:
    return normalize_group_id(chat_id), str(int(user_id))


def set_awaiting(chat_id, user_id, *, ttl: float = AWAITING_TTL_SECONDS) -> None:
    if chat_id is None or user_id is None:
        return
    with _AWAITING_LOCK:
        _AWAITING_INPUT[_await_key(chat_id, user_id)] = time.monotonic() + float(ttl)


def clear_awaiting(chat_id, user_id) -> None:
    if chat_id is None or user_id is None:
        return
    with _AWAITING_LOCK:
        try:
            _AWAITING_INPUT.pop(_await_key(chat_id, user_id), None)
        except (TypeError, ValueError):
            pass


def clear_all_awaiting() -> None:
    """پاک‌سازی کامل وضعیت‌های انتظار (برای تست‌ها)."""
    with _AWAITING_LOCK:
        _AWAITING_INPUT.clear()


def is_awaiting(chat_id, user_id) -> bool:
    """بررسی سریع O(1) بدون I/O: آیا مدیر منتظر وارد کردن زمان است؟"""
    if chat_id is None or user_id is None:
        return False
    try:
        key = _await_key(chat_id, user_id)
    except (TypeError, ValueError):
        return False
    now_m = time.monotonic()
    with _AWAITING_LOCK:
        exp = _AWAITING_INPUT.get(key)
        if exp is None:
            return False
        if now_m > exp:
            _AWAITING_INPUT.pop(key, None)
            return False
        return True


def _parse_command_kind(text: str) -> Tuple[Optional[str], str]:
    norm = group_reopen.normalize_text(text)
    if not norm:
        return None, ""
    if norm == "بازگشایی گروه":
        return "start", ""
    if norm.startswith("بازگشایی گروه "):
        return "inline", norm[len("بازگشایی گروه "):].strip()
    if norm in ("لغو بازگشایی گروه", "لغو بازگشایی"):
        return "cancel_schedule", ""
    return None, norm


def is_command(text: str, chat_id=None, user_id=None) -> bool:
    """تشخیص سریع دستور «بازگشایی گروه» یا مرحلهٔ دریافت زمان از مدیر."""
    kind, norm = _parse_command_kind(text)
    if kind is not None:
        return True
    if not norm or chat_id is None or user_id is None:
        return False
    if not is_awaiting(chat_id, user_id):
        return False
    if norm in _PASSTHROUGH_OWNER_COMMANDS or norm.startswith(
        _PASSTHROUGH_PREFIXES
    ):
        return False
    return True


def _remember_event_peer(bot, event, chat_id, chat=None) -> None:
    """ذخیرهٔ InputPeer گروه در کش ربات تا اجرای آیندهٔ زمان‌بند بدون خطا باشد."""
    cache = getattr(bot, "reply_input_peer_cache", None)
    if not isinstance(cache, dict):
        return
    candidate = getattr(event, "input_chat", None)
    if candidate is not None and not callable(candidate):
        cache[chat_id] = candidate
        return
    chat_obj = chat or getattr(event, "chat", None)
    cid = getattr(chat_obj, "id", None)
    ahash = getattr(chat_obj, "access_hash", None)
    if isinstance(cid, int) and isinstance(ahash, int):
        try:
            from splusthon.tl import types

            cache[chat_id] = types.InputPeerChannel(
                channel_id=cid, access_hash=ahash
            )
        except Exception:  # noqa: BLE001
            pass


async def _reply_formatted(event, text: str, entities: list) -> None:
    await event.reply(
        text,
        formatting_entities=list(entities) if entities else None,
    )


async def _reply_optional(event, kind: str, **context) -> None:
    tpl = texts.group_reopen_optional_template(kind, **context)
    if not tpl:
        return
    if isinstance(tpl, tuple) and len(tpl) == 2:
        await _reply_formatted(event, tpl[0], tpl[1])
    else:
        await _reply_formatted(event, str(tpl), [])


async def _reply_already_open(event) -> None:
    """«❗ گروه شما در حال حاضر باز است» — گروه واقعاً قفل نیست."""
    text, entities = texts.group_reopen_already_open()
    await _reply_formatted(event, text, entities)


async def handle(
    bot,
    event,
    chat_id,
    user_id,
    sender,
    raw_text: str,
    logger=None,
    *,
    chat=None,
) -> bool:
    """مدیریت دستور «بازگشایی گروه» و دریافت زمان از مالک/ادمین مجاز."""
    if getattr(event, "is_private", False):
        return False
    # Preserve the platform peer ID for role RPCs; state storage normalizes it.
    chat_id = getattr(event, "chat_id", None) or chat_id

    log = logger or getattr(bot, "logger", None)
    kind, arg = _parse_command_kind(raw_text)

    # ۱) بررسی سطح دسترسی در همین گروه
    if kind is not None:
        if not await group_reopen.is_authorized(
            bot, chat_id, user_id, actor=sender, resolved_chat=chat
        ):
            if log and hasattr(log, "log_info"):
                log.log_info(
                    f"[GROUP_REOPEN] رد دستور غیرمجاز chat={chat_id} "
                    f"user={user_id} cmd={kind}"
                )
            await _reply_optional(
                event, "unauthorized", chat_id=chat_id, user_id=user_id
            )
            return True

        _remember_event_peer(bot, event, chat_id, chat=chat)

        if kind == "start":
            # درِ امن: زمان‌بندی فقط برای گروهی که واقعاً قفل است.
            if not await _group_is_locked(bot, chat_id, log):
                clear_awaiting(chat_id, user_id)
                await _reply_already_open(event)
                return True
            set_awaiting(chat_id, user_id)
            prompt_text, prompt_entities = texts.group_reopen_prompt()
            await _reply_formatted(event, prompt_text, prompt_entities)
            return True

        if kind == "cancel_schedule":
            clear_awaiting(chat_id, user_id)
            cancelled = await group_reopen.cancel_reopen_for_user(
                bot, chat_id, user_id, actor=sender, resolved_chat=chat, logger=log
            )
            await _reply_optional(
                event, "cancelled", chat_id=chat_id, cancelled=cancelled
            )
            return True

        if kind == "inline":
            clear_awaiting(chat_id, user_id)
            return await _schedule_from_input(
                bot, event, chat_id, user_id, arg, log,
                keep_awaiting_on_error=False, actor=sender, resolved_chat=chat,
            )

    # ۲) مرحلهٔ دریافت زمان در وضعیت انتظار
    if not is_awaiting(chat_id, user_id):
        return False

    # بررسی مجدد دسترسی هنگام دریافت زمان
    if not await group_reopen.is_authorized(
        bot, chat_id, user_id, actor=sender, resolved_chat=chat
    ):
        clear_awaiting(chat_id, user_id)
        return False

    if arg in _PASSTHROUGH_OWNER_COMMANDS or arg.startswith(
        _PASSTHROUGH_PREFIXES
    ):
        clear_awaiting(chat_id, user_id)
        return False

    if arg in ("لغو", "انصراف"):
        clear_awaiting(chat_id, user_id)
        await _reply_optional(event, "cancelled", chat_id=chat_id, cancelled=False)
        return True

    _remember_event_peer(bot, event, chat_id, chat=chat)
    return await _schedule_from_input(
        bot, event, chat_id, user_id, raw_text, log,
        keep_awaiting_on_error=True, actor=sender, resolved_chat=chat,
    )


async def _group_is_locked(bot, chat_id, logger=None) -> bool:
    """وضعیت واقعی قفل؛ اگر استعلام ممکن نشد، «قفل نیست» فرض نمی‌شود.

    در خطای شبکه/API تصمیم را به زمان‌بند می‌سپاریم (اجازهٔ ادامه) چون در لحظهٔ
    اجرا دوباره و به‌صورت قطعی بررسی می‌شود و در آن مرحله هیچ عملیات اضافه‌ای
    انجام نمی‌گیرد.
    """
    try:
        return bool(await group_reopen.group_lock_state(bot, chat_id, logger=logger))
    except Exception as error:  # noqa: BLE001
        if logger and hasattr(logger, "log_error"):
            logger.log_error(
                f"[GROUP_REOPEN] استعلام وضعیت قفل ممکن نشد chat={chat_id}: {error!r}"
            )
        return True


async def _schedule_from_input(
    bot,
    event,
    chat_id,
    user_id,
    duration_text: str,
    logger=None,
    *,
    keep_awaiting_on_error: bool = True,
    actor=None,
    resolved_chat=None,
) -> bool:
    try:
        secs = group_reopen.parse_duration_seconds(duration_text)
    except group_reopen.DurationTooLongError as exc:
        if keep_awaiting_on_error:
            set_awaiting(chat_id, user_id)
        if logger and hasattr(logger, "log_info"):
            logger.log_info(
                f"[GROUP_REOPEN] رد زمان بیش از سقف chat={chat_id} user={user_id} "
                f"seconds={exc.seconds} max={exc.maximum}"
            )
        tpl = texts.group_reopen_optional_template(
            "duration_too_long",
            chat_id=chat_id,
            seconds=exc.seconds,
            maximum=exc.maximum,
        )
        if tpl is not None:
            await _reply_optional(
                event,
                "duration_too_long",
                chat_id=chat_id,
                seconds=exc.seconds,
                maximum=exc.maximum,
            )
        else:
            await _reply_optional(
                event, "invalid_input", chat_id=chat_id, reason="duration_too_long"
            )
        return True
    except group_reopen.InvalidDurationError as exc:
        if keep_awaiting_on_error:
            set_awaiting(chat_id, user_id)
        if logger and hasattr(logger, "log_info"):
            logger.log_info(
                f"[GROUP_REOPEN] ورودی زمان نامعتبر chat={chat_id} user={user_id} "
                f"reason={exc.reason} input={duration_text!r}"
            )
        await _reply_optional(
            event, "invalid_input", chat_id=chat_id, reason=exc.reason
        )
        return True

    # درِ امن دوم: پیش از ثبت، دوباره مطمئن می‌شویم گروه واقعاً قفل است.
    if not await _group_is_locked(bot, chat_id, logger):
        clear_awaiting(chat_id, user_id)
        await _reply_already_open(event)
        return True

    clear_awaiting(chat_id, user_id)
    await group_reopen.schedule_reopen(
        bot,
        chat_id,
        user_id,
        duration_text,
        duration_seconds=secs,
        logger=logger,
        actor=actor,
        resolved_chat=resolved_chat,
    )
    ok_text, ok_entities = texts.group_reopen_scheduled(seconds=secs)
    await _reply_formatted(event, ok_text, ok_entities)
    return True


def recover(bot, logger=None) -> dict:
    """نقطهٔ ورود بازیابی استارتاپ (هماهنگ با سایر ماژول‌های manage_features)."""
    return group_reopen.recover(bot, logger=logger)
