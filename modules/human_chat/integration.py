"""اتصال موتور گفت‌وگوی انسانی روباه به هستهٔ ربات.

این ماژول **تنها** نقطهٔ تماس با ``handlers/message_handler.py`` است و عمداً
همهٔ منطق را در خودش نگه می‌دارد تا تغییر فایل ۱۲٬۷۰۰ خطی حداقل باشد:

* ``handle_control(...)``  — دستورهای مالک (روشن/خاموش/مجوز/لغو مجوز)
* ``offer_conversation(...)`` — پیشنهاد پیام کاربر مجاز به موتور گفتگو

هر دو تابع «fail-safe» هستند: هر خطایی داخل آن‌ها گرفته و لاگ می‌شود و مسیر
عادی ربات دست‌نخورده ادامه پیدا می‌کند.
"""
from __future__ import annotations

import asyncio as _asyncio

import logging
import re
import time

from . import (access, config, engine as engine_module, formats, reporting, texts,
               threads)

_LOG = logging.getLogger(__name__)

GRANT_WORD = "fox"
REVOKE_WORD = "لغو fox"
REPORT_TEST_COMMANDS = (
    "هوش روباه تست گزارش",
    "تست گزارش هوش روباه",
)
STATUS_COMMANDS = (
    "هوش روباه وضعیت",
    "وضعیت هوش روباه",
    "هوش روباه چرا کار نمیکنه",
    "هوش روباه چرا کار نمی کند",
)
ON_COMMAND = "هوش روباه روشن"
OFF_COMMAND = "هوش روباه خاموش"

_ZWNJ = "\u200c"
_USERNAME_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{2,63})$")
_NUMERIC_RE = re.compile(r"^[0-9]{3,20}$")
_LINK_RE = re.compile(r"(https?://|t\.me/|@[A-Za-z0-9_]{4,}\b|www\.)", re.IGNORECASE)

_READ_TIMEOUT = 15.0


# ---------------------------------------------------------------------------
# کمکی‌های متن/هویت
# ---------------------------------------------------------------------------
def normalize_command(text: str) -> str:
    """یکسان‌سازی متن دستور (نیم‌فاصله، ي/ك، فاصله‌های تکراری، حروف بزرگ)."""
    value = str(text or "")
    for source, target in (
        (_ZWNJ, " "), ("\u200f", ""), ("\u200e", ""), ("\ufeff", ""),
        ("ي", "ی"), ("ك", "ک"), ("\u0640", ""),
    ):
        value = value.replace(source, target)
    value = " ".join(value.split())
    return value.strip()


def _command_key(text: str) -> str:
    """کلید مقایسهٔ دستور: حذف فاصله‌های اضافی و یکسان‌سازی لاتین."""
    return normalize_command(text).lower()


def parse_command(text: str):
    """تشخیص نوع دستور. خروجی: ``(kind, argument)`` یا ``(None, None)``."""
    raw = normalize_command(text)
    key = _command_key(text)
    if key == _command_key(ON_COMMAND):
        return "on", None
    if key == _command_key(OFF_COMMAND):
        return "off", None
    for probe in REPORT_TEST_COMMANDS:
        if key == _command_key(probe):
            return "report_test", None
    for probe in STATUS_COMMANDS:
        if key == _command_key(probe):
            return "status", None
    if key == GRANT_WORD:
        return "grant", None
    if key.startswith(GRANT_WORD + " "):
        return "grant", raw[len(GRANT_WORD):].strip()
    if key == _command_key(REVOKE_WORD):
        return "revoke", None
    if key.startswith(_command_key(REVOKE_WORD) + " "):
        return "revoke", raw[len(REVOKE_WORD):].strip()
    return None, None


def _actor_id(event, sender=None):
    for candidate in (
        getattr(sender, "id", None),
        getattr(event, "sender_id", None),
        getattr(getattr(event, "sender", None), "id", None),
    ):
        try:
            value = int(candidate)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return None


def _actor_username(event, sender=None):
    for candidate in (
        getattr(sender, "username", None),
        getattr(getattr(event, "sender", None), "username", None),
    ):
        if candidate:
            return str(candidate).lstrip("@")
    return None


