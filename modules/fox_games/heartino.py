# -*- coding: utf-8 -*-
"""💛 قلبینو — پنج سؤالِ پشتِ‌سرهم در **یک پیام** با چهار قلب.

قواعد:

* ۵ سؤالِ متوالی، شروع با ۴ قلب؛ هر پاسخِ غلط یک قلب کم می‌کند و پاسخِ
  درست هیچ قلبی نمی‌برد.
* با صفر شدنِ قلب‌ها بازی تمام می‌شود و پاسخ‌های درست + وضعیتِ بازی نشان
  داده می‌شود (بدونِ جایزه). هر ۵ سؤالِ درست → ۱۰ سکهٔ برنز.
* بانکِ ۲۰۰ سؤالیِ قطعی (علوم، ریاضی، فیزیک، شیمی، زیست، تاریخ، جغرافیا،
  ادبیات، اطلاعات عمومی، فناوری، نجوم) با پاسخِ درست داخلِ خودِ بانک.
* **تاریخچهٔ سؤالِ هر کاربر**: هر دور ۵ سؤالِ «دیده‌نشده» برای همان کاربر و
  با ترتیبِ تصادفی انتخاب می‌شود؛ هر سؤال در همان لحظه‌ای که نمایش داده
  می‌شود «دیده‌شده» ثبت می‌شود. فقط وقتی همهٔ ۲۰۰ سؤال دیده شد، دورِ تازه
  شروع می‌شود و این موضوع شفاف به کاربر اطلاع داده می‌شود.
* تاریخچه با ``economy.game_progress`` نگه داشته می‌شود؛ هیچ دیتابیس یا
  سیستمِ اقتصادیِ تازه‌ای ساخته نشده است.
"""
from __future__ import annotations

import random
import time

from economy import game_progress

from .edited_games_bank import QUESTIONS, TOTAL_QUESTIONS
from .edited_games_core import (
    EditedSessionStore,
    bold_every_line,
    fa,
    words_match,
)

GAME = "heartino"
COMMAND = "قلبینو"
COMMANDS = (COMMAND,)
REWARD = 10
QUESTIONS_PER_RUN = 5
HEARTS = 4
#: مهلتِ هر سؤال (ثانیه).
QUESTION_SECONDS = 180
TITLE = "💛 قلبینو"

ALREADY = "❗ شما یک دورِ «قلبینو» باز دارید؛ اول آن را تمام کنید."
CYCLE_NOTICE = ("🔄 دورِ تازه! همهٔ سؤال‌های بانک را دیده بودی؛ حالا از ابتدا "
                "با ترتیبی تازه شروع می‌شود.")

STORE = EditedSessionStore(GAME, QUESTION_SECONDS)
_RANDOM = random.SystemRandom()
HEART_FULL = "❤️"
HEART_EMPTY = "🖤"


# ---------------------------------------------------------------------------
# انتخابِ سؤال با تاریخچهٔ کاربر
# ---------------------------------------------------------------------------
def _item_key(index):
    return f"q{index}"


def _seen(chat_id, user_id):
    try:
        return game_progress.seen(chat_id, user_id, GAME)
    except Exception:
        return set()


def _mark(chat_id, user_id, index):
    try:
        game_progress.mark_seen(chat_id, user_id, GAME, _item_key(index))
    except Exception:
        pass


def _start_new_cycle(chat_id, user_id):
    try:
        return game_progress.start_new_cycle(chat_id, user_id, GAME)
    except Exception:
        return 0


def pick_questions(chat_id, user_id, count=QUESTIONS_PER_RUN):
    """۵ سؤالِ دیده‌نشده برای همین کاربر.

    خروجی: ``(indices, new_cycle)``؛ اگر سؤالِ دیده‌نشده به اندازهٔ کافی
    نبود، دورِ تازه شروع می‌شود و ``new_cycle`` True است.
    """
    seen = _seen(chat_id, user_id)
    available = [index for index in range(TOTAL_QUESTIONS)
                 if _item_key(index) not in seen]
    new_cycle = False
    if len(available) < count:
        _start_new_cycle(chat_id, user_id)
        available = list(range(TOTAL_QUESTIONS))
        new_cycle = True
    chosen = _RANDOM.sample(available, min(count, len(available)))
    return chosen, new_cycle


def _question_block(index):
    text, answer, alts = QUESTIONS[index]
    return {"index": index, "text": text, "answer": answer,
            "alts": list(alts or ()), "given": None, "correct": None}


# ---------------------------------------------------------------------------
# چرخهٔ حیات
# ---------------------------------------------------------------------------
def start(chat_id, user_id, name=""):
    if STORE.get(chat_id, user_id) is not None:
        return None
    indices, new_cycle = pick_questions(chat_id, user_id)
    questions = [_question_block(index) for index in indices]
    state = {
        "run_id": STORE.next_run_id(),
        "chat_id": chat_id,
        "user_id": user_id,
        "name": name or "",
        "questions": questions,
        "index": 0,
        "hearts": HEARTS,
        "solved": 0,
        "new_cycle": new_cycle,
        "message_id": None,
        "created_at": time.time(),
        "done": False,
    }
    # هر پنج سؤال همان لحظهٔ انتخاب «دیده‌شده» ثبت می‌شوند تا تضمین شود دورِ
    # بعد هیچ‌کدام از این پنج سؤال را دوباره نمی‌گیرد (حتی اگر کاربر دور را
    # نیمه‌کاره رها کند).
    for question in questions:
        _mark(chat_id, user_id, question["index"])
    STORE.touch(state, QUESTION_SECONDS)
    STORE.put(state)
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


