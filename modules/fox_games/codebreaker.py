# -*- coding: utf-8 -*-
"""🔐 رمزنگار — سه مرحلهٔ رمزگشایی، همه در **همان یک پیام**.

مرحله‌ها:

1. حروفِ به‌هم‌ریختهٔ یک **شیء** + سرنخِ محیطی (کلید، مبل، میز، …).
2. حروفِ به‌هم‌ریختهٔ یک **نامِ رایج فارسی** (پسرانه یا دخترانه).
3. حروفِ به‌هم‌ریختهٔ یک **میوه یا پرنده**.

هر مرحله فقط وقتی باز می‌شود که مرحلهٔ قبل درست پاسخ داده شود؛ پاسخِ غلط
راهنما می‌دهد و پس از سه تلاشِ نادرست، دور با نمایشِ پاسخ‌ها بسته می‌شود
(بدونِ جایزه). حلِ هر سه مرحله → ۱۰ سکهٔ برنز از مسیرِ موجودِ اقتصاد.

state به تفکیکِ ``(chat_id, user_id)`` روی دیسک ذخیره می‌شود، پس دو کاربرِ
هم‌زمان در یک گروه روی هم نمی‌افتند و ری‌استارت هم نشست را از بین نمی‌برد.
"""
from __future__ import annotations

import random
import time

from .edited_games_bank import NAMES, OBJECTS, SECRET_WORDS
from .edited_games_core import (
    EditedSessionStore,
    RecentPicks,
    answer_key,
    bold_every_line,
    fa,
)

GAME = "codebreaker"
COMMAND = "رمزنگار"
COMMANDS = (COMMAND,)
REWARD = 10
STAGES = 3
MAX_TRIES = 3
#: مهلتِ هر مرحله برای پاسخ (ثانیه).
STAGE_SECONDS = 240
TITLE = "🔐 رمزنگار"

ALREADY = "❗ شما یک دورِ «رمزنگار» باز دارید؛ اول آن را تمام کنید."

STORE = EditedSessionStore(GAME, STAGE_SECONDS)
_PICKS = RecentPicks(GAME, limit=10)
_RANDOM = random.SystemRandom()


# ---------------------------------------------------------------------------
# ابزار
# ---------------------------------------------------------------------------
def scramble(word):
    """حروفِ کلمه را به‌هم می‌ریزد (هیچ‌وقت خروجی = خودِ کلمه)."""
    letters = [ch for ch in word if not ch.isspace()]
    if len(letters) < 2:
        return word
    for _ in range(40):
        shuffled = list(letters)
        _RANDOM.shuffle(shuffled)
        if "".join(shuffled) == "".join(letters):
            continue
        if shuffled[0] == letters[0]:
            continue
        return "".join(shuffled)
    shuffled = list(letters)
    _RANDOM.shuffle(shuffled)
    return "".join(shuffled)


def spaced(word):
    """حروف را با نقطهٔ وسط جدا می‌کند تا خواندنشان راحت باشد."""
    return " · ".join(ch for ch in word if not ch.isspace())


def _build_stage(kind, answer, clue, hint):
    return {
        "kind": kind,
        "answer": answer,
        "clue": clue,
        "hint": hint,
        "scrambled": scramble(answer),
        "tries": 0,
        "solved": False,
    }


def build_stages(chat_id, user_id):
    """سه مرحلهٔ تازه با انتخابِ بی‌تکرار برای همین کاربر."""
    obj_pool = [item for item in OBJECTS]
    object_choice = _PICKS.choose(f"{chat_id}:{user_id}:object", obj_pool)
    _PICKS.remember(f"{chat_id}:{user_id}:object", object_choice)

    name_choice = _PICKS.choose(f"{chat_id}:{user_id}:name", NAMES)
    _PICKS.remember(f"{chat_id}:{user_id}:name", name_choice)

    secret_choice = _PICKS.choose(f"{chat_id}:{user_id}:secret", SECRET_WORDS)
    _PICKS.remember(f"{chat_id}:{user_id}:secret", secret_choice)

    object_word, object_clue = object_choice
    name_word, gender = name_choice
    secret_word, secret_kind = secret_choice

    return [
        _build_stage(
            "object", object_word, object_clue,
            f"اولین حرف: {object_word[0]} — تعدادِ حروف: {fa(len(object_word))}",
        ),
        _build_stage(
            "name", name_word, f"یک نامِ {gender}ِ رایج در فارسی",
            f"اولین حرف: {name_word[0]} — تعدادِ حروف: {fa(len(name_word))}",
        ),
        _build_stage(
            "secret", secret_word, f"نامِ یک {secret_kind}",
            f"اولین حرف: {secret_word[0]} — تعدادِ حروف: {fa(len(secret_word))}",
        ),
    ]


# ---------------------------------------------------------------------------
# چرخهٔ حیات
# ---------------------------------------------------------------------------
def start(chat_id, user_id, name=""):
    if STORE.get(chat_id, user_id) is not None:
        return None
    state = {
        "run_id": STORE.next_run_id(),
        "chat_id": chat_id,
        "user_id": user_id,
        "name": name or "",
        "stage": 0,
        "stages": build_stages(chat_id, user_id),
        "created_at": time.time(),
        "message_id": None,
        "done": False,
    }
    STORE.touch(state, STAGE_SECONDS)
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


