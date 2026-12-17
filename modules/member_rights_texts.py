# -*- coding: utf-8 -*-
"""قالب‌های متنی «اختیارات کاربر» و «رسانه ها» — Foxora.ai

هر سازنده در این ماژول یک جفت ``(text, entities)`` برمی‌گرداند که مستقیم به
``client.send_message(chat, text, formatting_entities=entities)`` یا
``event.reply(text, formatting_entities=entities)`` داده می‌شود.

قواعد ثابتِ قالب‌ها (هم‌راستا با تصاویر تأییدشدهٔ مالک):

* همهٔ خطوط **bold** هستند، به‌جز:
  - خط دومِ بلوک‌های دوخطی («آخرین بازدید …» و «همیشه») که «نازک» است،
  - خط جداکنندهٔ «- - - -» بین ردیف‌های رسانه.
* بین بلوک‌ها فقط **یک خط خالی** (یک اینتر) هست؛ خطوطِ یک بلوک با یک ``\\n``.
* ستون «وضعیت» با فاصله (space) تا عرض ثابتِ ``pad`` می‌شود. تنها تنظیم‌کنندهٔ
  ظاهریِ قالب همین دو عدد ``MEDIA_PAD`` و ``USER_PAD`` هستند؛ اگر در دستگاه
  دیگری ستون‌ها کمی جابه‌جا دیده شد، فقط عددها را ±۱ کنید.

هیچ متن یا عددی داخل کد هاردکد نشده که به وضعیت گروه/کاربر مربوط باشد؛
وضعیت‌ها از ``allowed`` (دیکشنریِ پرچمِ API → «مجاز است؟») خوانده می‌شوند.
"""
from __future__ import annotations

import datetime as _dt
import re as _re

try:  # موجود در splusthon (LAYER 182)
    from splusthon.tl.types import MessageEntityBlockquote, MessageEntityBold
except ImportError:  # pragma: no cover - فقط برای تست/محیط بدون کتابخانه
    MessageEntityBold = None
    MessageEntityBlockquote = None


# ---------------------------------------------------------------------------
# تنظیمات ظاهری (تنها اعداد قابل تغییر)
# ---------------------------------------------------------------------------
#: فاصلهٔ اضافیِ ستون (برحسب em) بعد از بلندترین برچسبِ همان پنل.
MEDIA_PAD = 1.0
USER_PAD = 1.0
SEPARATOR_DASHES = 19   # تعداد «- » در خط جداکنندهٔ ردیف‌های رسانه

STATE_ON = "روشن"
STATE_OFF = "خاموش"
MARK_ON = "◽"          # ◽ رسانه/دسترسی باز
MARK_OFF = "◾"          # ◾ بسته/مسدود
MARK_COUNT = "◽"       # نشانهٔ ردیف «ارسال رسانه» (x/8) — همیشه روشن

HEADER_MEDIA = "رسانه ها"
HEADER_ASK = "این کاربر چه کارهایی میتواند انجام دهد؟"

# ---------------------------------------------------------------------------
# نگاشت برچسب‌ها به پرچم‌های واقعی ChatBannedRights (معکوس: True = مسدود)
# ---------------------------------------------------------------------------
# ردیف‌های پنل «رسانه ها» = پیش‌فرضِ گروه (messages.editChatDefaultBannedRights)
MEDIA_ROWS = (
    ("عکس ها", ("send_photos",)),
    ("ویدیو ها.", ("send_videos",)),
    ("فایل ها.", ("send_docs",)),
    ("موزیک ها.", ("send_audios",)),
    ("پیام های صوتی.", ("send_voices",)),
    ("پیام های ویدیویی.", ("send_roundvideos",)),
    ("استیکر و گیف ها.", ("send_stickers", "send_gifs")),
    ("نظرسنجی ها.", ("send_polls",)),
)
LINK_ROW = ("ارسال لینک.", ("embed_links",))
MEDIA_PANEL_ROWS = MEDIA_ROWS + (LINK_ROW,)   # ۹ ردیف تصویر
MEDIA_COUNT_TOTAL = len(MEDIA_ROWS)           # مخرجِ «0/8»: بدون ردیف لینک

# ردیف‌های پنل «اختیارات کاربر» = محدودیتِ تک‌کاربره (channels.editBanned)
USER_MEDIA_LABEL = "ارسال رسانه."
USER_ROWS = (
    ("ارسال پیام", ("send_messages", "send_plain")),
    (USER_MEDIA_LABEL, ("send_media",)),
    ("افزودن اعضا", ("invite_users",)),
    ("سنجاق کردن پیام ها.", ("pin_messages",)),
    ("تغییر اطلاعات گروه.", ("change_info",)),
)


