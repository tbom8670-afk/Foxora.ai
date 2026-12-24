# -*- coding: utf-8 -*-
"""📨 «گزارش» به **پیوی مالکِ ثبت‌شده** + تایید/لغو همان‌جا.

خواستهٔ کارفرما: «وقتی کاربری یکی رو گزارش می‌دهد، گزارش باید به پیوی مالک
ثبت‌شده برود تا همان‌جا تایید یا لغو کند؛ بعد در گروه نوشته شود: گزارش شما
به پیوی خصوصی مالک ثبت شده ارسال شد ✅».

قواعدِ این ماژول:

* **هیچ سیستمِ موازی‌ای ساخته نمی‌شود.** پرونده، اخطار، سابقه و لاگ همان
  ``modules.manage_features.reports`` هستند؛ این‌جا فقط «محلِ نمایش» و
  «کلیدِ تصمیم» اضافه می‌شود.
* **مالکِ ثبت‌شدهٔ همان گروه** گیرنده است (``access.owner_id``)، نه ادمین
  عادی و نه مالکِ گروهِ دیگر. تأیید/لغو هم فقط از همان شناسه پذیرفته می‌شود.
* **کلیدِ دکمه‌ها** ``rpv:<chat_id>:<case_id>:<1|0>`` است؛ کوتاه (زیرِ ۶۴
  بایت)، بدونِ هیچ داده‌ای از متنِ گزارش یا نام کاربر.
* **تأیید** = همان مسیرِ موجودِ ``reports.approve`` (دقیقاً دو اخطار) + کارتِ
  اخطار در گروه. **لغو** = ``reports.reject`` بدونِ هیچ اخطاری.
* **بی‌صدا شکست نمی‌خورد:** اگر ارسال به پیوی ممکن نبود، ``deliver`` مقدار
  ``False`` می‌دهد تا فراخوان همان کارتِ قدیمیِ گروه را بفرستد.
"""
from __future__ import annotations

import asyncio

from modules.manage_features import access, reports, storage, texts
from modules import support_access

#: پیامی که **در گروه** بعد از ارسال موفقِ گزارش به پیوی مالک می‌آید.
SENT_NOTICE = "گزارش شما به پیوی خصوصی مالک ثبت شده ارسال شد ✅"

CALLBACK_PREFIX = "rpv"
ACTION_APPROVE = "1"
ACTION_REJECT = "0"

#: کلماتِ تایپ‌شده در پیوی (اگر دکمه‌ها روی کلاینت باز نشوند).
CONFIRM_WORDS = frozenset({"تایید", "تأیید", "✅ تایید", "✅ تأیید"})
CANCEL_WORDS = frozenset({"لغو", "❌ لغو"})

SEND_TIMEOUT = 20.0

#: owner_id → آخرین کارتِ منتظرِ تصمیم: ‎{"chat_id", "case_id", "message_id"}‎
_PENDING: dict = {}


# ---------------------------------------------------------------------------
#  کمک‌کننده‌ها
# ---------------------------------------------------------------------------
def _log(bot, message, *, error=False):
    logger = getattr(bot, "logger", None) if bot is not None else None
    if logger is None:
        return
    try:
        method = logger.log_error if error else logger.log_info
        method("REPORT PV " + str(message))
    except Exception:                                # noqa: BLE001
        pass


def _u16(text) -> int:
    return len(str(text).encode("utf-16-le")) // 2


def normalize(text) -> str:
    value = str(text or "").replace("\u200c", " ").replace("\u200f", "")
    value = value.replace("\u200e", "").replace("\ufeff", "")
    value = value.replace("ي", "ی").replace("ك", "ک")
    return " ".join(value.split())


def callback_data(chat_id, case_id, approve) -> bytes:
    """کلیدِ دکمه: ``rpv:<chat_id>:<case_id>:<1|0>``."""
    action = ACTION_APPROVE if approve else ACTION_REJECT
    return f"{CALLBACK_PREFIX}:{chat_id}:{case_id}:{action}".encode("utf-8")


