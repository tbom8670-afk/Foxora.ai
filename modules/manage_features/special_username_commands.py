# -*- coding: utf-8 -*-
"""🎛️ روترِ دستورهای «یوزرنیم اختصاصی» / «لیست یوزرنیم» / «لغو یوزرنیم».

جریان‌ها (قالب‌ها عینِ اسکرین‌شات در ``texts``):

* «یوزرنیم اختصاصی» با ریپلای: اگر کاربر یوزرنیم دارد هشدارِ ⚠️ داده
  می‌شود و چیزی ساخته نمی‌شود؛ وگرنه یک کدِ ``FOX88####`` یکتا ساخته و با
  منشنِ واقعی (کلیک ⇒ پروفایل) نمایش داده می‌شود.
* «لیست یوزرنیم»: فهرست + انتخابِ عددی ⇒ منوی ۱۳ دستورِ مدیریتی ⇒ اجرای
  همان دستور با **همان روشِ فعلیِ خودش** (بازاجرا از روترِ اصلی با ریپلایِ
  جعلی روی یک پیامِ واقعیِ کاربر؛ و اگر پیامِ اخیری نبود، مسیرِ مستقیمِ
  همان موتور + همان پیام‌های شاخهٔ اصلی).
* «لغو یوزرنیم»: فهرست + انتخابِ عددی ⇒ حذفِ رکورد.
* خروجِ کاربر از گروه (ChatAction یا پیامِ سرویس): رکورد خودکار لغو و با
  قالبِ «لغو شد» اعلام می‌شود؛ رویدادِ دوم بی‌اثر است (رکوردی نیست).

دسترسیِ همهٔ قدم‌ها: فقط مالک/ادمینِ **ثبت‌شده** (``access``)؛ مجوزِ خاصِ
هر دستورِ مدیریتی هم در اجرای خودش دوباره بررسی می‌شود.
"""
from __future__ import annotations

import asyncio
import re
import time
from types import SimpleNamespace

from modules.manage_features import access, peers, special_usernames, storage, texts

PENDING_TTL = 300.0
#: منوی دستوراتِ مدیریتی با یک انتخاب بسته نمی‌شود: مدیر تا ۴۰ ثانیه
#: بعد از هر انتخاب می‌تواند شمارهٔ بعدی را (بدونِ لیستِ دوباره) بزند و
#: هر انتخابِ تازه این پنجره را ۴۰ ثانیهٔ دیگر تمدید می‌کند.
ACTION_TTL = 40.0
SCAN_LIMIT = 1200
SCAN_TIMEOUT = 30.0

#: کلیدِ نرمالِ هر سه فرمان (هر دو املای «یوزرنیم/یوزنیم» یکی می‌شوند).
CREATE_COMMAND = "یوزنیم اختصاصی"
LIST_COMMAND = "لیست یوزنیم"
REVOKE_COMMAND = "لغو یوزنیم"
_COMMANDS = frozenset({CREATE_COMMAND, LIST_COMMAND, REVOKE_COMMAND})

#: (متنِ دستورِ واقعیِ فعلی) به ترتیبِ منوی اسکرین‌شات؛ برچسب‌ها در texts.
ACTION_COMMANDS = (
    "لغو ادمین",
    "سکوت",
    "اخراج",
    "vip",
    "متخلف",
    "ثبت ادمین",
    "پاک کامل",
    "رفع سکوت",
    "آزاد",
    "fox",
    "لغو vip",
    "اختصاصی",
    "ادمین گروه",
)
#: دستورهایی که با آرگومانِ شناسهٔ عددی هم کار می‌کنند (بدونِ پیامِ اخیر).
_ARG_COMMANDS = {
    1: "لغو ادمین x {uid}",
    6: "ثبت ادمین x {uid}",
    10: "fox {uid}",
    12: "اختصاصی {uid}",
}

_PENDING: dict = {}          # (chat_key, actor_key) → state
_INPUT_USERS: dict = {}      # user_id → InputUser (برای منشنِ کلیکی)
_REGISTERED_BOTS: set = set()
_CODE_RE = re.compile(r"@?(FOX\d{4,6})", re.IGNORECASE)
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


# ---------------------------------------------------------------------------
#  نرمال‌سازی و تشخیص
# ---------------------------------------------------------------------------
def normalize(text) -> str:
    value = str(text or "").replace("\u200c", " ").replace("\u200f", "")
    value = value.replace("\u200e", "").replace("\ufeff", "")
    value = value.replace("ي", "ی").replace("ك", "ک")
    value = " ".join(value.split())
    # هر دو املا یک فرمان‌اند: «یوزرنیم» ⇒ «یوزنیم».
    value = value.replace("یوزرنیم", "یوزنیم")
    while value[:1] in ("!", "/", "."):
        value = value[1:].lstrip()
    return value


def is_command(text) -> bool:
    cleaned = normalize(text)
    return cleaned in _COMMANDS or cleaned.startswith(CREATE_COMMAND + " ")


def _target_token(text):
    cleaned = normalize(text)
    if cleaned.startswith(CREATE_COMMAND + " "):
        rest = cleaned[len(CREATE_COMMAND):].strip()
        if rest:
            return rest.lstrip("@")
    return None


def _parse_number(text):
    value = normalize(text).translate(_DIGITS)
    return int(value) if value.isdigit() else None


def _code_token(text):
    match = _CODE_RE.fullmatch(normalize(text).strip())
    return match.group(1).upper() if match else None