# ---------------------------------------------------------------------------
# ابزارهای پایه
# ---------------------------------------------------------------------------
#: عرض تقریبیِ هر نویسه برحسب em (فونت‌های فارسیِ رایج). تنها کاربردش
#: ستون‌بندیِ «◾/◽» است؛ نه اندازه‌گیریِ دقیقِ پیکسلی.
_CHAR_WIDTH = {
    "ا": 0.27, "آ": 0.32, "أ": 0.28, "إ": 0.28, "ب": 0.44, "پ": 0.45,
    "ت": 0.39, "ث": 0.44, "ج": 0.34, "چ": 0.38, "ح": 0.34, "خ": 0.36,
    "د": 0.35, "ذ": 0.35, "ر": 0.33, "ز": 0.33, "ژ": 0.36, "س": 0.44,
    "ش": 0.47, "ص": 0.44, "ض": 0.47, "ط": 0.44, "ظ": 0.46, "ع": 0.38,
    "غ": 0.40, "ف": 0.40, "ق": 0.42, "ک": 0.45, "گ": 0.46, "ل": 0.27,
    "م": 0.44, "ن": 0.44, "و": 0.36, "ه": 0.38, "ی": 0.36, "ي": 0.36,
    "ك": 0.45, "ء": 0.22, "ئ": 0.36, "ة": 0.38, "ۀ": 0.40,
    ".": 0.25, ":": 0.25, "،": 0.25, "؛": 0.25, "«": 0.38, "»": 0.38,
    "/": 0.40, "-": 0.33, "0": 0.50, "1": 0.50, "2": 0.50, "3": 0.50,
    "4": 0.50, "5": 0.50, "6": 0.50, "7": 0.50, "8": 0.50, "9": 0.50,
    "۰": 0.50, "۱": 0.50, "۲": 0.50, "۳": 0.50, "۴": 0.50, "۵": 0.50,
    "۶": 0.50, "۷": 0.50, "۸": 0.50, "۹": 0.50,
}
_DEFAULT_CHAR_WIDTH = 0.46
SPACE_WIDTH = 0.26
_INVISIBLE = "\u200c\u200d\u200e\u200f\ufeff"


def visual_width(text: str) -> float:
    """عرضِ تقریبیِ متن برحسب em (برای هم‌ترازیِ ستونِ ◾/◽)."""
    total = 0.0
    for char in str(text or ""):
        if char in _INVISIBLE:
            continue
        if char == " ":
            total += SPACE_WIDTH
        else:
            total += _CHAR_WIDTH.get(char, _DEFAULT_CHAR_WIDTH)
    return total


def column_width(labels, extra: float = 1.0) -> float:
    """عرضِ مشترکِ ستونِ برچسب‌ها = بلندترین برچسب + فاصلهٔ اضافی."""
    widths = [visual_width(label) for label in labels]
    return (max(widths) if widths else 0.0) + float(extra)


def _u16(text: str) -> int:
    """طول متن برحسب واحد UTF-16 (همان چیزی که سرور انتظار دارد)."""
    return len(text.encode("utf-16-le")) // 2


FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _fa(value) -> str:
    return str(value).translate(FA_DIGITS)


def _allowed(allowed, flags) -> bool:
    """آیا همهٔ پرچم‌های یک ردیف مجاز هستند؟ (True = روشن)"""
    if allowed is None:
        return True
    getter = allowed.get if hasattr(allowed, "get") else (lambda f: getattr(allowed, f, True))
    return all(bool(getter(flag, True)) for flag in flags)


def _spaces(label: str, column: float) -> str:
    """فاصله‌های لازم تا رسیدن به عرضِ ستون (حداقل یکی)."""
    gap = max(float(column) - visual_width(label), 0.0)
    return " " * max(int(round(gap / SPACE_WIDTH)), 1)


