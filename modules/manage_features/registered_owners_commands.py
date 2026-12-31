# -*- coding: utf-8 -*-
"""🎛️ روترِ دستورِ «ثبت شده ها» — لیستِ مالکِ ثبت‌شدهٔ هر گروه.

* فقط **مالکِ سراسریِ اصلی** (همان شناسهٔ ``config/owner.json``) می‌تواند
  از این دستور استفاده کند؛ مالکِ گروه، ادمینِ ثبت‌شده و کاربرِ عادی
  پاسخی نمی‌گیرند.
* هر خط: مالکِ ثبت‌شدهٔ همان گروه جلوی گروهِ خودش — با یوزرنیم اگر دارد،
  وگرنه نامِ نمایشی‌اش با منشنِ کلیکی (کلیک ⇒ پروفایل).
* قالب‌ها در ``texts`` (§۱۳)؛ کلِ متن Bold و عنوان داخل نقل‌قول.
"""
from __future__ import annotations

import asyncio

from modules import group_storage
from modules.user_display import format_user

from . import peers, texts
from .rpc import call

COMMAND = "ثبت شده ها"

_OWNER_CACHE: dict = {}   # user_id → entity یا None (کَشِ resolve)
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
    return is_command(text)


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


async def _resolve_owner(bot, uid):
    if uid in _OWNER_CACHE:
        return _OWNER_CACHE[uid]
    entity = None
    client = getattr(bot, "client", None)
    getter = getattr(client, "get_entity", None) if client else None
    if callable(getter):
        try:
            entity = await asyncio.wait_for(getter(int(uid)), timeout=10.0)
        except Exception:                            # noqa: BLE001
            entity = None
    if entity is not None and peers.user_identifier(entity) != int(uid):
        entity = None
    _OWNER_CACHE[int(uid)] = entity
    return entity


async def _group_label(bot, gkey, stored_title, logger=None):
    title = str(stored_title or "").strip()
    if title:
        return title
    if gkey in _GROUP_CACHE:
        return _GROUP_CACHE[gkey]
    label = str(gkey)
    client = getattr(bot, "client", None)
    getter = getattr(client, "get_entity", None) if client else None
    if callable(getter):
        try:
            peer = peers.group_peer(bot, gkey)
            entity = await asyncio.wait_for(getter(peer), timeout=10.0)
            for attr in ("title", "name"):
                value = str(getattr(entity, attr, "") or "").strip()
                if value:
                    label = value
                    break
        except Exception:                            # noqa: BLE001
            pass
    _GROUP_CACHE[gkey] = label
    return label


async def collect_rows(bot, logger=None):
    """فهرستِ ``(uid, برچسبِ مالک, برچسبِ گروه, entity)`` مالکِ هر گروه."""
    try:
        data = group_storage.load_groups()
    except Exception as exc:                         # noqa: BLE001
        if logger is not None and hasattr(logger, "log_error"):
            logger.log_error(f"[REGISTERED_OWNERS] خواندنِ گروه‌ها ناموفق: {exc!r}")
        return []
    rows = []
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
        entity = await _resolve_owner(bot, uid)
        if entity is not None:
            label = format_user(entity, fallback="کاربر")
        else:
            label = str(uid)
        group_label = await _group_label(bot, str(gkey),
                                         group.get("title"), logger)
        rows.append((uid, label, group_label, entity))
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
    if not is_command(text):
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
