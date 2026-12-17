# -*- coding: utf-8 -*-
"""⚙️ «اختیارات» — تغییر اختیارات یک کاربر عادی با ریپلای یا یوزرنیم.

فقط دو حالتِ فرمان (بقیهٔ متن‌ها دست‌نخورده به بقیهٔ ربات می‌رسند):

* ``اختیارات`` + **ریپلای** روی پیام کاربر
* ``اختیارات @osine`` یا ``اختیارات osine`` یا ``اختیارات 61234567``

پس از نمایشِ پنل، همان گفت‌وگو با نامِ قابلیت ادامه پیدا می‌کند:

* ``افزودن اعضا``                → «… در حال حاضر برای این کاربر خاموشه …»
* ``افزودن اعضا روشن``           → اعمالِ واقعی + پنلِ تازه‌شده
* ``رسانه ها``                   → پنلِ رسانه‌ها (وضعیتِ گروه)
* ``عکس ها خاموش`` / ``… روشن``   → محدودیتِ همان رسانه برای همین کاربر
* ``انصراف`` / ``لغو``            → بستنِ گفت‌وگو

مجوز: مالکِ ثبت‌شدهٔ همان گروه، ادمینِ ثبت‌شدهٔ ربات یا مالکِ سراسری
(``access.is_registered_admin``). ادمینِ *واقعیِ* سروش به‌تنهایی مجاز نیست،
همان قاعدهٔ بقیهٔ دستورهای مدیریتیِ ربات.
"""
from __future__ import annotations

import time

from modules import member_rights_service as service
from modules import member_rights_texts as texts
from modules.group_admin_manager import is_registered_group_owner
from modules.group_id import normalize_group_id
from modules.manage_features import access, peers
from modules.admin_tools import is_admin as is_registered_admin_id

COMMAND = "اختیارات"
FLOW_TTL = 600.0
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_FLOWS: dict = {}


