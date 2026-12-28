"""نرمال‌سازی متن فارسی برای موتور گفت‌وگوی انسانی روباه.

دو خروجی مستقل تولید می‌شود و این مهم‌ترین نکتهٔ این ماژول است:

* ``text``  — فرم نمایشی/بازنویسی‌شده (حروف یکسان‌شده، فاصلهٔ درست). این فرم
  فقط برای اکو کردن حرف کاربر یا لاگ استفاده می‌شود و نیم‌فاصله را نگه می‌دارد.
* ``match`` — فرم تطبیق: نیم‌فاصله‌ها به فاصله/چسبیده تبدیل می‌شوند، نشانه‌ها
  حذف می‌شوند و غلط‌های تایپی رایج اصلاح می‌شوند.

نکته‌ها:
* نویسه‌های عربی/فارسیِ هم‌معنی (ي/ك/ة/أ/إ/آ/ؤ/ئ/ى/ۀ) یکسان می‌شوند.
* ارقام فارسی/عربی به ASCII تبدیل می‌شوند.
* کشیدگی («سلاااام») فشرده می‌شود تا با «سلام» یکی شود.
* اصلاح غلط تایپی از نقشهٔ موجود پروژه (``modules/word_correction.WORDS``)
  بازاستفاده می‌شود تا دادهٔ تکراری ساخته نشود.
"""
from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple

from . import config

# ---------------------------------------------------------------------------
# نگاشت نویسه‌ها
# ---------------------------------------------------------------------------
_CHAR_MAP = {
    "ي": "ی", "ﻰ": "ی", "ى": "ی", "ﻲ": "ی",
    "ك": "ک", "ﻙ": "ک", "ﻚ": "ک",
    "ة": "ه", "ۀ": "ه", "ۃ": "ه",
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ٲ": "ا", "ٳ": "ا",
    "ؤ": "و", "ئ": "ی",
    "\u0640": "",  # کشیدگی نوشتاری (tatweel)
}

_DIACRITICS = re.compile(r"[\u064B-\u0652\u0670\u0654\u0655\u0653]")
_INVISIBLES = dict.fromkeys(
    map(ord, "\u200b\u200e\u200f\u202a\u202b\u202c\u202d\u202e\ufeff\u2066\u2067\u2068\u2069"),
    None,
)
_ZWNJ = "\u200c"

_EMOJI_RE = re.compile(
    "[" "\U0001F300-\U0001FAFF" "\U00002600-\U000027BF" "\U0001F1E6-\U0001F1FF"
    "\U00002190-\U000021FF" "\U00002B00-\U00002BFF" "\u2764\u2665\u2666\u2660" "]",
    flags=re.UNICODE,
)

_PUNCT = "؟?!.,،:;؛…ـ«»\"'()[]{}<>*_~^%$#@/\\|+=—–-"
_PUNCT_RE = re.compile("[" + re.escape(_PUNCT) + "]")

_SPACES_RE = re.compile(r"\s+")
_ELONGATION_RE = re.compile(r"([^\W\d_])\1{2,}", flags=re.UNICODE)
_MULTI_PUNCT_RE = re.compile(r"([؟?!.,،])\1{1,}")

# پیشوندهای فعلی که اگر جدا نوشته شوند باید بچسبند تا توکن‌بندی درست بماند
_VERB_PREFIX_RE = re.compile(r"\b(نمی|می)\s+(?=[^\W\d_])", flags=re.UNICODE)

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


class Normalized(NamedTuple):
    """نتیجهٔ نرمال‌سازی یک پیام."""

    original: str
    text: str          # فرم نمایشی
    match: str         # فرم تطبیق (بدون نشانه، با غلط‌گیری)
    has_question: bool
    exclamations: int
    emoji_count: int
    ended_with_question_word: bool


_TYPO_MAP: dict | None = None


