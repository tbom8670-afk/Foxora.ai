# -*- coding: utf-8 -*-
"""🧠 ذهن خوان — نمایشِ زنجیره‌ایِ عدد/کلمه در **یک پیام** و بعد پاسخِ ترتیبی.

قواعد (طبق سفارش):

* یک رشته عدد یا کلمه را یکی‌یکی و با فاصلهٔ کوتاهِ **قابل تنظیم** نشان
  می‌دهد؛ همهٔ نمایش‌ها با ویرایشِ همان یک پیام انجام می‌شود.
* بعد از نمایش، همان پیام به «چه اعدادی مشاهده کردی؟ به همان ترتیب وارد
  کن.» تبدیل می‌شود و کاربر باید همه را به ترتیب بفرستد.
* پاسخِ درست → ۴ سکهٔ برنز (از مسیرِ موجودِ اقتصاد)، پاسخِ غلط → چیزی
  نمی‌گیرد و پاسخِ درست نشان داده می‌شود.
* تعداد و سرعت قابل تنظیم است: ``ذهن خوان`` (تصادفی)، ``ذهن خوان ۵``،
  ``ذهن خوان کلمات``، ``ذهن خوان اعداد ۴``. سرعت هم با متغیرِ محیطی
  ``FOX_MIND_READER_SPEED`` (ثانیه بین هر آیتم) قابل تغییر است.
* بانکِ ۱۲۰ مجموعهٔ عددی و ۱۲۰ مجموعهٔ کلمه/عبارت؛ مجموعهٔ دورِ قبلیِ
  همان کاربر دوباره داده نمی‌شود (و ۸ مجموعهٔ اخیر کنار گذاشته می‌شوند).
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import time

from modules.runtime_paths import runtime_config_file
from modules.atomic_write import write_json

from .edited_games_bank import NUMBER_SETS, WORD_SETS
from .edited_games_core import (
    EditedSessionStore,
    answer_key,
    bold_every_line,
    fa,
    split_numbers,
    to_ascii_digits,
)
from .session_core import normalize_text

GAME = "mind_reader"
COMMAND = "ذهن خوان"
COMMANDS = (COMMAND,)
REWARD = 4

#: فاصلهٔ پیش‌فرضِ بین دو آیتم (ثانیه) — قابل تغییر با متغیرِ محیطی.
DEFAULT_SPEED = 1.1
MIN_SPEED = 0.4
MAX_SPEED = 5.0
#: زمان نمایشِ «آماده باش» پیش از اولین آیتم.
READY_SECONDS = 1.4
#: مهلتِ پاسخ بعد از پایانِ نمایش.
ANSWER_SECONDS = 45
#: مهلتِ کلِ نشست (اگر کاربر هیچ کاری نکند).
SESSION_SECONDS = 180
#: تعداد آیتم‌های مجاز (بیشینه برابرِ بلندترین مجموعهٔ بانک است).
MIN_COUNT = 3
MAX_COUNT = 6
#: چند مجموعهٔ اخیرِ هر کاربر کنار گذاشته شود.
RECENT_LIMIT = 8

TITLE = "🧠 ذهن خوان"
ALREADY = "❗ شما یک دورِ «ذهن خوان» باز دارید؛ اول آن را تمام کنید."
WRONG = "متأسفانه اشتباه کردی!"
TIMEOUT_TEXT = "⏰ زمانِ پاسخ تمام شد!"
NOT_NOW = "⏳ هنوز نمایش ادامه دارد؛ صبر کن و بعد پاسخ بده."

STORE = EditedSessionStore(GAME, SESSION_SECONDS)

_HISTORY_FILE = runtime_config_file(f"{GAME}_recent.json")
_RANDOM = random.SystemRandom()
_HISTORY = None


# ---------------------------------------------------------------------------
# تنظیمات
# ---------------------------------------------------------------------------
def display_speed():
    """فاصلهٔ بین آیتم‌ها؛ از متغیرِ محیطی خوانده و بین حدِ مجاز محدود می‌شود."""
    try:
        value = float(os.environ.get("FOX_MIND_READER_SPEED", DEFAULT_SPEED))
    except (TypeError, ValueError):
        value = DEFAULT_SPEED
    return max(MIN_SPEED, min(MAX_SPEED, value))


def parse_command(text):
    """دستور را می‌خواند: حالت (اعداد/کلمات) و تعدادِ خواسته‌شده.

    خروجی ``None`` یعنی این متن دستورِ شروعِ این بازی نیست.
    """
    raw = normalize_text(text)
    if not raw:
        return None
    parts = raw.split()
    words = normalize_text(COMMAND).split()
    if len(parts) < len(words) or parts[:len(words)] != words:
        return None
    mode = "numbers"
    count = None
    for token in parts[len(words):]:
        number = to_ascii_digits(token)
        if number.isdigit():
            count = int(number)
            continue
        if token in ("کلمه", "کلمات", "واژه", "واژه‌ها", "جمله"):
            mode = "words"
        elif token in ("عدد", "اعداد", "رقم", "ارقام"):
            mode = "numbers"
    if count is not None:
        count = max(MIN_COUNT, min(MAX_COUNT, count))
    return {"mode": mode, "count": count}


# ---------------------------------------------------------------------------
# حافظهٔ «تکرار نشود»
# ---------------------------------------------------------------------------
def _history():
    global _HISTORY
    if _HISTORY is None:
        try:
            data = json.loads(_HISTORY_FILE.read_text(encoding="utf-8")) \
                if _HISTORY_FILE.exists() else {}
            _HISTORY = data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            _HISTORY = {}
    return _HISTORY


def _history_key(chat_id, user_id, mode):
    return f"{chat_id}:{user_id}:{mode}"


def _remember(state):
    history = _history()
    key = _history_key(state["chat_id"], state["user_id"], state["mode"])
    entries = list(history.get(key, []))
    signature = state["signature"]
    if signature in entries:
        entries.remove(signature)
    entries.append(signature)
    history[key] = entries[-RECENT_LIMIT:]
    try:
        _HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_json(_HISTORY_FILE, history, indent=2)
    except Exception:
        pass


def _signature(items):
    return "|".join(items)


def _pick_set(pool, chat_id, user_id, mode, count):
    """مجموعه‌ای که کاربر در دورهای اخیر ندیده است.

    اگر همهٔ بانک دیده شده باشد، دورِ تازه شروع می‌شود (فقط تاریخچهٔ همین
    کاربر پاک می‌شود) و انتخاب ادامه پیدا می‌کند.
    """
    history = _history()
    key = _history_key(chat_id, user_id, mode)
    used = set(history.get(key, []))
    candidates = [item for item in pool if _signature([str(x) for x in item]) not in used]
    if not candidates:
        history[key] = []
        candidates = list(pool)
    if count is not None:
        exact = [item for item in candidates if len(item) == count]
        if exact:
            candidates = exact
        else:
            longer = [item for item in candidates if len(item) > count]
            if longer:
                base = list(_RANDOM.choice(longer))
                return tuple(str(x) for x in base[:count])
    return tuple(str(x) for x in _RANDOM.choice(candidates))


# ---------------------------------------------------------------------------
# چرخهٔ حیات
# ---------------------------------------------------------------------------
def start(chat_id, user_id, name="", mode=None, count=None):
    """نشستِ تازه می‌سازد؛ ``None`` اگر همین حالا نشستِ فعالی دارد."""
    if STORE.get(chat_id, user_id) is not None:
        return None
    mode = mode or ("words" if _RANDOM.random() < 0.35 else "numbers")
    if mode == "words":
        # عبارت با «و» به کلمه‌هایش شکسته می‌شود تا یکی‌یکی نمایش داده شود.
        phrase = _pick_set(WORD_SETS, chat_id, user_id, mode, None)
        items = [token for token in " ".join(phrase).split() if token]
        signature = " ".join(items)
    else:
        items = list(_pick_set(NUMBER_SETS, chat_id, user_id, mode, count))
        signature = "|".join(items)
    state = {
        "run_id": STORE.next_run_id(),
        "chat_id": chat_id,
        "user_id": user_id,
        "name": name or "",
        "mode": mode,
        "items": items,
        "signature": signature,
        "delay": display_speed(),
        "phase": "ready",
        "index": 0,
        "message_id": None,
        "created_at": time.time(),
    }
    STORE.touch(state, SESSION_SECONDS)
    STORE.put(state)
    _remember(state)
    return state


def bind_message(state, message_id):
    state["message_id"] = message_id
    STORE.put(state)
    return state


def has_active(chat_id, user_id):
    return STORE.get(chat_id, user_id) is not None


def is_active(chat_id=None, user_id=None):
    """بدونِ ``user_id`` یعنی «آیا در این چت کسی ذهن‌خوانِ باز دارد»."""
    if user_id is not None:
        return STORE.get(chat_id, user_id) is not None
    return STORE.has_any(chat_id)


def current(chat_id, user_id):
    return STORE.get(chat_id, user_id)


# ---------------------------------------------------------------------------
# نمایش
# ---------------------------------------------------------------------------
def _header(state):
    lines = [TITLE]
    if state.get("name"):
        lines.append(f"👤 {state['name']}")
    return lines


def frame_ready(state):
    lines = _header(state)
    lines.append("")
    lines.append("⏳ آماده باش…")
    text = "\n".join(lines)
    return text, list(bold_every_line(text))


def frame_item(state, index):
    items = state["items"]
    total = len(items)
    lines = _header(state)
    lines.append("")
    label = "🔢" if state["mode"] == "numbers" else "🔤"
    lines.append(f"{label} {fa(index + 1)} از {fa(total)}")
    lines.append("")
    value = items[index]
    lines.append(fa(value) if state["mode"] == "numbers" else value)
    text = "\n".join(lines)
    parts = [line for line in text.split("\n") if line.strip()]
    return text, parts


def frame_prompt(state):
    lines = _header(state)
    lines.append("")
    if state["mode"] == "numbers":
        lines.append("📝 چه اعدادی مشاهده کردی؟ به همان ترتیب وارد کن.")
    else:
        lines.append("📝 چه کلماتی مشاهده کردی؟ به همان ترتیب وارد کن.")
    lines.append(f"🔢 تعداد: {fa(len(state['items']))} — ⏳ "
                 f"{fa(ANSWER_SECONDS)} ثانیه")
    text = "\n".join(lines)
    return text, bold_every_line(text)


def correct_answer(state):
    """پاسخِ درست به شکلِ خوانا."""
    if state["mode"] == "numbers":
        return " ".join(fa(item) for item in state["items"])
    return " ".join(state["items"])


async def run_display(edit, state):
    """نمایشِ یکی‌یکیِ آیتم‌ها با ویرایشِ همان پیام، سپس تبدیل به پرسش."""
    chat_id, user_id = state["chat_id"], state["user_id"]
    try:
        await asyncio.sleep(READY_SECONDS)
        for index in range(len(state["items"])):
            live = STORE.get(chat_id, user_id)
            if live is None or live.get("run_id") != state["run_id"]:
                return
            state["index"] = index
            state["phase"] = "showing"
            text, parts = frame_item(state, index)
            await edit(text, parts)
            await asyncio.sleep(state["delay"])
        live = STORE.get(chat_id, user_id)
        if live is None or live.get("run_id") != state["run_id"]:
            return
        state["phase"] = "answer"
        state["shown_at"] = time.time()
        STORE.touch(state, ANSWER_SECONDS)
        STORE.put(state)
        text, parts = frame_prompt(state)
        await edit(text, parts)
        schedule_timeout(state, edit)
    except asyncio.CancelledError:                    # pragma: no cover
        raise
    except Exception:
        pass


def schedule_timeout(state, edit):
    """اگر کاربر تا پایانِ مهلت پاسخ نداد، همان پیام به «زمان تمام شد» می‌رود."""
    chat_id, user_id = state["chat_id"], state["user_id"]
    key = STORE.key(chat_id, user_id)

    async def _wait():
        await asyncio.sleep(float(state.get("expires_at", 0)) - time.time() + 0.2)
        live = STORE.get(chat_id, user_id)
        if live is None or live.get("run_id") != state["run_id"]:
            return
        STORE.take(chat_id, user_id)
        await edit(*timeout_message(live))

    STORE.schedule(key, _wait)


def display_budget(state):
    """حداکثر زمانی که نمایشِ این دور باید طول بکشد (ثانیه)."""
    return READY_SECONDS + (len(state.get("items", ())) * float(state.get("delay", 0))) + 5.0


def stale_display(state):
    """آیا نمایشِ این دور به‌طورِ غیرعادی طول کشیده است؟

    اگر ربات در میانهٔ نمایش ری‌استارت شود، تایمرِ نمایش از بین می‌رود و state
    روی «showing» می‌ماند. این تابع چنین حالتی را تشخیص می‌دهد تا کاربر
    بی‌پاسخ نماند و دور تازه شروع کند (بدونِ پرداختِ اشتباه).
    """
    return (state.get("phase") == "showing"
            and time.time() - float(state.get("created_at", 0)) > display_budget(state))


def cancelled_message(state):
    lines = [TITLE, "", "♻️ نمایشِ این دور نیمه‌کاره ماند (ری‌استارت ربات).",
             "🔁 دوباره «ذهن خوان» را بفرست."]
    text = "\n".join(lines)
    return text, bold_every_line(text)


def timeout_message(state):
    lines = _header(state)
    lines.append("")
    lines.append(TIMEOUT_TEXT)
    lines.append(f"✅ پاسخِ درست: {correct_answer(state)}")
    text = "\n".join(lines)
    return text, bold_every_line(text)


# ---------------------------------------------------------------------------
# پاسخ
# ---------------------------------------------------------------------------
def _phrase_key(text):
    """کلیدِ مقایسه در حالتِ کلمات: بدونِ فاصله/کاما و بدونِ «و»."""
    return answer_key(text).replace("و", "")


def check(chat_id, user_id, text):
    """پاسخِ کاربر را می‌سنجد.

    خروجی یک dict با ``status`` یکی از ``none``/``not_now``/``correct``/
    ``wrong`` و متنِ آماده برای ویرایش است.
    """
    state = STORE.get(chat_id, user_id)
    if state is None:
        return {"status": "none"}
    if state.get("phase") != "answer":
        return {"status": "not_now", "state": state}

    if state["mode"] == "numbers":
        given = split_numbers(text)
        expected = [to_ascii_digits(item).strip() for item in state["items"]]
        ok = given == expected
    else:
        expected_text = " ".join(state["items"])
        ok = bool(_phrase_key(text)) and _phrase_key(text) == _phrase_key(expected_text)

    # برداشتنِ اتمیک: پاسخِ دوم دیگر نشستی پیدا نمی‌کند ⇒ جایزه دوباره پرداخت
    # نمی‌شود.
    state = STORE.take(chat_id, user_id) or state
    state["answered"] = True

    lines = _header(state)
    lines.append("")
    if ok:
        lines.append("🎉 آفرین! همه را درست به یاد آوردی.")
    else:
        lines.append(f"❌ {WRONG}")
        lines.append(f"✅ پاسخِ درست: {correct_answer(state)}")
    body = "\n".join(lines)
    return {
        "status": "correct" if ok else "wrong",
        "state": state,
        "text": body,
        "parts": list(bold_every_line(body)),
        "reward": REWARD if ok else 0,
        "reference": f"{GAME}:{chat_id}:{user_id}:{state.get('run_id')}",
    }


def already_message():
    text = "\n".join([TITLE, "", ALREADY])
    return text, bold_every_line(text)


def reset_all(chat_id=None):
    STORE.reset_all(chat_id)