def _pending(chat_id, actor_id):
    if chat_id is None or actor_id is None:
        return None
    key = (storage.group_key(chat_id), str(actor_id))
    state = _PENDING.get(key)
    if state is None:
        return None
    ttl = float(state.get("ttl") or PENDING_TTL)
    if storage.monotonic() - float(state.get("ts") or 0) > ttl:
        _PENDING.pop(key, None)
        return None
    return state


def _set_pending(chat_id, actor_id, **state):
    state["ts"] = storage.monotonic()
    _PENDING[(storage.group_key(chat_id), str(actor_id))] = state


def _clear_pending(chat_id, actor_id):
    _PENDING.pop((storage.group_key(chat_id), str(actor_id)), None)


def is_awaiting(chat_id, user_id) -> bool:
    """آیا این کاربر انتخابِ معلقی از این قابلیت دارد؟ (ارزان، بدون RPC)"""
    return _pending(chat_id, user_id) is not None


def claims(chat_id, user_id, text) -> bool:
    """تشخیصِ ارزانِ روتر: فرمانِ قابلیت یا پاسخِ انتخابِ معلق."""
    if is_command(text):
        return True
    if _pending(chat_id, user_id) is None:
        return False
    return _parse_number(text) is not None or _code_token(text) is not None


def reset_all():
    _PENDING.clear()
    _INPUT_USERS.clear()
    special_usernames.reset_all()


# ---------------------------------------------------------------------------
#  منشنِ کلیکی روی «@FOX…» (مثل نامِ نمایشیِ کاربرِ بدونِ یوزرنیم)
# ---------------------------------------------------------------------------
def _display_name_of(user) -> str:
    if user is None:
        return ""
    if isinstance(user, dict):
        parts = (user.get("first_name"), user.get("last_name"))
    else:
        parts = (getattr(user, "first_name", None),
                 getattr(user, "last_name", None))
    return " ".join(str(p).replace("\n", " ").strip()
                    for p in parts if p and str(p).strip()).strip()


def _make_input_user(uid, access_hash, bot_flag=False):
    """ساختِ ``InputUser`` از آیدی+hash خام، یا ``None``."""
    if access_hash is None:
        return None
    try:
        from splusthon.tl.types import InputUser
    except Exception:                                # noqa: BLE001
        return None
    # امضای InputUser بینِ بیلدهای SPlusthon فرق می‌کند (`bot` گاهی نیست).
    for kwargs in ({"user_id": uid, "access_hash": access_hash},
                   {"user_id": uid, "access_hash": access_hash,
                    "bot": bool(bot_flag)}):
        try:
            return InputUser(**kwargs)
        except TypeError:
            continue
        except Exception:                            # noqa: BLE001
            return None
    return None


def _input_from(resolved, uid, utils):
    """``InputUser`` از هر شیءِ resolve‌شدهٔ کاربر، یا ``None``."""
    if resolved is None or peers.user_identifier(resolved) != uid:
        return None
    try:
        candidate = utils.get_input_user(resolved)
        if candidate is not None and peers.user_identifier(candidate) == uid:
            return candidate
    except Exception:                                # noqa: BLE001
        pass
    return _make_input_user(uid, getattr(resolved, "access_hash", None),
                            bool(getattr(resolved, "bot", False)))


async def _input_user(bot, user_id, entity=None, *, chat_id=None,
                      access_hash=None):
    """InputUserِ کاربر برای ``InputMessageEntityMentionName`` یا ``None``.

    ترتیبِ تلاش — تا منشنِ لیست مثلِ منشنِ «ساخته شد» همیشه کلیک‌پذیر
    باشد و متنِ خامِ ``@FOX…`` به‌عنوان یوزرنیمِ واقعی لینک نشود:

    1. کشِ حافظه، 2. ``access_hash`` ذخیره‌شده موقعِ ساخت، 3. entityِ داده‌شده،
    4. ``get_input_entity``، 5. ``get_entity``،
    6. پیامِ اخیرِ کاربر در همین گروه ← فرستندهٔ زندهٔ او.
    """
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    cached = _INPUT_USERS.get(uid)
    if cached is not None:
        return cached
    if access_hash is not None:
        made = _make_input_user(uid, access_hash)
        if made is not None:
            _INPUT_USERS[uid] = made
            return made
    try:
        from splusthon import utils
    except Exception:                                # noqa: BLE001
        return None
    attempts = [entity] if entity is not None else []
    client = getattr(bot, "client", None)
    for getter_name in ("get_input_entity", "get_entity"):
        getter = getattr(client, getter_name, None)
        if not callable(getter):
            continue
        try:
            resolved = await asyncio.wait_for(getter(uid), timeout=10.0)
        except Exception:                            # noqa: BLE001
            resolved = None
        if resolved is not None:
            attempts.append(resolved)
    for resolved in attempts:
        candidate = _input_from(resolved, uid, utils)
        if candidate is not None:
            _INPUT_USERS[uid] = candidate
            return candidate
    if chat_id is not None and client is not None:
        try:
            mid = await _find_target_message_id(bot, chat_id, uid,
                                                limit=300, timeout=10.0)
            if mid:
                message = await client.get_messages(
                    peers.group_peer(bot, chat_id), ids=mid)
                if isinstance(message, (list, tuple)):
                    message = message[0] if message else None
                sender = await message.get_sender() if message else None
                candidate = _input_from(sender, uid, utils)
                if candidate is not None:
                    _INPUT_USERS[uid] = candidate
                    return candidate
        except Exception:                            # noqa: BLE001
            pass
    return None


