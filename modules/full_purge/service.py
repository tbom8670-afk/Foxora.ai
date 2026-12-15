# -*- coding: utf-8 -*-
"""🧬 «پاکسازی کامل» — جریانِ دستور: تأیید، قفل، صفِ اختصاصی، پیامِ وضعیت.

معماری (مطابقِ خواستهٔ کارفرما):

1. دستور «پاکسازی کامل» فقط از مالک/ادمینِ ثبت‌شده پذیرفته می‌شود
   (``_has_group_management_permission`` همان تابعِ بقیهٔ دستورهای مدیریتی).
2. اول پیامِ قالب ۱ (تأیید) فرستاده می‌شود؛ «تایید» ⇐ شروع، «لغو» ⇐ انصراف.
3. بعد از تأیید: گروه با همان سیستمِ قفلِ موجود
   (``bot.group_actions.lock_group/unlock_group``) قفل می‌شود، یک پیام
   وضعیت فرستاده و همان پیام در طول کار ویرایش می‌شود.
4. خودِ پاکسازی در یک تسکِ مستقل و صفِ مخصوصِ همین گروه اجرا می‌شود؛ هیچ
   اشتراکی با صف‌های حذفِ دیگر ندارد. در پایان، قفل به وضعیت قبلی برمی‌گردد
   (حتی در خطا/لغو).
"""
from __future__ import annotations

import asyncio
import time

from modules.full_purge import core, texts, diagnostics
from modules.full_purge.texts import MessageEntityBold

#: (chat_id, user_id) → {"created_at": float} — فقط تأییدهای در انتظارِ هر گروه.
_PENDING: dict = {}
PENDING_TTL = 180.0
_TASKS: dict = {}
_STARTING: set = set()


def _busy(chat_id):
    task = _TASKS.get(str(chat_id))
    return (core.is_running(chat_id) or str(chat_id) in _STARTING
            or (task is not None and not task.done()))


CONFIRM_WORDS = frozenset({"تایید", "تأیید", "✅ تایید", "✅ تأیید"})
CANCEL_WORDS = frozenset({"لغو", "❌ لغو"})


def normalize(text) -> str:
    value = str(text or "").replace("\u200c", " ").replace("\u200f", "")
    value = value.replace("\u200e", "").replace("\ufeff", "")
    value = value.replace("ي", "ی").replace("ك", "ک")
    return " ".join(value.split())


def is_command(text) -> bool:
    return normalize(text) == "پاکسازی کامل"


def _set_ids(chat_id, **ids):
    entry = _PENDING.get(str(chat_id))
    if not isinstance(entry, dict):
        return
    for key, value in ids.items():
        if isinstance(value, int) and value > 0:
            entry[key] = value


def pending_for(chat_id):
    entry = _PENDING.get(str(chat_id))
    if not entry:
        return None
    if time.monotonic() - entry.get("created_at", 0) > PENDING_TTL:
        _PENDING.pop(str(chat_id), None)
        return None
    return entry


def claims(chat_id, user_id, text) -> bool:
    """آیا این پیام مربوط به «پاکسازی کامل» است؟ (برای مسیر روتر)"""
    normalized = normalize(text)
    if normalized == "پاکسازی کامل":
        return True
    entry = pending_for(chat_id)
    if not entry:
        return False
    if entry.get("user_id") not in (None, user_id):
        return False
    return normalized in CONFIRM_WORDS or normalized in CANCEL_WORDS


def _remember(chat_id, user_id):
    _PENDING[str(chat_id)] = {"user_id": user_id,
                              "created_at": time.monotonic()}
    while len(_PENDING) > 500:
        oldest = min(_PENDING, key=lambda key: _PENDING[key]["created_at"])
        _PENDING.pop(oldest, None)


def forget(chat_id):
    _PENDING.pop(str(chat_id), None)


# ---------------------------------------------------------------------------
# ارسال/ویرایش
# ---------------------------------------------------------------------------
async def _reply(bot, event, chat_id, text, entities, logger=None, *, report=None):
    # This flow needs actual message IDs, not dispatch's enqueue-and-return-None.
    from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
    token = DISPATCH_ACTIVE_VAR.set(False)
    try:
        try:
            sent = await asyncio.wait_for(
                event.reply(text, formatting_entities=entities), timeout=15.0)
            if (sent is None or sent is False) and report is not None:
                report.add('status', RuntimeError('status_missing_ack'))
            return sent
        except asyncio.TimeoutError as error:
            if report is not None:
                report.add('status', error)
            # The send may have applied. Do not create a duplicate on timeout.
            return None
        except Exception as error:
            if report is not None:
                report.add('status', error)
            try:
                return await asyncio.wait_for(
                    bot.client.send_message(core._peer(bot, chat_id), text,
                                            formatting_entities=entities),
                    timeout=15.0)
            except Exception as error:
                if report is not None:
                    report.add('status', error)
                return None
    finally:
        DISPATCH_ACTIVE_VAR.reset(token)