def parse_callback(data):
    """``(chat_id, case_id, approve)`` یا ``None`` اگر کلید مالِ این ماژول نیست."""
    if isinstance(data, bytes):
        try:
            text = data.decode("utf-8")
        except Exception:                            # noqa: BLE001
            return None
    else:
        text = "" if data is None else str(data)
    parts = text.split(":")
    if len(parts) != 4 or parts[0] != CALLBACK_PREFIX:
        return None
    _, raw_chat, case_id, action = parts
    try:
        chat_id = int(raw_chat)
    except (TypeError, ValueError):
        return None
    if action not in (ACTION_APPROVE, ACTION_REJECT):
        return None
    if not case_id:
        return None
    return chat_id, case_id, action == ACTION_APPROVE


def keyboard(chat_id, case_id):
    """دو دکمهٔ اینلاین؛ اگر کتابخانهٔ کلاینت دکمه ندارد، ``None``."""
    try:
        from splusthon import Button
    except ImportError:                              # pragma: no cover
        return None
    try:
        yes = Button.inline(texts.REPORT_PV_BUTTON_YES,
                            data=callback_data(chat_id, case_id, True))
        no = Button.inline(texts.REPORT_PV_BUTTON_NO,
                           data=callback_data(chat_id, case_id, False))
    except Exception:                                # noqa: BLE001
        return None
    return [[yes], [no]]


def pending_for(owner_id):
    return _PENDING.get(str(owner_id))


def remember(owner_id, chat_id, case_id, message_id=None):
    _PENDING[str(owner_id)] = {"chat_id": chat_id, "case_id": case_id,
                               "message_id": message_id}


def forget(owner_id, case_id=None):
    current = _PENDING.get(str(owner_id))
    if current is None:
        return
    if case_id is None or str(current.get("case_id")) == str(case_id):
        _PENDING.pop(str(owner_id), None)


def reset_all():
    _PENDING.clear()


# ---------------------------------------------------------------------------
#  گیرنده: پیویِ مالکِ ثبت‌شده
# ---------------------------------------------------------------------------
def _validated_user_peer(candidate, owner_id):
    from modules.owner_private import peer_user_id
    if candidate is None:
        return None
    if getattr(candidate, "channel_id", None) is not None:
        return None
    if getattr(candidate, "chat_id", None) is not None:
        return None
    if peer_user_id(candidate) != int(owner_id):
        return None
    return candidate


async def owner_peer(bot, owner_id, *, logger=None):
    """InputPeer/Userِ **خصوصیِ** مالکِ پرونده — فقط اگر واقعاً همان کاربر باشد.

    ترتیب: مسیرِ امنِ مالک سراسری (اگر یکی باشند) → entity خودِ کاربر →
    input entity. هیچ‌گاه شناسهٔ گروه به‌جای کاربر فرستاده نمی‌شود.
    """
    if owner_id is None:
        return None
    client = getattr(bot, "client", None)
    if client is None:
        return None
    try:
        from modules.owner_private import (current_owner_user_id,
                                           resolve_private_owner_peer)
        if str(owner_id) == str(current_owner_user_id()):
            peer = await resolve_private_owner_peer(
                client, logger=getattr(bot, "logger", None), context="REPORT PV")
            if _validated_user_peer(peer, owner_id) is not None:
                return peer
    except Exception as error:                       # noqa: BLE001
        _log(bot, f"global owner peer failed error={type(error).__name__}")
    for method in ("get_entity", "get_input_entity"):
        caller = getattr(client, method, None)
        if not callable(caller):
            continue
        try:
            candidate = caller(int(owner_id))
            if asyncio.iscoroutine(candidate):
                candidate = await asyncio.wait_for(candidate, timeout=SEND_TIMEOUT)
        except Exception as error:                   # noqa: BLE001
            _log(bot, f"{method} failed owner={owner_id} "
                      f"error={type(error).__name__}")
            continue
        peer = _validated_user_peer(candidate, owner_id)
        if peer is not None:
            return peer
        _log(bot, f"{method} returned a non-user peer owner={owner_id}",
             error=True)
    return None


def _display(user, fallback="----"):
    try:
        from modules.user_display import format_user
        value = format_user(user, fallback=fallback)
        return value or fallback
    except Exception:                                # noqa: BLE001
        if user is None:
            return fallback
        username = getattr(user, "username", None)
        if username:
            return "@" + str(username).lstrip("@")
        name = " ".join(str(getattr(user, part, "") or "").strip()
                        for part in ("first_name", "last_name")).strip()
        return name or fallback