def _typo_map() -> dict:
    """نقشهٔ غلط→درست؛ از دادهٔ موجود پروژه بازاستفاده می‌شود."""
    global _TYPO_MAP
    if _TYPO_MAP is not None:
        return _TYPO_MAP
    mapping: dict = {}
    try:
        from modules.word_correction import WORDS as _WORDS

        for wrong, correct in _WORDS:
            key = _plain(str(wrong))
            if key:
                mapping.setdefault(key, _plain(str(correct)))
    except Exception:  # pragma: no cover - اگر ماژول بازی تغییر کند
        mapping = {}
    _TYPO_MAP = mapping
    return mapping


def _plain(value: str) -> str:
    """بدون نشانه، بدون فاصله‌های اضافه، حروف یکسان‌شده (برای کلید نقشه)."""
    text = value.translate(_ARABIC_DIGITS)
    for source, target in _CHAR_MAP.items():
        text = text.replace(source, target)
    text = _DIACRITICS.sub("", text).translate(_INVISIBLES)
    text = text.replace(_ZWNJ, " ")
    text = _PUNCT_RE.sub(" ", text)
    return _SPACES_RE.sub(" ", text).strip()


def _display_form(raw: str) -> str:
    text = unicodedata.normalize("NFC", raw).translate(_ARABIC_DIGITS)
    for source, target in _CHAR_MAP.items():
        text = text.replace(source, target)
    text = _DIACRITICS.sub("", text).translate(_INVISIBLES)
    text = _SPACES_RE.sub(" ", text)
    # فاصلهٔ اضافه پیش از نشانه‌ها و بعد از بازکردن پرانتز
    text = re.sub(r"\s+([؟?!.,،:;؛…])", r"\1", text)
    text = re.sub(r"([(«])\s+", r"\1", text)
    text = _MULTI_PUNCT_RE.sub(r"\1", text)
    return text.strip()


def _match_form(display: str) -> str:
    text = display.replace(_ZWNJ, "")          # می‌خوام → میخوام (یک توکن)
    text = _ELONGATION_RE.sub(r"\1", text)     # سلاااام → سلام
    text = _VERB_PREFIX_RE.sub(r"\1", text)    # می خوام → میخوام
    text = _PUNCT_RE.sub(" ", text)
    text = _SPACES_RE.sub(" ", text).strip()
    if not text:
        return ""
    mapping = _typo_map()
    if mapping:
        tokens = []
        for token in text.split(" "):
            fixed = mapping.get(token)
            tokens.append(fixed if fixed else token)
        text = " ".join(tokens)
        # غلط‌های دو-واژه‌ای («هم اکنون», «نمی توانم»)
        phrase_fixes = {k: v for k, v in mapping.items() if " " in k}
        if phrase_fixes:
            for wrong, correct in phrase_fixes.items():
                if wrong in text:
                    text = text.replace(wrong, correct.replace(" ", ""))
            text = _SPACES_RE.sub(" ", text).strip()
    return text.lower()


_QUESTION_WORDS = frozenset(
    {"چی", "چرا", "کجا", "کی", "چطور", "چگونه", "چند", "آیا", "ایا", "چیه", "چیست"}
)


def normalize(raw: str) -> Normalized:
    """نرمال‌سازی یک پیام ورودی."""
    original = str(raw or "")
    display = _display_form(original)
    match = _match_form(display)
    question_marks = display.count("؟") + display.count("?")
    exclamations = display.count("!")
    emojis = len(_EMOJI_RE.findall(display))
    tokens = match.split()
    ended_with_question_word = bool(tokens) and tokens[-1] in _QUESTION_WORDS
    return Normalized(
        original=original,
        text=display[: config.MAX_TEXT_CHARS],
        match=match[: config.MAX_TEXT_CHARS],
        has_question=bool(question_marks) or ended_with_question_word,
        exclamations=exclamations,
        emoji_count=emojis,
        ended_with_question_word=ended_with_question_word,
    )


def is_meaningful(match: str) -> bool:
    """آیا پیام حداقل یک حرف/رقم معنادار دارد؟ (فقط ایموجی یا نشانه = نه)"""
    if not match:
        return False
    return any(char.isalnum() for char in match)