class _Builder:
    """سازندهٔ متن + entityها با آفست UTF-16 و ادغام خطوط هم‌نوع."""

    def __init__(self):
        self.lines = []          # (text, bold, quote)

    def line(self, text: str = "", *, bold: bool = True, quote: bool = False):
        self.lines.append((text, bold, quote))
        return self

    def blank(self):
        return self.line("", bold=False, quote=False)

    def done(self):
        text = "\n".join(t for t, _, _ in self.lines)
        entities = []

        offset = 0
        for index, (line_text, bold, _quote) in enumerate(self.lines):
            length = _u16(line_text)
            if length and bold and MessageEntityBold is not None:
                entities.append(MessageEntityBold(offset=offset, length=length))
            offset += length + (1 if index != len(self.lines) - 1 else 0)

        # بلوک‌های نقل‌قول: خطوط چسبیدهٔ quote=True به یک entity تبدیل می‌شوند
        if MessageEntityBlockquote is not None:
            position = 0
            run_start = None
            for index, (line_text, _bold, quote) in enumerate(self.lines):
                length = _u16(line_text)
                if quote:
                    if run_start is None:
                        run_start = position
                    run_end = position + length
                else:
                    if run_start is not None:
                        entities.append(MessageEntityBlockquote(
                            offset=run_start, length=run_end - run_start))
                        run_start = None
                position += length + (1 if index != len(self.lines) - 1 else 0)
            if run_start is not None:
                entities.append(MessageEntityBlockquote(
                    offset=run_start, length=run_end - run_start))

        entities.sort(key=lambda e: (e.offset, -e.length))
        return text, entities


def _state_row(label: str, enabled: bool, column: float) -> str:
    """«برچسب <فاصله‌ها> ◽ روشن» با ستونِ هم‌تراز (نه پله‌ای)."""
    mark = MARK_ON if enabled else MARK_OFF
    word = STATE_ON if enabled else STATE_OFF
    return f"{label}{_spaces(label, column)}{mark} {word}"


# ---------------------------------------------------------------------------
# ۱) پنل «رسانه ها» (اسکرین‌شات ۱)
# ---------------------------------------------------------------------------
def media_panel(allowed) -> tuple[str, list]:
    """پنل ۹ ردیفیِ رسانه‌ها.

    ``allowed``: دیکشنریِ «پرچم → مجاز؟» که از ``default_banned_rights`` گروه
    ساخته می‌شود (``{flag: not bool(getattr(rights, flag))}``).
    """
    builder = _Builder()
    builder.line(HEADER_MEDIA, bold=True, quote=True)
    builder.blank()

    separator = ("- " * SEPARATOR_DASHES).rstrip()
    column = column_width([label for label, _ in MEDIA_PANEL_ROWS], MEDIA_PAD)
    last = len(MEDIA_PANEL_ROWS) - 1
    for index, (label, flags) in enumerate(MEDIA_PANEL_ROWS):
        builder.line(_state_row(label, _allowed(allowed, flags), column))
        if index != last:
            builder.line(separator, bold=False)

    builder.blank()
    builder.line("⚠️ برای تغییر هرکدام به این صورت دستور رو بفرستید", bold=True, quote=True)
    builder.line("مثال « ارسال لینک خاموش »", bold=True, quote=True)
    return builder.done()


# ---------------------------------------------------------------------------
# ۲) پنل «اختیارات کاربر» (اسکرین‌شات ۲)
# ---------------------------------------------------------------------------
def media_count(allowed) -> int:
    """تعداد رسانه‌های مجاز از ۸ (مخرجِ «0/8»)."""
    return sum(1 for _label, flags in MEDIA_ROWS if _allowed(allowed, flags))


def user_panel(name: str, last_seen: str, allowed, duration: str = "همیشه",
               *, media_enabled: int | None = None) -> tuple[str, list]:
    """پنل اختیارات یک کاربر عادی.

    ``name``      : فقط نام نمایشی (بدون یوزرنیم/@ و بدون شناسه).
    ``last_seen`` : خروجیِ :func:`last_seen_text`.
    ``allowed``   : «پرچم → مجاز؟» برای همان کاربر روی همان گروه.
    ``duration``  : متنِ خط نازکِ زیر «مدت زمان» (پیش‌فرض «همیشه»).
    """
    count = media_count(allowed) if media_enabled is None else int(media_enabled)

    builder = _Builder()
    builder.line(f"کاربر : {name}", bold=True, quote=True)
    builder.line(str(last_seen), bold=False, quote=True)          # نازک
    builder.blank()
    builder.line(HEADER_ASK, bold=True)
    builder.blank()

    column = column_width([label for label, _ in USER_ROWS], USER_PAD)
    for label, flags in USER_ROWS:
        if label == USER_MEDIA_LABEL:
            value = f"{_fa(count)}/{_fa(MEDIA_COUNT_TOTAL)}"
            builder.line(f"{label}{_spaces(label, column)}{MARK_COUNT} {value}",
                         bold=True, quote=True)
        else:
            builder.line(_state_row(label, _allowed(allowed, flags), column),
                         bold=True, quote=True)

    builder.blank()
    builder.line("مدت زمان", bold=True, quote=True)
    builder.line(str(duration), bold=False, quote=True)           # نازک
    builder.blank()
    builder.line("⚠️ برای تغییر هرکدام فقط اسم قابلیت رو بفرستید", bold=True)
    builder.line("برای مثال « افزودن اعضا »", bold=True)
    return builder.done()


