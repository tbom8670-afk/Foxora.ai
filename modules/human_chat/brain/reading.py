"""تحلیلِ محتوایِ پیام: «این جمله چه نوع حرفی است و چه چیزی در آن هست؟»

این ماژول **تصمیمِ پاسخ نمی‌گیرد**؛ فقط یک «خوانش» ساختاری از متن می‌سازد که
سازندهٔ جمله (``compose``) و حافظهٔ موضوع (``topic``) از آن استفاده می‌کنند:

====================  ==========================================================
فیلد                  معنا
====================  ==========================================================
``kind``              نوعِ حرف: سؤال، درخواست، نفی، شوخی، توضیح، طفره، خبر،
                      واکنشِ کوتاه، احساس
``polarity``          جهتِ احساس: ``+1`` مثبت، ``-1`` منفی، ``0`` خنثی
``concepts``          مفهوم‌های شناسایی‌شده در همین پیام
``entities``          نام‌هایی که کاربر گفته و در واژگانِ روباه نیست
                      («اینترستلار»، «پرسپولیس») — حداکثر ۲ عدد
``aspects``           جنبه‌های موضوع که در همین پیام به آن‌ها اشاره شد
``is_short``          پیام کوتاه است (احتمالاً جوابِ کوتاه، نه موضوعِ تازه)
``answers_question``  دارد به پرسشِ روباه جواب می‌دهد
``relates``           به پیام/موضوعِ قبلی مربوط است (۰ تا ۱)
``evidence``          مقدارِ شاهد برای مفهومِ غالب (برای کنترلِ اطمینان)
====================  ==========================================================

همه‌چیز قاعده‌محور و محلی است: چند فهرستِ کوچک، چند جست‌وجوی دیکشنری و یک
``lru_cache``. هیچ مدل، API یا کتابخانهٔ سنگینی در کار نیست.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from . import concepts

# ── نوع‌های حرف ────────────────────────────────────────────────────────────
QUESTION = "question"
REQUEST = "request"
NEGATION = "negation"
JOKE = "joke"
EXPLAIN = "explain"
DODGE = "dodge"
STANCE = "stance"
STATEMENT = "statement"
EMOTION = "emotion"

#: واژه‌های پرسشی (اگر جمله با یکی از این‌ها شروع شود یا «؟» داشته باشد)
_QUESTION_WORDS = frozenset({
    "چی", "چیه", "چیست", "چرا", "چطور", "چگونه", "کجا", "کِی", "کی", "چند",
    "آیا", "کدوم", "کدام", "چقدر", "چندتا", "مگه",
})

_INTERROGATIVE_TAIL = ("؟", "?", "؟؟")

#: نشانه‌های درخواست/دستور
_REQUEST_WORDS = frozenset({
    "بگو", "بگی", "بگید", "بیا", "بیاید", "کمک", "یادم", "برام", "بهم",
    "بذار", "بزار", "نشونم", "یاد", "توضیح", "بپرس", "بخندون", "بخون",
})

#: نشانه‌های توضیح/دلیل
_EXPLAIN_WORDS = frozenset({"چون", "واسه", "برای", "یعنی", "دلیلش", "به‌خاطر", "بخاطر"})

#: نشانهٔ شوخی/خنده
_JOKE_WORDS = frozenset({"شوخی", "شوخ", "خنده", "خندیدم", "میخندم", "هه", "ههه", "لول"})

#: نشانه‌های طفره و بی‌محتوا بودن
_DODGE_WORDS = frozenset({
    "هیچ", "هیچی", "نمیدونم", "نمی‌دونم", "نگم", "نمیگم", "بیخیال",
    "بی‌خیال", "ولش", "بگذریم", "خصوصی", "بعدا", "بعداً",
})

#: واژه‌های احساسی (مفهومِ احساسی، نه واکنشِ ساده)
_EMOTION_TOKENS = frozenset({
    "خسته", "خستم", "خسته‌ام", "داغون", "داغونه", "داغونم", "عصبانیت", "عصبانی",
    "ناراحت", "ناراحتم", "غمگین", "افسرده", "دلگیر", "تنها", "تنهام", "استرس",
    "دلشوره", "گریه", "بغض", "اعصابم", "حرص", "کلافه", "خوشحال", "خوشحالم",
    "شاد", "شادم", "کیف", "حالم",
})

#: نشانه‌های نفی که جهتِ احساس را برمی‌گردانند
_NEGATORS = frozenset({
    "نه", "نیست", "نبود", "نبودم", "نشد", "نشده", "نمی", "نیم", "بدون",
    "هیچ", "اصلا", "اصلاً", "ابدا", "ابداً", "غیر", "نمیشه", "نبوده",
})

#: واژه/عبارت‌های مثبت (شکل‌های محاوره‌ای هم آمده‌اند)
_POSITIVE = (
    "خوب", "خوبه", "خوبی", "عالی", "عالیه", "جالب", "جالبه", "قشنگ", "قشنگه",
    "خفن", "باحال", "باحاله", "جذاب", "محشر", "کیف", "کیفور", "حال", "خوشم",
    "دوست", "داشتم", "لذت", "خندیدم", "خوش", "شاد", "بهتر", "بامزه", "اروم",
    "آروم", "دلچسب", "باحال‌ترین", "به‌یادموندنی", "تکرارنشدنی",
)

#: واژه/عبارت‌های منفی
#: صورت‌های التزامیِ «دادن» که با ریشهٔ صفتِ «بد» اشتباه می‌شوند
_VERB_FORMS_OF_DADAN = frozenset({
    "بدم", "بدی", "بده", "بدیم", "بدید", "بدن", "بدهم", "بدهی", "بدهد",
})

_NEGATIVE = (
    "بد", "بده", "بدی", "مزخرف", "چرت", "کسل", "کسل‌کننده", "خسته‌کننده",
    "حوصله", "ناراحت", "داغون", "غمگین", "افسرده", "اعصاب", "حرص", "پشیمون",
    "اذیت", "سرد", "بیخود", "بی‌خود", "ضعیف", "افتضاح", "گریه", "درد",
)

#: عبارت‌های چندواژه‌ای با جهتِ ثابت (اولویت بر واژهٔ تک دارند)
_POSITIVE_PHRASES = (
    "خوشم اومد", "خوشم اومده", "خوشم اومدش", "به دلم نشست", "دوستش داشتم",
    "دوسش داشتم", "حال داد", "کیف کردم", "لذت بردم", "خوش گذشت", "به دلم نشست",
    "حالم خوب شد", "خوشحال شدم", "عاشقش شدم", "خوب بود",
)
_NEGATIVE_PHRASES = (
    "خوشم نیومد", "به دلم ننشست", "حالم بد شد", "حالم گرفته", "دوستش نداشتم",
    "دوسش نداشتم", "اذیت شدم", "اعصابم خرد", "پشیمون شدم", "حوصلم سر رفت",
    "بد بود", "خیلی بد", "دلگیر شدم", "گریه کردم",
)

#: جنبه‌های هر مفهوم: «دربارهٔ چه چیزی از آن سؤال بپرسیم؟»
ASPECTS = {
    "media": (("فیلم", "داستان"), ("داستان", "بازیگری"), ("قصه", "پایان")),
    "music": (("آهنگ", "خواننده"), ("سبک", "متن")),
    "game": (("بازی", "گیم‌پلی"), ("مرحله", "گرافیک")),
    "study": (("درس", "امتحان"), ("مبحث", "نمره")),
    "work": (("کار", "محیط"), ("همکار", "ساعت کاری")),
    "sport": (("بازی", "نتیجه"), ("تمرین", "بازیکن")),
    "food": (("غذا", "طعم"), ("مواد", "پخت")),
    "weather": (("هوا", "دما"),),
    "health": (("حال", "درمان"),),
    "sleep": (("خواب", "شب"),),
    "money": (("خرج", "پول"),),
    "travel": (("سفر", "مسیر"),),
    "family": (("خانواده", "خونه"),),
    "love": (("احساس", "رابطه"),),
    "internet": (("اینترنت", "گوشی"),),
}

#: واژه‌های پرتکرار که «نام» نیستند
STOPWORDS = frozenset({
    "امروز", "دیروز", "فردا", "الان", "این", "اون", "همین", "همون", "یه", "یک",
    "برای", "واسه", "با", "بدون", "از", "به", "در", "که", "چون", "ولی", "اما",
    "خیلی", "کم", "زیاد", "بیشتر", "کمتر", "بهتر", "بدتر", "بود", "بودم",
    "شدم", "شد", "میشه", "میشد", "هست", "هستم", "نیست", "دارم", "داری",
    "کردم", "کرد", "کنم", "میکنم", "میکنی", "رفتم", "دیدم", "خوردم", "گفتم",
    "گفتی", "بگم", "بگی", "داشتم", "بوده", "چیز", "چیزه", "چیزا", "دیگه",
    "باز", "هم", "همش", "فقط", "چرا", "چطور", "چیه", "چی", "کی", "کجا",
    "من", "تو", "اون", "ما", "شما", "خودم", "خودت", "خودش", "باهم", "با هم",
    "آره", "اره", "بله", "نه", "باشه", "اوکی", "قبول", "دقیقا", "درست",
    # میان‌واژه‌ها و واژه‌های محبت‌آمیز: «جون من» یک پیامِ محتوایی نیست که
    # دربارهٔ خودش بپرسیم («جون رو نفهمیدم» غلط بود).
    "جون", "جان", "جانم", "جونم", "قربونت", "قربون", "فدات", "فدای", "عزیزم",
    "داداش", "بابا", "ای", "آی", "اِی", "خب", "هوم", "هومم", "ممم", "وای",
    # فعل‌های دعوت/حرکت: «پاشو بریم» یعنی «بریم»، نه اینکه «پاشو» یک چیزِ
    # ناشناخته باشد و بپرسیم «پاشو رو نفهمیدم». «بیا/بریم/بدو» هم اسم نیستند.
    "پاشو", "بلندشو", "بلند_شو", "یالا", "یالله", "بدو", "بیا", "بریم", "برو",
    "راه", "بیفت", "بزن", "بکش",
    # نشانهٔ قصد، نه چیزِ ناشناخته: «قراره فیلم ببینم» نباید «قراره» را به‌عنوان
    # یک اسمِ ناشناخته بپرسد.
    "قراره", "قرار", "قرار_شد", "باید", "شاید", "حتماً", "حتما",
})

#: حروفِ مجاز در «نام» (فارسی/عربی + لاتین)
_NAME_RE = re.compile(r"^[آ-یA-Za-z][آ-یA-Za-z0-9_\-]{2,19}$")
_LATIN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{1,19}$")


# ── فازِ زمانیِ موضوع (Part X) ──────────────────────────────────────────────
#: کاربر *قصد دارد* کاری را انجام دهد: «می‌خوام فیلم ببینم» (هنوز نشده)
PHASE_INTENT = "intent"
#: همین حالا در حالِ انجام است: «دارم فیلم می‌بینم»
PHASE_ONGOING = "ongoing"
#: انجام شده است: «فیلم رو دیدم»
PHASE_DONE = "done"
#: نتیجه/تجربهٔ کارِ انجام‌شده را گزارش می‌کند: «فیلم خوب بود»
PHASE_REPORT = "report"
#: معلوم نیست
PHASE_UNKNOWN = "unknown"

PHASES = (PHASE_INTENT, PHASE_ONGOING, PHASE_DONE, PHASE_REPORT, PHASE_UNKNOWN)

#: نشانه‌های قصد/آینده (روی متنِ بدونِ نیم‌فاصله)
_INTENT_MARKERS = (
    "می خوام", "میخوام", "می خواهم", "میخواهم", "قصد دارم", "قصد داری", "قراره",
    "برنامه دارم", "باید برم", "باید ببینم", "می خوام برم", "میخوام برم",
    "قرار شد", "نیت دارم", "در فکر", "می خوام شروع", "میخوام شروع",
    # خواستنِ محاوره‌ای: «دلم میخواد فیلم ببینم» هنوز اتفاق نیفتاده.
    "دلم می خواد", "دلم میخواد", "دلم می خواهد", "دلم میخواهد", "دوست دارم برم",
    # دعوت/پیشنهاد: «بیا بریم فیلم ببینیم» دربارهٔ آینده است، نه گذشته.
    "بیا بریم", "بیا برم", "بریم", "برم ", "بیایید", "پاشو", "راه بیفت",
)

#: فعل‌های وجهِ التزامیِ شخصِ اول/دومِ جمع که «قصد/پیشنهاد» را نشان می‌دهند
_SUBJUNCTIVE_INTENT = frozenset({
    "ببینیم", "ببینم", "بخوابیم", "بخوابم", "بخوریم", "بخورم", "بریم", "برم",
    "بزنیم", "بزنم", "بشیم", "باشیم", "بخندیم", "بپزیم", "بخریم", "بخرم",
})
#: نشانه‌های در حال انجام بودن
_ONGOING_MARKERS = (
    "دارم می", "دارم که", "الان دارم", "داریم می", "در حال", "مشغول", "وسط",
    "همین الان دارم", "دارم گوش", "دارم نگاه", "دارم بازی",
)
#: بن‌های گذشتهٔ پرکاربرد (شخصِ اول/سوم، مفرد/جمع)
_PAST_STEMS = (
    "دیدم", "دیدی", "دیدیم", "دیدن", "رفتم", "رفتی", "رفتیم", "رفتند",
    "خوردم", "خوردی", "خوردیم", "خوردن", "پختم", "پختی", "پختیم",
    "کردم", "کردی", "کردیم", "کردند", "شدم", "شدی", "شدیم", "شدند",
    "بودم", "بودی", "بودیم", "بودند", "گفتم", "گفتی", "گفتیم",
    "خریدم", "خریدی", "خریدیم", "خوندم", "خواندم", "نوشتم", "شنیدم",
    "آمدم", "اومدم", "اومد", "رسیدم", "رسید", "گذشت", "تموم شد",
    "بیدار شدم", "خوابیدم", "گوش دادم", "نگاه کردم", "زنگ زدم",
    "کار کردم", "درس خوندم", "تمرین کردم", "سفر رفتم", "بازی کردم",
    "باختم", "بردم", "موندم", "نشستم", "خندیدم", "گریه کردم", "پیدا کردم",
)


def _phase_of(flat: str, words: tuple, kind: str, polarity: int) -> tuple:
    """``(فاز, نشانه)`` — قصد / در حال انجام / انجام‌شده / گزارشِ نتیجه."""
    text = f" {flat} "
    for marker in _ONGOING_MARKERS:
        if marker in text:
            return PHASE_ONGOING, marker
    # «دارم فیلم می‌بینم» (نیم‌فاصله به فاصله تبدیل می‌شود): «دارم» + فعلِ «می…»
    if any(word in {"دارم", "داریم", "داری"} for word in words) and any(
            word == "می" or (word.startswith("می") and len(word) > 3)
            for word in words):
        return PHASE_ONGOING, "دارم + می…"
    for marker in _INTENT_MARKERS:
        if marker in text:
            return PHASE_INTENT, marker
    for word in words:
        if word in _SUBJUNCTIVE_INTENT:
            return PHASE_INTENT, word
    for word in words:
        for stem in _PAST_STEMS:
            if word == stem or (len(stem) >= 4 and word.startswith(stem)):
                return PHASE_DONE, stem
    if kind in (STANCE,) and polarity:
        return PHASE_REPORT, "stance"
    return PHASE_UNKNOWN, ""


@dataclass(frozen=True)
class Reading:
    """خوانشِ ساختاریِ یک پیام (تغییرناپذیر، ارزان)."""

    flat: str = ""
    words: tuple = ()
    kind: str = STATEMENT
    polarity: int = 0
    concepts: frozenset = frozenset()
    entities: tuple = ()
    aspects: tuple = ()
    is_short: bool = True
    is_question: bool = False
    answers_question: bool = False
    relates: float = 0.0
    evidence: int = 0
    dominant_concept: str | None = None
    #: واژهٔ ناشناختهٔ محتواییِ پیام (برای پرسشِ روشن‌کنندهٔ مرتبط)
    cue: str | None = None
    #: فازِ زمانیِ موضوع (Part X): قصد / در حال انجام / انجام‌شده / گزارش
    phase: str = PHASE_UNKNOWN
    #: واژه‌ای که فاز را مشخص کرد (برای دیباگ و تست)
    phase_marker: str = ""

    @property
    def has_content(self) -> bool:
        return bool(self.concepts or self.entities or self.polarity)


def _flip(value: int) -> int:
    return -value


@lru_cache(maxsize=512)
def _polarity_of(flat: str, words: tuple) -> int:
    """جهتِ احساس با در نظر گرفتنِ نفی («بد نبود» مثبت است)."""
    for phrase in _NEGATIVE_PHRASES:
        if phrase in flat:
            # «خوشم نیومد» منفی است؛ ولی اگر خودش نفی داشته باشد منفی می‌ماند
            return -1
    for phrase in _POSITIVE_PHRASES:
        if phrase in flat:
            return 1
    score = 0
    for index, word in enumerate(words):
        if word in _VERB_FORMS_OF_DADAN:
            # «گوش بدم» فعلِ دادن است؛ «بد» صفت نیست ⇒ احساس ساخته نشود.
            continue
        positive = any(word.startswith(root) for root in _POSITIVE)
        negative = any(word.startswith(root) for root in _NEGATIVE)
        if not (positive or negative):
            continue
        value = 1 if positive else -1
        window = words[max(0, index - 2):index]
        if any(item in _NEGATORS for item in window):
            value = _flip(value)
        if index + 1 < len(words) and words[index + 1] in _NEGATORS:
            value = _flip(value)
        score += value
    return (score > 0) - (score < 0)


def _kind_of(flat: str, words: tuple, *, polarity: int, concepts_found: set) -> str:
    if not words:
        return STATEMENT
    if flat.endswith(_INTERROGATIVE_TAIL) or (words and words[0] in _QUESTION_WORDS):
        return QUESTION
    word_set = set(words)
    if word_set & _DODGE_WORDS and len(words) <= 4:
        return DODGE
    if word_set & _JOKE_WORDS:
        return JOKE
    if word_set & _REQUEST_WORDS and not word_set & _EXPLAIN_WORDS:
        return REQUEST
    if word_set & _EXPLAIN_WORDS:
        return EXPLAIN
    if word_set & _EMOTION_TOKENS:
        return EMOTION
    if polarity and len(words) <= 6:
        return STANCE
    if word_set & _NEGATORS and len(words) <= 5:
        return NEGATION
    return STATEMENT


#: مفهوم‌های احساسی: رفتارشان با مسیرِ تأییدشدهٔ Part U می‌ماند
EMOTIONAL_CONCEPTS = frozenset({"sad", "anger", "tired", "stress", "health"})

#: مفهوم‌هایی که در آن‌ها «نام» طبیعی است (فیلم، بازی، موسیقی، سفر، ورزش)
NAME_FRIENDLY = frozenset({"media", "music", "game", "travel", "sport", "study"})

#: واژه‌های رکیک: نه «نام» می‌شوند، نه «واژهٔ پرسش»
_PROFANITY = frozenset({
    "عن", "کیر", "کص", "کون", "جق", "کس", "خایه", "لاشی", "کثافت", "گوه", "دیوث",
})

#: واژه‌هایی که هرگز به‌عنوان نام نگه داشته نمی‌شوند (ولی می‌توانند «واژهٔ پرسش» باشند)
_ENTITY_VETO = _PROFANITY | frozenset({
    "مهمونی", "مهمانی", "خونه", "بیرون", "دیشب", "دکتر", "کار", "صبح", "شب",
    "سبزی", "قورمه", "قرمه", "نان", "سنگک", "غذا", "آش", "پختم",
})

#: واژه‌های صفت/ژانر که «نام» نیستند (وگرنه «فیلم ترسناک» اسمِ فیلم می‌شود)
_MODIFIERS = frozenset({
    "ترسناک", "خنده‌دار", "خنده‌دار", "غمگین", "قشنگ", "باحال", "جذاب", "خسته‌کننده",
    "طولانی", "کوتاه", "جدید", "قدیمی", "ایرانی", "خارجی", "دوبله", "زیرنویس",
    "اکشن", "درام", "کمدی", "عاشقانه", "هیجانی", "معمولی", "تکراری", "ضعیف",
    "قوی", "سنگین", "سبک", "عجیب", "قشنگ‌تر", "بهتر", "بدتر", "خوب", "بد",
})

#: ضمیرهای متصلِ پایانی (برای برگرداندنِ «داستانش» به «داستان»)
_ENCLITIC_TAILS = ("شان", "مان", "تان", "شون", "مون", "تون", "ش", "م", "ت",
                   "اش", "ات")

#: پیشوندهایی که نشان می‌دهند واژه فعل/صفت است، نه نام
_VERB_PREFIXES = (
    "می", "نمی", "ن", "ب", "خوشم", "دوست", "حالم", "دلم", "اعصابم",
    "بود", "شد", "کرد", "دار", "هست", "نیست", "رفتم", "دیدم", "خوردم",
)


def _stem_known(word: str, known: frozenset) -> bool:
    """آیا با برداشتنِ ضمیرِ متصل، ریشهٔ واژه در واژگانِ شناخته‌شده است؟

    «داستانش» → «داستان» (شناخته‌شده) ⇒ اسم نیست؛ «اینترستلار» → ریشه‌ای
    نمی‌ماند ⇒ اسمِ احتمالی است. این کار جلوی «{داستانش}؟ اسمش رو شنیدم» را
    می‌گیرد، همان‌جا که روباه دارد دربارهٔ خودِ جمله‌اش حرف می‌زند.
    """
    for tail in _ENCLITIC_TAILS:
        if not word.endswith(tail):
            continue
        stem = word[: -len(tail)]
        if len(stem) >= 3 and (stem in known or stem in STOPWORDS):
            return True
    return False


def _looks_like_name(word: str, known: frozenset) -> bool:
    if word in known or word in STOPWORDS or word in _ENTITY_VETO or len(word) < 3:
        return False
    if word in _MODIFIERS or _stem_known(word, known):
        return False
    if not _NAME_RE.match(word):
        return False
    if any(word.startswith(prefix) for prefix in _VERB_PREFIXES):
        return False
    for roots in (_POSITIVE, _NEGATIVE):
        if any(word.startswith(root) for root in roots):
            return False
    return True


def _cue_of(words: tuple, known: frozenset) -> str | None:
    """مهم‌ترین واژهٔ ناشناختهٔ پیام (برای پرسشِ «{cue} چیه؟»).

    برخلاف «نام»، این یکی برای هر پیامِ کوتاه محاسبه می‌شود؛ فقط واژه‌های
    فعل/صفت/پرتکرار حذف می‌شوند تا سؤال مسخره نشود.
    """
    best = None
    for word in words:
        if not _looks_like_name(word, known) or word in _PROFANITY:
            continue
        if best is None or len(word) > len(best):
            best = word
    return best


def _entities_of(words: tuple, known: frozenset) -> tuple:
    """نام‌های احتمالی: واژه‌های ناشناخته، غیرپرتکرار و شبیهِ اسم."""
    found = []
    for word in words:
        if not _looks_like_name(word, known):
            continue
        if word in found:
            continue
        found.append(word)
        if len(found) >= 2:
            break
    return tuple(found)


@lru_cache(maxsize=1)
def known_words() -> frozenset:
    """واژگانی که روباه از قبل می‌شناسد (برای تشخیصِ نام‌های تازه)."""
    words = set(concepts.ALL_TOKENS)
    # واژگانِ خودِ موتور: هم‌معنی‌ها و کلیدواژه‌های نیت‌ها (اگر import شد)
    try:
        from .. import synonyms
        from ..intents import INTENTS

        words.update(synonyms.TOKEN_MAP)
        words.update(synonyms.TOKEN_MAP.values())
        for intent in INTENTS:
            words.update(intent.keywords)
            words.update(getattr(intent, "phrases", ()))
    except Exception:  # pragma: no cover - در تست‌های ایزوله
        pass
    for data in concepts.CONCEPTS.values():
        words.update(data["tokens"])
    for phrases in concepts.PHRASES.values():
        for phrase in phrases:
            words.update(phrase.replace("\u200c", " ").split())
    words.update(STOPWORDS)
    words.update(_QUESTION_WORDS)
    words.update(_REQUEST_WORDS)
    words.update(_EXPLAIN_WORDS)
    words.update(_JOKE_WORDS)
    words.update(_DODGE_WORDS)
    words.update(_EMOTION_TOKENS)
    words.update(_NEGATORS)
    words.update(_POSITIVE)
    words.update(_NEGATIVE)
    for aspect_list in ASPECTS.values():
        for group in aspect_list:
            words.update(group)
    return frozenset(words)


def aspects_for(concept: str | None) -> tuple:
    """جنبه‌های قابلِ پرسیدن برای یک مفهوم (اولین گروه)."""
    if not concept:
        return ()
    return ASPECTS.get(concept, ((),))[0]


def aspects_present(flat: str, concept: str | None) -> tuple:
    """کدام جنبه‌های همان مفهوم در متن آمده‌اند؟"""
    hits = []
    for group in ASPECTS.get(concept or "", ()):
        for aspect in group:
            if aspect in flat and aspect not in hits:
                hits.append(aspect)
    return tuple(hits)


def read(match_text: str, tokens=(), *, previous_concept: str | None = None,
         pending_question: str | None = None, known: frozenset | None = None) -> Reading:
    """پیام را بخوان: نوع، جهتِ احساس، نام‌ها، جنبه‌ها و ارتباط با موضوعِ قبل."""
    flat = str(match_text or "").replace("\u200c", " ").strip()
    words = tuple(flat.split())
    if not words:
        return Reading(flat=flat)
    token_set = set(tokens or ()) | set(words)
    found = concepts.concepts_in(token_set, flat)
    polarity = _polarity_of(flat, words)
    kind = _kind_of(flat, words, polarity=polarity, concepts_found=found)
    vocabulary = known if known is not None else known_words()

    dominant = None
    evidence = 0
    if found:
        from . import semantics  # import درون‌تابعی: پرهیز از چرخه

        dominant = semantics.dominant(found, token_set, flat)
        evidence = semantics.evidence_for(dominant, token_set, flat) if dominant else 0

    # «نام» فقط جایی پذیرفته می‌شود که طبیعی است: جوابِ پرسشِ روباه، جملهٔ
    # یک/دوتایی، یا موضوعی که در آن اسم آدم/فیلم/بازی طبیعی است.
    context_concept = dominant or previous_concept or (sorted(found)[0] if found else None)
    name_context = context_concept in NAME_FRIENDLY
    accepts_names = (bool(pending_question) or len(words) <= 2) and (
        name_context or bool(pending_question))
    entities = _entities_of(words, vocabulary) if accepts_names else ()
    cue = _cue_of(words, vocabulary) if len(words) <= 5 else None
    phase, phase_marker = _phase_of(flat, words, kind, polarity)
    aspects = aspects_present(flat, dominant or previous_concept)
    is_short = len(words) <= 4
    relates = 0.0
    if previous_concept:
        if previous_concept in found:
            relates += 0.6
        if aspects:
            relates += 0.2
        if is_short and (polarity or kind in (STANCE, DODGE, NEGATION)):
            # «آره خیلی جالب بود» = ادامهٔ همان موضوع، نه شروعِ موضوعِ تازه
            relates += 0.45
    if pending_question:
        relates = max(relates, 0.55 if is_short else 0.35)
    return Reading(
        flat=flat,
        words=words,
        kind=kind,
        polarity=polarity,
        concepts=frozenset(found),
        entities=entities,
        aspects=aspects,
        is_short=is_short,
        is_question=kind == QUESTION,
        answers_question=bool(pending_question),
        relates=round(min(relates, 1.0), 3),
        evidence=evidence,
        dominant_concept=dominant,
        cue=cue,
        phase=phase,
        phase_marker=phase_marker,
    )


def is_name_like(word: str) -> bool:
    """آیا این واژه می‌تواند یک «نام» باشد (برای حافظهٔ نام‌ها)؟"""
    word = str(word or "").strip()
    if not word or word in STOPWORDS or len(word) < 3:
        return False
    if _LATIN_RE.match(word):
        return True
    return bool(_NAME_RE.match(word))