# ---------------------------------------------------------------------------
# متن‌ها
# ---------------------------------------------------------------------------
def _block(lines, *, quote=False):
    """متنِ چندخطیِ bold (و در صورت نیاز نقل‌قول) بدون تکیه بر کلاسِ داخلی."""
    if isinstance(lines, str):
        lines = [lines]
    lines = [str(line) for line in lines]
    text = "\n".join(lines)
    entities = []
    if texts.MessageEntityBold is not None:
        position = 0
        for index, line in enumerate(lines):
            length = len(line.encode("utf-16-le")) // 2
            if length:
                entities.append(texts.MessageEntityBold(offset=position, length=length))
            position += length + 1
    if quote and texts.MessageEntityBlockquote is not None:
        entities.append(texts.MessageEntityBlockquote(
            offset=0, length=len(text.encode("utf-16-le")) // 2))
    return text, entities


MSG_NO_PERMISSION = ("⛔️ این دستور فقط برای مالکِ ثبت‌شدهٔ همین گروه، "
                     "ادمینِ ثبت‌شدهٔ ربات یا مالکِ سراسری است.",)
MSG_USAGE = ("🔁 روی پیام کاربر ریپلای کنید یا یوزرنیمش را بعد از دستور بنویسید.",
             "مثال: اختیارات @osine")
MSG_NOT_FOUND = ("❌ کاربری با این یوزرنیم در این گروه پیدا نشد.",)
MSG_ADMIN_TARGET = ("⛔️ این کاربر ادمینِ واقعیِ گروه است؛ اختیاراتش از این مسیر "
                    "تغییر نمی‌کند.",)
MSG_NOT_SUPERGROUP = ("ℹ️ این گروه سوپرگروه نیست؛ اختیاراتِ تک‌کاربره در آن "
                      "پشتیبانی نمی‌شود.",)
MSG_CANCELLED = ("✅ گفت‌وگوی اختیارات بسته شد.",)
MSG_GROUP_LOCKED = ("🔒 «{label}» در اختیارات گروه بسته است؛ اول از «تغییر اختیارات "
                    "گروه» بازش کنید.",)


# ---------------------------------------------------------------------------
# حالتِ گفت‌وگو
# ---------------------------------------------------------------------------
def normalize(text) -> str:
    value = str(text or "").translate(_DIGITS)
    value = (value.replace("ي", "ی").replace("ك", "ک")
             .replace("\u200c", " ").replace("\u200f", "")
             .replace("\u200e", "").replace("\ufeff", ""))
    return " ".join(value.split()).strip()


def _chat_key(chat_id):
    try:
        return normalize_group_id(chat_id)
    except Exception:  # noqa: BLE001
        return chat_id


def _key(chat_id, user_id):
    return _chat_key(chat_id), str(user_id)


def _get_flow(chat_id, user_id):
    flow = _FLOWS.get(_key(chat_id, user_id))
    if flow and time.monotonic() - flow["ts"] > FLOW_TTL:
        _FLOWS.pop(_key(chat_id, user_id), None)
        return None
    return flow


def _set_flow(chat_id, user_id, **values):
    flow = _FLOWS.setdefault(_key(chat_id, user_id), {})
    flow.update(values)
    flow["ts"] = time.monotonic()
    return flow


def clear_flow(chat_id, user_id=None):
    if user_id is None:
        key = _chat_key(chat_id)
        for existing in [k for k in _FLOWS if k[0] == key]:
            _FLOWS.pop(existing, None)
    else:
        _FLOWS.pop(_key(chat_id, user_id), None)


def is_command(text) -> bool:
    """آیا پیام خودِ فرمانِ «اختیارات» است؟ (اولین کلمه و بس)"""
    normalized = normalize(text)
    if not normalized:
        return False
    first = normalized.split()[0]
    return first == COMMAND


def is_awaiting(chat_id, user_id) -> bool:
    return (chat_id is not None and user_id is not None
            and _get_flow(chat_id, user_id) is not None)


# ---------------------------------------------------------------------------
# مجوز و هدف
# ---------------------------------------------------------------------------
def _actor_username(sender):
    return str(getattr(sender, "username", "") or "").strip().lstrip("@")


def _has_permission(chat_id, user_id, sender=None) -> bool:
    if user_id is None:
        return False
    if is_registered_group_owner(chat_id, user_id):
        return True
    try:
        if access.is_registered_admin(chat_id, user_id, _actor_username(sender) or None):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        return is_registered_admin_id(chat_id, user_id, _actor_username(sender) or None)
    except Exception:  # noqa: BLE001
        return False


async def _reply_target(bot, event, chat_id, logger=None):
    """کاربرِ ریپلای‌شده (entity) یا ``None``."""
    sender = (getattr(event, "reply_to_sender", None)
              or getattr(event, "_bot_cached_reply_sender", None))
    reply_msg = None
    if sender is None:
        getter = getattr(event, "get_reply_message", None)
        if callable(getter):
            try:
                reply_msg = await getter()
            except Exception:  # noqa: BLE001
                reply_msg = None

    if reply_msg is None and sender is None:
        msg_id = (getattr(event, "reply_to_msg_id", None)
                  or getattr(getattr(event, "message", None), "reply_to_msg_id", None))
        client = getattr(bot, "client", None)
        if msg_id and client is not None:
            try:
                fetched = await client.get_messages(
                    peers.group_peer(bot, chat_id), ids=int(msg_id)
                )
                reply_msg = fetched[0] if isinstance(fetched, list) and fetched else fetched
            except Exception:  # noqa: BLE001
                reply_msg = None

    if reply_msg is not None:
        if (getattr(reply_msg, "action", None) is not None
                or "Service" in type(reply_msg).__name__):
            return None
        if sender is None:
            sender = getattr(reply_msg, "sender", None)
        if sender is None:
            getter = getattr(reply_msg, "get_sender", None)
            if callable(getter):
                try:
                    sender = await getter()
                except Exception:  # noqa: BLE001
                    sender = None
        if sender is None:
            user_id = peers.user_identifier(getattr(reply_msg, "sender_id", None))
            if user_id:
                sender = await _entity_of(bot, user_id)
                if sender is None:
                    return None

    if sender is None:
        return None
    user_id = peers.user_identifier(sender)
    if user_id is None or int(user_id) <= 0:
        return None
    return sender


async def _entity_of(bot, user_id):
    client = getattr(bot, "client", None)
    if client is None:
        return None
    try:
        return await client.get_entity(int(user_id))
    except Exception:  # noqa: BLE001
        return None


def _target_from_text(rest: str):
    """از متنِ بعد از «اختیارات» یک هدف می‌سازد: ``(target, username, remain)``."""
    tokens = normalize(rest).split()
    if not tokens:
        return None, None, ""
    raw = tokens[0].lstrip("@")
    remain = " ".join(tokens[1:])
    if raw.isdigit():
        return int(raw), None, remain
    if raw.lstrip("-").isdigit():
        return int(raw), None, remain
    return raw, raw, remain


# ---------------------------------------------------------------------------
# ارسال
# ---------------------------------------------------------------------------
async def _emit(event, payload, logger=None, what="MEMBER_RIGHTS"):
    if payload is None:
        return None
    text, entities = payload
    try:
        return await event.reply(text, formatting_entities=list(entities or ()))
    except Exception as error:  # noqa: BLE001
        if logger is not None:
            logger.log_error(f"{what} SEND FAILED error={error!r}")
        return None


async def _emit_lines(event, lines, *, quote=False, logger=None, what="MEMBER_RIGHTS"):
    return await _emit(event, _block(lines, quote=quote), logger=logger, what=what)


# ---------------------------------------------------------------------------
# پنل‌ها
# ---------------------------------------------------------------------------
def build_user_panel(state, allowed=None) -> tuple[str, list]:
    """پنل کاربر با اختیاراتِ ``allowed`` (پیش‌فرض: همان خوانده‌شده از سرور)."""
    values = state.allowed if allowed is None else allowed
    return texts.user_panel(
        name=state.name,
        last_seen=texts.last_seen_text(service.user_status(state.user)),
        allowed=values,
        duration=texts.duration_text(None),
        media_enabled=texts.media_count(values),
    )


async def _show_panel(bot, event, chat_id, target, *, actor_id, username=None,
                      logger=None):
    state = await service.inspect(bot, chat_id, target, username=username, logger=logger)
    if state.is_admin:
        await _emit_lines(event, MSG_ADMIN_TARGET, quote=True, logger=logger)
        return None
    _set_flow(chat_id, actor_id, target=state.peer, target_id=state.user_id,
              name=state.name, until=None)
    await _emit(event, build_user_panel(state), logger=logger)
    return state


# ---------------------------------------------------------------------------
# اعمال یک ردیف
# ---------------------------------------------------------------------------
def _group_locked(state, flags) -> bool:
    """آیا هر یک از پرچم‌های این ردیف در پیش‌فرضِ گروه بسته است؟"""
    return any(bool(getattr(state.group_rights, flag, False)) for flag in flags)


async def _emit_locked(event, label, *, logger=None):
    await _emit_lines(
        event, [MSG_GROUP_LOCKED[0].format(label=texts.clean_label(label))],
        quote=True, logger=logger,
    )


async def _apply_row(bot, event, chat_id, flow, row, state_on, *, actor_id,
                     logger=None):
    label, flags, scope = row
    state = await service.inspect(bot, chat_id, flow["target"], logger=logger)

    # اگر گروه خودش این مورد را بسته باشد، «روشن» کردنِ فردی بی‌اثر است.
    if state_on and _group_locked(state, flags):
        await _emit_locked(event, label, logger=logger)
        return True

    restrict = {flag: (not state_on) for flag in flags}
    try:
        result = await service.apply_user_flags(
            bot, chat_id, state.peer, restrict, until_date=flow.get("until"),
            logger=logger,
        )
    except service.TargetIsAdminError:
        await _emit_lines(event, MSG_ADMIN_TARGET, quote=True, logger=logger)
        return True
    except service.NotSupergroupError:
        await _emit_lines(event, MSG_NOT_SUPERGROUP, quote=True, logger=logger)
        return True
    except service.MemberRightsError as error:
        await _emit_lines(event, (f"⛔️ انجام نشد: {error}",), quote=True, logger=logger)
        return True
    except Exception as error:  # noqa: BLE001
        if logger is not None:
            logger.log_error(
                f"MEMBER RIGHTS APPLY FAILED chat={chat_id} label={label} "
                f"error={error!r}"
            )
        await _emit_lines(event, ("⛔️ انجام نشد؛ تغییر اختیارات با خطا برگشت.",),
                          quote=True, logger=logger)
        return True

    # RPC بدونِ خطا برگشت ⇒ تغییر انجام شده است. خواندنِ بلافاصلهٔ بعد از نوشتن
    # در سروش می‌تواند مقدارِ کش‌شدهٔ قبلی را بدهد؛ پس «هشدارِ عدم تأیید» به
    # کاربر نشان داده نمی‌شود و پنل با همان تغییری که اعمال شد هم‌تراز می‌شود.
    applied = dict(getattr(result.get("state"), "allowed", None) or state.allowed)
    for flag, restricted in restrict.items():
        # محدودیتِ فردی فقط می‌تواند ببندد؛ اگر گروه باز است، «روشن» یعنی باز.
        applied[flag] = (not restricted) and not bool(
            getattr(state.group_rights, flag, False))

    if not result.get("ok") and logger is not None:
        logger.log_info(
            f"MEMBER RIGHTS SOFT MISMATCH chat={chat_id} label={label} "
            f"mismatch={result.get('mismatch')}"
        )

    await _emit(event, texts.toggle_result(label, state_on), logger=logger)
    refreshed = result.get("state") or state
    if scope == "group":
        await _emit(event, texts.media_panel(applied), logger=logger)
    else:
        await _emit(event, build_user_panel(refreshed, applied), logger=logger)
    _set_flow(chat_id, actor_id, target=refreshed.peer,
              target_id=refreshed.user_id, name=refreshed.name,
              until=flow.get("until"))
    return True


async def _handle_flow_message(bot, event, chat_id, user_id, normalized, flow,
                               *, logger=None):
    actor_id = user_id
    row = texts.find_row(normalized)
    state_on = texts.parse_state(normalized)

    if normalized in {"رسانه ها", "رسانهها", "رسانه"}:
        state = await service.inspect(bot, chat_id, flow["target"], logger=logger)
        await _emit(event, texts.media_panel(state.allowed), logger=logger)
        return True

    if row is None:
        return False

    label, flags, scope = row
    state = await service.inspect(bot, chat_id, flow["target"], logger=logger)

    if state_on is None:
        # «ارسال رسانه» و ردیف‌های رسانه‌ای: به‌جای پرسشِ روشن/خاموش، فهرستِ
        # رسانه‌ها (قالب ۱) نشان داده می‌شود تا خودِ آیتم انتخاب شود.
        if scope == "group" or label == texts.USER_MEDIA_LABEL:
            # وضعیتِ مؤثرِ همین کاربر (گروه ∧ محدودیتِ فردی) — نه فقط گروه؛
            # وگرنه محدودیتی که ادمین دستی روی کاربر گذاشته دیده نمی‌شود.
            await _emit(event, texts.media_panel(state.allowed), logger=logger)
            return True
        if _group_locked(state, flags):
            await _emit_locked(event, label, logger=logger)
            return True
        current_on = all(bool(state.allowed.get(flag, True)) for flag in flags)
        await _emit(event, texts.toggle_prompt(label, current_on), logger=logger)
        return True

    return await _apply_row(bot, event, chat_id, flow, row, state_on,
                            actor_id=actor_id, logger=logger)


# ---------------------------------------------------------------------------
# ورودیِ اصلی
# ---------------------------------------------------------------------------
async def handle(bot, event, chat_id, user_id, text, sender=None, logger=None) -> bool:
    if getattr(event, "is_private", False):
        return False

    normalized = normalize(text)
    if not normalized:
        return False

    flow = _get_flow(chat_id, user_id)

    # ۱) خودِ فرمان
    if is_command(normalized):
        if not _has_permission(chat_id, user_id, sender):
            await _emit_lines(event, MSG_NO_PERMISSION, quote=True, logger=logger)
            return True

        rest = normalized[len(COMMAND):].strip()
        target, username, remain = _target_from_text(rest)
        if target is None:
            target = await _reply_target(bot, event, chat_id, logger=logger)
            if target is None:
                await _emit_lines(event, MSG_USAGE, quote=True, logger=logger)
                return True

        try:
            await _show_panel(bot, event, chat_id, target, actor_id=user_id,
                              username=username, logger=logger)
        except service.TargetNotFoundError:
            await _emit_lines(event, MSG_NOT_FOUND, quote=True, logger=logger)
        except service.NotSupergroupError:
            await _emit_lines(event, MSG_NOT_SUPERGROUP, quote=True, logger=logger)
        except service.MemberRightsError as error:
            await _emit_lines(event, (f"⛔️ {error}",), quote=True, logger=logger)

        if remain:
            flow = _get_flow(chat_id, user_id)
            if flow is not None:
                await _handle_flow_message(bot, event, chat_id, user_id, remain,
                                           flow, logger=logger)
        return True

    # ۲) ادامهٔ گفت‌وگو
    if flow is None:
        return False

    if normalized in {"انصراف", "لغو", "انصراف اختیارات", "لغو اختیارات"}:
        clear_flow(chat_id, user_id)
        await _emit_lines(event, MSG_CANCELLED, quote=True, logger=logger)
        return True

    return await _handle_flow_message(bot, event, chat_id, user_id, normalized,
                                      flow, logger=logger)
