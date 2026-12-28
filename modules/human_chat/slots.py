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
    # «به من بگو امیر» / «منو امیر صدا کن» / «اسم من محمد هست»
    re.compile(f"^به من بگو ([{PERSIAN_LETTERS}]{{2,20}})$"),
    re.compile(f"^منو ([{PERSIAN_LETTERS}]{{2,20}}) صدا کن$"),
    re.compile(f"^منو ([{PERSIAN_LETTERS}]{{2,20}}) خطاب کن$"),
    re.compile(f"^اسم من ([{PERSIAN_LETTERS}]{{2,20}}) هست$"),
    re.compile(f"^اسم من ([{PERSIAN_LETTERS}]{{2,20}}) است$"),
    re.compile(f"^اسمم ([{PERSIAN_LETTERS}]{{2,20}}) هست$"),
    re.compile(f"^من ([{PERSIAN_LETTERS}]{{2,20}}) هستم$"),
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
    # «من شیرازی ام» → شهر «شیراز» (وگرنه به‌اشتباه «شیرازی» نام می‌شد)
    re.compile(f"^من ([{PERSIAN_LETTERS}]{{2,19}})ی ام$"),
    re.compile(f"^من ([{PERSIAN_LETTERS}]{{2,19}})ی هستم$"),
    re.compile(f"^اهل ([{PERSIAN_LETTERS}]{{2,20}})"),
    re.compile(f"^شهرم ([{PERSIAN_LETTERS}]{{2,20}})$"),
)

#: شهرهای پرکاربرد؛ «من شیراز» هم بدونِ «اهل» فهمیده شود.
_CITIES = frozenset("""
تهران کرج مشهد اصفهان شیراز تبریز اهواز قم قزوین کرمانشاه ارومیه رشت زاهدان
همدان کرمان یزد اردبیل بندرعباس اراک ساری بجنورد بوشهر بیرجند خرم‌آباد سنندج
زنجان سمنان گرگان یاسوج ایلام شهرکرد قائم‌شهر کاشان نجف‌آباد ورامین سبزوار
دزفول آبادان خرمشهر ماهشهر شاهرود بابل آمل بهشهر لاهیجان انزلی رامسر چالوس
نوشهر گرگان مراغه مرند میاندوآب خوی سلماس بوکان مهاباد سقز مریوان ملایر نهاوند
بروجرد دورود الیگودرز خمین گلپایگان خوانسار سمیرم فسا لار جهرم مرودشت کازرون
بندرلنگه قشم کیش بندرترکمن ایرانشهر چابهار زابل سراوان طبس فردوس تربت‌حیدریه
نیشابور قوچان درگز شیروان اسفراین جهرم بیجار قروه دیواندره پاوه جوانرود
اسلام‌آباد غرب کنگاور صحنه هرسین دره‌شهر ایوان مهران دهلران آبدانان
""".split())

_BARE_CITY = re.compile(f"^من ([{PERSIAN_LETTERS}]{{3,20}})$")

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

# واژه‌های پرسشی/عمومی که هرگز نباید «شهر»، «شغل» یا «سرگرمی» کاربر شوند.
# بدون این فهرست، «اهل کجایی؟» («اهل» + «کجایی») به شهرِ «کجایی» تبدیل می‌شد و
# تا آخرِ مکالمه همان پاسخ تکراری «پس کجایی‌ای هستی» فرستاده می‌شد.
_STOP_FACTS = frozenset({
    "کجا", "کجایی", "کجاست", "کجایید", "کدوم", "کدام", "چی", "چیه", "چیست",
    "کی", "کیه", "چطور", "چطوری", "چرا", "چند", "چقدر", "آیا", "ایا",
    "شهر", "شهرم", "شهرت", "خونه", "خانه", "ایران", "خارج", "همین", "همون",
    "هستی", "نیستی", "بودی", "بگی", "بگم", "بگو", "میکنم", "میکنی", "دارم",
    "خوبی", "خوبم", "بده", "باشه", "زندگی", "کار", "کارم", "شغلم", "چیکار",
})


