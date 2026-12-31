# -*- coding: utf-8 -*-
"""🎛️ روترِ دستورِ «ثبت شده ها» — لیستِ مالکِ ثبت‌شدهٔ هر گروه.

* فقط **مالکِ سراسریِ اصلی** (همان شناسهٔ ``config/owner.json``) می‌تواند
  از این دستور استفاده کند؛ مالکِ گروه، ادمینِ ثبت‌شده و کاربرِ عادی
  پاسخی نمی‌گیرند.
* هر خط: مالکِ ثبت‌شدهٔ همان گروه جلوی گروهِ خودش — با یوزرنیم اگر دارد،
  وگرنه نامِ نمایشی‌اش با منشنِ کلیکی (کلیک ⇒ پروفایل).
* فقط گروه‌هایی در لیست‌اند که هنوز تاریخِ انقضاشان نذاشته باشد
  (``group_expiry``)؛ گروهِ منقضی جا می‌افتد و با تمدید/ثبتِ دوبارهٔ
  تاریخ برمی‌گردد. لیست در هر بار اجرا زنده از دادهٔ فعلی ساخته می‌شود.
* هیچ شناسهٔ عددی در خروجی نمی‌آید: اگر مالک یا عنوانِ گروه از هیچ
  مسیری پیدا نشد، آن خط از لیست جا می‌افتد (نه اینکه عدد نشان داده شود).
* قالب‌ها در ``texts`` (§۱۳)؛ کلِ متن Bold و عنوان داخل نقل‌قول.
"""
from __future__ import annotations

import asyncio

from modules import group_expiry, group_storage
from modules.user_display import format_user

from . import peers, texts
from .rpc import call

COMMAND = "ثبت شده ها"
SCAN_LIMIT = 300
SCAN_TIMEOUT = 15.0

_OWNER_CACHE: dict = {}   # user_id → entity (فقط موفقیت؛ None کش نمی‌شود)
_GROUP_CACHE: dict = {}   # group_key → عنوانِ resolve‌شده


def normalize(text) -> str:
    value = str(text or "").replace("\u200c", " ").replace("\u200f", "")
    value = value.replace("\u200e", "").replace("\ufeff", "")
    value = value.replace("ي", "ی").replace("ك", "ک")
    return " ".join(value.split())


def is_command(text) -> bool:
    return normalize(text) == COMMAND


def claims(chat_id, user_id, text) -> bool:
    """تشخیصِ ارزانِ روتر: فقط خودِ فرمان (انتخابِ عددی ندارد)."""
    if is_command(text):
        return True
    # «ثبت شده»ی بدونِ «ها» هم همان دستور است (املای کوتاهِ رایج).
    return normalize(text) == "ثبت شده"


def reset_all() -> None:
    _OWNER_CACHE.clear()
    _GROUP_CACHE.clear()


