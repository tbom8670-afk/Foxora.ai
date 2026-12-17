# -*- coding: utf-8 -*-
"""🎮 روترِ سه بازیِ ویرایش‌پیامی: «ذهن خوان»، «رمزنگار»، «قلبینو».

این فایل فقط **ورودی/خروجی** است؛ state و منطقِ هر بازی در ماژولِ خودش
(``modules/fox_games/mind_reader.py``، ``codebreaker.py``، ``heartino.py``)
زندگی می‌کند.

سه قانونِ سختِ این لایه (همه از باگِ واقعیِ «صدتا پیام جدا» آمده‌اند):

1. **یک پیام در کلِ دور.** پیامِ اول با ``client.send_message`` مستقیم
   فرستاده می‌شود تا واقعاً یک ``Message`` برگردد، و از آن به بعد فقط
   ``client.edit_message`` صدا زده می‌شود.
2. **هرگز پیامِ تازه به‌جای ویرایش.** اگر ویرایش شکست خورد فقط لاگ می‌شود؛
   فرستادنِ پیامِ جانشین ممنوع است (همان چیزی که بازی را لو می‌داد).
3. **peerِ درست.** با شناسهٔ خامِ چت، SPlusthon آن را «کاربر» فرض می‌کند و
   ویرایش بی‌اثر/خطا می‌شود؛ پس peer از ``modules.manage_features.peers``
   می‌آید — همان مسیری که حذف/ویرایشِ بقیهٔ قابلیت‌ها استفاده می‌کند.
"""
from __future__ import annotations

import asyncio
import time

from modules.fox_games import codebreaker, heartino, mind_reader
from modules.fox_games.edited_games_core import entities_for
from modules.fox_games.session_core import display_name, log, log_error

#: دستورهای این روتر.
COMMANDS = frozenset({mind_reader.COMMAND, codebreaker.COMMAND,
                      heartino.COMMAND})

MODULES = (mind_reader, codebreaker, heartino)

#: سقفِ زمانِ هر RPC (ویرایش/ارسال) تا یک درخواستِ کند کلِ بازی را نخواباند.
try:
    from modules.manage_features.timed import RPC_TIMEOUT as _RPC_TIMEOUT
except Exception:                                     # pragma: no cover
    _RPC_TIMEOUT = 15.0
RPC_TIMEOUT = min(15.0, float(_RPC_TIMEOUT))


# ---------------------------------------------------------------------------
# ارسال / ویرایش
# ---------------------------------------------------------------------------
def _peer(bot, chat_id):
    """InputPeerِ گروه؛ بدونِ RPC و با همان کشِ سراسریِ پروژه."""
    try:
        from modules.manage_features import peers as game_peers
        return game_peers.group_peer(bot, chat_id)
    except Exception:                                 # pragma: no cover
        return chat_id


def _detach_dispatch():
    """سندهای این تسک را از صفِ دیسپچ جدا می‌کند تا شناسهٔ واقعی برگردد."""
    try:
        from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
        return DISPATCH_ACTIVE_VAR, DISPATCH_ACTIVE_VAR.set(False)
    except Exception:                                 # pragma: no cover
        return None, None


async def _send_card(bot, event, chat_id, text, spec):
    """پیامِ اولِ بازی را می‌فرستد و **خودِ Message** را برمی‌گرداند."""
    entities = entities_for(text, spec)
    client = getattr(bot, "client", None)
    peer = _peer(bot, chat_id)
    var, token = _detach_dispatch()
    try:
        if client is not None:
            try:
                return await asyncio.wait_for(
                    client.send_message(peer, text,
                                        formatting_entities=entities or None,
                                        parse_mode=None),
                    timeout=RPC_TIMEOUT)
            except Exception:
                try:
                    return await asyncio.wait_for(
                        client.send_message(peer, text), timeout=RPC_TIMEOUT)
                except Exception:
                    pass
        if event is not None:
            try:
                return await asyncio.wait_for(
                    event.reply(text, formatting_entities=entities or None),
                    timeout=RPC_TIMEOUT)
            except Exception:
                return None
        return None
    finally:
        if var is not None and token is not None:
            try:
                var.reset(token)
            except Exception:                         # pragma: no cover
                pass


def _is_not_modified(error):
    return "notmodified" in type(error).__name__.lower()


