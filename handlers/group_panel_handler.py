# -*- coding: utf-8 -*-
"""Text-driven group panel for the registered owner of the current group."""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time

from modules import group_panel_texts as texts
from modules.group_admin_manager import is_registered_group_owner
from modules.group_id import normalize_group_id
from modules.group_storage import update_group_title

FLOW_TTL = 300.0
_FLOWS = {}
_BUSY = set()
ACTION_TIMEOUT = 45.0
PHOTO_TIMEOUT = 120.0
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize(value):
    text = str(value or "").translate(_DIGITS)
    text = (text.replace("ي", "ی").replace("ك", "ک")
            .replace("\u200c", " ").replace("\u200f", "")
            .replace("\u200e", "").replace("\ufeff", ""))
    return " ".join(text.split()).strip()


def _key(chat_id, user_id):
    return normalize_group_id(chat_id), str(user_id)


def _get_flow(chat_id, user_id):
    flow = _FLOWS.get(_key(chat_id, user_id))
    if flow and time.monotonic() - flow["updated"] > FLOW_TTL:
        _FLOWS.pop(_key(chat_id, user_id), None)
        return None
    return flow


def is_command(text):
    return normalize(text) == "پنل گروه"


def is_awaiting(chat_id, user_id):
    return chat_id is not None and user_id is not None and _get_flow(chat_id, user_id) is not None


async def _send(event, payload):
    text, entities = payload
    return await event.reply(text, formatting_entities=list(entities or ()))


def _owner_ok(chat_id, user_id):
    return is_registered_group_owner(chat_id, user_id)


def _message(event):
    return getattr(event, "message", None)


def _has_image_media(event):
    message = _message(event)
    if message is None:
        return False
    if getattr(message, "photo", None) is not None or getattr(event, "photo", None) is not None:
        return True
    media = getattr(message, "media", None)
    if media is not None and "photo" in type(media).__name__.lower():
        return True
    document = (getattr(message, "document", None)
                or getattr(media, "document", None))
    return str(getattr(document, "mime_type", "") or "").lower().startswith("image/")


async def _set_group_photo(bot, event, chat_id):
    message = _message(event)
    if not _has_image_media(event):
        await event.reply("❌ عکس یا فایل تصویری دریافت نشد؛ عکس را به‌صورت رسانه بفرستید.")
        return False
    suffix = ".jpg"
    document = getattr(message, "document", None)
    mime = str(getattr(document, "mime_type", "") or "")
    if mime.endswith("png"):
        suffix = ".png"
    elif mime.endswith("webp"):
        suffix = ".webp"
    fd, path = tempfile.mkstemp(prefix="foxora_group_photo_", suffix=suffix)
    os.close(fd)
    try:
        download = getattr(message, "download_media", None)
        if callable(download):
            downloaded = await download(file=path)
        else:
            downloader = getattr(bot.client, "download_media", None)
            if not callable(downloader):
                raise RuntimeError("این نسخهٔ کتابخانه دریافت رسانه را پشتیبانی نمی‌کند")
            downloaded = await downloader(message, file=path)
        actual_path = downloaded if isinstance(downloaded, (str, os.PathLike)) else path
        if not os.path.isfile(actual_path) or os.path.getsize(actual_path) <= 0:
            raise RuntimeError("دانلود عکس کامل نشد")
        await bot.group_actions.change_photo(chat_id, str(actual_path))
        await event.reply("🖼️ عکس گروه تغییر کرد ✅")
        return True
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _permission_input(raw):
    text = normalize(raw).lower()
    match = re.fullmatch(r"(.+?)\s+(روشن|خاموش)", text)
    if not match:
        return None
    label, state = match.groups()
    for shown_label, flags in texts.RIGHTS_ROWS:
        if normalize(shown_label).lower() == label:
            return flags, state == "روشن", shown_label
    # Common spellings that owners may type instead of the displayed label.
    aliases = {
        "عکس ها": "عکس ها", "عکسها": "عکس ها", "تصاویر": "عکس ها",
        "ویدیوها": "ویدیو ها", "ویدئو ها": "ویدیو ها", "ویدئوها": "ویدیو ها",
        "استیکر و گیف": "استیکر و گیف ها", "گیف و استیکر": "استیکر و گیف ها",
        "موزیک": "موزیک ها", "موسیقی": "موزیک ها", "فایل": "فایل ها",
        "صوتی ها": "پیام های صوتی", "پیام صوتی": "پیام های صوتی",
        "ویدیویی ها": "پیام های ویدیویی", "پیام ویدیویی": "پیام های ویدیویی",
        "لینک": "ارسال لینک", "ارسال لینک ها": "ارسال لینک",
        "سنجاق پیام ها": "سنجاق کردن پیام ها", "تغییر اطلاعات": "تغییر اطلاعات گروه",
        "ارسال متن": "ارسال پیام متنی", "پیام متنی": "ارسال پیام متنی",
        "افزودن عضو": "افزودن اعضا",
    }
    canonical = aliases.get(label)
    for shown_label, flags in texts.RIGHTS_ROWS:
        if shown_label == canonical:
            return flags, state == "روشن", shown_label
    return None


