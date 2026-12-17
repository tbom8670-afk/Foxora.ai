# -*- coding: utf-8 -*-
"""🎮 روترِ سه بازیِ ویرایش‌پیامی: «ذهن خوان»، «رمزنگار»، «قلبینو».

این فایل فقط **ورودی/خروجی** است: state و منطقِ هر بازی در ماژولِ خودش
(``modules/fox_games/mind_reader.py``، ``codebreaker.py``، ``heartino.py``)
زندگی می‌کند. اینجا سه کار انجام می‌شود:

1. دستورِ بازی (``ذهن خوان`` / ``رمزنگار`` / ``قلبینو``) را می‌گیرد،
   **یک** پیام می‌فرستد و از آن به بعد همهٔ مراحل را با **ویرایشِ همان
   پیام** جلو می‌برد.
2. پاسخ‌های درون‌بازی را (فقط برای کاربری که نشستِ فعال دارد) به ماژولِ
   همان بازی می‌سپارد.
3. جایزه را از مسیرِ موجودِ اقتصاد (``economy.award_game`` از طریق
   ``_coins`` روترِ بازی‌ها) و با ``reference`` یکتا پرداخت می‌کند؛ خودِ
   ماژول نشست را **پیش از** بازگشت حذف می‌کند، پس یک دور فقط یک بار
   پول می‌دهد.
"""
from __future__ import annotations

import asyncio
import time

from modules.fox_games import codebreaker, heartino, mind_reader
from modules.fox_games.edited_games_core import bold_entities, fa
from modules.fox_games.session_core import display_name, log, log_error

#: دستورهای این روتر.
COMMANDS = frozenset({mind_reader.COMMAND, codebreaker.COMMAND,
                      heartino.COMMAND})

MODULES = (mind_reader, codebreaker, heartino)

PRIZE_LINE = "🪙 +{amount} سکه {coin}"


# ---------------------------------------------------------------------------
# ارسال / ویرایش
# ---------------------------------------------------------------------------
async def _send(bot, event, text, parts):
    """پیام را با متنِ Bold می‌فرستد و خودِ Message را برمی‌گرداند."""
    entities = bold_entities(text, parts)
    try:
        return await event.reply(text, formatting_entities=entities or None)
    except Exception:
        try:
            return await event.reply(text)
        except Exception:
            return None


def _editor(bot, chat_id, message_id):
    """تابعِ ویرایشِ همان پیام؛ همهٔ مراحل بازی از همین استفاده می‌کنند."""
    client = getattr(bot, "client", None)

    async def edit(text, parts=()):
        entities = bold_entities(text, parts)
        method = getattr(client, "edit_message", None)
        if method is not None and message_id is not None:
            try:
                await method(chat_id, message_id, text,
                             formatting_entities=entities or None)
                return True
            except Exception:
                try:
                    await method(chat_id, message_id, text)
                    return True
                except Exception:
                    pass
        fallback = getattr(bot, "edit_message", None)
        if fallback is not None and message_id is not None:
            try:
                await fallback(chat_id, message_id, text)
                return True
            except Exception:
                pass
        # آخرین راه: اگر ویرایش به‌کل ممکن نبود (پیام پاک شده/خیلی قدیمی)
        # متن تازه فرستاده می‌شود تا کاربر بی‌پاسخ نماند.
        sender = getattr(client, "send_message", None)
        if sender is not None:
            try:
                await sender(chat_id, text, formatting_entities=entities or None)
                return True
            except Exception:
                try:
                    await sender(chat_id, text)
                    return True
                except Exception:
                    pass
        return False

    return edit


def _schedule_expiry(module, state, edit, frame):
    """اگر کاربر رها کرد، پس از مهلت همان پیام به «زمان تمام شد» می‌رود."""
    store = module.STORE
    chat_id, user_id = state["chat_id"], state["user_id"]
    key = store.key(chat_id, user_id)
    delay = max(1.0, float(state.get("expires_at", 0)) - time.time() + 0.5)

    async def _wait():
        await asyncio.sleep(delay)
        live = store.get(chat_id, user_id)
        if live is None or live.get("run_id") != state.get("run_id"):
            return
        store.take(chat_id, user_id)
        text, parts = frame(live)
        await edit(text, parts)

    store.schedule(key, _wait)