async def _edit_card(bot, chat_id, message_id, text, spec, logger=None):
    """همان پیام را ویرایش می‌کند. **هیچ پیامِ تازه‌ای نمی‌فرستد.**"""
    if message_id is None:
        log_error(logger, f"EDITED GAME EDIT SKIPPED chat_id={chat_id} "
                          f"reason=no-message-id")
        return False
    entities = entities_for(text, spec)
    client = getattr(bot, "client", None)
    method = getattr(client, "edit_message", None)
    if method is None:
        log_error(logger, f"EDITED GAME EDIT SKIPPED chat_id={chat_id} "
                          f"reason=no-edit-method")
        return False
    peer = _peer(bot, chat_id)
    attempts = (
        lambda: method(peer, message_id, text,
                       formatting_entities=entities or None, parse_mode=None),
        lambda: method(peer, message_id, text, formatting_entities=entities or None),
        lambda: method(peer, message_id, text),
    )
    last = None
    for attempt in attempts:
        try:
            await asyncio.wait_for(attempt(), timeout=RPC_TIMEOUT)
            return True
        except Exception as error:                    # noqa: BLE001
            if _is_not_modified(error):
                return True
            last = error
    log_error(logger, f"EDITED GAME EDIT FAILED chat_id={chat_id} "
                      f"message_id={message_id} error={last!r}")
    return False


def _editor(bot, chat_id, message_id, logger=None):
    """تابعِ ویرایشِ همان پیام؛ همهٔ مراحلِ بازی از همین استفاده می‌کنند."""
    async def edit(text, spec=()):
        return await _edit_card(bot, chat_id, message_id, text, spec, logger)

    return edit


# ---------------------------------------------------------------------------
# مهلت‌ها (تایمرِ همان پیام)
# ---------------------------------------------------------------------------
def _arm_timeout(module, state, edit, logger=None):
    """تایمرِ مهلتِ نشست را روی همان پیام می‌نشاند."""
    store = module.STORE
    chat_id, user_id = state["chat_id"], state["user_id"]
    key = store.key(chat_id, user_id)
    delay = max(0.5, float(state.get("expires_at", 0)) - time.time() + 0.2)

    async def _wait():
        await asyncio.sleep(delay)
        live = store.peek(chat_id, user_id)
        if live is None or live.get("run_id") != state.get("run_id"):
            return
        # 🛡 اگر پاسخِ کاربر همین حالا مهلت را از نو تنظیم کرده است، این تایمر
        # کهنه است و نباید سؤال را جلو ببرد (باگِ «جواب درست را قبول نکرد»).
        if float(live.get("deadline", 0)) != float(state.get("deadline", 0)):
            return
        if time.time() < float(live.get("deadline", 0)) - 0.05:
            return
        handler = getattr(module, "timeout", None)
        if handler is None:
            return
        try:
            async with store.lock(chat_id, user_id):
                result = handler(chat_id, user_id)
        except Exception as error:                    # noqa: BLE001
            log_error(logger, f"EDITED GAME TIMEOUT FAILED game={module.GAME} "
                              f"chat_id={chat_id} user_id={user_id} "
                              f"error={error!r}")
            return
        if not result or result.get("status") == "none":
            return
        await edit(result["text"], result["parts"])
        nxt = store.get(chat_id, user_id)
        if nxt is not None and nxt.get("run_id") == state.get("run_id"):
            _arm_timeout(module, nxt, edit, logger)

    store.schedule(key, _wait)


# ---------------------------------------------------------------------------
# جایزه (فقط از مسیرِ موجودِ اقتصاد)
# ---------------------------------------------------------------------------
def _award(bot, chat_id, user_id, name, amount, game, reference, logger):
    """جایزه را می‌دهد و **موجودی** را برمی‌گرداند تا در کارت نشان داده شود."""
    from economy import award_game as economy_award_game
    override = getattr(bot, "award_coins", None)
    try:
        if override is not None:
            balance = override(chat_id, user_id, name, amount)
        else:
            balance = economy_award_game(
                chat_id, user_id, game, reference=reference, name=name,
                amount=amount,
            )
        log(logger, f"EDITED GAME REWARD PAID chat_id={chat_id} "
                    f"user_id={user_id} game={game} amount={amount} "
                    f"balance={balance}")
        return True, balance
    except Exception as error:                        # noqa: BLE001
        log_error(logger, f"EDITED GAME REWARD FAILED chat_id={chat_id} "
                          f"user_id={user_id} game={game} amount={amount} "
                          f"error={error!r}")
        return False, None


