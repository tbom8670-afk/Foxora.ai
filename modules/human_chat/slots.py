"""استخراج اطلاعات کاربر از دل مکالمه (User Memory).

«اسم من امینه» → ``name=امین``؛ «اهل شیرازم» → ``city=شیراز``؛
«کارم برنامه‌نویسیه» → ``job=برنامه‌نویسی``؛ «۲۲ سالمه» → ``age=22``.

اعتبارسنجی نام با منابع موجود پروژه انجام می‌شود
(``modules.persian_names`` و ``modules.group_memory.extract_name``) تا نام
نامعتبر/رکیک در حافظه ذخیره نشود.
"""
from __future__ import annotations

import re

PERSIAN_LETTERS = r"آ-یءئؤةأإ"
_NAME_ONLY = re.compile(f"^[{PERSIAN_LETTERS}]{{2,20}}$")
_DIGITS = re.compile(r"[0-9]{1,3}")

_NAME_PATTERNS = (
    re.compile(f"^اسم من ([{PERSIAN_LETTERS}]{{2,20}})$"),
    re.compile(f"^اسمم ([{PERSIAN_LETTERS}]{{2,20}})(?:ه|است)?$"),
    re.compile(f"^من ([{PERSIAN_LETTERS}]{{2,20}}) هستم$"),
    re.compile(f"^من ([{PERSIAN_LETTERS}]{{2,20}}) ام$"),
    re.compile(f"^منو ([{PERSIAN_LETTERS}]{{2,20}}) صدا"),
    re.compile(f"^صدام کن ([{PERSIAN_LETTERS}]{{2,20}})$"),
    re.compile(f"^بهم بگو ([{PERSIAN_LETTERS}]{{2,20}})$"),
)

_CITY_PATTERNS = (
    re.compile(f"^من اهل ([{PERSIAN_LETTERS}]{{2,20}})"),
    re.compile(f"^اهل ([{PERSIAN_LETTERS}]{{2,20}})"),
    re.compile(f"^شهرم ([{PERSIAN_LETTERS}]{{2,20}})$"),
)

_JOB_PATTERNS = (
    re.compile(f"^کارم ([{PERSIAN_LETTERS} ]{{2,30}})$"),
    re.compile(f"^شغلم ([{PERSIAN_LETTERS} ]{{2,30}})$"),
    re.compile(f"^من ([{PERSIAN_LETTERS} ]{{2,30}}) کار میکنم$"),
)

_HOBBY_PATTERNS = (
    re.compile(f"^علاقه دارم به ([{PERSIAN_LETTERS} ]{{2,30}})$"),
    re.compile(f"^سرگرمیم ([{PERSIAN_LETTERS} ]{{2,30}})$"),
)

_AGE_PATTERNS = (
    re.compile(r"^(\d{1,3}) سالم"),
    re.compile(r"^(\d{1,3}) ساله"),
    re.compile(r"^من (\d{1,3}) سالم"),
    re.compile(r"^سنم (\d{1,3})"),
)

# واژه‌هایی که اگر به‌عنوان «نام» استخراج شوند یعنی اشتباه فهمیده‌ایم
# نام‌های واقعی که با «ه» تمام می‌شوند و نباید به شکل محاوره‌ای («اسم من امینه»)
# بریده شوند؛ بدون این فهرست «معصومه» به «معصوم» تبدیل می‌شد.
_H_NAMES = frozenset({
    "فرشته", "معصومه", "سمیه", "زهره", "سحر", "نرگسه", "شهله", "گلی",
    "زینب", "مرضیه", "سکینه", "طاهره", "فاطمه", "خدیجه", "رقیه", "حوریه",
    "سعیده", "حمیده", "مجیده", "وحیده", "نادره", "پروانه", "فرزانه",
})

_STOP_NAMES = frozenset({
    "چیه", "چیست", "کیه", "کی", "خوب", "خوبم", "بده", "باشه", "این", "اون",
    "چیزی", "همین", "همون", "امروز", "دیروز", "فردا", "روباه", "ربات",
    "دوستم", "رفیقم", "بیکار", "خسته", "ناراحت", "گرسنه",
})


def _clean(value: str) -> str:
    return " ".join(str(value or "").split()).strip()


def _valid_name(candidate: str) -> str | None:
    value = _clean(candidate)
    if not value or value in _STOP_NAMES:
        return None
    if not _NAME_ONLY.match(value):
        return None
    base = value
    # «امینه» → «امین»: در محاوره، «ه» پایانی اغلب جای «است» می‌نشیند.
    # نام‌های واقعیِ ه‌پایان (فهرست بالا) دست‌نخورده می‌مانند.
    if len(value) >= 4 and value.endswith("ه") and value not in _H_NAMES:
        without_he = value[:-1]
        if without_he and len(without_he) >= 3 and _known_name(without_he):
            base = without_he
    if _known_name(base):
        return base
    # نام‌های ثبت‌شده در حافظهٔ گروه هم معتبرند
    try:
        from modules.group_memory import extract_name

        parsed, error = extract_name(base)
        if not error and parsed:
            return parsed
    except Exception:
        pass
    return base if not _banned(base) else None


def _known_name(value: str) -> bool:
    try:
        from modules.persian_names import is_known_name

        return bool(is_known_name(value))
    except Exception:
        return False


def _banned(value: str) -> bool:
    try:
        from economy import name_filter

        return name_filter.classify(value) in {"banned", "restricted"}
    except Exception:
        return False


def extract(match_text: str) -> dict:
    """استخراج واقعیت‌های قابل‌اعتماد از متن (dict خالی اگر چیزی نبود)."""
    text = _clean(match_text)
    if not text:
        return {}
    found: dict = {}

    for pattern in _NAME_PATTERNS:
        hit = pattern.search(text)
        if hit:
            name = _valid_name(hit.group(1))
            if name:
                found["name"] = name
                break

    for pattern in _CITY_PATTERNS:
        hit = pattern.search(text)
        if hit:
            city = _clean(hit.group(1))
            if city and city not in _STOP_NAMES:
                found["city"] = city
                break

    for pattern in _JOB_PATTERNS:
        hit = pattern.search(text)
        if hit:
            job = _clean(hit.group(1))
            if job and job not in _STOP_NAMES and len(job) <= 30:
                found["job"] = job
                break

    for pattern in _HOBBY_PATTERNS:
        hit = pattern.search(text)
        if hit:
            hobby = _clean(hit.group(1))
            if hobby and hobby not in _STOP_NAMES and len(hobby) <= 30:
                found["hobby"] = hobby
                break

    for pattern in _AGE_PATTERNS:
        hit = pattern.search(text)
        if hit:
            age = hit.group(1)
            if 5 <= int(age) <= 99:
                found["age"] = age
                break

    return found


# نگاشت واقعیت → نیت متناظر (پاسخ اختصاصی برای همین «یاد گرفتن»)
FACT_INTENTS = {
    "name": "NAME_SET",
    "city": "CITY_SET",
    "job": "JOB_SET",
    "hobby": "HOBBY_SET",
    "age": "AGE_SET",
}
