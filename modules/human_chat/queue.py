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
    reset_group_queues()
    global _task, _loop
    _pending.clear()
    _task = None
    _loop = None
    for key in STATS:
        STATS[key] = 0


# ---------------------------------------------------------------------------
# صفِ مخصوصِ هر گروه برای ارسالِ پاسخ‌ها
#
# قاعدهٔ محصول: هیچ محدودیت نرخی وجود ندارد؛ هر کس هر وقت خواست حرف بزند جواب
# می‌گیرد. برای اینکه در گروهِ شلوغ پاسخ‌ها قاطی نشوند و ترتیب حفظ شود، هر گروه
# **صفِ خودش** را دارد و پاسخ‌های همان گروه یکی‌یکی (FIFO) ارسال می‌شوند.
# هیچ کاری «حذف» نمی‌شود؛ فقط ترتیب رعایت می‌شود.
# ---------------------------------------------------------------------------
_group_pending: dict = {}
_group_worker: dict = {}
GROUP_QUEUE_LIMIT = 500
GROUP_STATS = {"queued": 0, "sent": 0, "failed": 0, "groups": 0}


def _group_key(chat_id) -> str:
    try:
        from modules.group_id import normalize_group_id

        return str(normalize_group_id(chat_id))
    except Exception:  # pragma: no cover
        return str(chat_id)


async def _group_drain(key: str) -> None:
    queue = _group_pending.get(key)
    try:
        while queue:
            fn = queue.popleft()
            try:
                result = fn()
                if asyncio.iscoroutine(result):
                    await result
                GROUP_STATS["sent"] += 1
            except Exception as error:  # noqa: BLE001
                GROUP_STATS["failed"] += 1
                _LOG.warning(
                    "fox human chat group send failed group=%s error=%r", key, error
                )
            await asyncio.sleep(0)
    finally:
        _group_worker.pop(key, None)
        if not queue:
            _group_pending.pop(key, None)


def submit_group(chat_id, fn) -> bool:
    """ارسالِ یک پاسخ در صفِ همین گروه (FIFO، بدونِ حذف).

    اگر حلقهٔ asyncio در حال اجرا نباشد (تست همگام)، کار همان‌جا اجرا می‌شود.
    """
    if not callable(fn):
        return False
    key = _group_key(chat_id)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            fn()
        except Exception as error:  # noqa: BLE001
            GROUP_STATS["failed"] += 1
            _LOG.warning("fox human chat sync send failed group=%s error=%r", key, error)
        return True
    queue = _group_pending.setdefault(key, deque())
    if len(queue) >= GROUP_QUEUE_LIMIT:
        # صفِ یک گروه هم بی‌نهایت رشد نمی‌کند؛ ولی «حذفِ بی‌صدا» نداریم.
        GROUP_STATS["failed"] += 1
        _LOG.warning("fox human chat group queue full group=%s", key)
        return False
    queue.append(fn)
    GROUP_STATS["queued"] += 1
    if key not in _group_worker:
        _group_worker[key] = loop.create_task(
            _group_drain(key), name=f"fox-group:{key}"
        )
        GROUP_STATS["groups"] = len(_group_worker)
    return True


def group_queue_size(chat_id) -> int:
    return len(_group_pending.get(_group_key(chat_id), ()))


def reset_group_queues() -> None:
    for task in list(_group_worker.values()):
        try:
            task.cancel()
        except Exception:
            pass
    _group_worker.clear()
    _group_pending.clear()