def progress(chat_id, user_id):
    """چند سؤال از بانک را این کاربر دیده است (برای نمایشِ شفاف)."""
    return len(_seen(chat_id, user_id))


# ---------------------------------------------------------------------------
# نمایش
# ---------------------------------------------------------------------------
def hearts_line(state):
    filled = HEART_FULL * max(0, int(state["hearts"]))
    empty = HEART_EMPTY * max(0, HEARTS - int(state["hearts"]))
    return f"{filled}{empty}"


def _header(state):
    lines = [TITLE]
    if state.get("name"):
        lines.append(f"👤 {state['name']}")
    return lines


def frame_question(state, note=None):
    index = state["index"]
    question = state["questions"][index]
    lines = _header(state)
    lines.append(f"❓ سؤال {fa(index + 1)} از {fa(QUESTIONS_PER_RUN)}")
    lines.append(f"💛 قلب‌ها: {hearts_line(state)}")
    lines.append("")
    lines.append(f"🧠 {question['text']}")
    if note:
        lines.append("")
        lines.append(note)
    lines.append("")
    lines.append("✍️ پاسخ را بفرست.")
    text = "\n".join(lines)
    return text, bold_every_line(text)


def _answers_block(state, only_asked=True):
    lines = []
    for position, question in enumerate(state["questions"]):
        asked = question.get("given") is not None or position <= state["index"]
        if only_asked and not asked:
            continue
        mark = "✅" if question.get("correct") else "❌"
        lines.append(f"{mark} {fa(position + 1)}. {question['text']}")
        lines.append(f"   ✅ پاسخ: {question['answer']}")
    return lines


def frame_won(state):
    lines = _header(state)
    lines.append("")
    lines.append("🎉 تبریک! هر پنج سؤال را درست پاسخ دادی.")
    lines.append(f"💛 قلب‌های باقی‌مانده: {hearts_line(state)}")
    lines.append("")
    lines.extend(_answers_block(state))
    text = "\n".join(lines)
    return text, bold_every_line(text)


def frame_lost(state):
    lines = _header(state)
    lines.append("")
    lines.append("💔 قلب‌ها تمام شد! این دور را باختی.")
    lines.append(f"📊 وضعیت: {fa(state['solved'])} از "
                 f"{fa(QUESTIONS_PER_RUN)} پاسخ درست")
    lines.append("")
    lines.extend(_answers_block(state))
    text = "\n".join(lines)
    return text, bold_every_line(text)


def frame_timeout(state):
    lines = _header(state)
    lines.append("")
    lines.append("⏰ زمانِ این سؤال تمام شد و دور بسته شد.")
    lines.append(f"📊 وضعیت: {fa(state['solved'])} از "
                 f"{fa(QUESTIONS_PER_RUN)} پاسخ درست")
    lines.append("")
    lines.extend(_answers_block(state))
    text = "\n".join(lines)
    return text, bold_every_line(text)


# ---------------------------------------------------------------------------
# پاسخ
# ---------------------------------------------------------------------------
def answer(chat_id, user_id, text):
    """پاسخِ سؤالِ جاری.

    ``status``: ``none`` / ``correct`` / ``wrong`` / ``won`` / ``lost``.
    """
    state = STORE.get(chat_id, user_id)
    if state is None:
        return {"status": "none"}

    index = state["index"]
    question = state["questions"][index]
    question["given"] = text

    if words_match(text, [question["answer"]] + list(question["alts"])):
        question["correct"] = True
        state["solved"] = int(state.get("solved", 0)) + 1
        if index + 1 >= QUESTIONS_PER_RUN:
            state["done"] = True
            STORE.take(chat_id, user_id)
            body, parts = frame_won(state)
            return {
                "status": "won",
                "state": state,
                "text": body,
                "parts": list(parts),
                "reward": REWARD,
                "reference": f"{GAME}:{chat_id}:{user_id}:{state.get('run_id')}",
            }
        state["index"] = index + 1
        STORE.touch(state, QUESTION_SECONDS)
        STORE.put(state)
        body, parts = frame_question(state, note="✅ درست بود! سؤالِ بعد.")
        return {"status": "correct", "state": state, "text": body,
                "parts": list(parts), "index": state["index"],
                "hearts": state["hearts"]}

    question["correct"] = False
    state["hearts"] = max(0, int(state["hearts"]) - 1)
    if state["hearts"] <= 0:
        state["done"] = True
        STORE.take(chat_id, user_id)
        body, parts = frame_lost(state)
        return {"status": "lost", "state": state, "text": body,
                "parts": list(parts), "reward": 0}

    STORE.touch(state, QUESTION_SECONDS)
    STORE.put(state)
    note = (f"💔 پاسخ نادرست! یک قلب کم شد "
            f"({hearts_line(state)}) — دوباره تلاش کن.")
    body, parts = frame_question(state, note=note)
    return {"status": "wrong", "state": state, "text": body,
            "parts": list(parts), "index": index,
            "hearts": state["hearts"]}


def already_message():
    text = "\n".join([TITLE, "", ALREADY])
    return text, bold_every_line(text)


def reset_all(chat_id=None):
    STORE.reset_all(chat_id)