def is_private_event(event, override=None) -> bool:
    """تشخیص مطمئن چت خصوصی.

    پروژه در چند جا مستند کرده که SPlusthon گاهی پیوی را ``is_private=False``
    گزارش می‌کند؛ پس علاوه بر همان فلگ، از هلپرهای موجودِ خود پروژه
    (``handlers.private_handler`` و ``handlers.owner_photo_test``) هم استفاده
    می‌شود. قانون موتور صریح است: **هیچ پیام خصوصی وارد پردازش نمی‌شود.**
    """
    if override is not None:
        return bool(override)
    if bool(getattr(event, "is_private", False)):
        return True
    for module_name, function_name in (
        ("handlers.private_handler", "is_private_event"),
        ("handlers.owner_photo_test", "is_private_chat"),
    ):
        try:
            module = __import__(module_name, fromlist=[function_name])
            checker = getattr(module, function_name, None)
            if callable(checker) and checker(event):
                return True
        except Exception:
            continue
    return False


def _message_text(event) -> str:
    message = getattr(event, "message", None)
    if message is None:
        return ""
    return (
        getattr(message, "message", None)
        or getattr(message, "caption", None)
        or ""
    )


async def _replied_message(bot, event):
    """پیام ریپلای‌شده (اگر وجود داشته باشد)."""
    reply_to = getattr(event, "reply_to", None)
    message_id = getattr(reply_to, "reply_to_msg_id", None) or getattr(
        event, "reply_to_msg_id", None
    )
    if not message_id:
        return None
    getter = getattr(event, "get_reply_message", None)
    if callable(getter):
        try:
            found = await getter()
            if found is not None:
                return found
        except Exception:
            pass
    chat_id = getattr(event, "chat_id", None)
    try:
        client = getattr(bot, "client", None)
        if client is not None and chat_id is not None:
            found = await bot.client.get_messages(chat_id, ids=message_id)
            if found is not None:
                return found
    except Exception:
        pass
    return None


def _sent_id(message):
    try:
        from modules.notice_cleanup import extract_sent_id

        return extract_sent_id(message)
    except Exception:
        return None


def _message_sender_id(message):
    try:
        return int(getattr(message, "sender_id", None) or 0) or None
    except (TypeError, ValueError):
        return None


async def _label_for_user(bot, chat_id, user_id, sender=None) -> str:
    """برچسب ``@username`` برای قالب؛ اگر نبود، نام نمایشی یا شناسه."""
    username = getattr(sender, "username", None) if sender is not None else None
    if not username:
        try:
            from economy import directory

            username = directory.username_of(chat_id, user_id)
        except Exception:
            username = None
    if not username:
        try:
            client = getattr(bot, "client", None)
            if client is not None:
                entity = await client.get_entity(int(user_id))
                username = getattr(entity, "username", None)
        except Exception:
            username = None
    if username:
        return f"@{str(username).lstrip('@')}"
    display = " ".join(
        str(getattr(sender, "first_name", "") or "").split()
    ) if sender is not None else ""
    return display or str(user_id)


async def _resolve_username(bot, chat_id, username: str):
    """یوزرنیم → شناسهٔ عددی. خروجی: ``(user_id, label)`` یا ``None``."""
    match = _USERNAME_RE.match(str(username or "").strip())
    if not match:
        return None
    name = match.group(1)
    # ۱) دفترچهٔ یوزرنیم همین گروه (منبع اصلی پروژه)
    try:
        from economy import directory

        found = directory.lookup(chat_id, name)
        if found:
            return int(found), f"@{name}"
    except Exception:
        pass
    # ۲) نقشهٔ کاربران پروژه
    try:
        from modules.user_map import find_user

        _group, user_id = find_user(name)
        if user_id:
            return int(user_id), f"@{name}"
    except Exception:
        pass
    # ۳) پرس‌وجوی زنده از پلتفرم (فقط برای دستور مالک؛ نادر است)
    try:
        client = getattr(bot, "client", None)
        if client is not None:
            import asyncio

            entity = await asyncio.wait_for(
                client.get_entity("@" + name), timeout=_READ_TIMEOUT
            )
            entity_id = getattr(entity, "id", None)
            live_name = str(getattr(entity, "username", "") or "").lower()
            if entity_id and live_name == name.lower():
                return int(entity_id), f"@{live_name}"
    except Exception:
        pass
    return None


