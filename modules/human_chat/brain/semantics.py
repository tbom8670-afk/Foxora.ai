"""درکِ مفهومیِ افزودنی.

کارِ این ماژول **جایگزینیِ امتیازدهیِ فعلی نیست**؛ فقط وقتی موتور مطمئن نیست
(امتیازِ بهترین نیت کمتر از آستانهٔ غالب است) یک «پیشنهاد» می‌دهد: «این پیام
مفهومِ X را دارد و نیتِ Y پاسخِ همین مفهوم را دارد». موتور آزاد است پیشنهاد را
بپذیرد یا رد کند، و اگر خاموش باشد هیچ تغییری در رفتار نیست.

نکتهٔ ایمنی: روی نیت‌های حساس (توهین، مرزِ جنسی، ساکت‌شو، بحث) هیچ پیشنهادی
داده نمی‌شود تا رفتارِ فعلی هرگز تغییر نکند.
"""
from __future__ import annotations

from functools import lru_cache

from .. import config
from . import concepts

#: واژه‌هایی که تنهایی هم نشانهٔ روشنی هستند (بی‌ابهام)
STRONG_TOKENS = frozenset({
    "داغونه", "داغونم", "اعصابم", "کلافه", "کلافم", "حرص", "عصبانی", "عصبانی‌ام",
    "غمگین", "غمگینم", "افسرده", "افسرده‌ام", "تنها", "تنهام", "بی‌خوابی",
    "بیخوابی", "قرض", "قرضم", "کراش", "کراشم", "کنکور", "کنکورم", "بیکار",
    "بی‌کار", "گرسنه", "گشنمه", "پیتزا", "اینترستلار", "فیلم", "سریال",
    "بارون", "برفی", "زلزله", "دلشوره", "استرس", "کمرم", "سرم", "تب",
    "گیم", "گیمم", "کالاف", "پلی‌استیشن", "رئیسم", "رییسم", "شیفتم",
    "نتم", "قطعه", "قطعه‌ست", "وصله", "اینستام", "گوشیم", "پوستم", "ماشینم",
})

#: حداقلِ شاهد برای اینکه یک مفهوم از «یک واژهٔ مبهم» ساخته نشود
MIN_EVIDENCE = 2

#: نیت‌هایی که لایهٔ مفهومی هرگز دربارهٔ آن‌ها حرف نمی‌زند
PROTECTED = frozenset({
    "INSULT", "INSULT_MILD", "SEXUAL_OVER", "SHUT_UP", "MOCK_BACK",
    "DEFEND_RUDENESS", "TEASE_ACCUSE", "RL_REQUEST", "PROPOSE", "WANT_WIFE",
    "FLIRT_KISS", "NOTHING", "CONTINUE_ASK", "BOT_RENAME", "CALL_NAME",
    "SELF_HARM_SERIOUS", "MOURNING", "POLITICS_DEFLECT",
})

#: وزنِ نشانه‌های «قصد» که همراهِ مفهوم می‌آیند
_INTENT_TOKENS = {
    "question": frozenset({"چرا", "چطور", "چی", "کی", "کجا", "چند", "آیا", "میشه"}),
    "ask_about": frozenset({"بگو", "بگی", "نظرت", "فکر", "درباره", "راجع", "مورد"}),
    "state": frozenset({"دارم", "داره", "شدم", "شده", "هستم", "هست", "بود"}),
}


def evidence_for(concept: str | None, token_set, match_text: str | None = None) -> int:
    """چقدر شاهد برای این مفهوم داریم؟ (واژهٔ قوی ۲، واژهٔ عادی ۱، عبارت ۲)"""
    if not concept or concept not in concepts.CONCEPTS:
        return 0
    if isinstance(token_set, (set, frozenset)):
        return _evidence_cached(str(concept), tuple(sorted(token_set)),
                                str(match_text or "").replace("\u200c", " "))
    data = concepts.CONCEPTS[concept]
    hits = 0
    for token in data["tokens"]:
        if token_set and token in token_set:
            hits += 2 if token in STRONG_TOKENS else 1
    if match_text:
        flat = str(match_text).replace("\u200c", " ")
        for phrase in concepts.PHRASES.get(concept, ()):
            if phrase.replace("\u200c", " ") in flat:
                hits += 2
    return hits