async def _finalize(bot, payload, *, entity=None, chat_id=None,
                    access_hashes=None):
    """``(text, entities, mentions)`` ⇒ ``(text, entities)`` آمادهٔ ارسال."""
    if len(payload) == 3:
        text, entities, mentions = payload
    else:
        text, entities = payload
        mentions = []
    entities = list(entities or [])
    for offset, length, uid in mentions or []:
        stored_hash = None
        if access_hashes:
            stored_hash = access_hashes.get(uid)
            if stored_hash is None:
                stored_hash = access_hashes.get(str(uid))
        input_user = await _input_user(bot, uid, entity, chat_id=chat_id,
                                       access_hash=stored_hash)
        if input_user is None:
            continue
        try:
            from splusthon.tl.types import InputMessageEntityMentionName

            entities.append(InputMessageEntityMentionName(
                offset=int(offset), length=int(length), user_id=input_user))
        except Exception:                            # noqa: BLE001
            continue
    return text, entities


async def _reply(bot, event, payload, logger=None, *, entity=None,
                 chat_id=None, access_hashes=None):
    try:
        text, entities = await _finalize(
            bot, payload, entity=entity, chat_id=chat_id,
            access_hashes=access_hashes)
        return await event.reply(text, formatting_entities=entities)
    except Exception as error:                       # noqa: BLE001
        if logger is not None:
            try:
                logger.log_error(
                    f"SPECIAL USERNAME REPLY FAILED error={error!r}")
            except Exception:                        # noqa: BLE001
                pass
        return None


def _plain(text):
    return texts.special_plain(text)


# ---------------------------------------------------------------------------
#  ساختِ یوزرنیم اختصاصی
# ---------------------------------------------------------------------------
async def _resolve_create_target(bot, event, chat_id, token):
    """هدفِ ساخت: ``(entity, user_id, name, username)`` یا ``None``."""
    from modules.manage_features import violator_commands

    target, _token_used = await violator_commands._resolve_target(
        bot, event, chat_id, token)
    return target


async def _handle_create(bot, event, chat_id, user_id, sender, text, logger):
    token = _target_token(text)
    try:
        target = await _resolve_create_target(bot, event, chat_id, token)
    except Exception as error:                       # noqa: BLE001
        if logger is not None:
            try:
                logger.log_error(
                    "SPECIAL USERNAME TARGET RESOLVE CRASHED "
                    f"chat_id={chat_id} error={error!r}")
            except Exception:                        # noqa: BLE001
                pass
        target = None
    if target is None:
        kind = (texts.SPECIAL_USERNAME_NOT_FOUND if token
                else texts.SPECIAL_USERNAME_NO_TARGET)
        await _reply(bot, event, _plain(kind), logger)
        return True

    entity, target_id, target_name, target_username = target
    try:
        from modules.self_admin_shield import is_self_target

        if is_self_target(entity, bot=bot) or is_self_target(target_id,
                                                             bot=bot):
            await _reply(bot, event, _plain(
                "⚠️ این پیام متعلق به خود ربات است؛ روی پیام کاربر موردنظر "
                "ریپلای کنید"), logger)
            return True
    except Exception:                                # noqa: BLE001
        pass
    username = str(target_username
                   or getattr(entity, "username", None) or "").strip().lstrip("@")
    if username:
        # ⚠️ کاربرِ دارای یوزرنیم: اختصاصی ساخته نمی‌شود (عینِ اسکرین‌شات).
        await _reply(bot, event, texts.special_username_has_username(), logger,
                     entity=entity)
        return True
    if target_id is None:
        await _reply(bot, event, _plain(texts.SPECIAL_USERNAME_NOT_FOUND),
                     logger)
        return True

    name = _display_name_of(entity) or str(target_name or "").strip()
    if not name or name == "----":
        name = "کاربر"
    # access_hash همین‌جا ذخیره می‌شود تا منشنِ لیست (بعداً و بعد از
    # ری‌استارت) هم مثلِ منشنِ همین پیامِ «ساخته شد» به پروفایل برود.
    resolved_user = await _input_user(bot, target_id, entity)
    stored_hash = (getattr(resolved_user, "access_hash", None)
                   or getattr(entity, "access_hash", None))
    entry, created = special_usernames.create(
        chat_id, target_id, name=name, created_by=user_id,
        access_hash=stored_hash)
    if created:
        payload = texts.special_username_created(
            code=entry["code"], name=entry.get("name") or name,
            user_id=target_id)
    else:
        payload = texts.special_username_already(
            code=entry["code"], name=entry.get("name") or name,
            user_id=target_id)
    await _reply(bot, event, payload, logger, entity=entity)
    return True


# ---------------------------------------------------------------------------
#  لیست / لغو / منوی مدیریت
# ---------------------------------------------------------------------------
def _entry_payloads(rows):
    return [(row.get("code", ""), row.get("name") or "کاربر",
             row.get("user_id")) for row in rows]


def _hashes_of(rows):
    """``{user_id: access_hash ذخیره‌شده}`` — برای منشنِ بدونِ resolve."""
    hashes = {}
    for row in rows or []:
        if row.get("access_hash") is not None and row.get("user_id") is not None:
            hashes[row.get("user_id")] = row.get("access_hash")
    return hashes