def _is_main_global_owner(user_id) -> bool:
    """فقط مالکِ سراسریِ اصلی (شناسهٔ ``owner.json``)؛ نه هم‌مالکِ پشتیبانی."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    try:
        from modules import owner_check

        main_id = owner_check.get_owner().get("user_id")
    except Exception:                                # noqa: BLE001
        return False
    return main_id is not None and uid == int(main_id)


def _valid_user(entity, uid):
    if entity is None:
        return None
    return entity if peers.user_identifier(entity) == int(uid) else None


async def _try_get_entity(bot, target):
    client = getattr(bot, "client", None) if bot else None
    getter = getattr(client, "get_entity", None) if client else None
    if not callable(getter):
        return None
    try:
        return await asyncio.wait_for(getter(target), timeout=10.0)
    except Exception:                                # noqa: BLE001
        return None


def _admin_record(gkey, uid):
    """رکوردِ ادمینِ ثبت‌شدهٔ این مالک در همین گروه (یوزرنیم/نامِ ذخیره‌شده)."""
    try:
        from modules import admin_storage
        from modules.group_id import normalize_group_id

        data = admin_storage.load_admins() or {}
        wanted = normalize_group_id(gkey)
        entries = []
        for key, value in data.items():
            try:
                if normalize_group_id(key) == wanted:
                    entries = value or []
                    break
            except Exception:                        # noqa: BLE001
                continue
        for entry in entries:
            if isinstance(entry, dict) \
                    and str(entry.get("user_id")) == str(uid):
                return entry
    except Exception:                                # noqa: BLE001
        pass
    return {}


async def _scan_group_sender(bot, gkey, uid):
    """پیدا کردنِ entityِ زندهٔ مالک از پیام‌های خودش در گروهِ خودش."""
    client = getattr(bot, "client", None) if bot else None
    if client is None:
        return None
    peer = peers.group_peer(bot, gkey)
    messages = None
    getter = getattr(client, "get_messages", None)
    if callable(getter):
        try:
            messages = await asyncio.wait_for(
                getter(peer, limit=SCAN_LIMIT), timeout=SCAN_TIMEOUT)
        except Exception:                            # noqa: BLE001
            messages = None
    if messages is None and hasattr(client, "iter_messages"):
        async def _collect():
            collected = []
            async for item in client.iter_messages(peer, limit=SCAN_LIMIT):
                collected.append(item)
                if len(collected) >= SCAN_LIMIT:
                    break
            return collected

        try:
            messages = await asyncio.wait_for(_collect(), timeout=SCAN_TIMEOUT)
        except Exception:                            # noqa: BLE001
            messages = None
    for message in list(messages or []):
        sender = getattr(message, "sender", None)
        if peers.user_identifier(getattr(message, "sender_id", None)) != uid \
                and peers.user_identifier(sender) != uid:
            continue
        if sender is None and hasattr(message, "get_sender"):
            try:
                sender = await asyncio.wait_for(
                    message.get_sender(), timeout=10.0)
            except Exception:                        # noqa: BLE001
                continue
        valid = _valid_user(sender, uid)
        if valid is not None:
            return valid
    return None


async def _resolve_owner(bot, uid, gkey):
    """entityِ مالک: کش ← کشِ موتورِ محدودیت پیام ← get_entity ← یوزرنیمِ
    ذخیره‌شده ← اسکنِ پیام‌های خودِ مالک در همین گروه."""
    cached = _OWNER_CACHE.get(int(uid))
    if cached is not None:
        return cached
    entity = None
    try:
        from . import message_limit

        entity = _valid_user(message_limit.cached_user_entity(bot, uid), uid)
    except Exception:                                # noqa: BLE001
        entity = None
    if entity is None:
        entity = _valid_user(await _try_get_entity(bot, int(uid)), uid)
    if entity is None:
        record = _admin_record(gkey, uid)
        uname = str(record.get("username") or "").strip().lstrip("@")
        if uname:
            entity = _valid_user(await _try_get_entity(bot, uname), uid)
            if entity is None:
                entity = _valid_user(
                    await _try_get_entity(bot, "@" + uname), uid)
    if entity is None:
        entity = await _scan_group_sender(bot, gkey, uid)
    if entity is not None:
        _OWNER_CACHE[int(uid)] = entity
    return entity


async def _group_label(bot, gkey, stored_title):
    """عنوانِ گروه: رکوردِ گروه ← رکوردِ انقضا ← resolve؛ وگرنه ``None``."""
    title = " ".join(str(stored_title or "").split())
    if title:
        return title
    try:
        record = group_expiry.get_record(gkey) or {}
        title = " ".join(str(record.get("title") or "").split())
        if title:
            return title
    except Exception:                                # noqa: BLE001
        pass
    if gkey in _GROUP_CACHE:
        return _GROUP_CACHE[gkey]
    entity = await _try_get_entity(bot, peers.group_peer(bot, gkey))
    label = None
    if entity is not None:
        for attr in ("title", "name"):
            value = " ".join(str(getattr(entity, attr, "") or "").split())
            if value:
                label = value
                break
    if label:
        _GROUP_CACHE[gkey] = label
    return label


def _still_valid(gkey) -> bool:
    """گروه تاریخِ انقضای ثبت‌شده دارد و هنوز هم نگذشته است."""
    try:
        return bool(group_expiry.has_expiry(gkey)
                    and not group_expiry.is_expired(gkey))
    except Exception:                                # noqa: BLE001
        return False


async def collect_rows(bot, logger=None):
    """فهرستِ ``(uid, برچسبِ مالک, برچسبِ گروه, entity)`` مالکِ هر گروهِ
    معتبر (بدونِ شناسهٔ عددی در برچسب‌ها؛ ردیفِ ناشناس جا می‌افتد)."""
    try:
        data = group_storage.load_groups()
    except Exception as exc:                         # noqa: BLE001
        if logger is not None and hasattr(logger, "log_error"):
            logger.log_error(f"[REGISTERED_OWNERS] خواندنِ گروه‌ها ناموفق: {exc!r}")
        return []
    rows = []
    skipped = 0
    for gkey, group in (data or {}).items():
        if not isinstance(group, dict):
            continue
        owner_id = group.get("owner_id")
        if not owner_id:
            continue
        try:
            uid = int(owner_id)
        except (TypeError, ValueError):
            continue
        if not _still_valid(str(gkey)):
            continue
        entity = await _resolve_owner(bot, uid, str(gkey))
        if entity is not None:
            label = format_user(entity, fallback="کاربر")
        else:
            record = _admin_record(str(gkey), uid)
            uname = str(record.get("username") or "").strip().lstrip("@")
            aname = " ".join(str(record.get("name") or "").split())
            if uname:
                label = "@" + uname
            elif aname:
                label = aname
            else:
                skipped += 1
                continue
        group_label = await _group_label(bot, str(gkey), group.get("title"))
        if not group_label:
            skipped += 1
            continue
        rows.append((uid, label, group_label, entity))
    if skipped and logger is not None and hasattr(logger, "log_info"):
        logger.log_info(f"[REGISTERED_OWNERS] ردیفِ بدونِ هویت/عنوان جا افتاد: "
                        f"count={skipped}")
    return rows


async def _send_reply(bot, event, payload, logger=None):
    text, entities = payload
    try:
        return await call(
            lambda: event.reply(text, formatting_entities=entities),
            logger=logger, timeout=15.0, max_retry=2,
            what="REGISTERED_OWNERS CMD")
    except Exception as exc:                         # noqa: BLE001
        if logger is not None and hasattr(logger, "log_error"):
            logger.log_error(f"[REGISTERED_OWNERS] خطا در ارسال پاسخ: {exc!r}")
        return None


async def handle(bot, event, chat_id, user_id, sender, text, logger=None,
                 *, chat=None) -> bool:
    """``True`` یعنی پیام مصرف شد.

    در گروه و در پیویِ مالکِ سراسری کار می‌کند (لیستِ همهٔ گروه‌هاست و به
    چتِ جاری وابسته نیست)؛ مسیرِ پیوی از ``handlers.private_handler`` وصل
    شده است.
    """
    if not claims(chat_id, user_id, text):
        return False
    log = logger or getattr(bot, "logger", None)
    if not _is_main_global_owner(user_id):
        if log is not None and hasattr(log, "log_info"):
            log.log_info(f"[REGISTERED_OWNERS] رد شد (غیرِ مالکِ سراسری) "
                         f"chat={chat_id} user={user_id}")
        return True

    rows = await collect_rows(bot, log)
    if not rows:
        await _send_reply(bot, event, texts.registered_owners_empty(), log)
        return True

    text_out, entities = texts.registered_owners_list(
        [(label, group_label) for _uid, label, group_label, _e in rows])
    entities = list(entities)
    # کاربرِ بدونِ یوزرنیم: نامِ نمایشی‌اش منشنِ کلیکی می‌شود (کلیک ⇒ پروفایل).
    cursor = 0
    for uid, label, _group_label_text, entity in rows:
        index = text_out.find(label, cursor) if label else -1
        if index < 0:
            continue
        cursor = index + len(label)
        if str(label).startswith("@"):
            continue
        ent = await peers.mention_name_entity(
            bot, text_out, label, uid, entity, start=index)
        if ent is not None:
            entities.append(ent)
    await _send_reply(bot, event, (text_out, entities), log)
    return True