async def _resolve_target(bot, event, chat_id, argument):
    """هدف دستور fox/لغو fox: ریپلای، یوزرنیم یا شناسهٔ عددی.

    خروجی: ``(user_id, label, error)``؛ ``error`` یکی از
    ``need_target`` / ``bad_username`` / ``unknown_username`` است.
    """
    if argument:
        token = str(argument).strip()
        if _NUMERIC_RE.match(token):
            return int(token), token, None
        resolved = await _resolve_username(bot, chat_id, token)
        if resolved is None:
            return None, None, ("bad_username" if not _USERNAME_RE.match(token)
                                else "unknown_username")
        return resolved[0], resolved[1], None

    replied = await _replied_message(bot, event)
    if replied is None:
        return None, None, "need_target"
    target_id = _message_sender_id(replied)
    if not target_id:
        return None, None, "need_target"
    label = await _label_for_user(
        bot, chat_id, target_id, sender=getattr(replied, "sender", None)
    )
    return target_id, label, None


# ---------------------------------------------------------------------------
# دستورهای مالک
# ---------------------------------------------------------------------------
def _group_title(event, chat_id) -> str:
    chat = getattr(event, "chat", None)
    title = getattr(chat, "title", None)
    if title:
        return str(title)
    try:
        from modules.group_storage import load_groups

        for key, value in (load_groups() or {}).items():
            if str(key) == str(chat_id) and isinstance(value, dict) and value.get("title"):
                return str(value["title"])
    except Exception:
        pass
    return "گروه"


async def _owner_display(bot, chat_id) -> str:
    """برچسب مالک ثبت‌شده برای ردیف «⏣ مالک ثبت شده».

    ترتیب: یوزرنیم ثبت‌شده در دفترچهٔ همین گروه → یوزرنیم زندهٔ پلتفرم →
    شناسهٔ عددی. هرگز به یوزرنیمِ نوشته‌شده در متن پیام اعتماد نمی‌شود.
    """
    owner_id = access.registered_group_owner(chat_id)
    if owner_id is None:
        return "ثبت نشده"
    try:
        from economy import directory

        username = directory.username_of(chat_id, owner_id)
    except Exception:
        username = None
    if not username:
        try:
            client = getattr(bot, "client", None)
            if client is not None:
                import asyncio

                entity = await asyncio.wait_for(
                    client.get_entity(int(owner_id)), timeout=_READ_TIMEOUT
                )
                username = getattr(entity, "username", None)
        except Exception:
            username = None
    if not username:
        try:
            from modules.owner_check import get_owner

            owner = get_owner() or {}
            if int(owner.get("user_id") or 0) == int(owner_id) and owner.get("username"):
                username = owner["username"]
        except Exception:
            username = None
    return f"@{str(username).lstrip('@')}" if username else str(owner_id)


def _now():
    try:
        from modules.time_utils import now_local

        return now_local()
    except Exception:  # pragma: no cover
        import datetime

        return datetime.datetime.now()


def _log(bot, message: str, error: bool = False) -> None:
    logger = getattr(bot, "logger", None)
    if logger is None:
        return
    try:
        if error:
            logger.log_error(message)
        else:
            logger.log_info(message)
    except Exception:
        pass


async def _send(event, bot, text: str) -> None:
    try:
        # هر بلوکِ «❝ … ❞» به‌صورتِ نقل‌قولِ واقعی (blockquote) فرستاده می‌شود
        await formats.reply_card(event, text)
    except Exception as error:  # noqa: BLE001
        _log(bot, f"FOX HUMAN CHAT SEND FAILED error={error!r}", error=True)
        reporting.report_soon(
            bot,
            chat_id=getattr(event, "chat_id", None),
            problem="send_failed",
            group=_group_title(event, getattr(event, "chat_id", None)),
            detail=repr(error),
        )


_EXPLAIN_LAST: dict = {}


def _explain_skip_soon(bot, event, chat_id, user_id, reason: str) -> None:
    """نسخهٔ غیرمنتظر (fire-and-forget) برای مسیرهای همگام."""
    try:
        loop = _asyncio.get_running_loop()
    except Exception:
        return
    try:
        loop.create_task(
            _explain_skip(bot, event, chat_id, user_id, reason),
            name=f"fox-skip:{chat_id}",
        )
    except Exception:
        pass


