"""پنلِ «تغییر اسپم» — فقط برای مالکِ ثبت‌شدهٔ سراسری.

همهٔ متن‌های نمایشی عیناً از قالب‌های مالک‌اند و خطِ خالی بینشان نیست؛
خط‌های نقل‌قولی (بولد+بلاک‌کوت) با entity ساخته می‌شوند.
"""
from __future__ import annotations

import re
import time

from modules import spam_settings
from modules.owner_check import is_global_owner

try:
    from splusthon.tl.types import MessageEntityBold, MessageEntityBlockquote
except Exception:  # pragma: no cover - در تستِ بدونِ کتابخانه
    class MessageEntityBold:
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length

    class MessageEntityBlockquote:
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length


MENU_HEADER = "سیستم خودکار اسپم گروه"
MENU_BODY = "انتخاب کنید کدام مورد اسپم را میخواهید تغییر دهید یا مشاهده کنید در چه حالتی می‌باشد"
MENU_OPTIONS = (
    "1- پیام متنی - پیام های ارسالی",
    "2- گیف ها",
    "3- ویدیو ها",
)
TEXT_EXAMPLE = "3 پیام × 10 ثانیه"
GIF_EXAMPLE = "اسپم گیف 4"
VIDEO_EXAMPLE = "4 ویدیو × 20 ثانیه"
SET_DONE_HEADER = "✅ تنظیم شد"

_MENU_PENDING_SECONDS = 300

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_TEXT_SET = re.compile(r"(\d+)\s*پیام\s*[×xX*]\s*(\d+)\s*ثانیه")
_GIF_SET = re.compile(r"اسپم\s*گیف\s*(\d+)")
_VIDEO_SET = re.compile(r"(\d+)\s*ویدیو\s*[×xX*]\s*(\d+)\s*ثانیه")


def _norm(text):
    value = str(text or "").translate(_DIGITS)
    value = value.replace("\u200c", " ").replace("\u064a", "\u06cc").replace("\u0643", "\u06a9")
    return " ".join(value.split())


def _u16(text):
    return len(str(text).encode("utf-16-le")) // 2


def _entities(segments):
    entities = []
    offset = 0
    for text, quoted in segments:
        length = _u16(text)
        if quoted:
            entities.append(MessageEntityBlockquote(offset=offset, length=length))
            entities.append(MessageEntityBold(offset=offset, length=length))
        offset += length + 1
    return entities


async def _reply(event, segments):
    full = "\n".join(text for text, _quoted in segments)
    entities = _entities(segments)
    try:
        await event.reply(full, formatting_entities=entities)
    except TypeError:
        await event.reply(full)


def _menu_segments():
    return (
        [(MENU_HEADER, True), (MENU_BODY, False)]
        + [(option, True) for option in MENU_OPTIONS]
    )


def _text_info_segments():
    limit, window = spam_settings.get_text()
    body = (
        f"حالت عادی و حال حاضر ربات {{ {limit} }} پیام در {window} ثانیه می‌باشد "
        f"در صورتی که یک کاربر {limit} پیام تکراری در {window} ثانیه ارسال کند متخلف شناخته خواهد شد\n"
        "🔺 برای تغییر دستور به صورت دلخواه این صورت بنویسید"
    )
    return [("تغییر اسپم پیام", True), (body, False), (TEXT_EXAMPLE, True)]


def _gif_info_segments():
    limit = spam_settings.get_gif_limit()
    body = (
        f"حالت عادی و حال حاضر ربات {{ {limit} }} گیف پی در پی می‌باشد "
        f"صورتی که یک کاربر {limit} گیف تکراری ارسال کند {spam_settings.GIF_MUTE_SECONDS} ثانیه سکوت می‌شود\n"
        "🔺 برای تغییر دستور به صورت دلخواه این صورت بنویسید"
    )
    return [("تغییر اسپم گیف", True), (body, False), (GIF_EXAMPLE, True)]


def _video_info_segments():
    limit, window = spam_settings.get_video()
    body = (
        f"حالت عادی و حال حاضر ربات {{{limit} }} ویدیو در {window} ثانیه می‌باشد "
        f"در صورتی که یک کاربر {limit} ویدیو تکراری طی مدت {window} ثانیه ارسال کند {spam_settings.VIDEO_MUTE_SECONDS} ثانیه سکوت می‌شود\n"
        "🔺 برای تغییر دستور به صورت دلخواه این صورت بنویسید"
    )
    return [("تغییر اسپم ویدیو", True), (body, False), (VIDEO_EXAMPLE, True)]