async def _handle_list(bot, event, chat_id, user_id, logger, *, mode):
    rows = special_usernames.entries(chat_id)
    if not rows:
        await _reply(bot, event, texts.special_username_empty(), logger)
        return True
    _set_pending(chat_id, user_id, mode=mode)
    await _reply(bot, event,
                 texts.special_username_list(_entry_payloads(rows), mode=mode),
                 logger, chat_id=chat_id,
                 access_hashes=_hashes_of(rows))
    return True


def _pick_entry(chat_id, text):
    """انتخاب با عدد (۱-based نسبت به لیستِ تازه) یا با خودِ کدِ FOX…."""
    rows = special_usernames.entries(chat_id)
    number = _parse_number(text)
    if number is not None:
        if 1 <= number <= len(rows):
            return rows[number - 1]
        return None
    code = _code_token(text)
    if code:
        return special_usernames.get_by_code(chat_id, code)
    return None


async def _handle_selection(bot, event, chat_id, user_id, sender, text, logger):
    state = _pending(chat_id, user_id)
    if state is None:
        return False
    mode = state.get("mode")

    if mode in ("manage", "revoke"):
        entry = _pick_entry(chat_id, text)
        if entry is None:
            await _reply(bot, event, _plain(texts.SPECIAL_USERNAME_BAD_CHOICE),
                         logger)
            return True
        if mode == "revoke":
            removed = special_usernames.remove_by_user(
                chat_id, entry.get("user_id"))
            _clear_pending(chat_id, user_id)
            row = removed or entry
            await _reply(bot, event, texts.special_username_revoked(
                code=row.get("code", ""), name=row.get("name") or "کاربر",
                user_id=row.get("user_id")), logger, chat_id=chat_id,
                access_hashes=_hashes_of([row]))
            return True
        _set_pending(chat_id, user_id, mode="action",
                     target_id=entry.get("user_id"), code=entry.get("code"),
                     name=entry.get("name") or "کاربر", ttl=ACTION_TTL)
        await _reply(bot, event, texts.special_username_menu(
            code=entry.get("code", ""), name=entry.get("name") or "کاربر",
            user_id=entry.get("user_id")), logger, chat_id=chat_id,
            access_hashes=_hashes_of([entry]))
        return True

    if mode == "action":
        number = _parse_number(text)
        if number is None or not (1 <= number <= len(ACTION_COMMANDS)):
            await _reply(bot, event, _plain(texts.SPECIAL_USERNAME_BAD_CHOICE),
                         logger)
            return True
        entry = special_usernames.get_by_user(chat_id, state.get("target_id"))
        if entry is None:
            _clear_pending(chat_id, user_id)
            await _reply(bot, event, _plain(
                "این کاربر در لیست یوزرنیم های اختصاصی نیست"), logger)
            return True
        await _dispatch_action(bot, event, chat_id, user_id, sender, entry,
                               number, logger)
        # منو با یک انتخاب لغو نمی‌شود: تا ۴۰ ثانیهٔ دیگر هم می‌توان
        # شماره‌های بعدی را بدونِ لیستِ دوباره روی همین کاربر اجرا کرد؛
        # هر انتخابِ تازه پنجره را از نو ۴۰ ثانیه تمدید می‌کند.
        _set_pending(chat_id, user_id, mode="action",
                     target_id=entry.get("user_id"), code=entry.get("code"),
                     name=entry.get("name") or "کاربر", ttl=ACTION_TTL)
        return True
    return False


# ---------------------------------------------------------------------------
#  اجرای دستورِ انتخاب‌شده روی کاربر
# ---------------------------------------------------------------------------
class _TargetMessage:
    """پیامِ جانشین: متن = دستورِ واقعی، ریپلای = پیامِ واقعیِ کاربر."""

    def __init__(self, original, text, reply_to_msg_id, bot=None, chat_id=None):
        self._original = original
        self._bot = bot
        self._chat_id = chat_id
        self.message = text
        self.id = getattr(original, "id", None)
        self.reply_to_msg_id = reply_to_msg_id
        self.reply_to = (SimpleNamespace(reply_to_msg_id=reply_to_msg_id)
                         if reply_to_msg_id else None)
        # ریپلایِ پیامِ انتخابِ مدیر نباید «هدفِ کش‌شده» شود.
        self.reply_to_message = None

    async def get_reply_message(self):
        if not self.reply_to_msg_id or self._bot is None:
            return None
        try:
            found = await self._bot.client.get_messages(
                self._chat_id, ids=self.reply_to_msg_id)
        except Exception:                            # noqa: BLE001
            return None
        if isinstance(found, (list, tuple)):
            return found[0] if found else None
        return found

    def __getattr__(self, name):
        original = self.__dict__.get("_original")
        if original is None:
            raise AttributeError(name)
        return getattr(original, name)