async def _handle(bot, event, chat_id, user_id, raw_text, *, logger=None):
    """Handle the panel command and its short, owner-scoped follow-up flow."""
    if chat_id is None or user_id is None or getattr(event, "is_private", False):
        return False
    raw = normalize(raw_text)
    key = _key(chat_id, user_id)
    command = raw == "پنل گروه"
    flow = _get_flow(chat_id, user_id)
    if not command and flow is None:
        return False

    if not _owner_ok(chat_id, user_id):
        _FLOWS.pop(key, None)
        await event.reply("⛔ فقط مالک ثبت‌شدهٔ همین گروه می‌تواند از پنل استفاده کند.")
        return True

    if command:
        _FLOWS[key] = {"phase": "menu", "updated": time.monotonic()}
        await _send(event, texts.menu())
        return True

    if raw in {"انصراف پنل", "لغو پنل", "لغو"}:
        _FLOWS.pop(key, None)
        await event.reply("✅ عملیات پنل لغو شد.")
        return True

    if flow["phase"] == "menu" and not (raw.isdigit() and 1 <= int(raw) <= 9):
        _FLOWS.pop(key, None)
        return False
    if (flow["phase"] == "rights"
            and not re.search(r"\s+(?:روشن|خاموش)$", raw)):
        _FLOWS.pop(key, None)
        return False

    if flow["phase"] == "menu" and raw.isdigit() and 1 <= int(raw) <= 9:
        option = int(raw)
        if option in (1, 2, 4):
            phase = {1: "about", 2: "title", 4: "photo"}[option]
            _FLOWS[key] = {"phase": phase, "updated": time.monotonic()}
            await _send(event, texts.action_prompt(option))
            return True
        if option in (5, 6, 8):
            phase = {5: "members", 6: "reactions", 8: "invite"}[option]
            _FLOWS[key] = {"phase": phase, "updated": time.monotonic()}
            await _send(event, texts.choice_prompt(option))
            return True
        if option == 3:
            _FLOWS.pop(key, None)
            await event.reply(
                "👤 برای افزودن مدیر، روی پیام کاربر موردنظر ریپلای کنید و «ادمین گروه» بفرستید."
            )
            return True
        if option == 7:
            _FLOWS.pop(key, None)
            await event.reply(
                "🚪 برای اخراج کاربر، روی پیام او ریپلای کنید و «اخراج» بفرستید."
            )
            return True
        if option == 9:
            actions = getattr(bot, "group_actions", None)
            if actions is None or not hasattr(actions, "get_group_settings"):
                await event.reply("❌ تنظیمات گروه در این نسخه در دسترس نیست.")
                return True
            try:
                current = await actions.get_group_settings(chat_id)
            except Exception as error:
                if logger:
                    logger.log_error(f"GROUP PANEL RIGHTS READ FAILED: {error!r}")
                await event.reply("❌ نتوانستم وضعیت اختیارات گروه را از سرور بخوانم.")
                return True
            _FLOWS[key] = {"phase": "rights", "updated": time.monotonic()}
            await _send(event, texts.rights_board(current))
            return True
        await _send(event, texts.unavailable(option))
        return True

    if flow["phase"] == "menu":
        await event.reply("🔎 یک گزینه از 1 تا 9 انتخاب کنید؛ برای لغو «انصراف پنل» را بفرستید.")
        return True

    if flow["phase"] in {"members", "reactions", "invite"}:
        mode = None
        if raw in {"1", "روشن", "فعال", "روشن کردن"}:
            mode = 1
        elif raw in {"2", "خاموش", "غیرفعال", "غیر فعال", "خاموش کردن"}:
            mode = 2
        if mode is None:
            await event.reply("❌ یکی از گزینه‌های 1 یا 2 را بفرستید؛ برای لغو «انصراف پنل».")
            return True
        try:
            if flow["phase"] == "members":
                await bot.group_actions.set_participants_hidden(chat_id, mode == 1)
                answer = "🔷 نمایش اعضا روشن شد؛ فهرست اعضا فقط برای مدیران قابل مشاهده است." \
                    if mode == 1 else "🔷 نمایش اعضا خاموش شد؛ محدودیت نمایش فهرست مدیران برداشته شد."
                _FLOWS.pop(key, None)
                await _send(event, texts.result(answer))
                return True
            if flow["phase"] == "reactions":
                enabled = mode == 1
                await bot.group_actions.set_group_reactions(chat_id, enabled)
                answer = "✅ واکنش‌های گروه روشن شد." if enabled \
                    else "✅ واکنش‌های گروه خاموش شد."
                _FLOWS.pop(key, None)
                await _send(event, texts.result(answer))
                return True
            if mode == 1:
                link = await bot.group_actions.get_group_invite_link(chat_id)
                if not link:
                    flow["updated"] = time.monotonic()
                    await event.reply("ℹ️ لینک فعالی پیدا نشد؛ همین‌جا «2» را بفرستید تا لینک جدید ساخته شود.")
                    return True
                _FLOWS.pop(key, None)
                await _send(event, texts.invite_link(link))
                return True
            link = await bot.group_actions.create_or_replace_invite_link(chat_id)
            _FLOWS.pop(key, None)
            await _send(event, texts.invite_link(link, replaced=True))
            return True
        except Exception as error:
            if logger:
                logger.log_error(
                    f"GROUP PANEL {flow['phase'].upper()} FAILED chat_id={chat_id}: {error!r}"
                )
            _FLOWS.pop(key, None)
            await event.reply(
                "❌ سرور تغییر را نپذیرفت یا امکان تأییدش نبود؛ "
                "ادمین‌بودن ربات، مجوز تغییر اطلاعات و محدودیت‌های گروه را بررسی کنید."
            )
            return True

    if flow["phase"] == "about":
        about = "" if raw == "پاک کردن" else str(raw_text or "")
        try:
            await bot.group_actions.change_description(chat_id, about)
        except Exception as error:
            if logger:
                logger.log_error(f"GROUP PANEL ABOUT FAILED chat_id={chat_id}: {error!r}")
            _FLOWS.pop(key, None)
            await event.reply("❌ ویرایش بیوگرافی گروه انجام نشد؛ مجوز تغییر اطلاعات را بررسی کنید.")
            return True
        _FLOWS.pop(key, None)
        await event.reply("✅ بیوگرافی گروه تغییر کرد." if about else "✅ بیوگرافی گروه پاک شد.")
        return True

    if flow["phase"] == "title":
        if not raw or raw.isdigit():
            await event.reply("❌ نام گروه را به‌صورت متن بفرستید؛ برای لغو «انصراف پنل».")
            return True
        try:
            await bot.group_actions.change_title(chat_id, raw)
            update_group_title(chat_id, raw)
        except Exception as error:
            if logger:
                logger.log_error(f"GROUP PANEL TITLE FAILED chat_id={chat_id}: {error!r}")
            _FLOWS.pop(key, None)
            await event.reply("❌ تغییر نام گروه انجام نشد؛ دسترسی ادمین ربات و خطای سرور را بررسی کنید.")
            return True
        _FLOWS.pop(key, None)
        await event.reply("✅ نام گروه تغییر کرد.")
        return True

    if flow["phase"] == "photo":
        if not _has_image_media(event):
            await event.reply("🖼️ لطفاً عکس را به‌صورت عکس یا فایل تصویری بفرستید؛ برای لغو «انصراف پنل».")
            return True
        try:
            _FLOWS.pop(key, None)
            await _set_group_photo(bot, event, chat_id)
        except Exception as error:
            if logger:
                logger.log_error(f"GROUP PANEL PHOTO FAILED chat_id={chat_id}: {error!r}")
            await event.reply("❌ تعویض عکس گروه انجام نشد؛ فایل عکس و دسترسی تغییر اطلاعات گروه را بررسی کنید.")
        return True

    if flow["phase"] == "rights":
        setting = _permission_input(raw)
        if setting is None:
            await event.reply(
                "❌ دستور را مثل نمونه بفرستید: «تغییر اطلاعات گروه خاموش» یا «ارسال پیام متنی روشن»."
            )
            return True
        flags, enabled, label = setting
        try:
            await bot.group_actions.set_group_settings(chat_id, flags, enabled)
            current = await bot.group_actions.get_group_settings(chat_id)
        except Exception as error:
            if logger:
                logger.log_error(f"GROUP PANEL RIGHTS WRITE FAILED chat_id={chat_id}: {error!r}")
            await event.reply("❌ سرور تغییر این اختیار را تأیید نکرد؛ وضعیت گروه را دوباره بررسی کنید.")
            return True
        flow["updated"] = time.monotonic()
        await _send(event, texts.rights_board(current))
        await event.reply(f"✅ {label} {'روشن' if enabled else 'خاموش'} شد.")
        return True

    _FLOWS.pop(key, None)
    return False


