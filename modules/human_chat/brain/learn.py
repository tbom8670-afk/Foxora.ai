"""یادگیریِ تدریجیِ کنترل‌شده.

این ماژول **هرگز خودش قاعده اضافه نمی‌کند.** کارش:

1. پیام‌هایی را که موتور نتوانست بفهمد (بی‌نیت ماند) در یک بافرِ محدود نگه
   می‌دارد (فقط توکن‌های ناشناخته، بدونِ ذخیرهٔ متنِ کاملِ حساس).
2. از آن‌ها «پیشنهادِ قاعده» می‌سازد: توکنی که چند بار تکرار شده و در واژگانِ
   موتور نیست.
3. اعمالِ قاعده فقط با **تأییدِ صریح** (CLI ``tools/fox_learn.py --apply``) و
   بعد از اعتبارسنجی انجام می‌شود، و در فایلِ جدا
   (``human_chat_learned.json``) ذخیره می‌گردد تا ری‌استارت هم بماند.

اعتبارسنجیِ پیشنهاد (جلوگیری از یادگیریِ اشتباه):

* توکن باید حداقل ۳ نویسه و فقط حرف باشد
* در واژگانِ فعلیِ موتور (``synonyms``/``intents``) نباشد
* در فهرستِ واژه‌های بی‌معنا/توهین نباشد
* مقصد (target) باید یکی از توکن‌های شناخته‌شدهٔ موتور باشد (انتخابِ انسان)
* حداقلِ تکرار (پیش‌فرض ۳) و حداکثر ۵۰ پیشنهادِ باز
"""
from __future__ import annotations

import re
import time
from collections import Counter

from .. import config, storage

_SAMPLES: Counter = Counter()
_EXAMPLES: dict = {}
_APPLIED: dict = {}
_REJECTED: set = set()
#: تعدادِ نمونه‌های ثبت‌شده از آخرین نوشتن روی دیسک (نوشتنِ دسته‌ای)
_PENDING = 0
_FLUSH_EVERY = 20
_store = None
_loaded = False

#: واژه‌هایی که هرگز قاعده نمی‌شوند
BLOCKED = frozenset({
    "عن", "کیر", "کص", "کون", "جق", "کس", "خایه", "لاشی", "کثافت", "گوه",
    "دیوث", "زر", "چرت", "مزخرف", "خفه", "گمشو", "ببند",
})

_WORD_RE = re.compile(r"^[آ-یA-Za-z]{3,20}$")


def _get_store():
    global _store
    if _store is None:
        _store = storage.JsonStore("human_chat_learned.json")
    return _store


def _ensure_loaded() -> None:
    """قاعده‌های تأییدشدهٔ قبلی را در حافظه بارگذاری می‌کند (یک‌بار)."""
    global _loaded, _APPLIED
    if _loaded:
        return
    _loaded = True
    try:
        data = _get_store().read() or {}
    except Exception:
        return
    rules = data.get("rules") if isinstance(data, dict) else None
    if isinstance(rules, dict):
        _APPLIED = {str(key): str(value) for key, value in rules.items()}
        _apply_to_engine(_APPLIED)
    rejected = data.get("rejected") if isinstance(data, dict) else None
    if isinstance(rejected, list):
        _REJECTED.update(str(item) for item in rejected)
    samples = data.get("samples") if isinstance(data, dict) else None
    if isinstance(samples, dict):
        for word, count in samples.items():
            try:
                _SAMPLES[str(word)] = int(count)
            except Exception:
                continue


def _apply_to_engine(rules: dict) -> None:
    """قاعده‌ها را به نگاشتِ هم‌معنای موتور تزریق می‌کند (بدونِ بازنویسی)."""
    try:
        from .. import synonyms
    except Exception:  # pragma: no cover
        return
    for source, target in rules.items():
        try:
            synonyms.add_rule(source, target)
        except Exception:
            continue


def note(tokens, *, now: float | None = None) -> None:
    """ثبتِ توکن‌های ناشناختهٔ یک پیامِ بی‌نیت (بافرِ محدود)."""
    global _PENDING
    if not getattr(config, "LEARN_ENABLED", False):
        return
    _ensure_loaded()
    limit = int(getattr(config, "LEARN_MAX_SAMPLES", 400))
    for token in tokens or ():
        word = str(token or "")
        if not _WORD_RE.match(word) or any(char.isdigit() for char in word):
            continue
        if word in BLOCKED or word in _APPLIED or word in _REJECTED:
            continue
        if len(_SAMPLES) >= limit and word not in _SAMPLES:
            continue
        _SAMPLES[word] += 1
        _PENDING += 1
    _maybe_flush()


def _maybe_flush(force: bool = False) -> None:
    """نوشتنِ دسته‌ایِ نمونه‌ها (هر ۲۰ نمونه) تا CLI هم آن‌ها را ببیند.

    این کار RAM/CPU را کنترل می‌کند: هیچ نوشتنِ دیسکی روی مسیرِ هر پیام نیست.
    """
    global _PENDING
    if not force and _PENDING < _FLUSH_EVERY:
        return
    _PENDING = 0
    snapshot = dict(_SAMPLES)

    def _mutate(data: dict) -> None:
        data["samples"] = dict(sorted(snapshot.items(), key=lambda item: -item[1])[:200])

    try:
        _get_store().mutate(_mutate)
    except Exception:
        pass