# ---------------------------------------------------------------------------
# جایزه
# ---------------------------------------------------------------------------
def _award(bot, chat_id, user_id, name, amount, game, reference, logger):
    """جایزه از مسیرِ موجودِ اقتصاد؛ نوعِ سکه از جدولِ rewards می‌آید."""
    from handlers import fox_games_router as fox_router   # ضدِ import چرخه‌ای
    paid = fox_router._coins(bot, chat_id, user_id, name, amount, logger,
                             reference=reference, game=game)
    if not paid:
        return ""
    line = PRIZE_LINE.format(amount=fa(amount),
                             coin=fox_router.coin_word(game))
    return line


# ---------------------------------------------------------------------------
# شروعِ بازی‌ها
# ---------------------------------------------------------------------------
def _command_text(event, text):
    raw = getattr(event, "raw_text", None)
    if raw:
        return str(raw)
    return str(text or "")


async def start_mind_reader(bot, event, chat_id, user_id, sender, text,
                            logger=None):
    options = mind_reader.parse_command(_command_text(event, text)) or {}
    name = display_name(sender)
    async with mind_reader.STORE.lock(chat_id, user_id):
        state = mind_reader.start(chat_id, user_id, name,
                                 mode=options.get("mode"),
                                 count=options.get("count"))
        if state is None:
            body, parts = mind_reader.already_message()
            await _send(bot, event, body, parts)
            return True
        body, parts = mind_reader.frame_ready(state)
        sent = await _send(bot, event, body, parts)
        message_id = getattr(sent, "id", None)
        state = mind_reader.bind_message(state, message_id)
        log(logger, f"MIND READER START chat_id={chat_id} user_id={user_id} "
                    f"mode={state['mode']} items={len(state['items'])} "
                    f"speed={state['delay']} message_id={message_id}")
    edit = _editor(bot, chat_id, message_id)
    mind_reader.STORE.schedule(
        mind_reader.STORE.key(chat_id, user_id),
        lambda: mind_reader.run_display(edit, state))
    return True


async def start_codebreaker(bot, event, chat_id, user_id, sender, logger=None):
    name = display_name(sender)
    async with codebreaker.STORE.lock(chat_id, user_id):
        state = codebreaker.start(chat_id, user_id, name)
        if state is None:
            body, parts = codebreaker.already_message()
            await _send(bot, event, body, parts)
            return True
        body, parts = codebreaker.frame_stage(state)
        sent = await _send(bot, event, body, parts)
        message_id = getattr(sent, "id", None)
        state = codebreaker.bind_message(state, message_id)
        log(logger, f"CODEBREAKER START chat_id={chat_id} user_id={user_id} "
                    f"message_id={message_id}")
    edit = _editor(bot, chat_id, message_id)
    _schedule_expiry(codebreaker, state, edit, codebreaker.frame_timeout)
    return True


async def start_heartino(bot, event, chat_id, user_id, sender, logger=None):
    name = display_name(sender)
    async with heartino.STORE.lock(chat_id, user_id):
        state = heartino.start(chat_id, user_id, name)
        if state is None:
            body, parts = heartino.already_message()
            await _send(bot, event, body, parts)
            return True
        note = heartino.CYCLE_NOTICE if state.get("new_cycle") else None
        body, parts = heartino.frame_question(state, note=note)
        sent = await _send(bot, event, body, parts)
        message_id = getattr(sent, "id", None)
        state = heartino.bind_message(state, message_id)
        log(logger, f"HEARTINO START chat_id={chat_id} user_id={user_id} "
                    f"new_cycle={state.get('new_cycle')} "
                    f"message_id={message_id}")
    edit = _editor(bot, chat_id, message_id)
    _schedule_expiry(heartino, state, edit, heartino.frame_timeout)
    return True


# ---------------------------------------------------------------------------
# پاسخ‌های درون‌بازی
# ---------------------------------------------------------------------------
async def _finish_mind_reader(bot, event, chat_id, user_id, text, logger):
    async with mind_reader.STORE.lock(chat_id, user_id):
        result = mind_reader.check(chat_id, user_id, text)
    status = result.get("status")
    if status == "none":
        return False
    if status == "not_now":
        live = result.get("state") or {}
        if mind_reader.stale_display(live):
            # نمایش در میانهٔ ری‌استارت از بین رفته است؛ دور بسته می‌شود تا
            # کاربر بداند چه شد (هیچ سکه‌ای هم پرداخت نمی‌شود).
            mind_reader.STORE.take(chat_id, user_id)
            body, parts = mind_reader.cancelled_message(live)
            await _editor(bot, chat_id, live.get("message_id"))(body, parts)
            log(logger, f"MIND READER STALE DISPLAY chat_id={chat_id} "
                        f"user_id={user_id}")
            return True
        # پاسخ در میانهٔ نمایش نادیده گرفته می‌شود تا شماره‌های در حال نمایش
        # روی همان پیام پاک نشوند؛ فقط لاگ می‌شود.
        log(logger, f"MIND READER ANSWER TOO EARLY chat_id={chat_id} "
                    f"user_id={user_id}")
        return True
    body, parts = result["text"], result["parts"]
    if status == "correct":
        line = _award(bot, chat_id, user_id, result["state"].get("name", ""),
                      result.get("reward", mind_reader.REWARD), mind_reader.GAME,
                      result.get("reference"), logger)
        if line:
            body = f"{body}\n\n{line}"
            parts = list(parts) + [line]
    message_id = result["state"].get("message_id")
    await _editor(bot, chat_id, message_id)(body, parts)
    log(logger, f"MIND READER ANSWER chat_id={chat_id} user_id={user_id} "
                f"status={status}")
    return True