def _text_done_segments():
    limit, window = spam_settings.get_text()
    body = (
        f"اسپم متن از این پس {limit} پیام تکراری در {window} ثانیه خواهد بود "
        f"در صورتی که یک کاربر {limit} پیام تکراری در طول {window} ثانیه بفرستد متخلف شناسایی خواهد شد"
    )
    return [(SET_DONE_HEADER, True), (body, False)]


def _gif_done_segments():
    limit = spam_settings.get_gif_limit()
    body = (
        f"اسپم گیف از این پس {limit} گیف پی در پی خواهد بود "
        f"در صورتی که یک کاربر {limit} گیف تکراری ارسال کند {spam_settings.GIF_MUTE_SECONDS} ثانیه سکوت می‌شود"
    )
    return [(SET_DONE_HEADER, True), (body, False)]


def _video_done_segments():
    limit, window = spam_settings.get_video()
    body = (
        f"اسپم ویدیو از این پس {limit} ویدیو تکراری در {window} ثانیه خواهد بود "
        f"در صورتی که یک کاربر {limit} ویدیو تکراری در طول {window} ثانیه ارسال کند {spam_settings.VIDEO_MUTE_SECONDS} ثانیه سکوت می‌شود"
    )
    return [(SET_DONE_HEADER, True), (body, False)]


def _pending_map(bot):
    pending = getattr(bot, "_spam_settings_menu_pending", None)
    if pending is None:
        pending = bot._spam_settings_menu_pending = {}
    return pending


def _take_pending(bot, chat_id):
    pending = _pending_map(bot)
    key = str(chat_id)
    expiry = pending.pop(key, None)
    return expiry is not None and expiry > time.monotonic()


def _reset_gif_counters():
    try:
        from modules import gif_spam_detector
        gif_spam_detector.reset_counters()
    except Exception:
        pass


def _reset_video_counters():
    try:
        from modules import video_spam_detector
        video_spam_detector.reset_all_counters()
    except Exception:
        pass


async def handle(bot, event, chat_id, user_id, clean_text, message_text=None):
    """فقط مالک؛ پیامِ نامربوط دست‌نخورده برمی‌گردد (False)."""
    if not is_global_owner(user_id):
        return False
    norm = _norm(clean_text or message_text or "")

    match = _TEXT_SET.fullmatch(norm)
    if match:
        spam_settings.set_text(int(match.group(1)), int(match.group(2)))
        _take_pending(bot, chat_id)
        await _reply(event, _text_done_segments())
        return True

    match = _GIF_SET.fullmatch(norm)
    if match:
        spam_settings.set_gif(int(match.group(1)))
        _reset_gif_counters()
        _take_pending(bot, chat_id)
        await _reply(event, _gif_done_segments())
        return True

    match = _VIDEO_SET.fullmatch(norm)
    if match:
        spam_settings.set_video(int(match.group(1)), int(match.group(2)))
        _reset_video_counters()
        _take_pending(bot, chat_id)
        await _reply(event, _video_done_segments())
        return True

    if norm == "تغییر اسپم":
        _pending_map(bot)[str(chat_id)] = time.monotonic() + _MENU_PENDING_SECONDS
        await _reply(event, _menu_segments())
        return True

    info = {
        "تغییر اسپم پیام": _text_info_segments,
        "تغییر اسپم گیف": _gif_info_segments,
        "تغییر اسپم ویدیو": _video_info_segments,
    }
    if norm in info:
        _take_pending(bot, chat_id)
        await _reply(event, info[norm]())
        return True

    # انتخاب از منو: فقط وقتی همین چت تازه منو دیده باشد.
    pending = _pending_map(bot)
    expiry = pending.get(str(chat_id))
    if expiry is not None and expiry > time.monotonic():
        selection = {
            "1": _text_info_segments,
            "2": _gif_info_segments,
            "3": _video_info_segments,
            "پیام متنی": _text_info_segments,
            "گیف ها": _gif_info_segments,
            "ویدیو ها": _video_info_segments,
        }.get(norm)
        if selection is None:
            if norm.startswith("1-"):
                selection = _text_info_segments
            elif norm.startswith("2-"):
                selection = _gif_info_segments
            elif norm.startswith("3-"):
                selection = _video_info_segments
        if selection is not None:
            _take_pending(bot, chat_id)
            await _reply(event, selection())
            return True
    elif expiry is not None:
        pending.pop(str(chat_id), None)
    return False