def _balance_line(balance):
    """سطرِ «موجودی برنز شما : N» عیناً مثلِ قالب."""
    try:
        value = int(balance)
    except (TypeError, ValueError):
        return ""
    return f"موجودی برنز شما : {value}"


def _with_balance(body, parts, balance):
    line = _balance_line(balance)
    if not line:
        return body, parts
    body = f"{body}\n{line}"
    if isinstance(parts, dict):
        spec = dict(parts)
        spec["bolds"] = tuple(spec.get("bolds") or ()) + (line,)
        return body, spec
    return body, tuple(parts or ()) + (line,)


# ---------------------------------------------------------------------------
# شروعِ بازی‌ها
# ---------------------------------------------------------------------------
def _command_text(event, text):
    raw = getattr(event, "raw_text", None)
    if raw:
        return str(raw)
    return str(text or "")


async def _start(module, bot, event, chat_id, user_id, sender, logger,
                 frame_factory, after=None, start_kwargs=None):
    """الگوی مشترکِ شروع: یک پیام، بعد فقط ویرایش."""
    name = display_name(sender) if sender is not None else ""
    store = module.STORE
    async with store.lock(chat_id, user_id):
        state = module.start(chat_id, user_id, name, **(start_kwargs or {}))
        if state is None:
            body, spec = module.already_message()
            log(logger, f"EDITED GAME CARD SENT game={module.GAME} "
                        f"chat_id={chat_id} user_id={user_id} reason=already")
            await _send_card(bot, event, chat_id, body, spec)
            return True
        body, spec = frame_factory(state)
        log(logger, f"EDITED GAME CARD SENT game={module.GAME} chat_id={chat_id} "
                    f"user_id={user_id} reason=start")
        sent = await _send_card(bot, event, chat_id, body, spec)
        message_id = getattr(sent, "id", None)
        if message_id is None and sent is not None:
            message_id = getattr(sent, "message_id", None)
        if message_id is None:
            # بدونِ شناسهٔ پیام ویرایش ممکن نیست؛ دور بسته می‌شود تا کاربر
            # پیامِ تکراری نبیند.
            store.take(chat_id, user_id)
            log_error(logger, f"EDITED GAME START FAILED game={module.GAME} "
                              f"chat_id={chat_id} user_id={user_id} "
                              f"reason=no-message-id")
            return True
        state = module.bind_message(state, message_id)
        log(logger, f"EDITED GAME START game={module.GAME} chat_id={chat_id} "
                    f"user_id={user_id} message_id={message_id}")
    edit = _editor(bot, chat_id, message_id, logger)
    if after is not None:
        after(module, state, edit, logger)
    return True


async def start_mind_reader(bot, event, chat_id, user_id, sender, text,
                            logger=None):
    options = mind_reader.parse_command(_command_text(event, text)) or {}

    def _frame(state):
        return mind_reader.frame_ready(state)

    def _after(module, state, edit, log_):
        module.STORE.schedule(
            module.STORE.key(chat_id, user_id),
            lambda: module.run_display(edit, state))

    start_kwargs = {"mode": options.get("mode"), "count": options.get("count")}
    return await _start(mind_reader, bot, event, chat_id, user_id, sender,
                        logger, _frame, after=_after,
                        start_kwargs=start_kwargs)


async def start_codebreaker(bot, event, chat_id, user_id, sender, logger=None):
    def _frame(state):
        return codebreaker.frame_stage(state)

    def _after(module, state, edit, log_):
        _arm_timeout(module, state, edit, log_)

    return await _start(codebreaker, bot, event, chat_id, user_id, sender,
                        logger, _frame, after=_after)


async def start_heartino(bot, event, chat_id, user_id, sender, logger=None):
    def _frame(state):
        return heartino.frame_question(state)

    def _after(module, state, edit, log_):
        _arm_timeout(module, state, edit, log_)

    return await _start(heartino, bot, event, chat_id, user_id, sender,
                        logger, _frame, after=_after)