def proposals(min_count: int | None = None) -> list:
    """پیشنهادِ قاعده‌های تازه (مرتب‌شده بر اساسِ تکرار)."""
    _ensure_loaded()
    need = int(getattr(config, "LEARN_MIN_COUNT", 3)) if min_count is None else int(min_count)
    try:
        from .. import intents, synonyms
    except Exception:  # pragma: no cover
        return []
    known = set(synonyms.TOKEN_MAP) | set(synonyms.TOKEN_MAP.values())
    for intent in intents.INTENTS:
        known.update(intent.keywords)
        known.update(intent.phrases)
    out = []
    for word, count in _SAMPLES.most_common():
        if count < need:
            continue
        if word in known or word in _APPLIED or word in _REJECTED:
            continue
        out.append({
            "source": word,
            "count": count,
            "target": _guess_target(word, known),
        })
        if len(out) >= 50:
            break
    return out


def _guess_target(word: str, known: set) -> str | None:
    """حدسِ محافظه‌کارانهٔ مقصد: نزدیک‌ترین واژهٔ شناخته‌شده با یک حرف اختلاف."""
    if len(word) < 4:
        return None
    best = None
    for candidate in known:
        if len(candidate) < 3 or abs(len(candidate) - len(word)) > 1:
            continue
        if _one_edit(word, candidate):
            best = candidate
            break
    return best


def _one_edit(first: str, second: str) -> bool:
    """آیا این دو واژه حداکثر یک ویرایش اختلاف دارند؟"""
    if first == second:
        return False
    if abs(len(first) - len(second)) > 1:
        return False
    if len(first) == len(second):
        return sum(1 for a, b in zip(first, second) if a != b) <= 1
    longer, shorter = (first, second) if len(first) > len(second) else (second, first)
    index = 0
    skipped = False
    for char in longer:
        if index < len(shorter) and char == shorter[index]:
            index += 1
        elif skipped:
            return False
        else:
            skipped = True
    return True


def apply_rule(source: str, target: str) -> bool:
    """اعمالِ یک قاعدهٔ تأییدشده (فقط با فراخوانیِ صریح)."""
    global _APPLIED
    _ensure_loaded()
    word = str(source or "").strip()
    mapped = str(target or "").strip()
    if not _WORD_RE.match(word) or not mapped or word in BLOCKED:
        return False
    if word == mapped or any(char.isdigit() for char in mapped):
        return False
    if not _is_known_target(mapped):
        return False
    existing = dict(_APPLIED)
    existing[word] = mapped

    def _mutate(data: dict) -> None:
        if not isinstance(data.get("rules"), dict):
            data["rules"] = {}
        data["rules"][word] = mapped
        history = data.get("history")
        if not isinstance(history, list):
            history = []
            data["history"] = history
        history.append({"source": word, "target": mapped, "at": int(time.time())})
        if len(history) > 300:
            del history[: len(history) - 300]

    try:
        _get_store().mutate(_mutate)
    except Exception:
        return False
    _APPLIED = existing
    _apply_to_engine({word: mapped})
    return True


def _is_known_target(word: str) -> bool:
    """مقصدِ قاعده باید واژه‌ای باشد که موتور از قبل می‌شناسد."""
    try:
        from .. import intents, synonyms
    except Exception:  # pragma: no cover
        return False
    if word in synonyms.TOKEN_MAP.values():
        return True
    for intent in intents.INTENTS:
        if word in intent.keywords or word in intent.phrases:
            return True
    return False


def reject(source: str) -> bool:
    """ردِ یک پیشنهاد: واژه در فهرستِ ردشده‌ها می‌ماند (حتی پس از ری‌استارت)."""
    word = str(source or "").strip()
    if not word:
        return False
    _REJECTED.add(word)
    _SAMPLES.pop(word, None)

    def _mutate(data: dict) -> None:
        rejected = data.get("rejected")
        if not isinstance(rejected, list):
            rejected = []
            data["rejected"] = rejected
        if word not in rejected:
            rejected.append(word)
        if len(rejected) > 500:
            del rejected[: len(rejected) - 500]

    try:
        _get_store().mutate(_mutate)
    except Exception:
        pass
    return True


def applied() -> dict:
    _ensure_loaded()
    return dict(_APPLIED)


def report() -> dict:
    _ensure_loaded()
    return {
        "enabled": bool(getattr(config, "LEARN_ENABLED", False)),
        "samples": len(_SAMPLES),
        "top": _SAMPLES.most_common(10),
        "proposals": len(proposals()),
        "applied": len(_APPLIED),
    }


def reset_for_tests() -> None:
    global _PENDING
    _SAMPLES.clear()
    _EXAMPLES.clear()
    _APPLIED.clear()
    _REJECTED.clear()
    _PENDING = 0
    global _loaded, _store
    _loaded = False
    _store = None
