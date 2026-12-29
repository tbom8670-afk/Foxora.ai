"""حافظهٔ موضوع و انسجامِ مکالمه.

هدف: روباه بداند «الان دربارهٔ چه چیزی حرف می‌زنیم» تا:

* پاسخِ مرتبط بدهد، نه جملهٔ بی‌ربط؛
* اگر کاربر ادامه داد، «ادامهٔ همان موضوع» را تشخیص بدهد؛
* اگر موضوع عوض شد، شمارش کند (برای پرهیز از پرش‌های بی‌دلیل).

هزینه: چند عملِ دیکشنری روی مجموعه‌ای کوچک؛ هیچ I/O و هیچ حلقهٔ سنگین.
"""
from __future__ import annotations

import time

from .. import config
from . import concepts, semantics, state

#: فاصلهٔ زمانی که بعد از آن، «ادامه» حساب نمی‌شود (ثانیه)
CONTINUE_WINDOW = float(getattr(config, "TOPIC_TTL_SECONDS", 1800.0)) / 3.0


def observe(chat_id, user_id, tokens, intent_name: str | None = None,
            *, match_text: str | None = None, now: float | None = None) -> dict:
    """مفهوم‌های پیام را ثبت می‌کند و می‌گوید ادامهٔ موضوع بود یا نه."""
    if not concepts.ALL_TOKENS:
        return {}
    found = concepts.concepts_in(tokens, match_text)
    if not found:
        return {"found": set(), "continued": False, "concept": None}
    session = state.get(chat_id, user_id, now)
    previous = session.concept
    chosen = (semantics.dominant(found, tokens, match_text)
              or next(iter(sorted(found))))
    continued = False
    if previous and (previous in found):
        continued = True
        session.continuations += 1
    elif previous and previous != chosen:
        session.switches += 1
    session.concept = chosen
    session.concept_since = session.last_seen
    if not session.recent or session.recent[-1] != chosen:
        session.recent.append(chosen)
    return {
        "found": found,
        "continued": continued,
        "concept": chosen,
        "previous": previous,
        "switch": bool(previous and previous != chosen and not continued),
    }


def current(chat_id, user_id, *, now: float | None = None) -> str | None:
    """مفهومِ جاریِ مکالمه (اگر نشست منقضی شده باشد، ``None``)."""
    session = state.peek(chat_id, user_id)
    if session is None or not session.concept:
        return None
    stamp = time.monotonic() if now is None else now
    if (stamp - session.last_seen) > float(config.TOPIC_TTL_SECONDS):
        return None
    return session.concept


def is_continuation(chat_id, user_id, tokens, *, match_text: str | None = None,
                    now: float | None = None) -> bool:
    """آیا این پیام همان موضوعِ قبلی را ادامه می‌دهد؟"""
    if not concepts.ALL_TOKENS:
        return False
    session = state.get(chat_id, user_id, now)
    if not session.concept:
        return False
    found = concepts.concepts_in(tokens, match_text)
    return session.concept in found


def phrase(chat_id, user_id, *, now: float | None = None) -> str:
    """عبارتِ اسمیِ موضوعِ جاری برای استفاده در جمله («کار»، «درس و مدرسه»)."""
    return concepts.topic_phrase(current(chat_id, user_id, now=now))


def observe_text(chat_id, user_id, text: str, tokens, intent_name=None,
                 *, now: float | None = None) -> dict:
    """نسخهٔ تحمل‌پذیر (همهٔ خطاها بلعیده می‌شوند)."""
    try:
        return observe(chat_id, user_id, tokens, intent_name, now=now)
    except Exception:
        return {}