async def send_confirm(bot, event, chat_id, logger=None, *, report=None):
    text = texts.confirm_text()
    return await _reply(bot, event, chat_id, text,
                        texts.confirm_entities(text), logger, report=report)


def start_allowed(bot, chat_id, user_id, username) -> bool:
    """فقط مالک/ادمینِ ثبت‌شده — از همان سیستمِ دسترسیِ موجود."""
    try:
        from handlers.message_handler import _has_group_management_permission
        return bool(_has_group_management_permission(
            bot, chat_id, user_id, username))
    except Exception:
        try:
            from modules import admin_tools
            return bool(admin_tools.has_admin_permission(chat_id, user_id, username))
        except Exception:
            return False


# ---------------------------------------------------------------------------
# پاکسازی
# ---------------------------------------------------------------------------
def _lock_hooks(bot, chat_id):
    """قلاب‌های قفل/بازکردن با همان ``group_actions`` بات."""
    actions = getattr(bot, "group_actions", None)

    async def lock():
        if actions is None:
            return False
        try:
            return (await actions.lock_group(chat_id)) is not False
        except Exception as error:
            diagnostics.record('lock', error)
            if getattr(bot, "logger", None):
                bot.logger.log_error(
                    f"FULL PURGE LOCK FAILED chat_id={chat_id} error={error!r}")
            return False

    async def unlock():
        if actions is None:
            return False
        try:
            return (await actions.unlock_group(chat_id)) is not False
        except Exception as error:
            diagnostics.record('unlock', error)
            if getattr(bot, "logger", None):
                bot.logger.log_error(
                    f"FULL PURGE UNLOCK FAILED chat_id={chat_id} error={error!r}")
            return False

    return lock, unlock


class _LiveStatus:
    """پیام وضعیت زنده + رد کردنِ خودِ پیام از فهرست حذف.

    ترتیب کار عمداً این است:
    1. اول پیامِ «آغاز پاکسازی خودکار» ارسال می‌شود،
    2. شناسهٔ همان پیام و پیام دستور/تأیید در فهرستِ محافظت‌شده می‌نشیند،
    3. بعد قفل و پاکسازی شروع می‌شود.

    نتیجه: پاکسازی هرگز پیامِ خودش را حذف نمی‌کند و پیام وضعیت تا آخر
    ویرایش می‌شود.
    """

    def __init__(self, bot, chat_id, message, edge_ids=(), logger=None):
        self.bot = bot
        self.chat_id = chat_id
        self.message = message
        self.protected = {int(value) for value in edge_ids if value}
        self.protected.update(self._message_id(message))
        self.logger = logger
        self.last_text = None
        self.last_at = 0.0
        self.last_count = 0
        self.failures = 0
        self.edits = 0
        self.final_delivered = False

    @staticmethod
    def _message_id(message):
        for attr in ("id", "message_id"):
            value = getattr(message, attr, None)
            if isinstance(value, int) and value > 0:
                return {value}
        return set()

    async def maybe_update(self, *, deleted, duration, state="running",
                           remaining=None, total=None, lock_released=False,
                           force=False):
        if self.message is None or (not force and self.failures >= core.MAX_STATUS_FAILURES):
            return False
        now = time.monotonic()
        if not force:
            if now - self.last_at < core.STATUS_MIN_INTERVAL:
                return False
            if deleted - self.last_count < core.STATUS_MIN_DELTA:
                return False
        text = texts.status_text(state=state, deleted=deleted,
                                 duration=duration, remaining=remaining,
                                 total=total, lock_released=lock_released)
        if text == self.last_text:
            return False
        entities = texts.status_entities(text)
        try:
            sent = await asyncio.wait_for(
                self.bot.client.edit_message(
                    self.message, text, formatting_entities=entities),
                timeout=core.RPC_TIMEOUT,
            )
            if sent is None or sent is False:
                raise RuntimeError('status_missing_ack')
        except asyncio.CancelledError:
            raise
        except Exception as error:
            diagnostics.record('status', error)
            self.failures += 1
            if self.logger is not None:
                try:
                    self.logger.log_error(
                        "FULL PURGE STATUS EDIT FAILED "
                        f"chat_id={self.chat_id} failures={self.failures} "
                        f"error={error!r}")
                except Exception:
                    pass
            return False
        # اگر کلاینت نسخهٔ تازهٔ پیام را برگرداند، همین را برای ویرایش بعدی
        # می‌گیریم (بعضی فورک‌ها به‌جای InputMessageID شیء پیام می‌خواهند).
        if sent is not None and getattr(sent, "id", None) == getattr(
                self.message, "id", None):
            self.message = sent
        self.last_text = text
        self.last_at = now
        self.last_count = deleted
        self.edits += 1
        if state in {'done', 'failed', 'partial'}:
            self.final_delivered = True
        return True