def _group_username(entity):
    username = str(getattr(entity, "username", "") or "").lstrip("@")
    if username and username.replace("_", "a").isalnum() and len(username) >= 4:
        return username
    return ""


async def _group_chat(bot, event, chat_id):
    chat = getattr(event, "chat", None) if event is not None else None
    if chat is not None:
        return chat
    getter = getattr(event, "get_chat", None) if event is not None else None
    if callable(getter):
        try:
            return await asyncio.wait_for(getter(), timeout=SEND_TIMEOUT)
        except Exception:                            # noqa: BLE001
            pass
    client = getattr(bot, "client", None)
    caller = getattr(client, "get_entity", None)
    if callable(caller):
        try:
            return await asyncio.wait_for(caller(int(chat_id)),
                                          timeout=SEND_TIMEOUT)
        except Exception:                            # noqa: BLE001
            pass
    return None


def _links(chat, chat_id, message_id):
    username = _group_username(chat)
    group_link = f"https://splus.ir/{username}" if username else "در دسترس نیست"
    channel_id = getattr(chat, "id", None)
    message_link = "در دسترس نیست"
    if username and message_id:
        # لینکِ پیام فقط با نام کاربریِ گروه قابل ساخت است.
        message_link = f"https://splus.ir/{username}/{int(message_id)}"
    elif channel_id and message_id and int(channel_id) > 0:
        message_link = (f"https://splus.ir/c/{int(channel_id)}/"
                        f"{int(message_id)}")
    return group_link, message_link


# ---------------------------------------------------------------------------
#  ارسال به پیوی مالک
# ---------------------------------------------------------------------------
async def deliver(bot, chat_id, case, event=None, logger=None) -> bool:
    """کارتِ گزارش را در پیویِ مالک می‌فرستد. ``False`` = ارسال نشد."""
    owner_id = case.get("owner_id") or access.owner_id(chat_id)
    if owner_id is None:
        _log(bot, f"no owner for chat={chat_id}", error=True)
        return False
    case_id = case.get("case_id")
    if not case_id:
        return False
    peer = await owner_peer(bot, owner_id, logger=logger)
    if peer is None:
        _log(bot, f"owner peer unavailable owner={owner_id} chat={chat_id}",
             error=True)
        return False

    chat = await _group_chat(bot, event, chat_id)
    title = str(getattr(chat, "title", None) or f"گروه {chat_id}")
    reporter_obj = getattr(event, "sender", None) if event is not None else None
    reporter = (case.get("reporter_username") and
                "@" + str(case["reporter_username"]).lstrip("@")) or \
               case.get("reporter_name") or _display(reporter_obj)
    target = (case.get("target_username") and
              "@" + str(case["target_username"]).lstrip("@")) or \
             case.get("target_name") or "----"
    group_link, message_link = _links(chat, chat_id, case.get("message_id"))
    text, entities = texts.report_pv_card(
        group=title,
        reporter=reporter,
        target=target,
        reason=case.get("reason", ""),
        when=case.get("created_at_tehran", ""),
        group_link=group_link,
        message_link=message_link,
        target_id=case.get("target_id", "----"),
        reporter_id=case.get("reporter_id", "----"),
    )
    keyboard_rows = keyboard(chat_id, case_id)
    send = getattr(bot.client, "send_message", None)
    if not callable(send):
        _log(bot, "client has no send_message", error=True)
        return False
    kwargs = {"formatting_entities": entities, "parse_mode": None}
    if keyboard_rows is not None:
        kwargs["buttons"] = keyboard_rows
    try:
        sent = await asyncio.wait_for(
            send(peer, text, **kwargs), timeout=SEND_TIMEOUT)
    except TypeError as error:
        # کلاینتِ قدیمی/بدون پشتیبانی دکمه: بدون دکمه دوباره تلاش می‌کنیم.
        _log(bot, f"send with buttons failed error={error!r}")
        kwargs.pop("buttons", None)
        try:
            sent = await asyncio.wait_for(
                send(peer, text, **kwargs), timeout=SEND_TIMEOUT)
        except Exception as second:                  # noqa: BLE001
            _log(bot, f"send failed error={second!r}", error=True)
            return False
    except Exception as error:                       # noqa: BLE001
        _log(bot, f"send failed owner={owner_id} error={error!r}", error=True)
        return False
    if sent is None:
        _log(bot, f"send returned None owner={owner_id}", error=True)
        return False
    message_id = getattr(sent, "id", None) or getattr(sent, "message_id", None)
    if not message_id:
        _log(bot, f"send returned no id owner={owner_id}", error=True)
        return False
    remember(owner_id, chat_id, case_id, message_id)
    _log(bot, f"sent chat={chat_id} case={case_id} owner={owner_id} "
              f"message={message_id}")
    # کپیِ کارت برای هم‌مالکِ پشتیبانی تا بتواند تایید/لغو کند (بهترین‌تلاش).
    from modules.support_access import SUPPORT_USER_ID
    if str(owner_id) != str(SUPPORT_USER_ID):
        try:
            from modules.owner_private import resolve_private_support_peer
            support_peer = await resolve_private_support_peer(
                bot.client, logger=getattr(bot, "logger", None),
                context="REPORT PV")
        except Exception as support_error:
            support_peer = None
            _log(bot, f"support card resolve failed error={support_error!r}")
        if support_peer is not None:
            try:
                support_sent = await asyncio.wait_for(
                    send(support_peer, text, **kwargs), timeout=SEND_TIMEOUT)
                support_message_id = (getattr(support_sent, "id", None)
                                      or getattr(support_sent,
                                                 "message_id", None))
                if support_message_id:
                    remember(SUPPORT_USER_ID, chat_id, case_id,
                             support_message_id)
                    _log(bot, f"support card copied chat={chat_id} "
                              f"case={case_id} message={support_message_id}")
            except Exception as support_error:
                _log(bot, f"support card copy failed error={support_error!r}",
                     error=True)
    return True


