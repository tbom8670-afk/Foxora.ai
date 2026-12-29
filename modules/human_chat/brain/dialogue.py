"""وضعیتِ مکالمه + کنشِ گفتاری + تعهدها + پرهیز از حلقه (Part X).

مشکلِ واقعی که این لایه حل می‌کند: روباه حرفِ *خودش* را فراموش می‌کرد.

    روباه: «خب دیگه، نوبتِ منم هست یه چیزی بگم؟»
    کاربر: «بگو»
    روباه: «جانم؟ بگو ببینم»      ← غلط: باید همان چیزی را می‌گفت که وعده داد

و همین‌طور:

    کاربر: «می‌خوام فیلم ببینم»
    روباه: «داستانش چطور بود؟»    ← غلط: فیلم هنوز دیده نشده

این ماژول یک وضعیتِ مکالمهٔ مستقل نگه می‌دارد (به‌ازای هر ``(chat, user)``) و
پیش از ساختنِ پاسخ چند سؤال را جواب می‌دهد:

۱. **کنشِ گفتاری** پیام چیست؟ (سؤال، جواب، دستور، درخواستِ ادامه، موافقت،
   مخالفت، اصلاح، درخواستِ توضیح، درخواستِ انجامِ وعده، تغییرِ موضوع، شوخی،
   واکنشِ احساسی، مبهم)
۲. آیا روباه **تعهدِ بازی** دارد که همین حالا باید انجامش دهد؟
۳. آیا کاربر به **سؤالِ بازِ** روباه جواب داد (پس نباید دوباره پرسیده شود)؟
۴. «دومی»/«همون»/«بعدش» به چه چیزی در پیامِ قبلی اشاره دارد؟
۵. آیا پاسخِ پیشنهادی **حلقه** می‌سازد (تکرارِ همان سؤال/همان جمله)؟

همه‌چیز در RAM است، سقف و TTL دارد، و «موارد ضروری» (تعهدهای باز، انتظار،
آخرین جملهٔ روباه، موضوع) با یک فایلِ کوچکِ اتمیک پایدار می‌شوند تا با
ری‌استارت، مکالمه از هم نپاشد. هیچ I/O روی مسیرِ داغ انجام نمی‌شود: نوشتن
حداکثر هر چند ثانیه یک‌بار.
"""
from __future__ import annotations

import atexit
import time

from functools import lru_cache
from collections import deque
from dataclasses import dataclass, field

from .. import config, storage
from . import reading as reading_module

# ── کنش‌های گفتاری ─────────────────────────────────────────────────────────
QUESTION = "question"
ANSWER = "answer"
COMMAND = "command"                  # «بگو»، «تعریف کن»
CONTINUE = "continue"                # «بعدش چی؟»، «خب؟»
AGREE = "agree"
DISAGREE = "disagree"
CHOICE = "choice"                    # «دومی»، «اولی»
CORRECT = "correct"                  # «نه منظورم این بود…»
CLARIFY = "clarify"                  # «منظورت چیه؟»
PROMISE_REQUEST = "promise_request"  # «قول دادی»، «پس بگو»
TOPIC_SHIFT = "topic_shift"
JOKE = "joke"
EMOTION = "emotion"
AMBIGUOUS = "ambiguous"
STATEMENT = "statement"

ACTS = (QUESTION, ANSWER, COMMAND, CONTINUE, AGREE, DISAGREE, CHOICE, CORRECT,
        CLARIFY, PROMISE_REQUEST, TOPIC_SHIFT, JOKE, EMOTION, AMBIGUOUS,
        STATEMENT)

#: سقفِ نشست‌ها (هم‌ردیف با بقیهٔ حافظه‌های موتور)
MAX_STATES = 2000
#: فاصلهٔ کمینهٔ نوشتنِ دیسک برای هر نشست (ثانیه) — مسیرِ داغ به I/O وابسته نشود
PERSIST_MIN_INTERVAL = 5.0
#: سقفِ کلیدهای پایدارشده (فایل بی‌نهایت رشد نکند)
MAX_PERSISTED = 400

_AGREE_WORDS = frozenset({
    "آره", "اره", "بله", "بلی", "بعله", "حتما", "حتماً", "اوکی", "اکی", "باشه",
    "قبول", "درسته", "خوبه", "یس", "yes", "ok", "oki", "sure", "خب",
})
_DISAGREE_WORDS = frozenset({
    "نه", "نخیر", "خیر", "نخوندم", "نمیخوام", "نمی", "no", "nope", "اصلا",
    "اصلاً", "بیخیال",
})
_CHOICE_WORDS = {
    "اولی": 0, "اول": 0, "یکمی": 0, "یکم": 0, "۱": 0, "1": 0,
    "دومی": 1, "دوم": 1, "۲": 1, "2": 1,
    "سومی": 2, "سوم": 2, "۳": 2, "3": 2,
    "چهارمی": 3, "چهارم": 3, "۴": 3, "4": 3,
    "پنجمی": 4, "پنجم": 4, "۵": 4, "5": 4,
}
_COMMAND_MARKERS = ("بگو", "بگو ببینم", "تعريف کن", "تعریف کن", "بازگو", "بفرما",
                    "بگو ديگه", "بگو دیگه", "شروع کن", "پس بگو")