# ---------------------------------------------------------------------------
# ۳) پیام راهنمای روشن/خاموش کردن یک قابلیت
# ---------------------------------------------------------------------------
def clean_label(label: str) -> str:
    """برچسب نمایشیِ دستور: بدون نقطهٔ پایانی («سنجاق کردن پیام ها.» → «سنجاق کردن پیام ها»)."""
    return str(label or "").strip().rstrip(".").strip()


def toggle_prompt(label: str, current_on: bool) -> tuple[str, list]:
    """«افزودن اعضا در حال حاضر برای این کاربر خاموشه / برای روشن شدن بنویسید …»"""
    label = clean_label(label)
    current = STATE_ON if current_on else STATE_OFF
    target = STATE_OFF if current_on else STATE_ON
    builder = _Builder()
    builder.line(f"{label} در حال حاضر برای این کاربر {current}ه", bold=True, quote=True)
    builder.line(f"برای {target} شدن بنویسید « {label} {target} »", bold=True, quote=True)
    return builder.done()


def toggle_result(label: str, new_state_on: bool) -> tuple[str, list]:
    """تأیید نهاییِ پس از اعمالِ موفق (کوتاه، یک خط نقل‌قول)."""
    label = clean_label(label)
    state = STATE_ON if new_state_on else STATE_OFF
    builder = _Builder()
    builder.line(f"✅ {label} برای این کاربر {state} شد", bold=True, quote=True)
    return builder.done()


# ---------------------------------------------------------------------------
# ۴) آخرین بازدید و مدت زمان
# ---------------------------------------------------------------------------
def _fa_number(value: int) -> str:
    return _fa(int(value))