class _TargetEvent:
    """رویدادِ جانشین برای بازاجرا از روترِ اصلی (مثلِ مسیرِ دو مرحله‌ای).

    فرستنده/چت/پاسخ همان پیامِ انتخابِ مدیر است؛ فقط متن و ریپلای عوض
    می‌شود تا هر دستور دقیقاً با شاخه، مجوز و پیامِ فعلیِ خودش اجرا شود.
    """

    def __init__(self, bot, event, chat_id, text, reply_to_msg_id=None):
        self._bot = bot
        self._original = event
        self._chat_id = chat_id
        self._target_mid = reply_to_msg_id
        self.chat_id = chat_id
        self.message = _TargetMessage(
            getattr(event, "message", None), text, reply_to_msg_id,
            bot=bot, chat_id=chat_id)
        self.reply_to = self.message.reply_to
        self.reply_to_msg_id = reply_to_msg_id
        # کش‌های «فرستندهٔ ریپلای»ِ پیامِ انتخاب نباید هدفِ اشتباه بسازند.
        self.reply_to_sender = None
        self._bot_cached_reply_sender = None

    async def get_reply_message(self):
        return await self.message.get_reply_message()

    def __getattr__(self, name):
        original = self.__dict__.get("_original")
        if original is None:
            raise AttributeError(name)
        return getattr(original, name)


async def _run_existing_command(bot, event, chat_id, text, reply_to_msg_id=None):
    """بازاجرای دستور از همان روترِ اصلی — بدونِ نوشتنِ دوبارهٔ منطق."""
    from handlers.message_handler import handle_new_message

    fake = _TargetEvent(bot, event, chat_id, text, reply_to_msg_id)
    await handle_new_message(bot, fake)


def _is_target_message(message, target_id) -> bool:
    if message is None:
        return False
    if type(message).__name__ == "MessageService":
        return False
    if getattr(message, "action", None) is not None:
        return False
    try:
        from modules.user_message_purge import message_sender_id

        sender_id = message_sender_id(message)
    except Exception:                                # noqa: BLE001
        sender_id = getattr(message, "sender_id", None)
    if sender_id is None:
        sender_id = peers.user_identifier(getattr(message, "sender", None))
    return sender_id is not None and str(sender_id) == str(target_id)


async def _find_target_message_id(bot, chat_id, target_id, *,
                                  limit=SCAN_LIMIT, timeout=SCAN_TIMEOUT):
    """یک پیامِ واقعیِ اخیر از کاربرِ هدف (برای ریپلایِ دستورهای فعلی)."""
    if target_id is None:
        return None
    peer = peers.group_peer(bot, chat_id)
    client = getattr(bot, "client", None)
    if client is None:
        return None

    async def scan():
        iterator = getattr(client, "iter_messages", None)
        if callable(iterator):
            async for message in iterator(peer, limit=limit):
                if _is_target_message(message, target_id):
                    return getattr(message, "id", None)
            return None
        messages = await client.get_messages(peer, limit=limit)
        for message in messages or []:
            if _is_target_message(message, target_id):
                return getattr(message, "id", None)
        return None

    try:
        return await asyncio.wait_for(scan(), timeout=timeout)
    except Exception as error:                       # noqa: BLE001
        logger = getattr(bot, "logger", None)
        if logger is not None:
            try:
                logger.log_error(
                    "SPECIAL USERNAME TARGET SCAN FAILED "
                    f"chat_id={chat_id} error={error!r}")
            except Exception:                        # noqa: BLE001
                pass
        return None


async def _dispatch_action(bot, event, chat_id, actor_id, sender, entry,
                           action_number, logger=None):
    target_id = entry.get("user_id")
    command = ACTION_COMMANDS[action_number - 1]
    try:
        # مسیرِ اصلی: بازاجرا از روتر با ریپلای روی پیامِ واقعیِ کاربر —
        # هر دستور دقیقاً با شاخه و پیامِ فعلیِ خودش اجرا می‌شود.
        reply_to_msg_id = await _find_target_message_id(bot, chat_id,
                                                        target_id)
        if reply_to_msg_id is not None:
            await _run_existing_command(bot, event, chat_id, command,
                                        reply_to_msg_id)
            return True
        if action_number in _ARG_COMMANDS:
            # این چهار دستور با شناسهٔ عددی هم از روترِ اصلی اجرا می‌شوند.
            text = _ARG_COMMANDS[action_number].format(uid=target_id)
            await _run_existing_command(bot, event, chat_id, text, None)
            return True
        await _dispatch_direct(bot, event, chat_id, actor_id, sender, entry,
                               action_number, logger)
        return True
    except Exception as error:                       # noqa: BLE001
        if logger is not None:
            try:
                logger.log_error(
                    "SPECIAL USERNAME ACTION FAILED "
                    f"chat_id={chat_id} action={command!r} error={error!r}")
            except Exception:                        # noqa: BLE001
                pass
        await _reply(bot, event,
                     _plain(texts.SPECIAL_USERNAME_ACTION_FAILED), logger)
        return True


async def _native_admin_check(bot, chat_id, target_id, entity):
    """معافیتِ ادمینِ بومی — همان تابعِ شاخه‌های فعلی؛ در خطا ``False``."""
    try:
        from handlers.message_handler import _is_native_group_admin

        return bool(await _is_native_group_admin(
            bot, chat_id, target_id, entity,
            peers.group_peer(bot, chat_id), fresh=True))
    except Exception:                                # noqa: BLE001
        return False