# ---------------------------------------------------------------------------
# پاسخ‌های درون‌بازی
# ---------------------------------------------------------------------------
async def _mind_reader_answer(bot, event, chat_id, user_id, text, logger):
    async with mind_reader.STORE.lock(chat_id, user_id):
        result = mind_reader.check(chat_id, user_id, text)
    status = result.get("status")
    if status == "none":
        return False
    if status == "not_now":
        live = result.get("state") or {}
        if mind_reader.stale_display(live):
            mind_reader.STORE.take(chat_id, user_id)
            body, spec = mind_reader.cancelled_message(live)
            await _editor(bot, chat_id, live.get("message_id"), logger)(body, spec)
            log(logger, f"MIND READER STALE DISPLAY chat_id={chat_id} "
                        f"user_id={user_id}")
            return True
        log(logger, f"MIND READER ANSWER TOO EARLY chat_id={chat_id} "
                    f"user_id={user_id}")
        return True

    body, spec = result["text"], result["parts"]
    if status == "correct":
        paid, balance = _award(bot, chat_id, user_id,
                               result["state"].get("name", ""),
                               result.get("reward", mind_reader.REWARD),
                               mind_reader.GAME, result.get("reference"),
                               logger)
        if paid:
            body, spec = _with_balance(body, spec, balance)
    await _editor(bot, chat_id, result["state"].get("message_id"), logger)(body, spec)
    log(logger, f"MIND READER ANSWER chat_id={chat_id} user_id={user_id} "
                f"status={status}")
    return True


async def _codebreaker_answer(bot, event, chat_id, user_id, text, logger):
    async with codebreaker.STORE.lock(chat_id, user_id):
        result = codebreaker.answer(chat_id, user_id, text)
    status = result.get("status")
    if status == "none":
        return False
    body, spec = result["text"], result["parts"]
    state = result.get("state") or {}
    if status == "finished":
        paid, balance = _award(bot, chat_id, user_id, state.get("name", ""),
                               result.get("reward", codebreaker.REWARD),
                               codebreaker.GAME, result.get("reference"),
                               logger)
        if paid:
            body, spec = _with_balance(body, spec, balance)
    edit = _editor(bot, chat_id, state.get("message_id"), logger)
    await edit(body, spec)
    if status in ("correct", "hint"):
        live = codebreaker.current(chat_id, user_id)
        if live is not None:
            _arm_timeout(codebreaker, live, edit, logger)
    log(logger, f"CODEBREAKER ANSWER chat_id={chat_id} user_id={user_id} "
                f"status={status}")
    return True


async def _heartino_answer(bot, event, chat_id, user_id, text, logger):
    async with heartino.STORE.lock(chat_id, user_id):
        result = heartino.answer(chat_id, user_id, text)
    status = result.get("status")
    if status == "none":
        return False
    if status == "revealing":
        log(logger, f"HEARTINO ANSWER WHILE REVEALING chat_id={chat_id} "
                    f"user_id={user_id}")
        return True
    body, spec = result["text"], result["parts"]
    state = result.get("state") or {}
    if status == "won":
        paid, balance = _award(bot, chat_id, user_id, state.get("name", ""),
                               result.get("reward", heartino.REWARD),
                               heartino.GAME, result.get("reference"),
                               logger)
        if paid:
            body, spec = _with_balance(body, spec, balance)
    edit = _editor(bot, chat_id, state.get("message_id"), logger)
    # ✅ اول «درست گفتی» روی همان پیام، بعد سؤالِ بعدی — خواستهٔ کارفرما.
    if result.get("ack_text") and status in ("correct", "won"):
        await edit(result["ack_text"], result["ack_parts"])
        await asyncio.sleep(heartino.ACK_SECONDS)
    await edit(body, spec)
    if status in ("correct", "wrong"):
        live = heartino.current(chat_id, user_id)
        if live is not None:
            _arm_timeout(heartino, live, edit, logger)
    log(logger, f"HEARTINO ANSWER chat_id={chat_id} user_id={user_id} "
                f"status={status} hearts={result.get('hearts')}")
    return True


#: ترتیبِ بررسی: هر کاربر در هر چت فقط یک بازیِ فعال از این سه دارد.
_ANSWERS = (
    (mind_reader, _mind_reader_answer),
    (codebreaker, _codebreaker_answer),
    (heartino, _heartino_answer),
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
        except Exception:                             # noqa: BLE001
            continue
        try:
            return await handler(bot, event, chat_id, user_id, text, logger)
        except Exception as error:                    # noqa: BLE001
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
        except Exception:                             # noqa: BLE001
            continue
    return False


def active_count(chat_id):
    """چند تا از این سه بازی در این چت نشستِ فعال دارند (برای سقفِ بازی‌ها)."""
    total = 0
    for module in MODULES:
        try:
            if module.is_active(chat_id):
                total += 1
        except Exception:                             # noqa: BLE001
            continue
    return total


def reset_all(chat_id=None):
    for module in MODULES:
        try:
            module.reset_all(chat_id)
        except Exception:                             # noqa: BLE001
            pass