@lru_cache(maxsize=512)
def _evidence_cached(concept: str, tokens: tuple, flat: str) -> int:
    """نسخهٔ کش‌شدهٔ شاهد (هر پیام یک‌بار محاسبه می‌شود، نه سه‌بار)."""
    data = concepts.CONCEPTS.get(concept) or {}
    token_set = set(tokens)
    hits = 0
    for token in data.get("tokens", ()):
        if token in token_set:
            hits += 2 if token in STRONG_TOKENS else 1
    for phrase in concepts.PHRASES.get(concept, ()):
        if phrase.replace("\u200c", " ") in flat:
            hits += 2
    return hits


def _dominant_uncached(found, token_set, match_text) -> str | None:
    if not found:
        return None
    best = None
    best_score = 0
    for concept in sorted(found):
        hits = 0
        data = concepts.CONCEPTS[concept]
        for token in data["tokens"]:
            if token in token_set:
                hits += 1
        for phrase in concepts.PHRASES.get(concept, ()):
            if match_text and phrase.replace("\u200c", " ") in str(match_text).replace("\u200c", " "):
                hits += 2  # عبارتِ چندواژه‌ای نشانهٔ قوی‌تری است
        if hits > best_score:
            best, best_score = concept, hits
    return best


def dominant(found: set, token_set, match_text: str | None = None) -> str | None:
    """کدام مفهوم غالب است؟ (تعدادِ نشانه‌های منطبق، بعد ترتیبِ ثابت)"""
    if not found:
        return None
    if not isinstance(token_set, (set, frozenset)):
        return _dominant_uncached(found, token_set, match_text)
    return _dominant_cached(tuple(sorted(found)), tuple(sorted(token_set)),
                            str(match_text or "").replace("\u200c", " "))


@lru_cache(maxsize=512)
def _dominant_cached(found: tuple, tokens: tuple, flat: str) -> str | None:
    return _dominant_uncached(set(found), set(tokens), flat)


def suggest(token_set, *, match_text: str | None = None,
            current_concept: str | None = None,
            taken=(), min_score: float = 0.0) -> dict | None:
    """پیشنهادِ نیت بر پایهٔ مفهومِ پیام.

    خروجی: ``{"intent": ..., "concept": ..., "score": ...}`` یا ``None``.
    """
    if not getattr(config, "SEMANTIC_ENABLED", False):
        return None
    found = concepts.concepts_in(token_set, match_text)
    if not found:
        return None
    concept = dominant(found, token_set, match_text)
    if not concept:
        return None
    if evidence_for(concept, token_set, match_text) < MIN_EVIDENCE:
        # «منظور جمله را صرفاً از روی یک کلمه نباید تشخیص داد»
        return None
    candidates = [name for name in concepts.intents_for(concept) if name not in PROTECTED]
    if not candidates:
        return None
    for name in candidates:
        if name in taken:
            return None
    boost = float(getattr(config, "SEMANTIC_BOOST", 0.18))
    score = 0.30 + boost
    if current_concept and current_concept == concept:
        score += 0.05
    if token_set & _INTENT_TOKENS["state"]:
        score += 0.04
    if score < min_score:
        return None
    return {"intent": candidates[0], "concept": concept, "score": round(score, 3)}


def acceptable(suggestion: dict | None, *, min_score: float) -> bool:
    """آیا این پیشنهاد به‌قدرِ کافی مطمئن است که جای پاسخِ عمومی را بگیرد؟"""
    return bool(suggestion) and float(suggestion.get("score", 0.0)) >= min_score


def render(intent_name: str, session, *, name: str | None = None) -> tuple[str, str, str | None]:
    """پاسخِ آمادهٔ یک نیت را (با پرهیز از تکرار) برمی‌گرداند.

    این تابع عمداً از ``generation.build`` استفاده نمی‌کند تا لایهٔ مفهومی به
    ساختارِ داخلیِ تولید پاسخ وابسته نشود؛ فقط همان استخرِ پاسخ‌های خودِ نیت
    را می‌خواند (هیچ متنی بازنویسی یا حذف نمی‌شود).
    """
    from .. import generation
    from ..intents import INDEX

    intent = INDEX.get(str(intent_name or ""))
    if intent is None or not intent.responses:
        return "", "", None
    responses = list(intent.responses)
    for _attempt in range(len(responses) * 2):
        template = responses[_attempt % len(responses)]
        text = str(template).replace("{name}", str(name) if name else "")
        text = " ".join(text.split()).strip()
        if name is None and "{name}" in str(template):
            continue
        if text and not session.is_repeating_text(text):
            return text, f"semantic:{intent_name}", None
    return "", "", None