async def _dispatch_direct(bot, event, chat_id, actor_id, sender, entry,
                           action_number, logger=None):
    """مسیرِ مستقیمِ همان موتورها وقتی پیامِ اخیرِ کاربر پیدا نشد."""
    from modules.self_admin_shield import is_self_target
    from modules.user_display import format_user

    command = ACTION_COMMANDS[action_number - 1]
    target_id = entry.get("user_id")
    name = entry.get("name") or "کاربر"
    entity, resolved_id = await peers.resolve_user(bot, target_id,
                                                   chat_id=chat_id)
    if resolved_id is not None:
        target_id = resolved_id
    label = format_user(entity, fallback=name) if entity is not None else name
    peer = peers.group_peer(bot, chat_id)

    async def say(text):
        return await event.reply(text)

    if action_number == 2:  # سکوت
        if is_self_target(entity, bot=bot):
            await say("⚠️ این پیام متعلق به خود ربات است و سکوت نشد")
            return
        from modules import manual_mute_storage, vip_storage

        if vip_storage.is_vip(chat_id, target_id):
            await say("⚠️ این کاربر vip است و نمی‌تواند سکوت شود")
            return
        if await _native_admin_check(bot, chat_id, target_id, entity):
            await say("⚠️ این کاربر ادمین است و سکوت نشد")
            return
        target_key = f"{chat_id}:{target_id}"
        if (manual_mute_storage.is_manual_muted(chat_id, target_id)
                or target_key in getattr(bot.tracker, "muted_users", {})
                or target_key in getattr(bot, "punished_users", set())):
            await say("⚠️ این کاربر قبلا سکوت شده")
            return
        result = await bot.admin_actions.mute_user(
            chat_id, target_id, user=entity, chat=peer)
        if result is False:
            await say("❌ انجام سکوت ناموفق بود")
            return
        manual_mute_storage.add_manual_mute(
            chat_id, target_id, username=None, display_name=name)
        try:
            from handlers.message_handler import add_mute

            add_mute(chat_id)
        except Exception:                            # noqa: BLE001
            pass
        await say(f"「 {label} 」**سکوت دائم شد** 🔊")
        return

    if action_number == 3:  # اخراج
        if is_self_target(entity, bot=bot):
            await say("⚠️ این پیام متعلق به خود ربات است و قابل اخراج نیست")
            return
        from modules import banned_storage, vip_storage

        if vip_storage.is_vip(chat_id, target_id):
            await say("⚠️ این کاربر vip است و نمی‌تواند اخراج شود")
            return
        if await _native_admin_check(bot, chat_id, target_id, entity):
            await say("⚠️ این کاربر ادمین این گروه است و نمی‌تواند اخراج شود")
            return
        try:
            await bot.client.edit_permissions(
                chat_id, entity, until_date=None, view_messages=False)
            banned_storage.add_banned(
                chat_id, target_id, username=None, display_name=name,
                reason="اخراج دستی توسط مالک یا ادمین", source="manual")
            await say("⟳ کاربر اخراج شد")
        except Exception as error:                   # noqa: BLE001
            if logger is not None:
                logger.log_error(f"SPECIAL USERNAME KICK FAILED {error!r}")
            await say("❌ اخراج کاربر انجام نشد")
        return

    if action_number == 4:  # vip
        from modules import vip_storage
        from modules.admin_storage import is_admin as _is_registered_admin

        if _is_registered_admin(chat_id, target_id, None):
            await say("⚠️ این کاربر ادمین است و vip نشد")
            return
        if not vip_storage.add_vip(chat_id, target_id, name=name,
                                   username=None):
            vip_storage.remember_user(chat_id, target_id, name, None)
            await say("⚠️ این کاربر قبلا vip ثبت شده است")
            return
        notice = (
            "\u200f☰ 𝐕𝐈𝐏 , #plus\n"
            f"🏔کاربر  「 {label} 」\n\n"
            "» لغو vip\n"
            "» لیست vip"
        )
        entities = []
        for word in ("لغو vip", "لیست vip"):
            pos = notice.find("» " + word)
            if pos != -1:
                start = pos + 2
                entities.append(texts.MessageEntityBold(
                    offset=texts.u16(notice[:start]),
                    length=texts.u16(word)))
        await event.reply(notice, formatting_entities=entities)
        return

    if action_number == 11:  # لغو vip
        from modules import vip_storage

        if not vip_storage.remove_vip(chat_id, target_id):
            await say("⚠️ این کاربر vip نیست")
            return
        await say(
            "\u200f☰ 𝐕𝐈𝐏 , #plus\n"
            f"🏔کاربر  「 {label} 」\n\n"
            "\u200f❌ vip لغو شد")
        return

    if action_number == 5:  # متخلف
        from modules.manage_features import violators

        try:
            await violators.mark(
                bot, chat_id, target_id, actor_id=actor_id, name=name,
                username=getattr(sender, "username", None), entity=entity,
                logger=logger)
            kind = "marked"
        except violators.AlreadyViolator:
            kind = "already"
        except violators.ProtectedUser:
            kind = "protected"
        except violators.CreatorUnknown:
            kind = "creator_unknown"
        except violators.BotLacksDeleteRights:
            kind = "bot_no_rights"
        except Exception as error:                   # noqa: BLE001
            if logger is not None:
                logger.log_error(f"SPECIAL USERNAME VIOLATOR FAILED {error!r}")
            kind = "failed"
        await _reply(bot, event,
                     texts.violator_message(username=name, kind=kind), logger)
        return

    if action_number == 7:  # پاک کامل
        if is_self_target(entity, bot=bot):
            await say("❌ پیام‌های خود ربات با این دستور پاک نمی‌شود")
            return
        from modules import user_message_purge

        async def finish():
            try:
                deleted, _remaining = await user_message_purge.purge_user_messages(
                    bot, chat_id, target_id, seed_ids=(),
                    exclude_ids=(getattr(getattr(event, "message", None),
                                         "id", None),),
                    target_user=entity, rpc_peer=peer)
                await event.reply(
                    user_message_purge.confirmation_text(deleted))
            except Exception as error:               # noqa: BLE001
                if logger is not None:
                    logger.log_error(
                        f"SPECIAL USERNAME PURGE FAILED {error!r}")
                try:
                    await event.reply(f"❌ خطا: {error}")
                except Exception:                    # noqa: BLE001
                    pass

        asyncio.create_task(finish(), name="special-username:purge")
        return

    if action_number == 8:  # رفع سکوت
        if is_self_target(entity, bot=bot):
            await say("⚠️ این پیام متعلق به خود ربات است؛ روی پیام کاربر موردنظر ریپلای کنید")
            return
        try:
            from handlers.message_handler import (
                _is_muted_by_message_limit, _reply_message_limit_locked)

            if _is_muted_by_message_limit(chat_id, target_id):
                await _reply_message_limit_locked(event)
                return
        except Exception:                            # noqa: BLE001
            pass
        result = await bot.admin_actions.unmute_user(
            chat_id, target_id, user=entity, chat=peer)
        if result is False:
            await say("❌ رفع سکوت انجام نشد")
            return
        try:
            from modules import manual_mute_storage

            manual_mute_storage.remove_manual_mute(chat_id, target_id,
                                                   username=None)
        except Exception:                            # noqa: BLE001
            pass
        target_key = f"{chat_id}:{target_id}"
        try:
            bot.punished_users.discard(target_key)
            bot.tracker.muted_users.pop(target_key, None)
            bot.tracker.banned_users.pop(target_key, None)
            bot.tracker.reset_count(chat_id, target_id)
            bot.clear_spam_lock((chat_id, target_id))
        except Exception:                            # noqa: BLE001
            pass
        await say("🔊 سکوت کاربر برداشته شد")
        return

    if action_number == 9:  # آزاد
        if is_self_target(entity, bot=bot):
            await say("⚠️ این پیام متعلق به خود ربات است؛ روی پیام کاربر موردنظر ریپلای کنید")
            return
        try:
            from handlers.message_handler import (
                _is_muted_by_message_limit, _reply_message_limit_locked)

            if _is_muted_by_message_limit(chat_id, target_id):
                await _reply_message_limit_locked(event)
                return
        except Exception:                            # noqa: BLE001
            pass
        try:
            from modules import manual_mute_storage

            if manual_mute_storage.is_manual_muted(chat_id, target_id):
                await say("⚠️ این کاربر سکوت دستی دارد؛ برای رفعش روی پیامش "
                          "ریپلای کنید و بنویسید: رفع سکوت")
                return
        except Exception:                            # noqa: BLE001
            pass
        result = await bot.admin_actions.unban_user(
            chat_id, target_id, None, user=entity, chat=peer)
        if result is False:
            await say("❌ آزاد کردن انجام نشد")
            return
        target_key = f"{chat_id}:{target_id}"
        try:
            bot.punished_users.discard(target_key)
            bot.tracker.reset_count(chat_id, target_id)
            bot.tracker.banned_users.pop(target_key, None)
            bot.tracker.muted_users.pop(target_key, None)
            bot.clear_spam_lock((chat_id, target_id))
        except Exception:                            # noqa: BLE001
            pass
        await say(f"♻️ کاربر آزاد شد ᯓ⁪⁮ [ {label} ]")
        return

    if action_number == 13:  # ادمین گروه — شروعِ همان فلوِ موجود
        from handlers import group_admin_handler as _group_admin

        if not _group_admin.native.is_registered_group_owner(chat_id,
                                                             actor_id):
            await _reply(bot, event, _group_admin.texts.bold(
                "⛔ فقط مالک ثبت‌شدهٔ همین گروه می‌تواند این دستور را اجرا کند."),
                logger)
            return
        state = _group_admin.Flow(target=entity, target_id=int(target_id),
                                  label=name)
        _group_admin._FLOWS[_group_admin._key(chat_id, actor_id)] = state
        await _group_admin._reply(event, _group_admin.texts.title_prompt())
        return

    await _reply(bot, event, _plain(texts.SPECIAL_USERNAME_ACTION_FAILED),
                 logger)