async def _explain_skip(bot, event, chat_id, user_id, reason: str) -> None:
    """اگر فرستنده مالکِ ثبت‌شده است، کوتاه بگوید چرا جواب ندادم.

    فقط برای مالک (نه کاربران عادی) و با فاصلهٔ زمانی، تا گروه شلوغ نشود و
    «کار نمی‌کند» به یک دلیلِ روشن تبدیل شود.
    """
    try:
        if not config.EXPLAIN_SKIPS or not reason:
            return
        if user_id is None or not access.is_owner_actor(chat_id, user_id):
            return
        moment = _now()
        key = (str(chat_id), str(user_id))
        if moment - float(_EXPLAIN_LAST.get(key, 0.0) or 0.0) < config.EXPLAIN_SKIPS_COOLDOWN:
            return
        _EXPLAIN_LAST[key] = moment
        if len(_EXPLAIN_LAST) > 1000:
            _EXPLAIN_LAST.clear()
        _log(bot, f"FOX HUMAN CHAT EXPLAIN chat_id={chat_id} reason={reason}")
        await _send(event, bot, texts.skip_card(reason))
    except Exception:  # noqa: BLE001 - هرگز مسیر پیام را نمی‌شکند
        pass


async def offer_incoming(bot, event, chat_id, user_id, sender, clean_text,
                         raw_text, **kwargs) -> bool:
    """لایهٔ async روی ``offer_conversation``.

    فقط یک کارِ اضافه دارد: اگر ریپلای روی پیامی باشد که **مالکش معلوم نیست**
    (بعضی کلاینت‌ها ``from_id`` را نمی‌فرستند)، همان یک‌بار پیامِ نقل‌شده با
    timeoutِ کوتاه خوانده می‌شود تا معلوم شود مالِ خودِ روباه است یا کاربرِ
    دیگر. نتیجه در حافظه کش می‌شود؛ پس برای هر پیام حداکثر یک lookup.
    """
    try:
        if (config.REPLY_ONLY and config.RESOLVE_QUOTED
                and config.feature_available() and access.engine_enabled(chat_id)
                and not is_private_event(event, kwargs.get("is_private"))
                and user_id is not None and access.is_allowed(chat_id, user_id)):
            state = threads.verdict(event, chat_id, bot=bot)
            if state is None:
                await _resolve_quoted(bot, event, chat_id)
    except Exception as error:  # noqa: BLE001 - هرگز مسیرِ پیام را نمی‌شکند
        _log(bot, f"FOX HUMAN CHAT RESOLVE FAILED error={error!r}", error=True)
        reporting.report_soon(
            bot, chat_id=chat_id, problem="resolve_failed",
            group=_group_title(event, chat_id), detail=repr(error),
        )
    return offer_conversation(
        bot, event, chat_id, user_id, sender, clean_text, raw_text, **kwargs
    )


async def _resolve_quoted(bot, event, chat_id) -> None:
    """کشفِ مالکِ پیامِ نقل‌شده، فقط برای حالتِ ناشناس و فقط یک‌بار."""
    reply_id = threads.replied_to_id(event)
    if reply_id is None:
        return
    getter = getattr(event, "get_reply_message", None)
    if not callable(getter):
        return
    quoted = None
    try:
        quoted = await _asyncio.wait_for(getter(), config.RESOLVE_QUOTED_TIMEOUT)
    except Exception:  # noqa: BLE001 - timeout/خطای شبکه: مثلِ قبل رفتار کن
        quoted = None
    own = threads.bot_id(bot, event)
    sender = threads.sender_id_of(quoted) if quoted is not None else None
    if sender is not None and own is not None and sender == own:
        threads.register_bot_message(chat_id, reply_id)
        _log(bot, f"FOX HUMAN CHAT QUOTE RESOLVED chat_id={chat_id} msg={reply_id} ours=1")
        return
    if sender is not None:
        threads.mark_not_ours(chat_id, reply_id)
        _log(bot, f"FOX HUMAN CHAT QUOTE RESOLVED chat_id={chat_id} msg={reply_id} ours=0")