async def _finish_codebreaker(bot, event, chat_id, user_id, text, logger):
    async with codebreaker.STORE.lock(chat_id, user_id):
        result = codebreaker.answer(chat_id, user_id, text)
    status = result.get("status")
    if status == "none":
        return False
    body, parts = result["text"], result["parts"]
    state = result.get("state") or {}
    if status == "finished":
        line = _award(bot, chat_id, user_id, state.get("name", ""),
                      result.get("reward", codebreaker.REWARD),
                      codebreaker.GAME, result.get("reference"), logger)
        if line:
            body = f"{body}\n\n{line}"
            parts = list(parts) + [line]
    edit = _editor(bot, chat_id, state.get("message_id"))
    await edit(body, parts)
    if status in ("correct", "hint"):
        live = codebreaker.current(chat_id, user_id)
        if live is not None:
            _schedule_expiry(codebreaker, live, edit,
                             codebreaker.frame_timeout)
    log(logger, f"CODEBREAKER ANSWER chat_id={chat_id} user_id={user_id} "
                f"status={status}")
    return True


async def _finish_heartino(bot, event, chat_id, user_id, text, logger):
    async with heartino.STORE.lock(chat_id, user_id):
        result = heartino.answer(chat_id, user_id, text)
    status = result.get("status")
    if status == "none":
        return False
    body, parts = result["text"], result["parts"]
    state = result.get("state") or {}
    if status == "won":
        line = _award(bot, chat_id, user_id, state.get("name", ""),
                      result.get("reward", heartino.REWARD),
                      heartino.GAME, result.get("reference"), logger)
        if line:
            body = f"{body}\n\n{line}"
            parts = list(parts) + [line]
    edit = _editor(bot, chat_id, state.get("message_id"))
    await edit(body, parts)
    if status in ("correct", "wrong"):
        live = heartino.current(chat_id, user_id)
        if live is not None:
            _schedule_expiry(heartino, live, edit, heartino.frame_timeout)
    log(logger, f"HEARTINO ANSWER chat_id={chat_id} user_id={user_id} "
                f"status={status} hearts={result.get('hearts')}")
    return True


#: ترتیبِ بررسی: هر کاربر در هر چت فقط یک بازیِ فعال از این سه دارد.
_ANSWERS = (
    (mind_reader, _finish_mind_reader),
    (codebreaker, _finish_codebreaker),
    (heartino, _finish_heartino),
)


async def handle_message(bot, event, chat_id, user_id, sender, text,
                         logger=None):
    """پیامِ درون‌بازی این کاربر را به بازیِ خودش می‌سپارد."""
    if not text:
        return False
    for module, handler in _ANSWERS:
        try:
            if not module.has_active(chat_id, user_id):
                continue
        except Exception:
            continue
        try:
            return await handler(bot, event, chat_id, user_id, text, logger)
        except Exception as error:
            log_error(logger, f"EDITED GAME ANSWER FAILED game={module.GAME} "
                              f"chat_id={chat_id} user_id={user_id} "
                              f"error={error!r}")
            return False
    return False


def answers_for(chat_id, user_id):
    """آیا این کاربر در این چت نشستِ فعالی از این سه بازی دارد."""
    if user_id is None:
        return False
    for module in MODULES:
        try:
            if module.has_active(chat_id, user_id):
                return True
        except Exception:
            continue
    return False


def active_count(chat_id):
    """چند تا از این سه بازی در این چت نشستِ فعال دارند (برای سقفِ بازی‌ها)."""
    total = 0
    for module in MODULES:
        try:
            if module.is_active(chat_id):
                total += 1
        except Exception:
            continue
    return total


def reset_all(chat_id=None):
    for module in MODULES:
        try:
            module.reset_all(chat_id)
        except Exception:
            pass
