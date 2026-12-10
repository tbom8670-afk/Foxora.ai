# -*- coding: utf-8 -*-
"""مسیر دستور «پاکسازی رسانه»: مجوز، منو، انتخاب و پیامِ وضعیت زنده."""
from __future__ import annotations

import asyncio
import time

from modules.media_purge import core, texts

try:
    from modules.group_id import normalize_group_id
except ImportError:  # pragma: no cover
    def normalize_group_id(value):
        try:
            return str(int(value))
        except Exception:
            return str(value)

COMMAND = "پاکسازی رسانه"
PENDING_TTL = 180.0
_PENDING = {}
_TASKS = {}


def _key(chat_id):
    return normalize_group_id(chat_id)


def _event_message_id(event):
    message = getattr(event, "message", None)
    for candidate in (message, event):
        if candidate is None:
            continue
        for attr in ("id", "message_id"):
            value = getattr(candidate, attr, None)
            if isinstance(value, int) and value > 0:
                return value
    return None


def _message_id(message):
    for attr in ("id", "message_id"):
        value = getattr(message, attr, None)
        if isinstance(value, int) and value > 0:
            return value
    return None


def _pending_for(chat_id, user_id=None):
    key = _key(chat_id)
    entry = _PENDING.get(key)
    if not entry:
        return None
    if time.monotonic() - entry.get("created_at", 0.0) > PENDING_TTL:
        _PENDING.pop(key, None)
        return None
    if user_id is None or str(entry.get("user_id")) != str(user_id):
        return None
    return entry


def claims(chat_id, user_id, text) -> bool:
    """تشخیص سریع دستور یا انتخابِ در انتظار؛ بدون RPC و فایل‌خوانی."""
    normalized = texts.normalize(text)
    if normalized == COMMAND:
        return True
    if _pending_for(chat_id, user_id) is None:
        return False
    return texts.category_from_choice(normalized) is not None


def _remember(chat_id, user_id, *, command_id=None, menu_id=None):
    key = _key(chat_id)
    _PENDING[key] = {
        "chat_id": chat_id,
        "user_id": user_id,
        "command_id": command_id,
        "menu_id": menu_id,
        "created_at": time.monotonic(),
    }
    while len(_PENDING) > 1000:
        oldest = min(_PENDING, key=lambda item: _PENDING[item]["created_at"])
        _PENDING.pop(oldest, None)


def forget(chat_id):
    _PENDING.pop(_key(chat_id), None)


def reset_all(chat_id=None):
    """پاک‌کردنِ state درون‌حافظه‌ای (برای تست/خاموش‌کردن کنترل‌شده)."""
    if chat_id is None:
        _PENDING.clear()
        return
    forget(chat_id)


def start_allowed(bot, chat_id, user_id, username) -> bool:
    """همان مجوز مالک/ادمینِ ثبت‌شده که پاکسازی کامل استفاده می‌کند."""
    try:
        from handlers.message_handler import _has_group_management_permission
        return bool(_has_group_management_permission(
            bot, chat_id, user_id, username))
    except Exception:
        try:
            from modules import admin_tools
            return bool(admin_tools.has_admin_permission(
                chat_id, user_id, username))
        except Exception:
            return False


async def _reply(bot, event, chat_id, text, entities=None, logger=None):
    kwargs = {}
    if entities is not None:
        kwargs["formatting_entities"] = list(entities)
    try:
        return await event.reply(text, **kwargs)
    except Exception as error:
        if logger is not None:
            try:
                logger.log_error(
                    "MEDIA PURGE REPLY FAILED "
                    f"chat_id={chat_id} error={error!r}")
            except Exception:
                pass
        try:
            return await bot.client.send_message(chat_id, text, **kwargs)
        except Exception as fallback_error:
            if logger is not None:
                try:
                    logger.log_error(
                        "MEDIA PURGE SEND FALLBACK FAILED "
                        f"chat_id={chat_id} error={fallback_error!r}")
                except Exception:
                    pass
            return None