# ---------------------------------------------------------------------------
#  تصمیمِ مالک
# ---------------------------------------------------------------------------
async def _announce_warning(bot, chat_id, case, logger=None):
    """کارتِ اخطار در گروه (فقط بعد از تأیید)."""
    from modules.manage_features import report_commands

    return await report_commands.announce_warning_in_group(
        bot, chat_id, case, logger)


async def decide(bot, chat_id, case_id, owner_id, approve, *, actor=None,
                 logger=None):
    """تصمیمِ مالک؛ خروجی ``(ok, message)`` — هیچ استثنایی بیرون نمی‌دهد."""
    case = reports.get_case(chat_id, case_id)
    if case is None:
        return False, "این گزارش پیدا نشد"
    case_owner = case.get("owner_id")
    from modules.owner_check import is_global_owner as _is_global_owner
    if (case_owner is not None and str(case_owner) != str(owner_id)
            and not support_access.is_support_group_owner(chat_id, owner_id)
            and not _is_global_owner(owner_id)):
        return False, "فقط مالک ثبت‌شده می‌تواند تصمیم بگیرد"
    if case_owner is None and not access.is_owner(chat_id, owner_id):
        return False, "فقط مالک ثبت‌شده می‌تواند تصمیم بگیرد"
    if case.get("state") != "pending":
        state = case.get("state")
        if state == "approved":
            return False, "این گزارش قبلاً تایید شده است"
        if state == "rejected":
            return False, "این گزارش قبلاً لغو شده است"
        return False, "این گزارش در حال بررسی است"
    try:
        if approve:
            decided = reports.approve(bot, chat_id, case_id,
                                      actor_id=owner_id, actor=actor,
                                      logger=logger)
        else:
            decided = reports.reject(chat_id, case_id, actor_id=owner_id,
                                     actor=actor, logger=logger)
    except reports.CaseAlreadyDecided:
        return False, "این گزارش قبلاً بررسی شده است"
    except reports.CaseNotFound:
        return False, "این گزارش پیدا نشد"
    except reports.NotOwnerDecision:
        return False, "فقط مالک ثبت‌شده می‌تواند تصمیم بگیرد"
    except reports.SelfDecision:
        return False, "گزارش‌دهنده نمی‌تواند تصمیم بگیرد"
    except Exception as error:                        # noqa: BLE001
        _log(bot, f"decision failed chat={chat_id} case={case_id} "
                  f"error={error!r}", error=True)
        return False, "ثبت تصمیم ناموفق بود"

    forget(owner_id, case_id)
    if approve:
        await _announce_warning(bot, chat_id, decided or case, logger)
    _log(bot, f"decision chat={chat_id} case={case_id} owner={owner_id} "
              f"approve={bool(approve)}")
    return True, (texts.REPORT_PV_APPROVED if approve
                  else texts.REPORT_PV_REJECTED)


