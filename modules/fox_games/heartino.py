# -*- coding: utf-8 -*-
"""💛 قلبینو — پنج سؤالِ پشتِ‌سرهم با چهار قلب، همه در **یک پیام**.

قالب دقیقاً مطابقِ اسکرین‌شاتِ کارفرماست:

    «❤️❤️❤️❤️»                       ← نقل‌قولِ قلب‌ها
    چهار قلب داری پس به سوالات درست جواب بده هر اشتباه یک قلبت از بین میره
    سوال ها داخل همین پیام ویرایش میشوند
    🕐 سوال 1/5
    🕐 مهلت 20 ثانیه
    زمین سیاره چندم منظومه شمسی هست ؟

قواعد: هر پاسخِ غلط یک قلب کم می‌کند (درست هیچ قلبی نمی‌برد)، صفر شدنِ
قلب‌ها دور را می‌بندد و پاسخ‌های درست + وضعیت نشان داده می‌شود، و هر پنج
سؤالِ درست ۱۰ سکهٔ برنز می‌دهد. هر سؤال ۲۰ ثانیه مهلت دارد؛ پایانِ مهلت
یک قلب کم می‌کند و به سؤالِ بعد می‌رود.

تاریخچهٔ سؤالِ هر کاربر با ``economy.game_progress`` نگه داشته می‌شود (هیچ
دیتابیس یا سیستمِ اقتصادیِ تازه‌ای ساخته نشده است).
"""
from __future__ import annotations

import random
import time

from economy import game_progress

from .edited_games_bank import QUESTIONS, TOTAL_QUESTIONS
from .edited_games_core import (
    EditedSessionStore,
    card,
    words_match,
)

GAME = "heartino"
COMMAND = "قلبینو"
COMMANDS = (COMMAND,)
REWARD = 10
QUESTIONS_PER_RUN = 5
HEARTS = 4
#: مهلتِ هر سؤال (ثانیه) — عیناً مثلِ قالب.
QUESTION_SECONDS = 20

#: متنِ ثابتِ بالای کارت، عیناً مثلِ قالبِ کارفرما.
INTRO = ("چهار قلب داری پس به سوالات درست جواب بده هر اشتباه یک قلبت از بین "
         "میره سوال ها داخل همین پیام ویرایش میشوند")

ALREADY = "❗ شما یک دورِ «قلبینو» باز دارید؛ اول اون رو تموم کن."
#: کارتِ تأییدِ پاسخِ درست — دقیقاً همان چیزی که کاربر خواست:
#: «وقتی یه سوال رو درست میگیم پیام همونجا باید بگه این سوالو درست گفتی».
ACK = "✅ درست گفتی!"
#: چند ثانیه کارتِ تأیید بماند و بعد سؤالِ بعدی بیاید (همان پیام).
ACK_SECONDS = 1.6
CYCLE_NOTICE = ("🔄 دور تازه! همهٔ سوال‌های بانک رو دیده بودی؛ حالا از اول با "
                "ترتیبی تازه شروع میشه.")

STORE = EditedSessionStore(GAME, QUESTION_SECONDS)
_RANDOM = random.SystemRandom()
HEART_FULL = "❤️"
HEART_EMPTY = "🖤"


# ---------------------------------------------------------------------------
# تاریخچهٔ سؤال (بدونِ سیستمِ تازه — همان game_progress موجود)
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
    """۵ سؤالِ دیده‌نشده برای همین کاربر؛ خروجی ``(indices, new_cycle)``."""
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
    # هر پنج سؤال همان لحظهٔ انتخاب «دیده‌شده» می‌شوند تا دورِ بعد تکرار نشوند.
    for question in questions:
        _mark(chat_id, user_id, question["index"])
    _arm(state)
    STORE.put(state)
    return state


def _arm(state):
    state["deadline"] = time.time() + float(QUESTION_SECONDS)
    STORE.touch(state, float(QUESTION_SECONDS))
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
    """چند سؤال از بانک را این کاربر دیده است."""
    return len(_seen(chat_id, user_id))


# ---------------------------------------------------------------------------
# نمایش
# ---------------------------------------------------------------------------
def hearts_line(state):
    filled = HEART_FULL * max(0, int(state["hearts"]))
    empty = HEART_EMPTY * max(0, HEARTS - int(state["hearts"]))
    return f"{filled}{empty}"


def frame_question(state, note=None):
    """کارتِ سؤال، عیناً با قالبِ کارفرما."""
    question = state["questions"][state["index"]]
    hearts = hearts_line(state)
    lines = [
        hearts,
        INTRO,
        f"🕐 سوال {state['index'] + 1}/{QUESTIONS_PER_RUN}",
        f"🕐 مهلت {QUESTION_SECONDS} ثانیه",
        question["text"],
    ]
    if note:
        lines.append(note)
    text = "\n".join(lines)
    return card(text, quotes=(hearts,))