class LiveStatus:
    """ویرایش همان پیام با نقل‌قولِ عنوان و شمارنده‌های Bold."""

    def __init__(self, bot, chat_id, message, category, initial_text, logger=None):
        self.bot = bot
        self.chat_id = chat_id
        self.message = message
        self.category = category
        self.last_text = initial_text
        self.last_at = time.monotonic()
        self.failures = 0
        self.edits = 0
        self.logger = logger

    async def maybe_update(self, state, *, duration, final_state=None,
                           force=False):
        if self.message is None or self.failures >= core.MAX_STATUS_FAILURES:
            return False
        now = time.monotonic()
        if not force and now - self.last_at < core.STATUS_INTERVAL:
            return False

        deleting = max(0, int(state.get("deleted", 0)))
        deleting += max(0, int(state.get("inflight", 0)))
        status_state = final_state or "running"
        text, entities = texts.status_message(
            self.category,
            deleting=deleting,
            queued=state.get("queued", 0),
            identified=state.get("identified", 0),
            scanned=state.get("scanned", 0),
            elapsed=duration,
            state=status_state,
            failed=state.get("failed", 0),
        )
        if text == self.last_text:
            return False

        try:
            sent = await asyncio.wait_for(
                self.bot.client.edit_message(
                    self.message, text, formatting_entities=entities),
                timeout=core.STATUS_RPC_TIMEOUT,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.failures += 1
            if self.logger is not None:
                try:
                    self.logger.log_error(
                        "MEDIA PURGE STATUS EDIT FAILED "
                        f"chat_id={self.chat_id} failures={self.failures} "
                        f"error={error!r}")
                except Exception:
                    pass
            return False

        if sent is not None and getattr(sent, "id", None) == getattr(
                self.message, "id", None):
            self.message = sent
        self.last_text = text
        self.last_at = now
        self.edits += 1
        # یک ویرایش موفق، شمارندهٔ خطا را صفر می‌کند تا چند خطای پراکنده در
        # عملیات‌های طولانی، تیکر وضعیت را برای همیشه از کار نیندازد.
        self.failures = 0
        return True


def _spawn(coro, name):
    try:
        return asyncio.get_running_loop().create_task(coro, name=name)
    except RuntimeError:
        return None


def _track(chat_id, task, logger=None):
    if task is None:
        return
    key = _key(chat_id)
    _TASKS[key] = task

    def _done(done_task, key=key, logger=logger, chat_id=chat_id):
        if _TASKS.get(key) is done_task:
            _TASKS.pop(key, None)
        try:
            error = done_task.exception()
        except asyncio.CancelledError:
            return
        except Exception as callback_error:
            error = callback_error
        if error is not None and logger is not None:
            try:
                logger.log_error(
                    "MEDIA PURGE TASK FAILED "
                    f"chat_id={chat_id} error={error!r}")
            except Exception:
                pass

    task.add_done_callback(_done)


async def _handle_command(bot, event, chat_id, user_id, sender, logger):
    if getattr(event, "is_private", False):
        await _reply(bot, event, chat_id, texts.PRIVATE_NOTICE, logger=logger)
        return True

    username = getattr(sender, "username", None)
    if not start_allowed(bot, chat_id, user_id, username):
        await _reply(bot, event, chat_id, texts.NO_PERMISSION, logger=logger)
        return True

    if core.is_running(chat_id):
        await _reply(bot, event, chat_id, texts.BUSY_TEXT, logger=logger)
        return True

    menu_text, menu_entities = texts.menu_message()
    menu_message = await _reply(
        bot, event, chat_id, menu_text, menu_entities, logger)
    if menu_message is None:
        return True
    _remember(
        chat_id,
        user_id,
        command_id=_event_message_id(event),
        menu_id=_message_id(menu_message),
    )
    return True


async def _handle_choice(bot, event, chat_id, user_id, sender, text, logger):
    pending = _pending_for(chat_id, user_id)
    category = texts.category_from_choice(text)
    if pending is None or category is None:
        return False

    username = getattr(sender, "username", None)
    if not start_allowed(bot, chat_id, user_id, username):
        forget(chat_id)
        await _reply(bot, event, chat_id, texts.NO_PERMISSION, logger=logger)
        return True

    state = core.reserve(chat_id, category)
    if state is None:
        forget(chat_id)
        await _reply(bot, event, chat_id, texts.BUSY_TEXT, logger=logger)
        return True

    initial_text, initial_entities = texts.status_message(
        category, deleting=0, queued=0, identified=0, elapsed=0,
        state="running",
    )
    status_message = await _reply(
        bot, event, chat_id, initial_text, initial_entities, logger)
    if status_message is None:
        core.release(chat_id, state)
        forget(chat_id)
        await _reply(bot, event, chat_id, texts.SEND_FAILED_TEXT,
                     logger=logger)
        return True

    protect_ids = [
        pending.get("command_id"),
        pending.get("menu_id"),
        _event_message_id(event),
        _message_id(status_message),
    ]
    status = LiveStatus(bot, chat_id, status_message, category,
                        initial_text, logger=logger)
    forget(chat_id)
    task = _spawn(
        core.run(
            bot,
            chat_id,
            category,
            status=status,
            logger=logger,
            protect_ids=protect_ids,
            state=state,
        ),
        name=f"media-purge:{_key(chat_id)}:{category.key}",
    )
    if task is None:
        core.release(chat_id, state)
        await status.maybe_update(
            state,
            duration=0,
            final_state="failed",
            force=True,
        )
        return True
    _track(chat_id, task, logger=logger)
    return True


async def handle(bot, event, chat_id, user_id, sender, text, logger=None):
    """فرمان، انتخاب و آغاز غیرهم‌زمان عملیات رسانه را مسیریابی می‌کند."""
    normalized = texts.normalize(text)
    if normalized == COMMAND:
        return await _handle_command(
            bot, event, chat_id, user_id, sender, logger)
    return await _handle_choice(
        bot, event, chat_id, user_id, sender, text, logger)