def _status_text(bot, event, chat_id, actor_id) -> str:
    """چک‌لیستِ کاملِ شرط‌های لازم برای اینکه روباه جواب بدهد."""
    enabled = access.engine_enabled(chat_id)
    feature = config.feature_available()
    allowed = len(access.allowed_users(chat_id))
    user_allowed = access.is_allowed(chat_id, actor_id) if actor_id else False
    owner = access.owner_label(chat_id)
    bot_identifier = threads.bot_id(bot, event)
    storage_ok = _storage_ok()
    note = _status_note(enabled, feature, allowed, user_allowed, storage_ok)
    return texts.status_card(
        group=_group_title(event, chat_id),
        enabled=enabled,
        feature=feature,
        allowed=allowed,
        user_allowed=user_allowed,
        reply_only=config.REPLY_ONLY,
        owner=owner,
        bot_id=bot_identifier,
        storage_ok=storage_ok,
        note=note,
    )


def _status_note(enabled, feature, allowed, user_allowed, storage_ok) -> str:
    """یک جملهٔ ساده: مهم‌ترین دلیلِ «کار نمی‌کند» چیست."""
    if not feature:
        return "کلید سراسری خاموش است؛ در تنظیمات FOX_HUMAN_CHAT=1 کنید"
    if not storage_ok:
        return "فایل وضعیت قابل نوشتن نیست؛ پوشهٔ داده را بررسی کنید"
    if not enabled:
        return "روشن نیست؛ بنویسید: هوش روباه روشن"
    if allowed <= 0:
        return "هیچ کاربری مجاز نیست؛ روی پیام کاربر ریپلای بزنید و بنویسید: fox"
    if not user_allowed:
        return "شما مجاز نیستید؛ مالک باید روی پیام‌تان ریپلای کند و بنویسد: fox"
    return "همه‌چیز روشن است؛ فقط روی پیام روباه ریپلای بزنید"


