"""موتور بهبود مکالمه (Conversation Improvement Engine).

چه چیزی ثبت می‌شود؟
* پیام‌هایی که هیچ Intentی برایشان پیدا نشد (``ignored``)
* پیام‌هایی که اطمینان تشخیص پایین بود و سؤال روشن‌کننده پرسیده شد
* نیت‌های هم‌پوشان (رقابت نزدیک دو Intent)
* واژه‌های پرتکرار که در واژگان هیچ نیتی نیستند ← پیشنهاد قاعدهٔ جدید

قانون طلایی: **این موتور هیچ‌وقت خودش قاعده به موتور مکالمه اضافه نمی‌کند.**
هر پیشنهاد باید از مسیر ``propose_rule`` → ``promote_rule`` برود و در آن مسیر
اعتبارسنجی ساختاری + عدم‌تداخل + تست رگرسیون اجرا می‌شود. فقط بعد از عبور از
این سه مرحله، قاعده در ``human_chat_rules.json`` نوشته و در بارگذاری بعدی
اعمال می‌شود.

هیچ‌کدام از این کارها در مسیر اصلی پیام اجرا نمی‌شود: ثبت در حافظه (حلقهٔ
محدود) و نوشتن روی دیسک با صف پس‌زمینه (``queue``).
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter, deque

from . import config, storage
from . import synonyms

_MAX_REPORT_TOKENS = 40

# 「friendly」= پیامی که نیتِ شناخته‌شده نداشت و پاسخِ گرمِ عمومی گرفت؛
# برای یادگیری همان‌قدر ارزشِ «ignored» را دارد.
_LEARNABLE = {"ignored", "clarified", "friendly", "shape", "out_of_scope"}

STATS = {
    "answered": 0,
    "clarified": 0,
    "ignored": 0,
    "friendly": 0,
    "duplicates": 0,
    "flushes": 0,
}

_recent: deque = deque(maxlen=max(50, config.IMPROVEMENT_MEMORY))
_token_counter: Counter = Counter()
_intent_counter: Counter = Counter()
_pairs: Counter = Counter()

_RULE_SOURCE_RE = re.compile(r"^[A-Za-zآ-یءئؤة0-9_ ]{2,30}$")


# ---------------------------------------------------------------------------
# ثبت
# ---------------------------------------------------------------------------
def record(chat_id, user_id, text: str, outcome: str, *,
           intent: str | None = None, score: float = 0.0,
           candidates=None) -> None:
    """ثبت یک رویداد مکالمه (کم‌هزینه، بدون I/O)."""
    outcome = str(outcome or "unknown")
    STATS[outcome] = STATS.get(outcome, 0) + 1
    if intent:
        _intent_counter[intent] += 1
    if outcome in _LEARNABLE and text:
        _recent.append({
            "t": int(time.time()),
            "c": _short_hash(chat_id),
            "u": _short_hash(user_id),
            "text": str(text)[:160],
            "outcome": outcome,
            "score": round(float(score), 3),
            "intent": intent,
        })
        for token in str(text).split():
            if len(token) >= 3 and token.isalpha():
                _token_counter[token] += 1
        if candidates and len(candidates) >= 2:
            names = tuple(sorted([candidates[0].name, candidates[1].name]))
            if candidates[0].score - candidates[1].score < 0.08:
                _pairs[names] += 1
    if outcome in _LEARNABLE or STATS["answered"] % 25 == 0:
        _flush()


def _short_hash(value) -> str:
    """هش کوتاه برای لاگ؛ محتوای خام شناسه‌ها ذخیره نمی‌شود."""
    import hashlib

    return hashlib.sha1(str(value).encode("utf-8", "ignore")).hexdigest()[:8]


def _flush() -> None:
    entries = list(_recent)
    if not entries:
        return
    _recent.clear()

    def _write() -> None:
        path = storage.memory_store.path.with_name("human_chat_improvement.jsonl")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _rotate(path)
            with path.open("a", encoding="utf-8") as handle:
                for entry in entries:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            STATS["flushes"] += 1
        except OSError:
            pass

    from .queue import submit

    submit(_write, name="improvement")


def _rotate(path) -> None:
    try:
        if path.stat().st_size < config.IMPROVEMENT_MAX_BYTES:
            return
    except OSError:
        return
    try:
        path.replace(path.with_suffix(".jsonl.1"))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# گزارش
# ---------------------------------------------------------------------------
def report(limit: int = 10) -> dict:
    """تحلیل سریع مکالمات ناموفق + پیشنهاد واژه‌های تازه."""
    known = _known_tokens()
    suggestions = [
        {"token": token, "count": count}
        for token, count in _token_counter.most_common(_MAX_REPORT_TOKENS)
        if token not in known
    ][:limit]
    return {
        "stats": dict(STATS),
        "top_intents": _intent_counter.most_common(10),
        "unknown_samples": list(_recent)[-limit:],
        "suggested_tokens": suggestions,
        "overlapping_intents": [
            {"pair": list(pair), "count": count}
            for pair, count in _pairs.most_common(5)
        ],
    }


def _known_tokens() -> set:
    from .intents import INTENTS

    tokens: set = set()
    for intent in INTENTS:
        for keyword in intent.keywords:
            tokens.update(part for part in keyword.split("_") if part)
        for phrase in intent.phrases:
            tokens.update(phrase.split())
    tokens.update(synonyms.TOKEN_MAP)
    tokens.update(synonyms.TOKEN_MAP.values())
    return tokens


def reset_for_tests() -> None:
    for key in STATS:
        STATS[key] = 0
    _recent.clear()
    _token_counter.clear()
    _intent_counter.clear()
    _pairs.clear()


# ---------------------------------------------------------------------------
# قواعد جدید: پیشنهاد → اعتبارسنجی → فعال‌سازی
# ---------------------------------------------------------------------------
def _rules_path():
    return storage.memory_store.path.with_name("human_chat_rules.json")


def load_active_rules() -> dict:
    """بارگذاری قواعد فعال (فقط خواندن). هر قاعده از نو اعتبارسنجی می‌شود."""
    path = _rules_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rules = raw.get("synonyms") if isinstance(raw, dict) else None
    applied = {}
    if isinstance(rules, dict):
        for source, target in rules.items():
            ok, _reason = validate_rule(source, target)
            if ok:
                synonyms.add_rule(source, target)
                applied[source] = target
    return applied


def validate_rule(source: str, target: str) -> tuple[bool, str]:
    """اعتبارسنجی ساختاری یک قاعده: بدون اعتبارسنجی هیچ قاعده‌ای پذیرفته نمی‌شود."""
    source = str(source or "").strip()
    target = str(target or "").strip()
    if not source or not target:
        return False, "empty"
    if source == target:
        return False, "identical"
    if not _RULE_SOURCE_RE.match(source) or not _RULE_SOURCE_RE.match(target):
        return False, "invalid_characters"
    if " " in target:
        return False, "target_must_be_token"
    canonical_values = set(synonyms.TOKEN_MAP.values())
    if target not in canonical_values:
        return False, "unknown_target"
    existing = synonyms.TOKEN_MAP.get(source)
    if existing is not None and existing != target:
        return False, "collision"
    return True, "ok"


def propose_rule(source: str, target: str) -> tuple[bool, str]:
    """ثبت پیشنهاد قاعده (هنوز فعال نیست)."""
    ok, reason = validate_rule(source, target)
    if not ok:
        return False, reason
    pending = _pending_rules()
    key = str(source).strip()
    if key in pending:
        return False, "already_proposed"
    pending[key] = str(target).strip()

    def _write() -> None:
        try:
            path = _rules_path().with_name("human_chat_rules_pending.json")
            path.parent.mkdir(parents=True, exist_ok=True)
            from modules.atomic_write import write_json

            write_json(path, pending, indent=2)
        except OSError:
            pass

    from .queue import submit

    submit(_write, name="rules_pending")
    return True, "proposed"


def _pending_rules() -> dict:
    path = _rules_path().with_name("human_chat_rules_pending.json")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def promote_rule(source: str) -> tuple[bool, str]:
    """فعال‌سازی یک پیشنهاد پس از اعتبارسنجی کامل و تست رگرسیون."""
    pending = _pending_rules()
    target = pending.get(str(source).strip())
    if not target:
        return False, "not_proposed"
    ok, reason = validate_rule(source, target)
    if not ok:
        return False, reason
    if not _regression_ok(source, target):
        return False, "regression_failed"
    active = _active_rules()
    active[str(source).strip()] = str(target).strip()
    try:
        from modules.atomic_write import write_json

        write_json(_rules_path(), {"version": 1, "synonyms": active}, indent=2)
    except OSError as error:
        return False, f"write_failed:{error.__class__.__name__}"
    synonyms.add_rule(source, target)
    pending.pop(str(source).strip(), None)
    try:
        from modules.atomic_write import write_json

        write_json(_rules_path().with_name("human_chat_rules_pending.json"),
                   pending, indent=2)
    except OSError:
        pass
    return True, "activated"


def _active_rules() -> dict:
    path = _rules_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rules = raw.get("synonyms") if isinstance(raw, dict) else None
        return dict(rules) if isinstance(rules, dict) else {}
    except (OSError, ValueError):
        return {}


def _regression_ok(source: str, target: str) -> bool:
    """تست رگرسیون کوتاه: قاعدهٔ جدید نباید رفتار پایه را عوض کند."""
    from . import normalizer, tokenizer, understanding
    from .context import Session

    # قاعدهٔ جدید نباید واژهٔ موجودی را به هدف دیگری برگرداند
    if synonyms.TOKEN_MAP.get(source) not in (None, target):
        return False
    checks = (
        ("سلام روباه", "GREETING"),
        ("حوصلم سر رفته", "BORED"),
        ("اسممو یادت هست", "ASK_MY_NAME"),
    )
    try:
        for sentence, expected in checks:
            norm = normalizer.normalize(sentence)
            tok = tokenizer.tokenize(norm.match)
            session = Session("0", "0")
            result = understanding.classify(tok, norm, session)
            if result.decision == "answer" and result.best and result.best != expected:
                return False
    except Exception:
        return False
    return True