def _questionable(value: str) -> bool:
    """آیا این مقدار «واژهٔ پرسشی/عمومی» است و نباید در حافظه ذخیره شود؟"""
    text = _clean(value)
    if not text:
        return True
    if text in _STOP_FACTS or text in _STOP_NAMES:
        return True
    # «کجایی؟» و «چیه؟» و هر چیزی که علامت پرسش دارد واقعیت کاربر نیست.
    if any(mark in text for mark in ("?", "؟", "!")):
        return True
    stem = text.rstrip("هی").strip()
    return stem in _STOP_FACTS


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
    if value in _STOP_FACTS:
        return None
    # «شیرازی»، «تهرانی»، «دانشجویی» صفت/نسبت است، نه نامِ کوچک.
    if len(value) >= 4 and value.endswith("ی") and not _known_name(value):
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


def _normalize_city(value: str) -> str:
    """«شیرازم» / «شیرازی» → «شیراز» (پسوندِ گویشی)."""
    city = _clean(value)
    for suffix in ("یم", "م", "ی", "ام", "هست"):
        if city.endswith(suffix) and city[: -len(suffix)] in _CITIES:
            return city[: -len(suffix)]
    return city


def find_city(text: str) -> str | None:
    """نامِ شهرِ موجود در جمله (اگر بود) — برای پاسخِ شهری."""
    value = _clean(text)
    if not value:
        return None
    hit = _BARE_CITY.search(value)
    if hit and _clean(hit.group(1)) in _CITIES:
        return _clean(hit.group(1))
    for token in value.replace("؟", " ").replace("?", " ").split():
        word = _normalize_city(token)
        if word in _CITIES:
            return word
    return None


def looks_like_name(text: str) -> str | None:
    """«حسین» تنها، وقتی ربات اسم پرسیده باشد، یک نامِ معتبر است."""
    value = _clean(text)
    if not _NAME_ONLY.match(value):
        return None
    return _valid_name(value)


def extract(match_text: str) -> dict:
    """استخراج واقعیت‌های قابل‌اعتماد از متن (dict خالی اگر چیزی نبود)."""
    text = _clean(match_text)
    if not text:
        return {}
    # «اهل کجایی؟» / «اسم من چیه؟» سؤال است، نه اعلامِ واقعیت.
    if text.endswith(("?", "؟")) or "?" in text:
        return {}
    found: dict = {}

    for pattern in _NAME_PATTERNS:
        hit = pattern.search(text)
        if hit:
            name = _valid_name(hit.group(1))
            if name:
                found["name"] = name
                break
    if "name" not in found:
        # «روباه به من بگو امیر» / «اسم من محمد هست تو اسمت چیه» — نامِ معتبر
        # وسطِ جمله هم پذیرفته می‌شود.
        for loose_pattern in (
            f"به من بگو ([{PERSIAN_LETTERS}]{{2,20}})",
            f"اسم من ([{PERSIAN_LETTERS}]{{2,20}})(?: هست| است|$| ،)",
            f"اسمم ([{PERSIAN_LETTERS}]{{2,20}})(?: هست| است|$| ،)",
        ):
            loose = re.search(loose_pattern, text)
            if loose:
                name = _valid_name(loose.group(1))
                if name:
                    found["name"] = name
                    break

    for pattern in _CITY_PATTERNS:
        hit = pattern.search(text)
        if hit:
            city = _normalize_city(hit.group(1))
            if city and not _questionable(city):
                found["city"] = city
                break
    if "city" not in found:
        # «من شیراز» / «شیرازم» / «شیرازی‌ام» — از فهرستِ شهرها
        bare = _BARE_CITY.search(text)
        if bare and _clean(bare.group(1)) in _CITIES:
            found["city"] = _clean(bare.group(1))
        else:
            for token in text.split():
                word = _clean(token).rstrip("م")
                if word in _CITIES:
                    found["city"] = word
                    break

    for pattern in _JOB_PATTERNS:
        hit = pattern.search(text)
        if hit:
            job = _clean(hit.group(1))
            if job and not _questionable(job) and len(job) <= 30:
                found["job"] = job
                break

    for pattern in _HOBBY_PATTERNS:
        hit = pattern.search(text)
        if hit:
            hobby = _clean(hit.group(1))
            if hobby and not _questionable(hobby) and len(hobby) <= 30:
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
