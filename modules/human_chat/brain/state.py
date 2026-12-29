"""وضعیتِ کوتاه‌مدتِ مغز: موضوعِ جاری، مفهوم‌های اخیر، جمله‌های ساخته‌شده.

عمداً بیرون از ``context.Session`` نگه داشته می‌شود تا هیچ فیلد/ساختارِ موجودی
تغییر نکند (شرطِ اصلی: سیستم فعلی دست‌نخورده). چرخهٔ عمر:

* کلید = ``(group, user)`` — مثل بقیهٔ حافظه‌ها، هیچ اشتراکی بین کاربران نیست.
* TTL بی‌کاری (پیش‌فرض ۳۰ دقیقه) و سقفِ تعداد نشست (پیش‌فرض ۲۰۰۰).
* همه‌چیز در RAM و بدون I/O.
"""
from __future__ import annotations

import time
from collections import deque

from .. import config

MAX_STATES = 2000


class BrainState:
    """وضعیتِ یک نشست برای لایهٔ مغز."""

    __slots__ = (
        "key", "created", "last_seen", "concept", "concept_since", "recent",
        "openers", "texts", "learned_hits", "continuations", "switches",
        # ── Part V ────────────────────────────────────────────────────────
        "thread", "clarifies", "frames", "entities",
        # ── Part W ────────────────────────────────────────────────────────
        "plans",
    )

    def __init__(self, key, now: float) -> None:
        self.key = key
        self.created = now
        self.last_seen = now
        #: مفهومِ غالبِ مکالمه (مثل ``sad``، ``game``، ``study``)
        self.concept: str | None = None
        self.concept_since = now
        #: آخرین مفهوم‌ها (تازه‌ترین در انتها)
        self.recent: deque = deque(maxlen=8)
        #: آغازگرهای استفاده‌شده تا جملهٔ ساخته‌شده پشتِ هم یکسان نشود
        self.openers: deque = deque(maxlen=6)
        #: متنِ جمله‌های ساخته‌شده (ضدتکرار)
        self.texts: deque = deque(maxlen=12)
        self.learned_hits = 0
        self.continuations = 0
        self.switches = 0
        #: گفت‌وگوی جاری: مفهوم، موجودیتِ نام‌برده، مرحله و آخرین پرسش
        self.thread: dict = {}
        #: آخرین پرسش‌های روشن‌کننده (برای اینکه یک سؤال دو بار پرسیده نشود)
        self.clarifies: deque = deque(maxlen=4)
        #: قالب‌های استفاده‌شده (پشتِ‌سرِهم یکسان نشوند)
        self.frames: deque = deque(maxlen=4)
        #: نام‌های شنیده‌شده از خودِ کاربر («اینترستلار»، «پرسپولیس»)
        self.entities: deque = deque(maxlen=4)
        #: امضای نقشه‌های پاسخِ استفاده‌شده (ضدتکرارِ ساختاری، Part W)
        self.plans: deque = deque(maxlen=6)

    def touch(self, now: float) -> None:
        self.last_seen = now


_states: dict = {}
_stats = {"created": 0, "pruned": 0}


def key_of(chat_id, user_id) -> tuple:
    return (str(chat_id), str(user_id))


def get(chat_id, user_id, now: float | None = None) -> BrainState:
    stamp = time.monotonic() if now is None else now
    key = key_of(chat_id, user_id)
    found = _states.get(key)
    if found is not None:
        found.touch(stamp)
        return found
    if len(_states) >= MAX_STATES:
        prune(stamp, force=True)
    created = BrainState(key, stamp)
    _states[key] = created
    _stats["created"] += 1
    return created


def peek(chat_id, user_id) -> BrainState | None:
    """خواندنِ وضعیت **بدونِ** تازه‌کردنِ زمان؛ لازم برای سنجشِ انقضا."""
    return _states.get(key_of(chat_id, user_id))


def prune(now: float | None = None, force: bool = False) -> int:
    stamp = time.monotonic() if now is None else now
    ttl = float(getattr(config, "TOPIC_TTL_SECONDS", 1800.0))
    expired = [key for key, item in _states.items() if stamp - item.last_seen > ttl]
    if force and not expired:
        ordered = sorted(_states.items(), key=lambda pair: pair[1].last_seen)
        expired = [key for key, _item in ordered[: max(1, len(ordered) // 4)]]
    for key in expired:
        _states.pop(key, None)
    _stats["pruned"] += len(expired)
    return len(expired)


def thread(chat_id, user_id, *, now: float | None = None) -> dict:
    """گفت‌وگوی جاریِ همان کاربر (همیشه یک دیکشنری، حتی خالی)."""
    return get(chat_id, user_id, now).thread


def stats() -> dict:
    return {"sessions": len(_states), **_stats}


def reset_for_tests() -> None:
    _states.clear()
    _stats.update({"created": 0, "pruned": 0})
