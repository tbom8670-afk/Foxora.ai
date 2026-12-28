"""وضعیت مکالمهٔ هر کاربر در هر گروه (Conversation State Engine).

هر کاربر در هر گروه یک ``Session`` مستقل دارد؛ کلید آن ترکیب
``(chat_id, user_id)`` است، پس چند کاربر که هم‌زمان با روباه حرف می‌زنند هیچ
حافظه‌ای را با هم شریک نمی‌شوند.

این کلاس عمداً «بدون I/O» است: فقط حافظه. هر چیزی که به دیسک می‌رود در
``memory`` انجام می‌شود تا مسیر داغ پیام سریع بماند.
"""
from __future__ import annotations

import time
from collections import deque

import re

from . import config

_SPACE_RE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """کلید مقایسهٔ جمله: فاصله‌ها، نیم‌فاصله و اعرابِ اضافی یکسان می‌شوند."""
    value = str(text or "").replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")
    value = _SPACE_RE.sub(" ", value)
    return value.strip().lower()


class Session:
    """وضعیت یک مکالمهٔ گروه×کاربر."""

    __slots__ = (
        "chat_id", "user_id", "created", "last_user_at", "last_bot_at",
        "turns", "topics", "last_intent", "last_family", "last_question",
        "pending_clarify", "pending_reply", "responses", "asked_questions",
        "tone", "humor", "facts", "topic_switches", "answered",
        "pending_until", "texts", "question_at", "reply_target",
    )

    def __init__(self, chat_id, user_id, *, now: float | None = None) -> None:
        stamp = time.monotonic() if now is None else now
        self.chat_id = chat_id
        self.user_id = user_id
        self.created = stamp
        self.last_user_at = stamp
        self.last_bot_at = 0.0
        self.turns: deque = deque(maxlen=config.MAX_TURNS)       # (intent, score, ts)
        self.topics: deque = deque(maxlen=config.MAX_TOPICS)     # (family, intent, ts)
        self.last_intent: str | None = None
        self.last_family: str | None = None
        self.last_question: str | None = None
        self.pending_clarify: tuple = ()
        self.pending_reply = 0
        self.responses: deque = deque(maxlen=config.MAX_RESPONSE_MEMORY)
        self.asked_questions: deque = deque(maxlen=8)
        self.tone = "normal"
        self.humor = 3
        self.facts: dict = {}
        self.topic_switches = 0
        self.answered = 0
        # متنِ دقیقِ پاسخ‌های اخیر: ضدتکرارِ جمله‌به‌جمله (نه فقط اثرانگشت)
        self.texts: deque = deque(maxlen=config.MAX_TEXT_MEMORY)
        # پنجرهٔ کوتاه «در حال ارسال» تا دو پاسخ هم‌زمان برای یک نشست ساخته نشود
        self.pending_until = 0.0
        # لحظهٔ پرسیدنِ آخرین سؤال (برای رفتارِ «منتظرِ جواب»)
        self.question_at = 0.0
        #: شناسهٔ آخرین پیامِ روباه که کاربر رویش ریپلای زده (تشخیصی/آینده)
        self.reply_target: int | None = None

    # -- چرخهٔ عمر ---------------------------------------------------------
    def touch(self, now: float) -> None:
        self.last_user_at = now

    def idle_seconds(self, now: float) -> float:
        return now - max(self.last_user_at, self.last_bot_at)

    # -- ثبت نوبت ----------------------------------------------------------
    def record_turn(self, intent: str | None, family: str | None, score: float,
                    now: float) -> bool:
        """ثبت پیام کاربر. خروجی ``True`` یعنی موضوع مکالمه عوض شده است."""
        self.turns.append((intent, round(float(score), 4), now))
        self.last_user_at = now
        shifted = False
        if intent and family:
            if self.last_family and family != self.last_family:
                shifted = True
                self.topic_switches += 1
            self.last_intent = intent
            self.last_family = family
            self.topics.append((family, intent, now))
        return shifted

    def record_answer(self, fingerprint: str, question: str | None,
                      now: float, text: str | None = None) -> None:
        self.responses.append(fingerprint)
        if text:
            self.texts.append(normalize_text(text))
        if question:
            self.last_question = question
            self.asked_questions.append(question)
            self.question_at = now
        self.last_bot_at = now
        self.answered += 1

    # -- کارهای تصمیم ------------------------------------------------------
    def is_repeating(self, fingerprint: str) -> bool:
        return fingerprint in self.responses

    def is_repeating_text(self, text: str) -> bool:
        """آیا همین جمله (کلمه‌به‌کلمه) اخیراً برای همین کاربر فرستاده شده؟"""
        if not text:
            return False
        return normalize_text(text) in self.texts

    def context_affinity(self, intent_name: str, family: str) -> float:
        """امتیاز C فرمول: چقدر این نیت با موضوع جاری مکالمه هم‌خوان است."""
        if self.pending_clarify and intent_name in self.pending_clarify:
            return 1.0
        if intent_name == self.last_intent:
            return 0.85
        if family and family == self.last_family:
            return 0.6
        for index, (topic_family, _topic_intent, _ts) in enumerate(
                reversed(self.topics)):
            if topic_family == family:
                # هر چه قدیمی‌تر، کم‌اثرتر
                return max(0.15, 0.4 - 0.1 * index)
        return 0.0

    # -- کمکی --------------------------------------------------------------
    def topic_label(self) -> str | None:
        if self.topics:
            return self.topics[-1][1]
        return self.last_intent

    def recent_question(self, question: str) -> bool:
        return question in self.asked_questions

    def clear_question(self) -> None:
        """پرسشِ باز بسته شد (کاربر جواب داد یا روباه واکنش نشان داد)."""
        self.last_question = None
        self.question_at = 0.0
        self.reply_target = None
        #: شناسهٔ آخرین پیامِ روباه که کاربر رویش ریپلای زده (تشخیصی/آینده)
        self.reply_target: int | None = None

    def clear_clarify(self) -> None:
        self.pending_clarify = ()

    def set_clarify(self, names) -> None:
        self.pending_clarify = tuple(names)[:2]
