# -*- coding: utf-8 -*-
"""🔐 رمزنگار — سه لایهٔ رمزگشایی، همه با **ویرایشِ همان یک پیام**.

قالب دقیقاً مطابقِ اسکرین‌شاتِ کارفرماست:

    🔐 رمز نگاری سه لایه دارد تا بتونی به 10 سکه برنز برسی …
    «ک ی ب د ح ق ل چ ث»        ← نقل‌قول، حروفِ به‌هم‌ریخته + چند حرفِ اضافه
    4 حرفی هست رمز بین حروف پیداش کن
    🕐 مهلت 30 ثانیه

نکتهٔ مهم: حروفِ داخلِ نقل‌قول **فقط جابه‌جاییِ حروفِ پاسخ نیستند**؛ پاسخ بین
حروفِ اضافه پنهان است و کاربر باید خودش آن را بین حروف پیدا کند (مثلِ قالب).
مهلتِ هر لایه ۳۰/۳۰/۴۰ ثانیه، و پرداخت فقط یک بار و در پایانِ هر سه لایه.
"""
from __future__ import annotations

import random
import time

from .edited_games_bank import NAMES, OBJECTS, SECRET_WORDS
from .edited_games_core import (
    EditedSessionStore,
    RecentPicks,
    answer_key,
    card,
)

GAME = "codebreaker"
COMMAND = "رمزنگار"
COMMANDS = (COMMAND,)
REWARD = 10
STAGES = 3
#: تعداد تلاشِ نادرست در هر لایه پیش از بستنِ دور.
MAX_TRIES = 3
#: مهلتِ هر لایه (ثانیه) — عیناً مثلِ قالب: ۳۰ / ۳۰ / ۴۰.
STAGE_SECONDS = (30, 30, 40)
#: تعدادِ حروفِ استخر در هر لایه (پاسخ + حروفِ اضافه) — مثلِ قالب: ۹ / ۷ / ۹.
POOL_SIZES = (9, 7, 9)

#: روایتِ هر لایه، عیناً مثلِ قالبِ کارفرما.
NARRATIVES = (
    "🔐 رمز نگاری سه لایه دارد تا بتونی به 10 سکه برنز برسی لایه اول در اتاقی "
    "هستی که باید با شکستن رمز ها بری سمت بیرون رمز شکسته شده رو پیدا کن",
    "🔐 لایه دوم از اتاق اومدی بیرون صندوقچه بیرون هست اما قفل دارد رمز عبور "
    "یک اسم هست پیدا کن",
    "🔐 لایه آخر صندوقچه باز شد طلسم صندوقچه رو بشکن و 10 سکه رو بردار اسم "
    "یک {kind} هست پیدا کن",
)

ALREADY = "❗ شما یک دورِ «رمزنگار» باز دارید؛ اول اون رو تموم کن."

STORE = EditedSessionStore(GAME, max(STAGE_SECONDS))
_PICKS = RecentPicks(GAME, limit=10)
_RANDOM = random.SystemRandom()

#: حروفِ فارسی برای ساختنِ حروفِ اضافهٔ استخر.
ALPHABET = "ابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی"


# ---------------------------------------------------------------------------
# استخرِ حروف
# ---------------------------------------------------------------------------
def letter_pool(word, size):
    """حروفِ پاسخ + حروفِ اضافه، به‌هم‌ریخته (بدونِ تکرارِ حرف)."""
    letters = [ch for ch in word if not ch.isspace()]
    pool = list(dict.fromkeys(letters))
    target = max(size, len(pool))
    guard = 0
    while len(pool) < target and guard < 200:
        guard += 1
        candidate = _RANDOM.choice(ALPHABET)
        if candidate in pool:
            continue
        pool.append(candidate)
    for _ in range(30):
        shuffled = list(pool)
        _RANDOM.shuffle(shuffled)
        if "".join(shuffled) != "".join(letters):
            return shuffled
    _RANDOM.shuffle(pool)
    return pool


def pool_text(stage):
    """حروفِ استخر با فاصله — همان چیزی که داخلِ نقل‌قول می‌آید."""
    return " ".join(stage["pool"])


def hint_text(stage):
    """سطرِ راهنما، مثلِ قالب: «4 حرفی هست رمز بین حروف پیداش کن»."""
    length = len([ch for ch in stage["answer"] if not ch.isspace()])
    if stage["kind"] == "object":
        return f"{length} حرفی هست رمز بین حروف پیداش کن"
    if stage["kind"] == "name":
        return f"{length} حرفی هست اسم پیدا کن"
    return f"{length} حرفی هست {stage['type']} پیدا کن"


def narrative(stage):
    template = NARRATIVES[stage["index"]]
    kind = stage.get("type") or "میوه"
    return template.format(kind=kind)


# ---------------------------------------------------------------------------
# ساختِ لایه‌ها
# ---------------------------------------------------------------------------
def _build_stage(index, kind, answer, type_label=None):
    return {
        "index": index,
        "kind": kind,
        "answer": answer,
        "type": type_label or "",
        "pool": letter_pool(answer, POOL_SIZES[index]),
        "tries": 0,
        "solved": False,
        "seconds": STAGE_SECONDS[index],
    }


def build_stages(chat_id, user_id):
    """سه لایهٔ تازه با انتخابِ بی‌تکرار برای همین کاربر."""
    object_word, _clue = _PICKS.choose(f"{chat_id}:{user_id}:object", OBJECTS)
    _PICKS.remember(f"{chat_id}:{user_id}:object", (object_word, _clue))

    name_word, _gender = _PICKS.choose(f"{chat_id}:{user_id}:name", NAMES)
    _PICKS.remember(f"{chat_id}:{user_id}:name", (name_word, _gender))

    secret_word, secret_kind = _PICKS.choose(
        f"{chat_id}:{user_id}:secret", SECRET_WORDS)
    _PICKS.remember(f"{chat_id}:{user_id}:secret", (secret_word, secret_kind))

    return [
        _build_stage(0, "object", object_word),
        _build_stage(1, "name", name_word),
        _build_stage(2, "secret", secret_word, type_label=secret_kind),
    ]