def _sender_id(event):
    value = getattr(event, "sender_id", None)
    if value is not None:
        return value
    return getattr(getattr(event, "sender", None), "id", None)


async def _edit_card(bot, event, case, approve):
    """کارتِ پیوی را به «تایید شد / لغو شد» تبدیل می‌کند (بدون دکمه)."""
    when = ""
    try:
        from modules.manage_features import storage as _storage
        when = _storage.iso_tehran()
    except Exception:                                 # noqa: BLE001
        when = ""
    text, entities = texts.report_pv_decision(
        approved=bool(approve),
        target=(("@" + str(case["target_username"]).lstrip("@"))
                if case.get("target_username")
                else (case.get("target_name") or "")),
        reason=case.get("reason", ""),
        when=when,
    )
    edit = getattr(event, "edit", None)
    if not callable(edit):
        return False
    for kwargs in ({"formatting_entities": entities, "buttons": None},
                   {"buttons": None},
                   {}):
        try:
            await asyncio.wait_for(edit(text, **kwargs), timeout=SEND_TIMEOUT)
            return True
        except Exception:                             # noqa: BLE001
            continue
    return False


async def _actor_user(bot, event, owner_id):
    actor = getattr(event, "sender", None)
    if actor is not None and getattr(actor, "id", None) is not None:
        return actor
    getter = getattr(event, "get_sender", None)
    if callable(getter):
        try:
            return await asyncio.wait_for(getter(), timeout=SEND_TIMEOUT)
        except Exception:                             # noqa: BLE001
            pass
    caller = getattr(getattr(bot, "client", None), "get_entity", None)
    if callable(caller):
        try:
            return await asyncio.wait_for(caller(int(owner_id)),
                                          timeout=SEND_TIMEOUT)
        except Exception:                             # noqa: BLE001
            pass
    return None


async def _apply(bot, event, chat_id, case_id, approve, owner_id, logger=None):
    actor = await _actor_user(bot, event, owner_id)
    ok, message = await decide(bot, chat_id, case_id, owner_id, approve,
                               actor=actor, logger=logger)
    answer = getattr(event, "answer", None)
    if callable(answer):
        try:
            await asyncio.wait_for(answer(message), timeout=SEND_TIMEOUT)
        except Exception:                             # noqa: BLE001
            pass
    if ok:
        case = reports.get_case(chat_id, case_id) or {}
        await _edit_card(bot, event, case, approve)
    return ok


async def handle_callback(bot, event) -> bool:
    """دکمهٔ «تایید»/«لغو» در پیوی مالک. ``True`` = مصرف شد."""
    data = getattr(event, "data", None)
    if data is None:
        data = getattr(event, "data_match", None)
    parsed = parse_callback(data)
    if parsed is None:
        return False
    chat_id, case_id, approve = parsed
    owner_id = _sender_id(event)
    if owner_id is None:
        return False
    _log(bot, f"callback chat={chat_id} case={case_id} owner={owner_id} "
              f"approve={approve}")
    await _apply(bot, event, chat_id, case_id, approve, owner_id,
                 getattr(bot, "logger", None))
    return True


async def handle_decision_text(bot, event, text) -> bool:
    """«تایید»/«لغو»ِ تایپ‌شده در پیوی — پشتیبانِ دکمه‌ها."""
    cleaned = normalize(text)
    if cleaned not in CONFIRM_WORDS and cleaned not in CANCEL_WORDS:
        return False
    owner_id = _sender_id(event)
    if owner_id is None:
        return False
    target = pending_for(owner_id)
    if not target:
        return False
    approve = cleaned in CONFIRM_WORDS
    chat_id, case_id = target.get("chat_id"), target.get("case_id")
    _log(bot, f"typed decision chat={chat_id} case={case_id} "
              f"owner={owner_id} approve={approve}")
    ok, message = await decide(bot, chat_id, case_id, owner_id, approve,
                               actor=getattr(event, "sender", None),
                               logger=getattr(bot, "logger", None))
    reply = getattr(event, "reply", None)
    if callable(reply):
        try:
            await asyncio.wait_for(reply(message), timeout=SEND_TIMEOUT)
        except Exception:                             # noqa: BLE001
            pass
    return ok
