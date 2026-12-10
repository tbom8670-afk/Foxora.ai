# -*- coding: utf-8 -*-
"""قالب‌های رابط «پاکسازی رسانه» با entityهای واقعی سروش‌پلاس.

آفست entityها برحسب واحد UTF-16 است؛ از Markdown، نشانه‌گذاریِ ساختگی
برای نقل‌قول، یا خط جداکننده استفاده نمی‌شود.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

try:  # pragma: no cover - به نصب SPlusthon وابسته است
    from splusthon.tl.types import MessageEntityBlockquote, MessageEntityBold
except ImportError:  # pragma: no cover - فقط برای اجرای تست بدون کلاینت
    class MessageEntityBold:
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length

    class MessageEntityBlockquote:
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length


@dataclass(frozen=True)
class MediaCategory:
    key: str
    label: str
    number: int


MEDIA_CATEGORIES = (
    MediaCategory("files", "فایل ها", 1),
    MediaCategory("gifs", "گیف ها", 2),
    MediaCategory("music", "موسیقی ها", 3),
    MediaCategory("media", "رسانه ها", 4),
    MediaCategory("links", "لینک ها", 5),
)
CATEGORY_BY_KEY = {category.key: category for category in MEDIA_CATEGORIES}

MENU_TITLE = (
    "♻️ پاکسازی رسانه های موجود انتخاب کدوم رسانه\n"
    "پاکسازی کامل شوند"
)
MENU_OPTIONS = tuple(
    (f"{category.number}- {category.label}", category)
    for category in MEDIA_CATEGORIES
)

NO_PERMISSION = "❌ فقط مالک یا ادمین‌های ثبت‌شده اجازهٔ پاکسازی رسانه دارند."
PRIVATE_NOTICE = "❌ این دستور فقط داخل گروه کار می‌کند."
BUSY_TEXT = "⏳ پاکسازی رسانهٔ این گروه در حال انجام است."
SEND_FAILED_TEXT = "❌ پیام وضعیت پاکسازی رسانه ارسال نشد؛ عملیات شروع نشد."

_DIGIT_MAP = str.maketrans({
    **{chr(ord("۰") + i): str(i) for i in range(10)},
    **{chr(ord("٠") + i): str(i) for i in range(10)},
})


def u16(text) -> int:
    """طول متن برحسب code unitهای UTF-16 برای offset/length در entityها."""
    return len(str(text).encode("utf-16-le")) // 2


def normalize(text) -> str:
    value = str(text or "")
    value = (value.replace("\u200c", " ").replace("\u200f", "")
             .replace("\u200e", "").replace("\ufeff", ""))
    value = value.replace("ي", "ی").replace("ك", "ک")
    value = value.translate(_DIGIT_MAP)
    return " ".join(value.split())


def category_for_key(value) -> MediaCategory | None:
    if isinstance(value, MediaCategory):
        return value
    return CATEGORY_BY_KEY.get(str(value or ""))


def category_from_choice(text) -> MediaCategory | None:
    """پاسخ عددی یا نامِ یکی از پنج گزینهٔ منو را می‌خواند."""
    value = normalize(text).replace("ـ", "")
    if not value:
        return None

    # هم عددِ تنها و هم متنِ دقیق گزینه‌های «۱- فایل ها» و مانند آن پذیرفته
    # می‌شود؛ شماره و نام دسته باید با هم تطبیق داشته باشند.
    numbered = re.fullmatch(r"([1-5])(?:\s*[-.)]\s*(.*))?", value)
    if numbered:
        number = int(numbered.group(1))
        remainder = normalize(numbered.group(2)) if numbered.group(2) else ""
        category = next(item for item in MEDIA_CATEGORIES
                        if item.number == number)
        if not remainder:
            return category
        aliases = {category.label, category.label.replace(" ", ""),
                   category.label.removesuffix(" ها"),
                   category.label.removesuffix("ها")}
        return category if remainder in aliases else None

    aliases = {
        "files": {"فایل ها", "فایلها", "فایل"},
        "gifs": {"گیف ها", "گیفها", "گیف", "گیف ها"},
        "music": {"موسیقی ها", "موسیقیها", "موسیقی", "موزیک", "موزیک ها"},
        "media": {"رسانه ها", "رسانهها", "رسانه", "عکس و فیلم", "عکس و ویدیو"},
        "links": {"لینک ها", "لینکها", "لینک", "لینک های گروه", "لینکهای گروه"},
    }
    for category in MEDIA_CATEGORIES:
        if value in aliases[category.key] or value == category.label:
            return category
    return None


def menu_message():
    """متن انتخاب دسته و entityهای واقعیِ عنوان/نقل‌قول گزینه‌ها."""
    parts = [MENU_TITLE]
    entities = [MessageEntityBold(offset=0, length=u16(MENU_TITLE))]
    cursor = u16(MENU_TITLE)
    for option, _category in MENU_OPTIONS:
        parts.append("\n")
        cursor += u16("\n")
        entities.append(MessageEntityBlockquote(offset=cursor,
                                                length=u16(option)))
        parts.append(option)
        cursor += u16(option)
    return "".join(parts), entities


def status_message(category, *, deleting=0, queued=0, identified=0,
                   scanned=None, elapsed=0, state="running", failed=0):
    """یک قالب پیشرفت/پایان؛ پیام اصلی فقط با همین متن ویرایش می‌شود.

    ``deleting`` تعداد حذف‌های موفق به‌علاوهٔ شناسه‌های RPC جاری است؛ پس عدد
    در طول کار پیش می‌رود و در پیام پایانی، تعداد حذف‌های موفق را نشان می‌دهد.
    ``scanned`` دیدِ پیمایش است: تا اولین صفحه از سرور برسد صفر می‌ماند و در
    حالت اجرا به‌جای عدد، «در انتظار پاسخ سرور...» نمایش داده می‌شود.
    """
    category = category_for_key(category)
    if category is None:
        raise ValueError("دستهٔ رسانه ناشناخته است")

    deleting = max(0, int(deleting or 0))
    queued = max(0, int(queued or 0))
    identified = max(0, int(identified or 0))
    seconds = max(0, int(elapsed or 0))

    if state == "done" or state == "partial":
        header = f"پاکسازی رسانهٔ {category.label} انجام شد"
    elif state == "failed":
        header = f"⚠️ پاکسازی رسانهٔ {category.label} کامل نشد"
    else:
        header = f"↻ درحال پاکسازی رسانه [ {category.label} ]"

    lines = [
        header,
        f"↷ تعداد در حال پاک شدن : [ {deleting} ]",
        f"↷ تعداد در صف : [ {queued} ]",
        f"↷ تعداد شناسایی شده : [ {identified} ]",
    ]
    scanned_bold = None
    if scanned is not None:
        scanned_value = max(0, int(scanned or 0))
        if state == "running" and scanned_value <= 0:
            lines.append("↷ در انتظار پاسخ سرور...")
        else:
            lines.append(f"↷ تعداد بررسی شده : [ {scanned_value} ]")
            scanned_bold = f"[ {scanned_value} ]"
    elapsed_index = len(lines)
    lines.append(f"↷ زمان در حال پاکسازی : {seconds} ثانیه")
    if state in ("partial", "failed") and failed:
        lines.append(f"↷ تعداد حذف‌نشده : [ {max(0, int(failed))} ]")

    text = "\n".join(lines)
    entities = [MessageEntityBlockquote(offset=0, length=u16(header))]

    def _bold_on_line(line_index, marker):
        line_start = u16("\n".join(lines[:line_index]))
        local_start = lines[line_index].find(marker)
        if local_start >= 0:
            prefix = "\n" if line_index else ""
            entities.append(MessageEntityBold(
                offset=line_start + u16(prefix + lines[line_index][:local_start]),
                length=u16(marker),
            ))

    _bold_on_line(1, f"[ {deleting} ]")
    _bold_on_line(2, f"[ {queued} ]")
    _bold_on_line(3, f"[ {identified} ]")
    if scanned_bold is not None:
        _bold_on_line(4, scanned_bold)
    _bold_on_line(elapsed_index, str(seconds))
    if state in ("partial", "failed") and failed:
        _bold_on_line(elapsed_index + 1, f"[ {max(0, int(failed))} ]")
    return text, entities