async def run_purge(bot, chat_id, *, status_message=None, logger=None,
                    protect_ids=()):
    """اجرای پاکسازیِ کامل. اگر همان گروه در حال پاکسازی باشد، کاری نمی‌کند."""
    if core.is_running(chat_id):
        return {"deleted": 0, "reason": "already_running"}
    lock, unlock = _lock_hooks(bot, chat_id)
    editor = _LiveStatus(bot, chat_id, status_message, edge_ids=protect_ids,
                         logger=logger)
    report = diagnostics.Report()
    token = diagnostics.SINK.set(report)
    try:
        result = await core.run(bot, chat_id, status=editor,
                                logger=logger, on_lock=lock, on_unlock=unlock,
                                protect_ids=editor.protected)
    finally:
        diagnostics.SINK.reset(token)
    if result.get('reason') or result.get('remaining') or not editor.final_delivered:
        await diagnostics.deliver(bot, chat_id, result, report)
    if logger is not None:
        try:
            logger.log_info(
                "FULL PURGE FINISHED "
                f"chat_id={chat_id} deleted={result.get('deleted')} "
                f"scanned={result.get('scanned')} pages={result.get('pages')} "
                f"remaining={result.get('remaining')} "
                f"reason={result.get('reason')!r} "
                f"elapsed_ms={int(result.get('elapsed', 0) * 1000)}"
            )
        except Exception:
            pass
    return result


def _spawn(coro, name):
    try:
        return asyncio.get_running_loop().create_task(coro, name=name)
    except RuntimeError:
        return None


def _track(chat_id, task):
    if task is None:
        return
    key = str(chat_id)
    _TASKS[key] = task

    def _done(_task, key=key):
        if _TASKS.get(key) is _task:
            _TASKS.pop(key, None)
        if not _task.cancelled():
            _task.exception()  # retrieve background exception; core reports failures

    try:
        task.add_done_callback(_done)
    except Exception:
        pass