def _storage_ok() -> bool:
    """آیا فایل وضعیت قابل نوشتن است؟ (بدون تغییرِ داده)"""
    try:
        from . import storage

        path = storage.state_store.path
        path.parent.mkdir(parents=True, exist_ok=True)
        probe = path.parent / ".write_probe"
        probe.write_text("1", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


async def handle_control(bot, event, chat_id, text, *, sender=None,
                         is_private=None) -> bool:
    """پردازش دستورهای مالک. خروجی ``True`` یعنی پیام مصرف شد."""
    if not config.feature_available():
        return False
    kind, argument = parse_command(text)
    if kind is None:
        return False

    actor_id = _actor_id(event, sender)
    if is_private_event(event, is_private):
        _log(bot, "FOX HUMAN CHAT CONTROL rejected reason=private")
        await _send(event, bot, texts.PV_BLOCKED)
        return True

    if actor_id is None or not access.is_owner_actor(chat_id, actor_id):
        # کاربر عادی یا ادمین: وضعیت عوض نمی‌شود، ولی *جواب* می‌گیرد که این
        # دستور مخصوصِ مالکِ ثبت‌شده است (به‌جای سکوتِ گیج‌کننده).
        _log(
            bot,
            f"FOX HUMAN CHAT CONTROL rejected reason=not_owner chat_id={chat_id} "
            f"user_id={actor_id} kind={kind}",
        )
        if config.NOTIFY_NON_OWNER:
            await _send(event, bot, texts.NOT_OWNER)
        # روشن/خاموش کردنِ موتور مالکِ همین گروه است و هیچ دستورِ دیگری با آن
        # هم‌نام نیست؛ پس پیام مصرف می‌شود تا دو پاسخِ متفاوت نیاید.
        # «fox» و «لغو fox» مصرف نمی‌شوند تا مسیر عادی/مدیریت دست‌نخورده بماند.
        return kind in {"on", "off"}

    moment = _now()
    group_title = _group_title(event, chat_id)
    owner_label = await _owner_display(bot, chat_id)

    if kind == "report_test":
        sent = await reporting.send_report(
            bot, chat_id=chat_id, problem="unknown",
            group=_group_title(event, chat_id),
            detail="این یک گزارشِ آزمایشی از طرف مالک است",
            force=True,
        )
        await _send(
            event, bot,
            "❝ ◾️ گزارش آزمایشی به پیوی شما فرستاده شد ❞"
            if sent else "❝ ◾️ ارسال گزارش ناموفق بود؛ لاگ ربات را ببینید ❞",
        )
        return True

    if kind == "status":
        await _send(event, bot, _status_text(bot, event, chat_id, actor_id))
        return True

    if kind == "on":
        changed = access.set_engine_enabled(
            chat_id, True, actor_id, _actor_username(event, sender)
        )
        _log(bot, f"FOX HUMAN CHAT ON chat_id={chat_id} by={actor_id} changed={changed}")
        if not access.engine_enabled(chat_id):
            # نوشتن روی دیسک شکست خورده (پوشهٔ فقط‌خواندنی/پر شده)
            _log(bot, f"FOX HUMAN CHAT ON SAVE FAILED chat_id={chat_id}", error=True)
            reporting.report_soon(
                bot, chat_id=chat_id, problem="storage_failed",
                group=_group_title(event, chat_id),
                detail="human_chat_state.json قابل نوشتن نیست",
            )
            await _send(event, bot, texts.SAVE_FAILED)
            return True
        if changed:
            # گرم‌کردن موتور در پس‌زمینه: اولین پیام کاربران دیگر هزینهٔ
            # import تنبل را نمی‌پردازد.
            try:
                from . import queue as _chat_queue

                _chat_queue.submit(
                    engine_module.get_engine().warmup, name="warmup"
                )
            except Exception:
                pass
            await _send(
                event, bot, texts.activation_card(group_title, owner_label, moment)
            )
        else:
            await _send(event, bot, "\n".join((texts.ALREADY_ON, texts.GUIDE_OFF)))
        return True

    if kind == "off":
        changed = access.set_engine_enabled(chat_id, False, actor_id)
        _log(bot, f"FOX HUMAN CHAT OFF chat_id={chat_id} by={actor_id} changed={changed}")
        if changed:
            await _send(
                event, bot, texts.deactivation_card(group_title, owner_label, moment)
            )
        else:
            await _send(event, bot, "\n".join((texts.ALREADY_OFF, texts.GUIDE_ON)))
        return True

    if kind == "grant":
        if not access.engine_enabled(chat_id):
            await _send(event, bot, texts.ENGINE_OFF_FIRST)
            return True
        target_id, label, error = await _resolve_target(bot, event, chat_id, argument)
        if error == "need_target":
            await _send(event, bot, texts.NEED_TARGET)
            return True
        if error == "bad_username":
            await _send(event, bot, texts.BAD_USERNAME)
            return True
        if error == "unknown_username":
            await _send(event, bot, texts.UNKNOWN_USERNAME)
            return True
        if target_id == actor_id or access.is_owner_actor(chat_id, target_id):
            await _send(event, bot, texts.SELF_TARGET)
            return True
        username = label.lstrip("@") if label and label.startswith("@") else None
        outcome = access.grant(chat_id, target_id, username, actor_id)
        _log(
            bot,
            f"FOX HUMAN CHAT GRANT chat_id={chat_id} target={target_id} "
            f"by={actor_id} outcome={outcome}",
        )
        if outcome == "granted":
            await _send(event, bot, texts.grant_card(label or str(target_id)))
        elif outcome == "already":
            await _send(event, bot, texts.ALREADY_GRANTED)
        else:
            await _send(event, bot, texts.BAD_USERNAME)
        return True

    if kind == "revoke":
        target_id, label, error = await _resolve_target(bot, event, chat_id, argument)
        if error == "need_target":
            await _send(event, bot, texts.NEED_TARGET)
            return True
        if error == "bad_username":
            await _send(event, bot, texts.BAD_USERNAME)
            return True
        if error == "unknown_username":
            await _send(event, bot, texts.UNKNOWN_USERNAME)
            return True
        outcome = access.revoke(chat_id, target_id)
        _log(
            bot,
            f"FOX HUMAN CHAT REVOKE chat_id={chat_id} target={target_id} "
            f"by={actor_id} outcome={outcome}",
        )
        if outcome == "revoked":
            await _send(event, bot, texts.revoke_card(label or str(target_id)))
        else:
            await _send(event, bot, texts.NOT_GRANTED)
        return True

    return False


# ---------------------------------------------------------------------------
# گفتگوی کاربران مجاز
# ---------------------------------------------------------------------------
def _looks_like_link(text: str) -> bool:
    return bool(_LINK_RE.search(str(text or "")))


def _is_forwarded(event) -> bool:
    message = getattr(event, "message", None)
    for attr in ("fwd_from", "forward", "fwd_from_id"):
        if getattr(message, attr, None) is not None:
            return True
    return bool(getattr(event, "fwd_from", None))


def offer_conversation(bot, event, chat_id, user_id, sender, clean_text,
                       raw_text, *, is_private=None, is_game_active=False,
                       schedule_reply=None) -> bool:
    """پیشنهاد پیام به موتور. خروجی ``True`` یعنی موتور پاسخ را به عهده گرفت."""
    try:
        if not config.feature_available():
            _explain_skip_soon(bot, event, chat_id, user_id, "feature_off")
            return False
        if is_private_event(event, is_private):
            return False
        if is_game_active:
            return False
        if not access.engine_enabled(chat_id):
            _explain_skip_soon(bot, event, chat_id, user_id, "engine_off")
            return False
        if user_id is None or not access.is_allowed(chat_id, user_id):
            _explain_skip_soon(bot, event, chat_id, user_id, "no_grant")
            return False
        # «فقط با ریپلای»: کاربر باید روی یکی از پیام‌های روباه ریپلای زده
        # باشد؛ پیام‌های آزادِ گروه پاسخ نمی‌گیرند (پیش‌فرض روشن).
        if config.REPLY_ONLY and not threads.is_reply_to_bot(event, chat_id, bot=bot):
            _log(
                bot,
                f"FOX HUMAN CHAT SKIP reason=not_a_reply chat_id={chat_id} "
                f"user_id={user_id}",
            )
            _explain_skip_soon(bot, event, chat_id, user_id, "not_a_reply")
            return False
        text = str(raw_text or clean_text or "").strip()
        if not text or _looks_like_link(text) or _is_forwarded(event):
            return False

        reply_target = threads.replied_to_id(event)
        chat_engine = engine_module.get_engine()
        decision = chat_engine.consider(
            chat_id, user_id, text, reply_to=reply_target
        )
        if decision is None or not decision.text:
            reason = chat_engine.last_skip(chat_id, user_id) or "no_intent"
            _log(
                bot,
                f"FOX HUMAN CHAT SKIP reason={reason} chat_id={chat_id} "
                f"user_id={user_id} reply_to={reply_target}",
            )
            _explain_skip_soon(bot, event, chat_id, user_id, reason)
            return False

        _log(
            bot,
            f"FOX HUMAN CHAT REPLY chat_id={chat_id} user_id={user_id} "
            f"reply_to={reply_target} kind={decision.kind} "
            f"intent={decision.intent} score={decision.score:.3f}",
        )
        if callable(schedule_reply):
            # صفِ مخصوصِ همین گروه: پاسخ‌ها به ترتیب ارسال می‌شوند و هیچ
            # محدودیت نرخی جلویشان را نمی‌گیرد.
            from . import queue as _chat_queue

            def _send_now() -> None:
                schedule_reply(bot, event, decision.text)

            if not _chat_queue.submit_group(chat_id, _send_now):
                reporting.report_soon(
                    bot, chat_id=chat_id, problem="queue_failed",
                    group=_group_title(event, chat_id),
                    detail="صفِ ارسالِ گروه پر شد",
                )
                _send_now()
        else:  # pragma: no cover - مسیر تست بدون لایهٔ ارسال
            _log(bot, "FOX HUMAN CHAT no scheduler available", error=True)
            return False
        return True
    except Exception as error:  # noqa: BLE001 - موتور هرگز مسیر پیام را نمی‌شکند
        _log(bot, f"FOX HUMAN CHAT OFFER FAILED error={error!r}", error=True)
        reporting.report_soon(
            bot, chat_id=chat_id, problem="engine_failed",
            group=_group_title(event, chat_id), detail=repr(error),
        )
        return False