# ---------------------------------------------------------------------------
#  خروج از گروه ⇒ لغوِ خودکار + اعلام
# ---------------------------------------------------------------------------
def _bot_id(bot):
    client = getattr(bot, "client", None)
    for value in (getattr(client, "_self_id", None),
                  getattr(bot, "bot_account_id", None),
                  getattr(bot, "account_id", None),
                  getattr(client, "bot_id", None)):
        try:
            if value:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


async def note_left(bot, chat_id, user_ids, logger=None):
    """برای هر کاربرِ خروجی که کد دارد: حذف رکورد + پیامِ قالبِ لغو."""
    if chat_id is None:
        return 0
    announced = 0
    bot_id = _bot_id(bot)
    for raw_id in user_ids or []:
        try:
            uid = int(raw_id)
        except (TypeError, ValueError):
            continue
        if bot_id is not None and uid == bot_id:
            continue
        entry = special_usernames.remove_by_user(chat_id, uid)
        if entry is None:
            continue
        payload = texts.special_username_left(
            code=entry.get("code", ""), name=entry.get("name") or "کاربر",
            user_id=uid)
        try:
            text, entities = await _finalize(
                bot, payload, chat_id=chat_id,
                access_hashes=_hashes_of([entry]))
            await bot.client.send_message(
                peers.group_peer(bot, chat_id), text,
                formatting_entities=entities)
            announced += 1
        except Exception as error:                   # noqa: BLE001
            if logger is not None:
                try:
                    logger.log_error(
                        "SPECIAL USERNAME LEFT NOTICE FAILED "
                        f"chat_id={chat_id} user_id={uid} error={error!r}")
                except Exception:                    # noqa: BLE001
                    pass
    return announced