_CONTINUE_MARKERS = ("بعدش", "بعد چی", "بعدش چی", "ادامه", "خب؟", "بعد از اون",
                     "بعد از آن", "در ادامه", "برو جلو")
_CLARIFY_MARKERS = ("منظورت چيه", "منظورت چیه", "يعنی چی", "یعنی چی", "نگرفتم",
                    "متوجه نشدم", "نفهمیدم", "چی میگی", "کدوم رو میگی", "واضح بگو")
_CORRECT_MARKERS = ("نه منظورم", "منظورم اين بود", "منظورم این بود", "اصلاح",
                    "اشتباه گفتی", "منظورم اين نبود", "منظورم این نبود",
                    "نه اينطور", "نه اینطور", "بذار درست کنم", "دقیق‌تر بگم")
_PROMISE_MARKERS = ("قول دادی", "گفتی میگی", "گفتی بگی", "گفتی می‌گی",
                    "پس بگو", "پس بگو دیگه", "هنوز نگفتی", "نگفتی ها")

_QUESTION_WORDS = ("چرا", "چی", "چيه", "چیه", "چطور", "چند", "کجا", "کی", "آیا",
                   "ايا", "کدوم", "کدام", "چقدر", "چگونه")

#: واژه‌های بی‌اثر در «اثرِ انگشتِ» یک سؤال
_STOP = frozenset({
    "از", "به", "با", "که", "در", "را", "رو", "و", "یا", "هم", "این", "اون",
    "آن", "یه", "یک", "می", "نمی", "شده", "بود", "هست", "است", "کن", "کنی",
    "کنم", "بگی", "بگو", "میگی", "می‌گی", "چی", "چیه", "کدوم", "چطور",
})

#: نشانه‌های اینکه جملهٔ روباه یک «قول» است
_SAY_PATTERNS = ("یه چیزی بگم", "یه چیزی میخوام بگم", "یه چیزی می‌خوام بگم",
                 "یه چیزی می خوام بگم", "نوبت من", "نوبتِ من", "بذار بگم",
                 "میخوام تعریف کنم", "می‌خوام تعریف کنم", "یه حرفی دارم",
                 "یه خبر دارم", "یه چیزی دارم برات")
_STORY_PATTERNS = ("داستان تعریف کنم", "داستان برات", "قصه تعریف کنم",
                   "یه داستان بگم", "داستان بگم")
_JOKE_PATTERNS = ("جوک بگم", "لطیفه بگم", "بخندونمت")


#: یکسان‌سازیِ نویسه‌ها — **همان** نگاشتِ ``normalizer`` تا پیامِ نرمال‌شده و
#: واژه‌های این فایل با یک خط‌کش سنجیده شوند. ریشهٔ باگ: «آ» در پیام به «ا»
#: تبدیل می‌شد ولی در واژگان‌ها «آ» مانده بود، پس «آره بگو» هرگز پذیرشِ قول
#: حساب نمی‌شد.
_CHAR_FOLD = str.maketrans({
    "آ": "ا", "أ": "ا", "إ": "ا", "ٱ": "ا", "ٲ": "ا", "ٳ": "ا",
    "ي": "ی", "ى": "ی", "ﻰ": "ی", "ك": "ک", "ﻙ": "ک", "ﻚ": "ک",
    "ة": "ه", "ۀ": "ه", "ؤ": "و", "ئ": "ی", "\u0640": "",
})


@lru_cache(maxsize=512)
def flat(text: str) -> str:
    """متنِ یکدست‌شده (کش‌شده: در هر پیام چند بار روی همان رشته صدا می‌شود)."""
    value = (str(text or "").translate(_CHAR_FOLD)
             .replace("\u200c", " "))
    return " ".join(value.split()).strip()


@lru_cache(maxsize=512)
def words(text: str) -> tuple:
    return tuple(word for word in flat(text).split() if word)


@lru_cache(maxsize=512)
def qprint(text: str) -> str:
    """اثرِ انگشتِ یک سؤال: واژه‌های معنادار، مرتب‌شده (کوتاه و ارزان)."""
    items = sorted({word.strip("،,.!?؟:؛…") for word in words(text)
                    if len(word) > 1 and word.strip("،,.!?؟:؛…") not in _STOP})
    return " ".join(items)


# ── تعهد ───────────────────────────────────────────────────────────────────
@dataclass
class Commitment:
    """قولِ بازِ روباه: «یه چیزی بگم؟»، «داستان تعریف کنم؟»"""

    kind: str                    # say | story | joke | news
    text: str = ""               # جمله‌ای که روباه گفت
    awaiting: str = "either"     # agree | command | either
    created: float = 0.0
    done: bool = False

    def as_dict(self) -> dict:
        return {"kind": self.kind, "text": self.text[:120],
                "awaiting": self.awaiting, "created": self.created,
                "done": self.done}

    @classmethod
    def of(cls, data: dict) -> "Commitment":
        return cls(kind=str(data.get("kind") or ""),
                   text=str(data.get("text") or ""),
                   awaiting=str(data.get("awaiting") or "either"),
                   created=float(data.get("created") or 0.0),
                   done=bool(data.get("done")))


