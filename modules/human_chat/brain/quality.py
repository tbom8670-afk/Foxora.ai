"""کنترلِ کیفیتِ پاسخِ ساخته‌شده.

سه سؤال ساده و سریع (بدونِ مدل، بدونِ I/O):

1. **کامل است؟** جای‌خالیِ پرنشده، جملهٔ نصفه، طولِ غیرمعقول، تکرارِ نشانه.
2. **تازه است؟** نه در ۱۲ جملهٔ اخیرِ همین کاربر، نه در حافظهٔ ضدتکرارِ موتور،
   و نه «همان جملهٔ قبلی با یکی‌دو واژهٔ عوض‌شده» (شباهتِ واژگانیِ بالا).
3. **به پیام ربط دارد؟** دستِ‌کم یک لنگر از خودِ پیام در جمله باشد: نامی که
   کاربر گفت، جنبهٔ موضوع، مفهوم، یا عبارتِ موضوع — وگرنه جوابِ بی‌ربط است.
"""
from __future__ import annotations

import re

_SPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[،,.!?؟:؛…]+")
_BRACE_RE = re.compile(r"\{[a-z_]+\}")

#: حداکثر شباهتِ واژگانی با جمله‌های اخیر (بیشتر از این = «همان جواب با
#: چند واژهٔ عوض‌شده»)
MAX_OVERLAP = 0.75

#: کوتاه‌ترین جملهٔ قابلِ قبول
MIN_CHARS = 12


def normalize(text: str) -> str:
    return _SPACE_RE.sub(" ", str(text or "")).strip()


def words_of(text: str) -> set:
    flat = _PUNCT_RE.sub(" ", normalize(text))
    return {word for word in flat.split() if len(word) > 1}


def similarity(first: str, second: str) -> float:
    """شباهتِ واژگانیِ دو جمله (۰ تا ۱)."""
    a, b = words_of(first), words_of(second)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def has_anchor(text: str, anchors) -> bool:
    """آیا جمله به چیزی از خودِ پیام اشاره می‌کند؟"""
    anchors = [str(item) for item in (anchors or ()) if item]
    if not anchors:
        return True
    flat = normalize(text).replace("\u200c", " ")
    for anchor in anchors:
        if anchor.replace("\u200c", " ") in flat:
            return True
    return False


def verdict(text: str, *, anchors=(), recent=(), is_repeating=None,
            max_chars: int = 220, min_chars: int = MIN_CHARS,
            require_anchor: bool = True) -> tuple[bool, str]:
    """``(قابلِ قبول؟, دلیل)`` — دلیل برای لاگ و تست‌ها."""
    body = normalize(text)
    if not body:
        return False, "empty"
    if _BRACE_RE.search(body):
        return False, "unfilled_slot"
    if len(body) < min_chars:
        return False, "too_short"
    if len(body) > max_chars:
        return False, "too_long"
    if _PUNCT_RE.search(body) and re.search(r"[،,.!?؟]{2,}", body):
        return False, "double_punctuation"
    if require_anchor and not has_anchor(body, anchors):
        return False, "off_topic"
    for previous in recent or ():
        if not previous:
            continue
        if similarity(body, previous) >= MAX_OVERLAP:
            return False, "near_duplicate"
    if is_repeating is not None and is_repeating(body):
        return False, "repeated"
    return True, "ok"
