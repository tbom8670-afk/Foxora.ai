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
* رکوردهای تکراریِ یک گروه زیرِ دو شکلِ کلید (راو ``-100…`` و کوتاه)
  روی هم **ادغام** می‌شوند و مثلِ ``group_storage.get_group_owner``
  رکوردِ راو authoritative است؛ پس بعد از انتقالِ مالکیت فقط ردیفِ
  مالکِ جدید می‌آید.
* هویتِ مالک از کش‌ها، ``get_entity``، یوزرنیمِ رکوردِ ادمین،
  شرکت‌کنندگانِ گروه و پیام‌های خودِ مالک پیدا می‌شود (ثبتِ مالک رکوردِ
  ادمینی با یوزرنیم نمی‌سازد). هیچ شناسهٔ عددی در خروجی نمی‌آید: اگر
  مالک یا عنوانِ گروه از هیچ مسیری پیدا نشد، آن ردیف جا می‌افتد.
* قالب‌ها در ``texts`` (§۱۳)؛ کلِ متن Bold و عنوان داخل نقل‌قول.
"""
from __future__ import annotations

import asyncio
import inspect

from modules import group_expiry, group_storage
from modules.group_id import CHANNEL_ID_OFFSET, normalize_group_id
from modules.user_display import format_user

from . import peers, texts
from .rpc import call

COMMAND = "ثبت شده ها"
SCAN_LIMIT = 300
PARTICIPANT_LIMIT = 1000
SCAN_TIMEOUT = 15.0

_OWNER_CACHE: dict = {}   # user_id → entityِ نام‌دار (فقط موفقیتِ کامل)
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


def _entity_label(entity) -> str:
    """برچسبِ واقعیِ یک entity (``@یوزرنیم`` یا نام)؛ خالی یعنی بی‌نام."""
    return str(format_user(entity, fallback="") or "").strip()


# ---------------------------------------------------------------------------
# ادغامِ رکوردهای تکراریِ یک گروه (کلیدِ راو و کوتاه)
# ---------------------------------------------------------------------------

def _record_score(raw_key, canon):
    """اولویتِ رکورد: راوِ ``-100…`` ← کوتاهِ canonical ← بقیه.

    همان ترجیحی که ``group_storage._group_key`` برای شناسهٔ زندهٔ گروه
    دارد؛ پس مالکی که انتقال/ثبت تازه روی رکوردِ authoritative می‌نویسد
    برنده است.
    """
    try:
        value = int(raw_key)
    except (TypeError, ValueError):
        return 2
    if value <= -CHANNEL_ID_OFFSET:
        return 0
    return 1 if str(raw_key) == canon else 2


def _canonical_groups(data):
    """یک رکوردِ ادغام‌شده به‌ازای هر گروهِ واقعی.

    خروجی: فهرستِ ``{key, owner_id, title}`` به ترتیبِ اولین ظهور.
    """
    grouped: dict = {}
    order: list = []
    for raw_key, record in (data or {}).items():
        if not isinstance(record, dict):
            continue
        canon = normalize_group_id(raw_key)
        if canon not in grouped:
            grouped[canon] = []
            order.append(canon)
        grouped[canon].append((str(raw_key), record))

    merged = []
    for canon in order:
        records = sorted(grouped[canon],
                           key=lambda item: _record_score(item[0], canon))
        owner_id = None
        title = ""
        for _raw, record in records:
            if owner_id is None and record.get("owner_id"):
                owner_id = record.get("owner_id")
            if not title:
                title = " ".join(str(record.get("title") or "").split())
            if owner_id is not None and title:
                break
        merged.append({"key": canon, "owner_id": owner_id, "title": title})
    return merged


def _admin_entries(canon):
    """همهٔ رکوردهای ادمینِ گروه از همهٔ شکل‌های کلید، ادغام‌شده."""
    entries = []
    try:
        from modules import admin_storage

        data = admin_storage.load_admins() or {}
        for key, value in data.items():
            try:
                if normalize_group_id(key) != canon:
                    continue
            except Exception:                        # noqa: BLE001
                continue
            for entry in value or []:
                if isinstance(entry, dict):
                    entries.append(entry)
    except Exception:                                # noqa: BLE001
        pass
    return entries


def _admin_record(canon, uid):
    """بهترین رکوردِ این کاربر: اولیِ یوزرنیم‌دار، وگرنه نام‌دار، وگرنه اولی."""
    named = {}
    for entry in _admin_entries(canon):
        if str(entry.get("user_id")) != str(uid):
            continue
        if entry.get("username"):
            return entry
        if entry.get("name") and not named:
            named = entry
    return named


# ---------------------------------------------------------------------------
# پیدا کردنِ هویتِ مالک
# ---------------------------------------------------------------------------

def _cache_lookup(bot, uid):
    """کش‌های موجودِ ربات: کشِ محدودیتِ پیام و کشِ peerهای پاسخ."""
    try:
        from . import message_limit

        entity = _valid_user(message_limit.cached_user_entity(bot, uid), uid)
        if entity is not None:
            return entity
    except Exception:                                # noqa: BLE001
        pass
    cache = getattr(bot, "reply_input_peer_cache", None) if bot else None
    if isinstance(cache, dict):
        for key in (int(uid), str(uid)):
            entity = _valid_user(cache.get(key), uid)
            if entity is not None:
                return entity
        for value in list(cache.values()):
            entity = _valid_user(value, uid)
            if entity is not None:
                return entity
    return None


async def _scan_participants(bot, canon, uid):
    """مالک میانِ شرکت‌کنندگانِ گروه (entityِ کامل با یوزرنیم/نام)."""
    client = getattr(bot, "client", None) if bot else None
    getter = getattr(client, "get_participants", None) if client else None
    if not callable(getter):
        return None
    peer = peers.group_peer(bot, canon)
    result = None
    for kwargs in ({"limit": PARTICIPANT_LIMIT}, {}):
        try:
            result = getter(peer, **kwargs)
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, timeout=SCAN_TIMEOUT)
            break
        except TypeError:
            continue
        except Exception:                            # noqa: BLE001
            return None
    if result is None:
        return None
    items = []
    try:
        if hasattr(result, "__aiter__"):
            async for item in result:
                items.append(item)
                if len(items) >= PARTICIPANT_LIMIT:
                    break
        else:
            items = list(result)
    except Exception:                                # noqa: BLE001
        return None
    for entity in items:
        valid = _valid_user(entity, uid)
        if valid is not None:
            return valid
    return None


async def _scan_group_sender(bot, canon, uid):
    """پیدا کردنِ entityِ زندهٔ مالک از پیام‌های خودش در گروهِ خودش."""
    client = getattr(bot, "client", None) if bot else None
    if client is None:
        return None
    peer = peers.group_peer(bot, canon)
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


async def _resolve_owner(bot, uid, canon):
    """بهترین entityِ مالک: entityِ نام‌دار برنده است؛ entityِ بی‌نام
    (فقط شناسه/هش دسترسی) فقط به‌عنوانِ پشتیبانِ منشن نگه داشته می‌شود.

    ترتیب: کش ← کش‌های ربات ← ``get_entity`` ← یوزرنیم/هشِ رکوردِ ادمین ←
    شرکت‌کنندگانِ گروه ← پیام‌های خودِ مالک در گروه.
    """
    uid = int(uid)
    cached = _OWNER_CACHE.get(uid)
    if cached is not None:
        return cached

    bare = None

    def _consider(entity):
        nonlocal bare
        valid = _valid_user(entity, uid)
        if valid is None:
            return None
        if _entity_label(valid):
            _OWNER_CACHE[uid] = valid
            return valid
        if bare is None:
            bare = valid
        return None

    entity = _consider(_cache_lookup(bot, uid))
    if entity is not None:
        return entity
    entity = _consider(await _try_get_entity(bot, uid))
    if entity is not None:
        return entity

    record = _admin_record(canon, uid)
    uname = str(record.get("username") or "").strip().lstrip("@")
    if uname:
        for target in (uname, "@" + uname):
            entity = _consider(await _try_get_entity(bot, target))
            if entity is not None:
                return entity
    access_hash = record.get("access_hash")
    if access_hash is not None:
        try:
            from splusthon.tl.types import InputPeerUser, InputUser

            for cls in (InputPeerUser, InputUser):
                try:
                    peer_obj = cls(uid, int(access_hash))
                except Exception:                    # noqa: BLE001
                    continue
                entity = _consider(await _try_get_entity(bot, peer_obj))
                if entity is not None:
                    return entity
        except Exception:                            # noqa: BLE001
            pass

    entity = _consider(await _scan_participants(bot, canon, uid))
    if entity is not None:
        return entity
    entity = _consider(await _scan_group_sender(bot, canon, uid))
    if entity is not None:
        return entity
    return bare


def _title_of(entity):
    if entity is None:
        return ""
    for attr in ("title", "name"):
        value = " ".join(str(getattr(entity, attr, "") or "").split())
        if value:
            return value
    return ""


async def _group_label(bot, canon, stored_title):
    """عنوانِ گروه: رکوردِ گروه ← رکوردِ انقضا ← کشِ کانال ← resolve."""
    title = " ".join(str(stored_title or "").split())
    if title:
        return title
    try:
        record = group_expiry.get_record(canon) or {}
        title = " ".join(str(record.get("title") or "").split())
        if title:
            return title
    except Exception:                                # noqa: BLE001
        pass
    title = _title_of(peers.channel_peer(bot, canon))
    if title:
        return title
    if canon in _GROUP_CACHE:
        return _GROUP_CACHE[canon]
    targets = [peers.group_peer(bot, canon)]
    try:
        short = int(canon)
        targets.append(-(CHANNEL_ID_OFFSET + short))
        targets.append(short)
    except (TypeError, ValueError):
        pass
    for target in targets:
        title = _title_of(await _try_get_entity(bot, target))
        if title:
            _GROUP_CACHE[canon] = title
            return title
    return ""


def _still_valid(canon) -> bool:
    """گروه تاریخِ انقضای ثبت‌شده دارد و هنوز هم نگذشته است."""
    try:
        return bool(group_expiry.has_expiry(canon)
                    and not group_expiry.is_expired(canon))
    except Exception:                                # noqa: BLE001
        return False


async def collect_rows(bot, logger=None):
    """فهرستِ ``(uid, برچسبِ مالک, برچسبِ گروه, entity)`` مالکِ هر گروهِ
    معتبر — هر گروهِ واقعی دقیقاً یک ردیف، بدونِ شناسهٔ عددی در برچسب‌ها."""
    try:
        data = group_storage.load_groups()
    except Exception as exc:                         # noqa: BLE001
        if logger is not None and hasattr(logger, "log_error"):
            logger.log_error(f"[REGISTERED_OWNERS] خواندنِ گروه‌ها ناموفق: {exc!r}")
        return []
    rows = []
    skipped = 0
    for group in _canonical_groups(data):
        canon = group["key"]
        owner_id = group["owner_id"]
        if not owner_id:
            continue
        try:
            uid = int(owner_id)
        except (TypeError, ValueError):
            continue
        if not _still_valid(canon):
            continue
        entity = await _resolve_owner(bot, uid, canon)
        label = _entity_label(entity) if entity is not None else ""
        if not label:
            record = _admin_record(canon, uid)
            uname = str(record.get("username") or "").strip().lstrip("@")
            aname = " ".join(str(record.get("name") or "").split())
            if uname:
                label = "@" + uname
            elif aname:
                label = aname
        if not label:
            # هیچ نام/یوزرنیمی پیدا نشد: شناسهٔ عددی نشان داده نمی‌شود.
            skipped += 1
            continue
        group_label = await _group_label(bot, canon, group["title"])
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
