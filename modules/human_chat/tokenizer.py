"""توکن‌بندی، ریشه‌یابی سبک فارسی و ساخت n-gram.

هدف سرعت است: هیچ کتابخانهٔ سنگین، هیچ regex سنگین و هیچ مدل زبانی. همه‌چیز
روی رشته‌های کوتاه و دیکشنری/``frozenset`` انجام می‌شود تا هزینهٔ هر پیام در
حد میکروثانیه بماند.

ریشه‌یابی «محافظه‌کارانه» است: اگر حذف پیشوند/پسوند باعث شود ریشه کوتاه‌تر از
حد مجاز شود، توکن دست‌نخورده می‌ماند. در تطبیق، هم شکل اصلی و هم ریشه بررسی
می‌شود، پس ریشه‌یابی هرگز باعث گم‌شدن معنا نمی‌شود.
"""
from __future__ import annotations

from typing import Iterable, NamedTuple

from .synonyms import canonicalize

_PREFIXES = ("نمی", "می", "بر", "بی")
_SUFFIXES = (
    "هایی", "های", "ها", "ترین", "تر", "تان", "شان", "مان",
    "ات", "اش", "ام", "یم", "ید", "ند",
)
_MIN_STEM = 3
_MIN_TOKEN_FOR_STEM = 4

# پسوندهای چسبیدهٔ محاوره‌ای: «قهرم»→«قهر»، «حرفی»→«حرف»، «دوستت»→«دوست»
_CLITIC_SUFFIXES = (
    "هایم", "هایت", "هایش", "های", "ها", "ام", "ای", "است", "یم", "ید", "ند",
    "مان", "تان", "شان", "مون", "تون", "شون", "کردم", "کردی", "کرد",
    "م", "ی", "ه", "ت", "ش", "و", "رو",
)


def loose_forms(token: str) -> set:
    """شکل‌های «بدون پسوندِ چسبیده» برای تطبیقِ کلیدواژه (بدون regex)."""
    forms = set()
    for suffix in _CLITIC_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= _MIN_STEM:
            forms.add(token[: -len(suffix)])
    return forms


def stem(token: str) -> str:
    """ریشهٔ سبک یک توکن فارسی (بدون تغییر شکل اگر مطمئن نیستیم)."""
    word = token
    if len(word) <= _MIN_TOKEN_FOR_STEM:
        return word
    changed = True
    while changed and len(word) > _MIN_TOKEN_FOR_STEM:
        changed = False
        for prefix in _PREFIXES:
            if word.startswith(prefix) and len(word) - len(prefix) >= _MIN_STEM:
                word = word[len(prefix):]
                changed = True
                break
        if changed:
            continue
        for suffix in _SUFFIXES:
            if word.endswith(suffix) and len(word) - len(suffix) >= _MIN_STEM:
                word = word[: -len(suffix)]
                changed = True
                break
    return word


class Tokenized(NamedTuple):
    tokens: tuple[str, ...]
    stems: tuple[str, ...]
    token_set: frozenset
    stem_set: frozenset
    gram_index: frozenset       # n-gram های ۱..۴ توکنی (شکل اصلی)
    stem_gram_index: frozenset  # n-gram های ۱..۴ توکنی (ریشه)
    flat_gram_index: frozenset = frozenset()       # همان n-gramها با چسب «_»
    flat_stem_gram_index: frozenset = frozenset()
    loose_set: frozenset = frozenset()  # توکن‌ها + شکلِ بی‌پسوندِ چسبیده

    def __len__(self) -> int:
        return len(self.tokens)


def flat_ngrams(grams: Iterable[str]) -> frozenset:
    """همان n-gramها با «_» به‌جای فاصله، تا «چه کار» با «چه_کار» یکی شود."""
    return frozenset(str(gram).replace(" ", "_") for gram in grams)


def ngrams(tokens: Iterable[str], *, max_n: int = 4) -> frozenset:
    items = tuple(tokens)
    grams = set(items)
    for size in range(2, max_n + 1):
        for index in range(0, len(items) - size + 1):
            grams.add(" ".join(items[index:index + size]))
    return frozenset(grams)


def _with_parts(tokens: tuple) -> frozenset:
    """اجزای توکن‌های مرکب («چه_کار» → «چه» و «کار») هم قابل تطبیق باشند."""
    items = set(tokens)
    for token in tokens:
        if "_" in token:
            items.update(part for part in token.split("_") if part)
    return frozenset(items)


def tokenize(match_text: str) -> Tokenized:
    """توکن‌بندی متنِ نرمال‌شدهٔ ``match``."""
    raw = [token for token in str(match_text or "").split(" ") if token]
    tokens = canonicalize(raw)
    stems = [stem(token) for token in tokens]
    loose = set(tokens)
    for token in tokens:
        loose |= loose_forms(token)
    grams = ngrams(tokens)
    stem_grams = ngrams(stems)
    return Tokenized(
        tokens=tuple(tokens),
        stems=tuple(stems),
        token_set=_with_parts(tuple(tokens)),
        stem_set=_with_parts(tuple(stems)),
        gram_index=grams,
        stem_gram_index=stem_grams,
        loose_set=frozenset(loose),
        flat_gram_index=flat_ngrams(grams),
        flat_stem_gram_index=flat_ngrams(stem_grams),
    )