async def handle(bot, event, chat_id, user_id, sender, text, logger=None):
    """مسیرِ کاملِ دستور: «پاکسازی کامل» → تأیید → اجرا → پایان.

    ``True`` یعنی پیام مصرف شد.
    """
    normalized = normalize(text)
    username = getattr(sender, "username", None)
    if getattr(event, "is_private", False):
        await _reply(bot, event, chat_id, texts.PRIVATE_NOTICE,
                     [MessageEntityBold(
                         offset=0, length=texts.u16(texts.PRIVATE_NOTICE))],
                     logger)
        return True

    # ---- ۱) دستور شروع ----
    if normalized == "پاکسازی کامل":
        if not start_allowed(bot, chat_id, user_id, username):
            await _reply(bot, event, chat_id, texts.NO_PERMISSION,
                         [MessageEntityBold(
                             offset=0,
                             length=texts.u16(texts.NO_PERMISSION))], logger)
            return True
        if _busy(chat_id):
            busy = f"{texts.BUSY_TITLE}\n\n{texts.BUSY_BODY}"
            await _reply(bot, event, chat_id, busy,
                         texts.status_entities(busy), logger)
            return True
        _remember(chat_id, user_id)
        command_id = getattr(getattr(event, "message", None), "id", None)
        start_report = diagnostics.Report()
        confirm = await send_confirm(bot, event, chat_id, logger, report=start_report)
        if not _LiveStatus._message_id(confirm):
            forget(chat_id)
            await diagnostics.deliver(bot, chat_id,
                {'reason': 'status_unavailable'}, start_report)
            return True
        _set_ids(chat_id,
                 command_message_id=command_id,
                 confirm_message_id=getattr(confirm, "id", None))
        if logger is not None:
            try:
                logger.log_info(
                    f"FULL PURGE CONFIRM SENT chat_id={chat_id} user_id={user_id}")
            except Exception:
                pass
        return True

    # ---- ۲) پاسخِ تأیید/لغو ----
    entry = pending_for(chat_id)
    if not entry:
        return False
    if entry.get("user_id") not in (None, user_id):
        return False
    if normalized in CANCEL_WORDS:
        forget(chat_id)
        cancel_text = f"{texts.CANCEL_TITLE}\n\n{texts.CANCEL_BODY}"
        await _reply(bot, event, chat_id, cancel_text,
                     texts.status_entities(cancel_text), logger)
        if logger is not None:
            try:
                logger.log_info(
                    f"FULL PURGE CANCELLED chat_id={chat_id} user_id={user_id}")
            except Exception:
                pass
        return True
    if normalized not in CONFIRM_WORDS:
        return False

    if not start_allowed(bot, chat_id, user_id, username):
        forget(chat_id)
        await _reply(bot, event, chat_id, texts.NO_PERMISSION,
                     texts.status_entities(texts.NO_PERMISSION), logger)
        return True
    if _busy(chat_id):
        busy = f"{texts.BUSY_TITLE}\n\n{texts.BUSY_BODY}"
        await _reply(bot, event, chat_id, busy, texts.status_entities(busy), logger)
        return True

    _STARTING.add(str(chat_id))
    try:
        # ۱) اول پیام وضعیت («آغاز پاکسازی خودکار») — پیش از قفل و پیش از حذف.
        status_text = texts.status_text(state="locked")
        start_report = diagnostics.Report()
        status_message = await _reply(bot, event, chat_id, status_text,
                                      texts.status_entities(status_text), logger,
                                      report=start_report)
        if not _LiveStatus._message_id(status_message):
            await diagnostics.deliver(bot, chat_id,
                {'reason': 'status_unavailable'}, start_report)
            return True
        # A cancel/expiry during awaited status transport must prevent deletion.
        if pending_for(chat_id) is not entry:
            return True
        if not start_allowed(bot, chat_id, user_id, username):
            forget(chat_id)
            editor = _LiveStatus(bot, chat_id, status_message, logger=logger)
            await editor.maybe_update(deleted=0, duration=0, state='failed', force=True)
            await diagnostics.deliver(bot, chat_id,
                {'reason': 'permission_revoked'}, start_report)
            return True
        forget(chat_id)
        # ۲) شناسهٔ پیام‌های خودِ ما محافظت می‌شوند: پیام وضعیت، پیام «تایید» و
        #    پیام دستورِ «پاکسازی کامل». (بعد از «forget» هیچ درخواست تکراری
        #    فرستاده نمی‌شود، پس محافظت از این پیام‌ها کارِ لازمِ بی‌ضرر است.)
        protect_ids = set()
        candidates = [status_message, getattr(event, "message", None)]
        for entry in (entry,):
            if isinstance(entry, dict):
                for key in ("command_message_id", "confirm_message_id"):
                    value = entry.get(key)
                    if isinstance(value, int) and value > 0:
                        protect_ids.add(value)
        for candidate in candidates:
            for attr in ("id", "message_id"):
                value = getattr(candidate, attr, None)
                if isinstance(value, int) and value > 0:
                    protect_ids.add(value)
        # ۳) حالا پاکسازی در تسکِ مستقل (که خودش اول قفل می‌کند).
        async def job():
            from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
            token = DISPATCH_ACTIVE_VAR.set(False)
            try:
                # Permission could have changed while awaiting status transport.
                if not start_allowed(bot, chat_id, user_id, username):
                    result = {"deleted": 0, "reason": "permission_revoked"}
                    editor = _LiveStatus(bot, chat_id, status_message, logger=logger)
                    await editor.maybe_update(deleted=0, duration=0, state='failed', force=True)
                    await diagnostics.deliver(bot, chat_id, result, start_report)
                    return result
                return await run_purge(
                    bot, chat_id, status_message=status_message, logger=logger,
                    protect_ids=protect_ids)
            finally:
                DISPATCH_ACTIVE_VAR.reset(token)

        task = _spawn(
            job(),
            name=f"full-purge:{chat_id}",
        )
        _track(chat_id, task)
        if logger is not None:
            try:
                logger.log_info(
                    f"FULL PURGE STARTED chat_id={chat_id} user_id={user_id}")
            except Exception:
                pass
    finally:
        _STARTING.discard(str(chat_id))
    return True


def reset_all(chat_id=None):
    """آزادسازیِ وضعیتِ درون‌حافظه (برای تست/ری‌استارت)."""
    if chat_id is None:
        _PENDING.clear()
        _TASKS.clear()
        _STARTING.clear()
        return
    forget(chat_id)
    _TASKS.pop(str(chat_id), None)
    _STARTING.discard(str(chat_id))
