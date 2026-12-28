"""صف مستقل و پس‌زمینهٔ موتور گفت‌وگوی انسانی روباه.

چرا صف جدا؟

* مسیر دریافت پیام نباید برای نوشتن روی دیسک یا تحلیل مکالمهٔ ناموفق منتظر
  بماند؛ هر کار سنگین به این صف سپرده می‌شود و همان‌جا «سریالی» اجرا می‌شود
  (ترتیب حفظ می‌شود، هم‌زمانی روی یک فایل نداریم).
* سقف ظرفیت دارد و در صورت سرریز، قدیمی‌ترین کار حذف می‌شود
  (``drop-oldest``) تا هرگز RAM رشد بی‌رویه نکند.
* هیچ ارتباطی با صف‌های موجود ربات (``rpc_queue`` / ``fair_queue`` /
  ``moderation_queue``) ندارد؛ اگر این موتور خطا بدهد یا خاموش شود، آن صف‌ها
  دست‌نخورده کار می‌کنند.

اگر حلقهٔ asyncio در حال اجرا نباشد (مثلاً در تست‌های همگام)، کارها همان‌جا و
به‌صورت مستقیم اجرا می‌شوند تا رفتار قابل پیش‌بینی بماند.
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque

from . import config

_LOG = logging.getLogger(__name__)

_pending: deque = deque()
_task: asyncio.Task | None = None
_loop: asyncio.AbstractEventLoop | None = None
STATS = {"submitted": 0, "dropped": 0, "failed": 0, "runs": 0}


def _run_job(job) -> None:
    fn, name = job
    try:
        fn()
    except Exception as error:  # noqa: BLE001 - صف پس‌زمینه هرگز مسیر پیام را نمی‌شکند
        STATS["failed"] += 1
        _LOG.warning("fox human chat background job failed name=%s error=%r", name, error)


async def _drain() -> None:
    while _pending:
        job = _pending.popleft()
        _run_job(job)
        STATS["runs"] += 1
        await asyncio.sleep(0)


def submit(fn, *, name: str = "job") -> bool:
    """ثبت یک کار پس‌زمینه. هیچ‌وقت بلاک نمی‌کند."""
    global _task, _loop
    if not callable(fn):
        return False
    STATS["submitted"] += 1
    _pending.append((fn, name))
    while len(_pending) > config.QUEUE_CAPACITY:
        _pending.popleft()
        STATS["dropped"] += 1
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # بدون حلقه: اجرای مستقیم (تست‌های همگام/اسکریپت)
        while _pending:
            _run_job(_pending.popleft())
            STATS["runs"] += 1
        return True
    if _task is None or _task.done() or _loop is not loop:
        _loop = loop
        _task = loop.create_task(_drain(), name="fox:human-chat-queue")
    return True


async def drain() -> None:
    """اجرای کامل صف (برای تست/خاموشی تمیز)."""
    while _pending:
        _run_job(_pending.popleft())
        STATS["runs"] += 1


def pending_count() -> int:
    return len(_pending)


def reset_for_tests() -> None:
    global _task, _loop
    _pending.clear()
    _task = None
    _loop = None
    for key in STATS:
        STATS[key] = 0