def _relative_past(moment, now=None) -> str:
    now = now or _dt.datetime.now(_dt.timezone.utc)
    if not isinstance(moment, _dt.datetime):
        try:
            moment = _dt.datetime.fromtimestamp(int(moment), _dt.timezone.utc)
        except (TypeError, ValueError, OSError):
            return "آخرین بازدید نامشخص"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_dt.timezone.utc)
    seconds = max((now - moment).total_seconds(), 0)
    minutes = int(seconds // 60)
    hours = int(seconds // 3600)
    days = int(seconds // 86400)

    if minutes < 1:
        return "آخرین بازدید همین حالا"
    if minutes < 60:
        return f"آخرین بازدید {_fa_number(minutes)} دقیقه پیش"
    if hours < 24:
        return f"آخرین بازدید {_fa_number(hours)} ساعت پیش"
    if days == 1:
        return "آخرین بازدید دیروز"
    if days < 7:
        return f"آخرین بازدید {_fa_number(days)} روز پیش"
    return "آخرین بازدید بیش از یک هفته پیش"


def last_seen_text(status=None, *, now=None) -> str:
    """متنِ خط نازکِ بالای پنل کاربر، از روی ``UserStatus`` سروش‌پلاس.

    پشتیبانی: UserStatusOnline / UserStatusOffline / UserStatusRecently /
    UserStatusLastWeek / UserStatusLastMonth و همچنین رشتهٔ آماده.
    """
    if status is None:
        return "آخرین بازدید نامشخص"
    if isinstance(status, str):
        return status

    name = type(status).__name__
    if name == "UserStatusOnline":
        return "آخرین بازدید : آنلاین"
    if name == "UserStatusOffline":
        return _relative_past(getattr(status, "was_online", None), now=now)
    if name == "UserStatusRecently":
        return "آخرین بازدید به تازگی"
    if name == "UserStatusLastWeek":
        return "آخرین بازدید این هفته"
    if name == "UserStatusLastMonth":
        return "آخرین بازدید این ماه"
    # وضعیت‌های دیگر (مثلاً UserEmpty / None در کش)
    return _relative_past(getattr(status, "was_online", None), now=now)


_G_DAYS_IN_MONTH = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)


def _gregorian_to_jalali(gy: int, gm: int, gd: int):
    """تبدیل تاریخ میلادی به شمسی (الگوریتم jalaali-js، بدون وابستگی)."""
    gy2 = gy + 1 if gm > 2 else gy
    days = (355666 + (365 * gy) + ((gy2 + 3) // 4) - ((gy2 + 99) // 100)
            + ((gy2 + 399) // 400) + gd + _G_DAYS_IN_MONTH[gm - 1])
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def duration_text(until=None, *, now=None) -> str:
    """خط نازکِ زیر «مدت زمان»: «همیشه» یا تاریخ/مدتِ پایانِ محدودیت."""
    if until in (None, 0, "", False):
        return "همیشه"
    if isinstance(until, (int, float)):
        try:
            until = _dt.datetime.fromtimestamp(int(until), _dt.timezone.utc)
        except (ValueError, OSError):
            return "همیشه"
    if not isinstance(until, _dt.datetime):
        return str(until)
    if until.tzinfo is None:
        until = until.replace(tzinfo=_dt.timezone.utc)

    now = now or _dt.datetime.now(_dt.timezone.utc)
    local = until.astimezone()
    remaining = (until - now).total_seconds()

    if remaining <= 0:
        return "پایان یافته"
    if remaining < 366 * 86400:
        jy, jm, jd = _gregorian_to_jalali(local.year, local.month, local.day)
        return f"تا {_fa(jy)}/{_fa(f'{jm:02d}')}/{_fa(f'{jd:02d}')}"
    return "همیشه"


# ---------------------------------------------------------------------------
# کمکی: ساخت «مجاز؟» از آبجکت ChatBannedRights سروش‌پلاس
# ---------------------------------------------------------------------------
BANNED_RIGHT_FLAGS = (
    "view_messages", "send_messages", "send_media", "send_stickers", "send_gifs",
    "send_games", "send_inline", "embed_links", "send_polls", "change_info",
    "invite_users", "pin_messages", "manage_topics", "send_photos", "send_videos",
    "send_roundvideos", "send_audios", "send_voices", "send_docs", "send_plain",
)


def effective_allowed(own_allowed, group_allowed) -> dict:
    """مجازِ **مؤثر** = گروه اجازه بدهد و کاربر هم محدودیتِ شخصی نداشته باشد.

    در سروش‌پلاس (مثل تلگرام) محدودیتِ فردی فقط می‌تواند چیزی را ببندد؛ اگر
    گروه رسانه‌ای را بسته باشد، «روشن» کردنِ فردی آن بی‌اثر است. پس نمایشِ
    وضعیت باید حاصلِ اشتراکِ این دو باشد، نه فقط محدودیتِ فردی.
    """
    own = own_allowed or {}
    group = group_allowed or {}
    flags = set(own) | set(group)
    return {flag: bool(own.get(flag, True)) and bool(group.get(flag, True))
            for flag in flags}


def allowed_from_rights(rights) -> dict:
    """``ChatBannedRights`` → دیکشنری «پرچم → مجاز؟» (پرچم True یعنی مسدود)."""
    if rights is None:
        return {flag: True for flag in BANNED_RIGHT_FLAGS}
    return {flag: not bool(getattr(rights, flag, False)) for flag in BANNED_RIGHT_FLAGS}


# ---------------------------------------------------------------------------
# ۵) تطبیق متنِ دستورِ مدیر با ردیف‌های پنل
# ---------------------------------------------------------------------------
def normalize_label(text) -> str:
    """یکسان‌سازی متن دستور: حذف ZWNJ/نقطه/«روشن|خاموش» و فاصله‌های اضافی."""
    value = str(text or "").strip()
    value = value.replace("ي", "ی").replace("ك", "ک").replace("\u200c", "")
    value = _re.sub(r"(روشن|خاموش|بکن|کن)\s*$", " ", value)
    value = _re.sub(r"\s+", " ", value).strip(" .،,:؛")
    return value


def find_row(text):
    """«برچسب دستور» → ``(label, flags, scope)`` یا ``None``.

    ``scope="user"``  → محدودیتِ تک‌کاربره (channels.editBanned)
    ``scope="group"`` → پیش‌فرضِ گروه (messages.editChatDefaultBannedRights)
    """
    target = normalize_label(text)
    if not target:
        return None
    for label, flags in USER_ROWS:
        if normalize_label(label) == target:
            return label, flags, "user"
    for label, flags in MEDIA_PANEL_ROWS:
        if normalize_label(label) == target:
            return label, flags, "group"
    return None


def parse_state(text):
    """آخرین کلمهٔ دستور: True=روشن، False=خاموش، None=نامشخص."""
    value = normalize_label(text)
    raw = str(text or "")
    if _re.search(r"خاموش\s*$", raw):
        return False
    if _re.search(r"روشن\s*$", raw):
        return True
    return None