async def handle(bot, event, chat_id, user_id, raw_text, *, logger=None):
    """Bound one owner interaction, including downloads and server read-back.

    Only a verified owner enters the interactive RPC context. Busy state is
    per group/user and is always cleared; unrelated groups remain responsive.
    No automatic retry of writes: a timeout can mean the server applied it.
    """
    if chat_id is None or user_id is None or getattr(event, "is_private", False):
        return False
    flow = _get_flow(chat_id, user_id)
    if not is_command(raw_text) and flow is None:
        return False
    if not _owner_ok(chat_id, user_id):
        return await _handle(bot, event, chat_id, user_id, raw_text, logger=logger)
    key = _key(chat_id, user_id)
    if key in _BUSY:
        await event.reply("⏳ درخواست قبلی پنل هنوز در حال انجام است؛ کمی صبر کنید.")
        return True
    _BUSY.add(key)

    async def run():
        from modules.rpc_governor import interactive_admin
        with interactive_admin():
            return await _handle(
                bot, event, chat_id, user_id, raw_text, logger=logger)

    timeout = PHOTO_TIMEOUT if flow and flow["phase"] == "photo" else ACTION_TIMEOUT
    try:
        return await asyncio.wait_for(run(), timeout=timeout)
    except asyncio.TimeoutError:
        _FLOWS.pop(key, None)
        if logger:
            logger.log_error(f"GROUP PANEL TIMEOUT chat_id={chat_id} timeout_s={timeout}")
        await asyncio.wait_for(event.reply(
            "⌛ مهلت عملیات پنل تمام شد. ممکن است تغییر روی سرور انجام شده باشد؛ "
            "قبل از تکرار وضعیت گروه را بررسی کنید. برای شروع دوباره «پنل گروه» را بفرستید."
        ), timeout=10.0)
        return True
    except asyncio.CancelledError:
        _FLOWS.pop(key, None)
        raise
    except Exception as error:
        _FLOWS.pop(key, None)
        if logger:
            logger.log_error(f"GROUP PANEL FAILED chat_id={chat_id}: {error!r}")
        await asyncio.wait_for(event.reply(
            "❌ عملیات پنل کامل نشد؛ وضعیت گروه و دسترسی ربات را بررسی کنید "
            "و برای شروع دوباره «پنل گروه» را بفرستید."
        ), timeout=10.0)
        return True
    finally:
        _BUSY.discard(key)