# ---------------------------------------------------------------------------
# چرخهٔ حیات
# ---------------------------------------------------------------------------
def start(chat_id, user_id, name=""):
    if STORE.get(chat_id, user_id) is not None:
        return None
    stages = build_stages(chat_id, user_id)
    state = {
        "run_id": STORE.next_run_id(),
        "chat_id": chat_id,
        "user_id": user_id,
        "name": name or "",
        "stage": 0,
        "stages": stages,
        "created_at": time.time(),
        "message_id": None,
        "done": False,
    }
    _arm(state)
    STORE.put(state)
    return state


def _arm(state):
    """مهلتِ لایهٔ جاری را روی state می‌نشاند."""
    stage = state["stages"][state["stage"]]
    state["deadline"] = time.time() + float(stage["seconds"])
    STORE.touch(state, float(stage["seconds"]))
    return state


def bind_message(state, message_id):
    state["message_id"] = message_id
    STORE.put(state)
    return state


def has_active(chat_id, user_id):
    return STORE.get(chat_id, user_id) is not None


def is_active(chat_id=None, user_id=None):
    if user_id is not None:
        return STORE.get(chat_id, user_id) is not None
    return STORE.has_any(chat_id)


def current(chat_id, user_id):
    return STORE.get(chat_id, user_id)


# ---------------------------------------------------------------------------
# نمایش
# ---------------------------------------------------------------------------
def frame_stage(state, note=None):
    """کارتِ لایهٔ جاری، عیناً با قالبِ کارفرما."""
    stage = state["stages"][state["stage"]]
    letters = pool_text(stage)
    lines = [narrative(stage), letters, hint_text(stage)]
    if note:
        lines.append(note)
    lines.append(f"🕐 مهلت {stage['seconds']} ثانیه")
    text = "\n".join(lines)
    return card(text, quotes=(letters,))


def frame_finished(state):
    """کارتِ برد؛ سطرِ موجودی را روتر بعد از پرداخت اضافه می‌کند."""
    text = ("برنده شدی و رمز هارو با موفقیت شکستی\n"
            f"🎖 جایزه : {REWARD} سکه برنز")
    return card(text)


def frame_failed(state, reason="tries"):
    stage = state["stages"][state["stage"]]
    if reason == "time":
        head = "⏰ مهلت این لایه تموم شد."
    else:
        head = "💔 متأسفانه! تعدادِ تلاش‌های این لایه تموم شد."
    text = (f"{head}\n"
            f"✅ رمز لایه {stage['index'] + 1} از {STAGES} : {stage['answer']}")
    solved = [f"✅ {row['answer']}" for row in state["stages"] if row.get("solved")]
    if solved:
        text = f"{text}\n🎯 لایه‌های باز‌شده : " + " | ".join(solved)
    return card(text)


def already_message():
    return card(ALREADY)


# ---------------------------------------------------------------------------
# پاسخ
# ---------------------------------------------------------------------------
def _matches(given, answer):
    key = answer_key(given)
    if not key:
        return False
    target = answer_key(answer)
    return key == target or key.replace(" ", "") == target.replace(" ", "")


def answer(chat_id, user_id, text):
    """پاسخِ لایهٔ جاری.

    ``status``: ``none`` / ``correct`` / ``finished`` / ``hint`` / ``failed``.
    """
    state = STORE.get(chat_id, user_id)
    if state is None:
        return {"status": "none"}

    index = state["stage"]
    stage = state["stages"][index]

    if _matches(text, stage["answer"]):
        stage["solved"] = True
        stage["tries"] = 0
        if index + 1 >= STAGES:
            state["done"] = True
            # برداشتنِ اتمیک پیش از پرداخت ⇒ جایزه فقط یک بار.
            STORE.take(chat_id, user_id)
            body, parts = frame_finished(state)
            return {
                "status": "finished",
                "state": state,
                "text": body,
                "parts": parts,
                "reward": REWARD,
                "reference": f"{GAME}:{chat_id}:{user_id}:{state.get('run_id')}",
            }
        state["stage"] = index + 1
        _arm(state)
        STORE.put(state)
        body, parts = frame_stage(state)
        return {"status": "correct", "state": state, "text": body,
                "parts": parts, "stage": state["stage"]}

    stage["tries"] = int(stage.get("tries", 0)) + 1
    if stage["tries"] >= MAX_TRIES:
        STORE.take(chat_id, user_id)
        body, parts = frame_failed(state, reason="tries")
        return {"status": "failed", "state": state, "text": body,
                "parts": parts, "reward": 0}

    STORE.put(state)
    left = MAX_TRIES - stage["tries"]
    body, parts = frame_stage(
        state, note=f"❌ اشتباه بود! {left} تلاش دیگه مونده")
    return {"status": "hint", "state": state, "text": body,
            "parts": parts, "stage": index, "tries": stage["tries"]}


def timeout(chat_id, user_id):
    """پایانِ مهلتِ لایه: دور بسته می‌شود و رمزِ همان لایه نشان داده می‌شود."""
    state = STORE.peek(chat_id, user_id)
    if state is None:
        return {"status": "none"}
    STORE.take(chat_id, user_id)
    body, parts = frame_failed(state, reason="time")
    return {"status": "timeout", "state": state, "text": body,
            "parts": parts, "reward": 0}


def reset_all(chat_id=None):
    STORE.reset_all(chat_id)