# ---------------------------------------------------------------------------
# نمایش
# ---------------------------------------------------------------------------
def _header(state, stage_index=None):
    lines = [TITLE]
    if state.get("name"):
        lines.append(f"👤 {state['name']}")
    if stage_index is not None:
        lines.append(f"🎯 مرحله {fa(stage_index + 1)} از {fa(STAGES)}")
    return lines


def solved_list(state):
    items = []
    for index, stage in enumerate(state["stages"]):
        if stage.get("solved"):
            items.append(f"{fa(index + 1)}. {stage['answer']}")
    return items


def frame_stage(state, note=None):
    """پیامِ مرحلهٔ جاری (همیشه همین پیام ویرایش می‌شود)."""
    index = state["stage"]
    stage = state["stages"][index]
    lines = _header(state, index)
    lines.append("")
    lines.append(f"🧩 سرنخ: {stage['clue']}")
    lines.append(f"🔤 حروف: {spaced(stage['scrambled'])}")
    solved = solved_list(state)
    if solved:
        lines.append("✅ حل‌شده‌ها: " + " | ".join(solved))
    if note:
        lines.append("")
        lines.append(note)
    lines.append("")
    lines.append("✍️ پاسخ را بفرست.")
    text = "\n".join(lines)
    return text, bold_every_line(text)


def frame_finished(state):
    lines = _header(state)
    lines.append("")
    lines.append("🎉 تبریک! تمام رمزها را شکستی و گنج را پیدا کردی!")
    lines.append("📜 رمزها:")
    for index, stage in enumerate(state["stages"]):
        lines.append(f"{fa(index + 1)}. {stage['answer']}")
    text = "\n".join(lines)
    return text, bold_every_line(text)


def frame_failed(state):
    lines = _header(state)
    lines.append("")
    lines.append("💔 متأسفانه! تعدادِ تلاش‌های این مرحله تمام شد.")
    lines.append("📜 پاسخ‌های درست:")
    for index, stage in enumerate(state["stages"]):
        mark = "✅" if stage.get("solved") else "❌"
        lines.append(f"{mark} {fa(index + 1)}. {stage['answer']}")
    text = "\n".join(lines)
    return text, bold_every_line(text)


def frame_timeout(state):
    lines = _header(state)
    lines.append("")
    lines.append("⏰ زمانِ این مرحله تمام شد.")
    lines.append("📜 پاسخ: " + state["stages"][state["stage"]]["answer"])
    text = "\n".join(lines)
    return text, bold_every_line(text)


# ---------------------------------------------------------------------------
# پاسخ
# ---------------------------------------------------------------------------
def _matches(given, answer):
    key = answer_key(given)
    if not key:
        return False
    target = answer_key(answer)
    if key == target:
        return True
    # چشم‌پوشی از فاصلهٔ داخلِ نام‌های دو بخشی («مرغ عشق»).
    return key.replace(" ", "") == target.replace(" ", "")


def answer(chat_id, user_id, text):
    """پاسخِ مرحلهٔ جاری را می‌سنجد.

    ``status``: ``none`` / ``correct`` (مرحله باز شد) / ``finished`` /
    ``hint`` / ``failed``.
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
            # برداشتنِ اتمیک پیش از پرداخت: پاسخِ دوم نشستی پیدا نمی‌کند.
            STORE.take(chat_id, user_id)
            body, parts = frame_finished(state)
            return {
                "status": "finished",
                "state": state,
                "text": body,
                "parts": list(parts),
                "reward": REWARD,
                "reference": f"{GAME}:{chat_id}:{user_id}:{state.get('run_id')}",
            }
        state["stage"] = index + 1
        STORE.touch(state, STAGE_SECONDS)
        STORE.put(state)
        body, parts = frame_stage(
            state, note=f"✅ «{stage['answer']}» درست بود؛ مرحلهٔ بعد باز شد.")
        return {"status": "correct", "state": state, "text": body,
                "parts": list(parts), "stage": state["stage"]}

    stage["tries"] = int(stage.get("tries", 0)) + 1
    if stage["tries"] >= MAX_TRIES:
        STORE.take(chat_id, user_id)
        body, parts = frame_failed(state)
        return {"status": "failed", "state": state, "text": body,
                "parts": list(parts), "reward": 0}

    STORE.touch(state, STAGE_SECONDS)
    STORE.put(state)
    left = MAX_TRIES - stage["tries"]
    note = (f"❌ اشتباه بود! راهنما: {stage['hint']}\n"
            f"🔁 تلاشِ باقی‌مانده: {fa(left)}")
    body, parts = frame_stage(state, note=note)
    return {"status": "hint", "state": state, "text": body,
            "parts": list(parts), "stage": index, "tries": stage["tries"]}


def already_message():
    text = "\n".join([TITLE, "", ALREADY])
    return text, bold_every_line(text)


def reset_all(chat_id=None):
    STORE.reset_all(chat_id)