# ── وضعیت ──────────────────────────────────────────────────────────────────
class TalkState:
    """وضعیتِ مکالمهٔ یک کاربر در یک چت (همه‌چیز در RAM، سقف‌دار)."""

    __slots__ = (
        "key", "created", "last_seen", "turns",
        # کاربر
        "last_user", "last_user_act", "last_phase", "intent_now", "intent_prev",
        # روباه
        "last_bot", "last_bot_fp", "open_questions", "unanswered",
        "commitments", "awaiting", "options", "asked", "answered", "asked_text", "repeat_streak",
        # ارتباط
        "acts", "link", "topic", "persisted_at", "dirty",
    )

    def __init__(self, key, now: float) -> None:
        self.key = key
        self.created = now
        self.last_seen = now
        self.turns = 0
        self.last_user = ""
        self.last_user_act = AMBIGUOUS
        self.last_phase = reading_module.PHASE_UNKNOWN
        self.intent_now = None
        self.intent_prev = None
        self.last_bot = ""
        self.last_bot_fp = ""
        self.open_questions: deque = deque(maxlen=3)
        self.unanswered: deque = deque(maxlen=3)
        self.commitments: deque = deque(maxlen=4)
        self.awaiting = ""
        self.options: tuple = ()
        self.asked: deque = deque(maxlen=10)
        self.answered: deque = deque(maxlen=6)
        self.asked_text: deque = deque(maxlen=10)
        #: چند نوبتِ پشتِ‌سرِهم روباه همان پرسشِ قبلی را تکرار کرده است
        self.repeat_streak = 0
        self.acts: deque = deque(maxlen=8)
        self.link = ""
        self.topic: dict = {}
        self.persisted_at = 0.0
        self.dirty = False

    # -- کمک ---------------------------------------------------------------
    def open_commitments(self) -> tuple:
        return tuple(item for item in self.commitments if not item.done)

    def recent_bot(self, limit: int = 3) -> tuple:
        return tuple(item for item in self.acts if item.startswith("bot:"))[:limit]

    def as_dict(self) -> dict:
        return {
            "last_user": self.last_user[:200], "last_user_act": self.last_user_act,
            "last_phase": self.last_phase, "intent_now": self.intent_now,
            "last_bot": self.last_bot[:300], "last_bot_fp": self.last_bot_fp,
            "awaiting": self.awaiting, "options": list(self.options),
            "commitments": [item.as_dict() for item in self.open_commitments()],
            "asked": list(self.asked), "answered": list(self.answered),
            "asked_text": list(self.asked_text),
            "topic": dict(self.topic), "turns": self.turns,
            "link": self.link,
        }

    def load(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        self.last_bot = str(data.get("last_bot") or "")[:300]
        self.last_bot_fp = str(data.get("last_bot_fp") or "")
        self.awaiting = str(data.get("awaiting") or "")
        options = data.get("options") or []
        self.options = tuple(str(item)[:80] for item in options)[:5]
        self.commitments = deque(
            (Commitment.of(item) for item in (data.get("commitments") or [])
             if isinstance(item, dict)), maxlen=4)
        self.asked = deque((str(item) for item in (data.get("asked") or [])),
                           maxlen=10)
        self.asked_text = deque((str(item) for item in (data.get("asked_text") or [])),
                                maxlen=10)
        self.answered = deque((str(item) for item in (data.get("answered") or [])),
                              maxlen=6)
        topic = data.get("topic")
        self.topic = dict(topic) if isinstance(topic, dict) else {}
        self.turns = int(data.get("turns") or 0)


_states: dict = {}
_stats = {"created": 0, "pruned": 0, "persisted": 0, "restored": 0, "flushes": 0}


def key_of(chat_id, user_id) -> tuple:
    return (str(chat_id), str(user_id))


# ── انبارِ پایدار (فقط موارد ضروری) ─────────────────────────────────────────
_store = storage.JsonStore("human_chat_dialogue.json")


def _persist_allowed() -> bool:
    return bool(getattr(config, "DIALOGUE_PERSIST", True))


_last_write = 0.0


def _flush(state: TalkState, *, force: bool = False) -> bool:
    """نوشتنِ اتمیکِ وضعیتِ ضروری (کنترل‌شده و کم‌تکرار).

    فاصلهٔ نوشتن با **ساعتِ واقعی** سنجیده می‌شود، نه با مهرِ زمانیِ پیام؛
    وگرنه در گفتگویی که مهرِ زمانی‌اش جلو می‌رود، هر پیام یک نوشتنِ دیسک
    می‌شد و سرعتِ پردازش پایین می‌آمد.
    """
    global _last_write
    if not _persist_allowed():
        return False
    if not state.dirty and not force:
        return False
    if not force:
        moment = time.monotonic()
        if (moment - _last_write) < PERSIST_MIN_INTERVAL:
            return False
    key = "%s|%s" % state.key
    snapshot = state.as_dict()
    snapshot["ts"] = state.last_seen

    def _mutate(data: dict) -> None:
        data[key] = snapshot
        if len(data) > MAX_PERSISTED:
            ordered = sorted(
                ((name, item) for name, item in data.items()
                 if isinstance(item, dict)), key=lambda pair: pair[1].get("ts") or 0)
            for name, _item in ordered[: max(1, len(ordered) - MAX_PERSISTED)]:
                data.pop(name, None)

    try:
        _store.mutate(_mutate)
    except Exception:
        return False
    _last_write = time.monotonic()
    _stats["persisted"] += 1
    _stats["flushes"] += 1
    state.persisted_at = state.last_seen
    state.dirty = False
    return True


def _restore(state: TalkState) -> bool:
    if not _persist_allowed():
        return False
    try:
        data = _store.read().get("%s|%s" % state.key)
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    ttl = float(getattr(config, "DIALOGUE_TTL", config.TOPIC_TTL_SECONDS))
    stamp = float(data.get("ts") or 0.0)
    if ttl and stamp and (state.created - stamp) > ttl:
        return False
    state.load(data)
    _stats["restored"] += 1
    return True


# ── چرخهٔ عمر ──────────────────────────────────────────────────────────────
def get(chat_id, user_id, now: float | None = None) -> TalkState:
    stamp = time.monotonic() if now is None else now
    key = key_of(chat_id, user_id)
    found = _states.get(key)
    if found is not None:
        ttl = float(getattr(config, "DIALOGUE_TTL", config.TOPIC_TTL_SECONDS))
        # ``abs`` برای این است که پرشِ زمانیِ منفی هم «کهنه» حساب شود (در
        # زمانِ واقعی ساعت یکنواست؛ این فقط امنیتِ بیشتر است).
        if ttl and abs(stamp - found.last_seen) > ttl:
            # مکالمهٔ کهنه: قولِ باز و سؤالِ قبلی به موضوعِ تازه کشیده نشوند.
            fresh = TalkState(key, stamp)
            _states[key] = fresh
            return fresh
        found.last_seen = stamp
        return found
    if len(_states) >= MAX_STATES:
        prune(stamp, force=True)
    state = TalkState(key, stamp)
    _restore(state)
    _states[key] = state
    _stats["created"] += 1
    return state


def peek(chat_id, user_id) -> TalkState | None:
    return _states.get(key_of(chat_id, user_id))


def prune(now: float | None = None, force: bool = False) -> int:
    stamp = time.monotonic() if now is None else now
    ttl = float(getattr(config, "DIALOGUE_TTL", config.TOPIC_TTL_SECONDS))
    expired = [key for key, item in _states.items() if stamp - item.last_seen > ttl]
    if force and not expired:
        ordered = sorted(_states.items(), key=lambda pair: pair[1].last_seen)
        expired = [key for key, _item in ordered[: max(1, len(ordered) // 4)]]
    for key in expired:
        state = _states.pop(key, None)
        if state is not None:
            _flush(state, force=True)
    _stats["pruned"] += len(expired)
    return len(expired)


#: واژه‌های احوال‌پرسی که «جوابِ سؤال» حساب نمی‌شوند
_GREETING_WORDS = frozenset({
    "سلام", "سلااام", "سلامی", "درود", "های", "هی", "چطوری", "خوبی", "خوبید",
    "صبح", "بخیر", "شبت", "روباه", "رفیق",
})


#: «نمی‌دانم»هایِ کوتاه ⇒ کنشِ مبهم (نه مخالفت)
_DONT_KNOW = frozenset({
    "نمی‌دونم", "نمیدونم", "نمی‌دانم", "نمیدانم", "نمی‌فهمم", "نمیفهمم",
    "هوم", "هومم", "ممم", "شاید", "هیچی", "؟", "?", "…", "...",
})


def _dont_know(items) -> bool:
    cleaned = [item.strip("،,.!?؟") for item in items]
    return bool(cleaned) and len(cleaned) <= 3 and all(
        item in _DONT_KNOW for item in cleaned)


def _phatic(text: str, reading=None) -> bool:
    """پیامِ تشریفاتی/«نمی‌دانم» است، نه پاسخ به پرسشِ روباه."""
    items = [word.strip("،,.!?؟") for word in words(text)]
    if not items or _unsure(text):
        return True
    if getattr(reading, "concepts", ()):
        return False
    return any(item in _GREETING_WORDS for item in items)


# ── تشخیصِ کنشِ گفتاری ─────────────────────────────────────────────────────
def _starts(text: str, markers) -> bool:
    return any(marker in text for marker in markers)


def act_of(text: str, reading=None, state: TalkState | None = None) -> str:
    """کنشِ گفتاریِ پیام را تشخیص بده (با توجه به وضعیتِ مکالمه)."""
    body = flat(text)
    items = words(text)
    if not items:
        return AMBIGUOUS
    joined = " ".join(items)

    if _starts(joined, _CORRECT_MARKERS):
        return CORRECT
    if _starts(joined, _PROMISE_MARKERS):
        return PROMISE_REQUEST
    if _starts(joined, _CLARIFY_MARKERS):
        return CLARIFY
    if _starts(joined, _COMMAND_MARKERS) and len(items) <= 5:
        return COMMAND
    if _starts(joined, _CONTINUE_MARKERS) and len(items) <= 5:
        return CONTINUE

    if _dont_know(items):
        return AMBIGUOUS

    # «دومی» / «اولی» فقط وقتی گزینه‌ای در کار باشد معنا دارد
    if len(items) <= 3:
        for item in items:
            clean = item.strip("،,.!?؟")
            if clean in _CHOICE_WORDS:
                return CHOICE
        if any(item.strip("،,.!?؟") in _DISAGREE_WORDS for item in items):
            return DISAGREE
        if any(item.strip("،,.!?؟") in _AGREE_WORDS for item in items):
            return AGREE

    if reading is not None:
        if reading.kind == reading_module.JOKE or "😂" in str(text or ""):
            return JOKE
        if reading.kind in (reading_module.EMOTION,):
            return EMOTION
        if reading.kind == reading_module.STANCE and reading.polarity:
            return EMOTION
        if reading.is_question:
            return QUESTION

    if any(word.strip("،,.!?؟") in _QUESTION_WORDS for word in items[:2]):
        return QUESTION
    if joined.endswith("?") or joined.endswith("؟"):
        return QUESTION

    if state is not None:
        if (state.awaiting and not _phatic(text, reading)
                and (getattr(reading, "answers_question", False)
                     or len(items) <= 6)):
            return ANSWER
        concept = getattr(reading, "dominant_concept", None)
        previous = (state.topic or {}).get("concept")
        if concept and previous and concept != previous:
            return TOPIC_SHIFT
    if len(items) <= 2 and not getattr(reading, "concepts", ()):
        return AMBIGUOUS
    return STATEMENT


# ── ثبتِ پیامِ کاربر ───────────────────────────────────────────────────────
def observe(chat_id, user_id, *, text: str, reading=None, intent: str | None = None,
            now: float | None = None) -> TalkState:
    """پیامِ کاربر را در وضعیت ثبت کن (کنش، فاز، ارتباط، موضوع)."""
    state = get(chat_id, user_id, now)
    stamp = state.last_seen
    body = flat(text)
    act = act_of(body, reading, state)
    if act == STATEMENT and state.open_questions:
        # جملهٔ خبری درست بعد از پرسشِ روباه = پاسخِ همان پرسش
        act = ANSWER

    state.intent_prev = state.intent_now
    state.intent_now = intent
    state.last_user = body[:200]
    state.last_user_act = act
    state.last_phase = getattr(reading, "phase", reading_module.PHASE_UNKNOWN)
    state.turns += 1
    state.acts.appendleft("act:" + act)

    # ارتباط با پیامِ قبلی: جواب/ادامه/موضوعِ تازه/بی‌ربط
    if act in (ANSWER, AGREE, DISAGREE, CHOICE, CONTINUE, PROMISE_REQUEST):
        state.link = "followup"
    elif act == CORRECT:
        state.link = "correction"
    elif act == TOPIC_SHIFT:
        state.link = "new_topic"
    else:
        state.link = "standalone"

    # موضوع
    concept = getattr(reading, "dominant_concept", None)
    if concept:
        phrase = None
        try:
            from . import concepts as concepts_module

            phrase = concepts_module.topic_phrase(concept)
        except Exception:
            phrase = None
        if (state.topic or {}).get("concept") != concept:
            state.topic = {"concept": concept, "phrase": phrase,
                           "since": stamp}
        else:
            state.topic["phrase"] = phrase or state.topic.get("phrase")

    # کاربر به سؤالِ بازِ روباه جواب داد ⇒ همان سؤال «پرسیده‌شده» بماند
    if (act in (ANSWER, AGREE, DISAGREE, CHOICE) and state.open_questions
            and not _phatic(body, reading)):
        fingerprint, _question, _ts = state.open_questions[-1]
        if fingerprint not in state.answered:
            state.answered.append(fingerprint)
        state.open_questions.clear()

    # «بگو»/«آره» که به قولِ باز مربوط است، درخواستِ بی‌پاسخ حساب می‌شود
    if act in (COMMAND, PROMISE_REQUEST):
        state.unanswered.append((act, body[:80], stamp))

    state.dirty = True
    _flush(state)
    return state


# ── ثبتِ پیامِ روباه ───────────────────────────────────────────────────────
#: واژه‌های «هستهٔ» هر نوع قول: اگر هر دو گروه در جمله باشند، جمله یک قول است
_STORY_CORE = (("داستان", "قصه"), ("تعریف", "بگم", "می‌گم", "بشنوی"))
_JOKE_CORE = (("جوک", "لطیفه", "بخندون"), ("بگم", "می‌گم", "بشنوی", "تعریف"))
_SAY_CORE = (("چیزی", "حرفی", "خبر", "نوبت"), ("بگم", "می‌گم", "میخوام بگم",
                                              "می‌خوام بگم", "دارم"))


def _has_core(body: str, groups) -> bool:
    return all(any(word in body for word in group) for group in groups)


def _commitment_of(text: str) -> Commitment | None:
    """آیا این جملهٔ روباه یک «قول» است؟ (نوع و شرطِ انجامش)"""
    body = flat(text)
    if _has_core(body, _STORY_CORE) or _starts(body, _STORY_PATTERNS):
        awaiting = "agree" if ("؟" in body or "?" in body) else "either"
        return Commitment(kind="story", text=body, awaiting=awaiting)
    if _has_core(body, _JOKE_CORE) or _starts(body, _JOKE_PATTERNS):
        awaiting = "agree" if ("؟" in body or "?" in body) else "either"
        return Commitment(kind="joke", text=body, awaiting=awaiting)
    if _has_core(body, _SAY_CORE) or _starts(body, _SAY_PATTERNS):
        # «یه چیزی بگم؟» با «آره» انجام می‌شود؛ «یه چیزی می‌خوام بگم» با «بگو»
        awaiting = "agree" if ("؟" in body or "?" in body) else "either"
        return Commitment(kind="say", text=body, awaiting=awaiting)
    return None


_DIGITS = {"۱": "1", "۲": "2", "۳": "3", "۴": "4", "۵": "5",
           "١": "1", "٢": "2", "٣": "3", "٤": "4", "٥": "5"}


def _options_of(text: str) -> tuple:
    """گزینه‌های فهرست‌شدهٔ جملهٔ روباه («۱) … ۲) …» یا «یا» بینِ دو گزینه)."""
    import re

    body = flat(text)
    for persian, latin in _DIGITS.items():
        body = body.replace(persian, latin)
    parts = [part.strip(" ،؛") for part in
             re.split(r"(?:^|[\s،؛])(?:[1-5])[\)\-\.]\s*", body)]
    parts = [part for part in parts if part]
    if len(parts) >= 2:
        return tuple(part[:80] for part in parts[:5])
    # «می‌خوای داستان بگم یا جوک؟» ⇒ دو گزینهٔ کوتاه
    if " یا " in body:
        head, tail = body.split(" یا ", 1)
        head = head.split("،")[-1].strip(" ؟?")
        tail = tail.strip(" ؟?").split("،")[0]
        if 2 <= len(head.split()) <= 6 and 1 <= len(tail.split()) <= 6:
            return (head[:80], tail[:80])
    return ()


def _awaiting_of(text: str, options: tuple, commitment: Commitment | None) -> str:
    body = flat(text)
    if commitment is not None:
        return "agree"
    if options:
        return "choice"
    if "؟" in body or "?" in body:
        return "content"
    return ""


def remember_reply(chat_id, user_id, *, text: str, fingerprint: str = "",
                   question: str | None = None, now: float | None = None) -> TalkState:
    """جملهٔ روباه را ثبت کن: تعهد، گزینه‌ها، سؤالِ باز و انتظار."""
    if not text:
        return get(chat_id, user_id, now)
    state = get(chat_id, user_id, now)
    stamp = state.last_seen
    body = flat(text)

    previous_bot = flat(state.last_bot)
    state.last_bot = body[:300]
    state.last_bot_fp = str(fingerprint or "")
    state.acts.appendleft("bot:" + (str(fingerprint or "")[:40]))

    options = _options_of(body)
    if options:
        state.options = options
    commitment = _commitment_of(body)
    if commitment is not None:
        commitment.created = stamp
        if not any(item.kind == commitment.kind and not item.done
                   for item in state.commitments):
            state.commitments.append(commitment)
    state.awaiting = _awaiting_of(body, options, commitment)

    asked = question if question else (body if "؟" in body else None)
    if asked and "؟" in body:
        # فقط بخشِ پرسشیِ جمله (بعد از آخرین «،»)
        part = body.split("،")[-1].strip()
        fingerprint_q = qprint(part)
        if fingerprint_q:
            state.open_questions.append((fingerprint_q, part[:120], stamp))
            if fingerprint_q not in state.asked:
                state.asked.append(fingerprint_q)
            if part not in state.asked_text:
                state.asked_text.append(part)
            previous = qprint(previous_bot.split("،")[-1]) if previous_bot else ""
            if (previous and fingerprint_q == previous
                    and state.last_user_act in (AMBIGUOUS, ANSWER)):
                state.repeat_streak += 1
            else:
                state.repeat_streak = 0

    state.dirty = True
    _flush(state)
    return state


def close(state: TalkState, commitment: Commitment) -> None:
    """تعهد انجام شد ⇒ بسته می‌شود (دیگر دوباره انجام نمی‌شود)."""
    commitment.done = True
    state.dirty = True


# ── تصمیم‌های گفتاری ───────────────────────────────────────────────────────
#: واژه‌هایی که «بگو» را فقط یک پذیرش می‌کنند، نه یک درخواستِ تازه
_ACCEPT_WORDS = frozenset({
    "بگو", "بگو.", "بگین", "ببینم", "ببینیم", "دیگه", "رفیق", "ها", "شروع",
    "کن", "بفرما", "تعریف", "بفرمایید", "پس", "خب", "آره", "باشه", "اوکی",
    "منتظرم", "گوش", "می‌دم", "می‌دم.", "دادم", "بشنو", "بشنوم",
})
#: واژه‌های هر نوع قول (برای «داستان رو بگو»)
_KIND_WORDS = {
    "story": ("داستان", "قصه"),
    "joke": ("جوک", "لطیفه"),
    "say": ("چیزی", "حرف", "خبر"),
    "news": ("خبر", "خبری"),
}


def _bare_acceptance(kind: str, text: str) -> bool:
    """آیا پیام فقط «پذیرشِ همان قول» است (نه یک درخواستِ تازه)؟

    «بگو» یا «داستان رو بگو» ⇒ پذیرش. «شعر بگو» ⇒ درخواستِ تازه و ربطی به
    قولِ قبلی ندارد.
    """
    items = [word.strip("،,.!?؟") for word in words(text)]
    if not items:
        return False
    kind_words = _KIND_WORDS.get(kind, ())
    if any(word in kind_words for word in items):
        return True
    return all(word in _ACCEPT_WORDS for word in items) and len(items) <= 4


def due(state: TalkState, act: str, text: str = "") -> Commitment | None:
    """قولِ بازی که همین حالا باید انجام شود (اگر باشد).

    «بگو» و «آره» هر دو پذیرشِ یک قول‌اند، ولی فقط وقتی پیام **همان پذیرش**
    باشد یا به نوعِ همان قول اشاره کند؛ درخواستِ تازهٔ دیگری («شعر بگو»)
    قولِ قبلی را نمی‌بلعد. قول‌ها هم عمر دارند و بعد از ``COMMITMENT_TTL``
    ثانیه خودبه‌خود باطل می‌شوند.
    """
    if act not in (AGREE, COMMAND, PROMISE_REQUEST, CONTINUE):
        return None
    open_items = tuple(item for item in state.open_commitments()
                       if _alive(item, state.last_seen))
    if not open_items:
        return None
    commitment = open_items[-1]
    if act == COMMAND and not _bare_acceptance(commitment.kind, text):
        return None
    return commitment


#: عمرِ یک «قول» (ثانیه) — بعد از این مدت، قولِ کهنه دوباره انجام نمی‌شود
COMMITMENT_TTL = 300.0


def _alive(commitment: Commitment, now: float) -> bool:
    age = now - commitment.created
    if age < 0:
        age = -age
    return age <= COMMITMENT_TTL


def choose(state: TalkState, text: str) -> tuple:
    """``(index, option)`` برای «دومی» — اگر گزینه‌ای در حافظه نباشد ``(-1, "")``."""
    for item in words(text):
        clean = item.strip("،,.!?؟")
        index = _CHOICE_WORDS.get(clean)
        if index is None:
            continue
        options = state.options or ()
        if 0 <= index < len(options):
            return index, options[index]
        return -1, ""
    return -2, ""


# ── کنترلِ کیفیت و حلقه ────────────────────────────────────────────────────
def _similarity(first: str, second: str) -> float:
    try:
        from . import quality

        return quality.similarity(first, second)
    except Exception:
        return 0.0


#: پیام‌های «نمی‌دانم»یِ کاربر که تکرارِ پرسش را به حلقه تبدیل می‌کند
_UNSURE_WORDS = frozenset({
    "نمی‌دونم", "نمیدونم", "نمی‌دانم", "نمیدانم", "نمی‌فهمم", "نمیفهمم",
    "هوم", "هومم", "ممم", "شاید", "هیچی", "خب", "اوکی", "باشه", "چی",
    "نمی‌دونم.", "نمیدونم.", "؟", "?", ":", "...", "…",
})


def _unsure(text: str) -> bool:
    """آیا پیامِ آخرِ کاربر «جوابِ سرراست ندادن» است؟"""
    items = [word.strip("،,.!?؟") for word in words(text)]
    if not items:
        return True
    return all(word in _UNSURE_WORDS for word in items)


#: چند پرسشِ آخر برای تشخیصِ «تکرار» در نظر گرفته می‌شود (نه همهٔ تاریخ)
REPEAT_WINDOW = 3


def _known_question(state: TalkState, body: str, window: int = REPEAT_WINDOW) -> str:
    """پرسشی که تکرارش «حلقه» است (نه صرفاً یک احوال‌پرسیِ تازه‌سازی‌شده).

    فقط دو حالت تکرارِ ممنوع است:
      • کاربر قبلاً به همان پرسش جواب داده است؛
      • کاربر پیامِ مبهم داده («نمی‌دونم») و روباه دارد همان پرسشِ نوبتِ قبل
        را بی‌هیچ تغییر دوباره می‌پرسد.
    """
    recent = tuple(state.asked_text)[-window:] + tuple(
        str(item[1]) for item in state.open_questions)
    ambiguous = state.last_user_act == AMBIGUOUS and _unsure(state.last_user)
    last_bot = flat(state.last_bot)
    for raw in recent:
        needle = flat(raw).rstrip("؟").strip()
        if len(needle) < 8 or needle not in body:
            continue
        if qprint(raw) in state.answered:
            return needle
        if ambiguous and needle in last_bot:
            return needle
    return ""


def check(state: TalkState, text: str, fingerprint: str = "") -> tuple:
    """آیا این پاسخ «پیشرفتِ مکالمه» است یا حلقه/تکرار؟ ``(ok, reason)``"""
    body = flat(text)
    if not body:
        return False, "empty"
    if fingerprint and fingerprint == state.last_bot_fp and _similarity(
            body, state.last_bot) > 0.6:
        return False, "same_fingerprint"
    if state.last_bot and _similarity(body, state.last_bot) >= 0.8:
        return False, "repeat_last_bot"

    if "؟" in body:
        question = body.split("،")[-1]
        fingerprint_q = qprint(question)
        if fingerprint_q and fingerprint_q in state.answered:
            return False, "already_answered"
        if fingerprint_q and fingerprint_q in state.asked:
            return False, "question_repeated"
        # «بگو» گرفتن در جوابِ «بگو»ی کاربر = حلقه
        if _known_question(state, body):
            return False, "question_repeated"
        if (state.last_user_act in (COMMAND, PROMISE_REQUEST)
                and not state.open_commitments()
                and any(marker in body for marker in ("بگو ببینم", "بگو رفیق",
                                                      "تو بگو"))):
            return False, "bounce_back"

    # فازِ زمانی: کاربر «می‌خوام انجام بدم»، روباه دربارهٔ گذشته نپرسد
    if (state.last_phase == reading_module.PHASE_INTENT
            and any(marker in body for marker in ("چطور بود", "دیدی", "خوردی",
                                                  "رفتی", "گوش دادی", "بازی کردی"))):
        return False, "wrong_phase"
    return True, "ok"


#: جمله‌های کوتاهِ «فهمیدم» برای وقتی که پاسخِ اصلی فقط تکرارِ یک سؤال بود
_FALLBACK_LINES = (
    "باشه، فهمیدم 🦊",
    "اوکی، گرفتم 🙂",
    "خب، گوش کردم 🦊",
    "پس این‌طوری 🙂",
    "منتظرم بگی 🦊",
    "هوم، ادامه بده 🙂",
)
_fallback_index = 0


def fallback_line() -> str:
    """جملهٔ کوتاهِ بی‌ادعا (آخرین چاره، فقط وقتی پرسشِ تکراری حذف شده)."""
    global _fallback_index
    text = _FALLBACK_LINES[_fallback_index % len(_FALLBACK_LINES)]
    _fallback_index += 1
    return text


def sanitize(state: TalkState, text: str) -> tuple:
    """اگر پرسشِ آخرِ پاسخ، پرسشِ تکراری/پاسخ‌داده‌شده باشد، حذفش کن.

    خروجی ``(متنِ اصلاح‌شده, دلیل)``؛ متنِ خالی یعنی کلِ پاسخ همان پرسشِ
    تکراری بود و باید جملهٔ جایگزین ساخته شود.
    """
    body = flat(text)
    if "؟" not in body:
        return text, "ok"
    needle = _known_question(state, body)
    if not needle:
        return text, "ok"
    head = body[:body.find(needle)].rstrip(" ،,؛.\u200c")
    if len(head) >= 6:
        return head, "dropped_question"
    return "", "repeated_question"


def resolve(state: TalkState) -> dict:
    """به چه چیزی می‌توان در پاسخ ارجاع داد (سؤال، گزینه‌ها، موضوع)."""
    question = state.open_questions[-1][1] if state.open_questions else ""
    return {
        "question": question,
        "options": state.options,
        "topic": dict(state.topic or {}),
        "has_commitment": bool(state.open_commitments()),
        "awaiting": state.awaiting,
        "last_act": state.last_user_act,
        "phase": state.last_phase,
        "link": state.link,
    }


# ── نگهداری و گزارش ────────────────────────────────────────────────────────
def persist_now(chat_id, user_id) -> bool:
    """نوشتنِ فوری (برای تست‌ها و خاموش‌کردنِ امن)."""
    state = _states.get(key_of(chat_id, user_id))
    if state is None:
        return False
    return _flush(state, force=True)


def persist_all() -> int:
    """همهٔ وضعیت‌های «کثیف» را ذخیره کن (هنگامِ خاموش‌شدنِ ربات)."""
    saved = 0
    for state in list(_states.values()):
        if state.dirty and _flush(state, force=True):
            saved += 1
    return saved


def _on_exit() -> None:  # pragma: no cover - فقط هنگامِ خروج
    try:
        persist_all()
    except Exception:
        pass


try:  # ثبتِ یک‌باره
    atexit.register(_on_exit)
except Exception:  # pragma: no cover
    pass


def reset_memory() -> None:
    """فقط RAM پاک شود (برای تستِ «ری‌استارت»)."""
    global _last_write
    _last_write = 0.0
    _states.clear()
    _stats.update({"created": 0, "pruned": 0, "persisted": 0, "restored": 0,
                   "flushes": 0})


def reset_for_tests() -> None:
    reset_memory()
    try:
        _store.reset_for_tests()
    except Exception:
        pass


def describe(chat_id=None, user_id=None) -> dict:
    """خلاصهٔ وضعیت برای ابزارها/تست‌ها."""
    if chat_id is None:
        return {"sessions": len(_states), **_stats,
                "persist": _persist_allowed()}
    state = peek(chat_id, user_id)
    if state is None:
        return {}
    return state.as_dict()


def stats() -> dict:
    return {"sessions": len(_states), **_stats,
            "acts": len(ACTS), "persist": _persist_allowed()}


# ── یکدست‌سازیِ واژگانِ همین فایل ──────────────────────────────────────────
def _canon(value):
    """واژه/مجموعه/نگاشت را به شکلِ تطبیقِ پیام دربیاور (بازگشتی)."""
    if isinstance(value, str):
        return flat(value)
    if isinstance(value, frozenset):
        return frozenset(flat(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_canon(item) for item in value)
    if isinstance(value, dict):
        return {flat(key): _canon(item) for key, item in value.items()}
    return value


_LEXICONS = (
    "_AGREE_WORDS", "_DISAGREE_WORDS", "_CHOICE_WORDS", "_COMMAND_MARKERS",
    "_CONTINUE_MARKERS", "_CLARIFY_MARKERS", "_CORRECT_MARKERS",
    "_PROMISE_MARKERS", "_QUESTION_WORDS", "_STOP", "_SAY_PATTERNS",
    "_STORY_PATTERNS", "_JOKE_PATTERNS", "_GREETING_WORDS", "_DONT_KNOW",
    "_STORY_CORE", "_JOKE_CORE", "_SAY_CORE", "_ACCEPT_WORDS", "_KIND_WORDS",
    "_UNSURE_WORDS",
)
for _name in _LEXICONS:
    if _name in globals():
        globals()[_name] = _canon(globals()[_name])