def _left_ids_from_chat_action(event):
    joined = bool(getattr(event, "user_joined", False)
                  or getattr(event, "user_added", False))
    left = bool(getattr(event, "user_left", False)
                or getattr(event, "user_kicked", False))
    if joined or not left:
        return []
    ids = getattr(event, "user_ids", None)
    if ids:
        return list(ids)
    single = getattr(event, "user_id", None)
    if single:
        return [single]
    sender = getattr(event, "sender_id", None)
    sender_id = getattr(sender, "user_id", None) or sender
    return [sender_id] if sender_id else []


def _left_ids_from_service(message):
    try:
        from modules.group_growth_events import (
            _LEAVE_SERVICE_NAMES, _service_action_name, _service_user_ids)

        if _service_action_name(message) not in _LEAVE_SERVICE_NAMES:
            return []
        return _service_user_ids(message, message.action)
    except Exception:                                # noqa: BLE001
        return []


async def handle_chat_action(bot, event, logger=None) -> int:
    chat_id = getattr(event, "chat_id", None)
    if chat_id is None:
        return 0
    return await note_left(bot, chat_id, _left_ids_from_chat_action(event),
                           logger)


def handle_service_message(bot, chat_id, message):
    """شناسه‌های خروجیِ پیامِ سرویس (برای تست/استفادهٔ مستقیم)."""
    return _left_ids_from_service(message)


async def handle_service_event(bot, event, logger=None) -> int:
    message = getattr(event, "message", None)
    chat_id = getattr(event, "chat_id", None)
    if message is None or chat_id is None:
        return 0
    return await note_left(bot, chat_id, _left_ids_from_service(message),
                           logger)


def register_sync(bot) -> bool:
    """نصبِ شنوندهٔ خروج — همان الگوی ``group_growth_events.register_sync``."""
    marker = id(bot)
    if marker in _REGISTERED_BOTS:
        return False
    client = getattr(bot, "client", None)
    on = getattr(client, "on", None)
    if on is None:
        return False
    logger = getattr(bot, "logger", None)

    async def _on_chat_action(event):
        await handle_chat_action(bot, event, logger)

    async def _on_new_message(event):
        try:
            from modules.group_growth_events import (
                is_service_membership_message)

            message = getattr(event, "message", None)
            if message is None or not is_service_membership_message(message):
                return
            await handle_service_event(bot, event, logger)
        except Exception as error:                   # noqa: BLE001
            if logger is not None:
                try:
                    logger.log_error(
                        f"SPECIAL USERNAME LEAVE HOOK FAILED {error!r}")
                except Exception:                    # noqa: BLE001
                    pass

    filters = []
    for module_name in ("splusthon", "telethon"):
        try:
            module = __import__(module_name, fromlist=["events"])
            filters = [module.events.ChatAction(), module.events.NewMessage()]
            break
        except Exception:                            # noqa: BLE001
            continue
    if not filters:
        class _AnyEvent:
            pass

        filters = [_AnyEvent(), _AnyEvent()]
    try:
        on(filters[0])(_on_chat_action)
        if len(filters) > 1:
            on(filters[1])(_on_new_message)
        _REGISTERED_BOTS.add(marker)
        if logger is not None:
            try:
                logger.log_info("SPECIAL USERNAME LEAVE LISTENER REGISTERED")
            except Exception:                        # noqa: BLE001
                pass
        return True
    except Exception:                                # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
#  روترِ اصلی
# ---------------------------------------------------------------------------
async def handle(bot, event, chat_id, user_id, sender, text, logger=None):
    """``True`` یعنی پیام مصرف شد."""
    if getattr(event, "is_private", False):
        return False
    cleaned = normalize(text)
    is_cmd = cleaned in _COMMANDS or cleaned.startswith(CREATE_COMMAND + " ")
    pending = _pending(chat_id, user_id)
    if not is_cmd and pending is None:
        return False
    if not is_cmd and not claims(chat_id, user_id, text):
        return False

    username = getattr(sender, "username", None)
    if not access.is_registered_admin(chat_id, user_id, username):
        _clear_pending(chat_id, user_id)
        await _reply(bot, event, _plain(texts.SPECIAL_USERNAME_NO_PERMISSION),
                     logger)
        return True

    if is_cmd:
        _clear_pending(chat_id, user_id)
        if cleaned == LIST_COMMAND:
            return await _handle_list(bot, event, chat_id, user_id, logger,
                                      mode="manage")
        if cleaned == REVOKE_COMMAND:
            return await _handle_list(bot, event, chat_id, user_id, logger,
                                       mode="revoke")
        return await _handle_create(bot, event, chat_id, user_id, sender,
                                    text, logger)

    return await _handle_selection(bot, event, chat_id, user_id, sender, text,
                                   logger)


def recover(bot, logger=None):
    """رکوردها روی دیسک‌اند؛ چیزی برای صف‌کردن نیست."""
    return []
