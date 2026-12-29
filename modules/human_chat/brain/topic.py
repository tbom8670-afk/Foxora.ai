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
            *, match_text: str | None = None, reading=None,
            now: float | None = None) -> dict:
    """مفهوم‌ها و «رشتهٔ گفت‌وگو» را ثبت می‌کند و می‌گوید ادامه بود یا نه.

    نکتهٔ Part V: پیامی مثل «آره خیلی جالب بود» هیچ مفهومِ تازه‌ای ندارد، ولی
    اگر به پیامِ قبلی مربوط باشد (``reading.relates``)، **ادامهٔ همان موضوع**
    حساب می‌شود؛ پس موضوع عوض نمی‌شود و حافظه از دست نمی‌رود.
    """
    if not concepts.ALL_TOKENS:
        return {}
    found = concepts.concepts_in(tokens, match_text)
    session = state.get(chat_id, user_id, now)
    _note_thread(session, reading, found, match_text)
    if not found:
        if reading is not None and session.concept and reading.relates >= 0.5:
            session.continuations += 1
            return {"found": set(), "continued": True, "concept": session.concept,
                    "previous": session.concept, "switch": False, "kept": True}
        return {"found": set(), "continued": False, "concept": None}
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


def _note_thread(session, reading, found, match_text) -> None:
    """رشتهٔ گفت‌وگو را به‌روز کن: نام، جنبه، مرحله."""
    thread = session.thread
    if reading is not None:
        for name in getattr(reading, "entities", ()) or ():
            if name not in session.entities:
                session.entities.append(name)
            thread["entity"] = name
            thread["entity_at"] = session.last_seen
        aspects = getattr(reading, "aspects", ()) or ()
        if aspects:
            thread["aspect"] = aspects[0]
        if getattr(reading, "kind", "") in ("stance", "statement", "explain"):
            thread["stage"] = int(thread.get("stage", 0)) + 1
    concept = None
    if found:
        concept = sorted(found)[0]
    if concept:
        if thread.get("concept") != concept:
            thread["concept"] = concept
            thread["stage"] = max(1, int(thread.get("stage", 0)))
            thread.pop("aspect", None) if not (reading and reading.aspects) else None
    thread["at"] = session.last_seen


def remember_question(chat_id, user_id, kind: str, *, text: str = "",
                      now: float | None = None) -> None:
    """ثبتِ پرسشی که روباه پرسید (نوع + متن) تا تکرار نشود و جوابش فهمیده شود."""
    session = state.get(chat_id, user_id, now)
    if not kind:
        return
    session.clarifies.append(str(kind))
    session.thread["asked"] = str(kind)
    if text:
        session.thread["asked_text"] = str(text)
        session.thread["asked_at"] = session.last_seen


def thread_question(chat_id, user_id, *, now: float | None = None) -> str | None:
    """آخرین پرسشی که مغز پرسید (اگر هنوز تازه است)."""
    session = state.peek(chat_id, user_id)
    if session is None:
        return None
    text = session.thread.get("asked_text")
    asked_at = float(session.thread.get("asked_at", 0.0) or 0.0)
    stamp = time.monotonic() if now is None else now
    if not text or not asked_at or abs(stamp - asked_at) > CONTINUE_WINDOW:
        return None
    return str(text)


def recently_asked(chat_id, user_id, kind: str) -> bool:
    """آیا همین نوع پرسش به‌تازگی (یکی از دو پرسشِ آخر) پرسیده شد؟"""
    session = state.peek(chat_id, user_id)
    if session is None:
        return False
    return str(kind) in list(session.clarifies)[-2:]


def thread(chat_id, user_id, *, now: float | None = None) -> dict:
    """رشتهٔ گفت‌وگو (مفهوم، نام، جنبه، مرحله)."""
    return dict(state.get(chat_id, user_id, now).thread)


def entity(chat_id, user_id, *, now: float | None = None) -> str | None:
    """آخرین نامی که کاربر گفته — فقط اگر تازه باشد (نه نامِ کهنهٔ نیم‌ساعتِ قبل)."""
    session = state.peek(chat_id, user_id)
    if session is None or not session.entities:
        return None
    asked_at = float(session.thread.get("entity_at", 0.0) or 0.0)
    stamp = time.monotonic() if now is None else now
    if not asked_at or abs(stamp - asked_at) > float(config.TOPIC_TTL_SECONDS):
        return None
    return session.entities[-1]


def current(chat_id, user_id, *, now: float | None = None) -> str | None:
    """مفهومِ جاریِ مکالمه (اگر نشست منقضی شده باشد، ``None``)."""
    session = state.peek(chat_id, user_id)
    if session is None or not session.concept:
        return None
    stamp = time.monotonic() if now is None else now
    if abs(stamp - session.last_seen) > float(config.TOPIC_TTL_SECONDS):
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