def _answers_block(state):
    lines = []
    for position, question in enumerate(state["questions"]):
        mark = "✅" if question.get("correct") else "❌"
        lines.append(f"{mark} {position + 1}. {question['text']}")
        lines.append(f"   پاسخ : {question['answer']}")
    return lines


def frame_ack(state, answer):
    """کارتِ کوتاهِ «درست گفتی» با جوابِ کاربر و قلب‌های باقی‌مانده."""
    hearts = hearts_line(state)
    text = f"{hearts}\n{ACK}\nجواب : {answer}"
    return card(text, quotes=(hearts,))


def frame_won(state):
    """کارتِ برد؛ سطرِ موجودی را روتر بعد از پرداخت اضافه می‌کند."""
    text = ("برنده شدی و هر 5 سوال رو درست جواب دادی\n"
            f"🎖 جایزه : {REWARD} سکه برنز")
    return card(text)


def frame_lost(state, reason="hearts"):
    hearts = hearts_line(state)
    if reason == "time":
        head = "⏰ مهلت این سوال تموم شد و قلبت تموم شد!"
    else:
        head = "💔 قلب هات تموم شد!"
    lines = [hearts, head,
             f"درست : {state['solved']} از {QUESTIONS_PER_RUN}"]
    lines.extend(_answers_block(state))
    text = "\n".join(lines)
    return card(text, quotes=(hearts,))


def already_message():
    return card(ALREADY)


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
    # تا وقتی کارتِ «درست گفتی» روی صفحه است، پیامِ تازه به سؤالِ بعدی نسبت
    # داده نمی‌شود (وگرنه پاسخِ سریعِ کاربر به سؤالِ نادیده خورده می‌شد).
    if float(state.get("revealing_until", 0)) > time.time():
        return {"status": "revealing", "state": state}

    index = state["index"]
    question = state["questions"][index]
    question["given"] = text

    if words_match(text, [question["answer"]] + list(question["alts"])):
        question["correct"] = True
        state["solved"] = int(state.get("solved", 0)) + 1
        ack_body, ack_parts = frame_ack(state, question["answer"])
        if index + 1 >= QUESTIONS_PER_RUN:
            state["done"] = True
            STORE.take(chat_id, user_id)
            body, parts = frame_won(state)
            return {
                "status": "won",
                "state": state,
                "text": body,
                "parts": parts,
                "ack_text": ack_body,
                "ack_parts": ack_parts,
                "reward": REWARD,
                "reference": f"{GAME}:{chat_id}:{user_id}:{state.get('run_id')}",
            }
        state["index"] = index + 1
        state["revealing_until"] = time.time() + ACK_SECONDS
        _arm(state)
        STORE.put(state)
        body, parts = frame_question(state)
        return {"status": "correct", "state": state, "text": body,
                "parts": parts, "ack_text": ack_body, "ack_parts": ack_parts,
                "index": state["index"], "hearts": state["hearts"]}

    question["correct"] = False
    state["hearts"] = max(0, int(state["hearts"]) - 1)
    if state["hearts"] <= 0:
        state["done"] = True
        STORE.take(chat_id, user_id)
        body, parts = frame_lost(state)
        return {"status": "lost", "state": state, "text": body,
                "parts": parts, "reward": 0}

    STORE.put(state)
    body, parts = frame_question(state, note="❌ اشتباه! یک قلبت کم شد")
    return {"status": "wrong", "state": state, "text": body,
            "parts": parts, "index": index, "hearts": state["hearts"]}


def timeout(chat_id, user_id):
    """پایانِ مهلتِ سؤال.

    ⚠️ پایانِ مهلت **قلب کم نمی‌کند**: قلب فقط برای پاسخِ غلط است. این‌طوری
    هر پنج سؤال همیشه پرسیده می‌شوند (باگِ «فقط ۳ سؤال دیدم» همین بود) و
    پاسخِ کاربری که وسطِ تایپ بوده به سؤالِ بعدی نسبت داده نمی‌شود.
    """
    state = STORE.peek(chat_id, user_id)
    if state is None:
        return {"status": "none"}
    if float(state.get("revealing_until", 0)) > time.time():
        return {"status": "none"}

    question = state["questions"][state["index"]]
    question["given"] = "⏰"
    question["correct"] = False
    note = f"⏰ مهلت تموم شد! جوابش : {question['answer']}"

    if state["index"] + 1 >= QUESTIONS_PER_RUN:
        state["done"] = True
        STORE.take(chat_id, user_id)
        body, parts = frame_lost(state, reason="time")
        return {"status": "lost", "state": state, "text": body,
                "parts": parts, "reward": 0}

    state["index"] = state["index"] + 1
    _arm(state)
    STORE.put(state)
    body, parts = frame_question(state, note=note)
    return {"status": "timeout", "state": state, "text": body,
            "parts": parts, "index": state["index"],
            "hearts": state["hearts"]}


def reset_all(chat_id=None):
    STORE.reset_all(chat_id)
