# -*- coding: utf-8 -*-
"""هستهٔ مستقلِ «پاکسازی رسانه» با اسکنِ فیلترشده و صفِ حذفِ خودش.

در SPlusthon، ``iter_messages(..., filter=...)`` به‌جای ``getHistory`` از
درخواستِ سمت‌سرورِ ``messages.SearchRequest`` با ``q=''`` و فیلترِ رسانه یا URL
استفاده می‌کند. اگر آن فیلتر چیزی برنگرداند یا شکست بخورد، برای همان یک بار
پیمایشِ تاریخچه با تشخیصِ سمت کلاینت ادامه می‌یابد تا پاکسازی واقعاً انجام
شود؛ جست‌وجوی متنیِ سمت‌سرور همچنان انجام نمی‌شود.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict

from modules.media_purge import texts

try:  # pragma: no cover - بسته به نصب SPlusthon
    from splusthon.tl.types import (
        InputMessagesFilterDocument,
        InputMessagesFilterGif,
        InputMessagesFilterMusic,
        InputMessagesFilterPhotoVideo,
        InputMessagesFilterUrl,
    )
except ImportError:  # pragma: no cover - fallback برای تست بدون کلاینت
    class InputMessagesFilterDocument:
        pass

    class InputMessagesFilterGif:
        pass

    class InputMessagesFilterMusic:
        pass

    class InputMessagesFilterPhotoVideo:
        pass

    class InputMessagesFilterUrl:
        pass


FILTER_TYPES = {
    "files": InputMessagesFilterDocument,
    "gifs": InputMessagesFilterGif,
    "music": InputMessagesFilterMusic,
    "media": InputMessagesFilterPhotoVideo,
    "links": InputMessagesFilterUrl,
}

BATCH_SIZE = 100
DELETE_WORKERS = 4
MAX_QUEUED_BATCHES = 8
READ_WAIT_TIME = 1.0
# SPlusthon auto-waits for FloodWait values up to its 60-second threshold;
# these timeouts leave room for that wait while the status ticker stays live.
READ_RPC_TIMEOUT = 75.0
DELETE_RPC_TIMEOUT = 75.0
STATUS_RPC_TIMEOUT = 15.0
MAX_RETRY = 3
FLOOD_MAX_WAIT = 60.0
STATUS_INTERVAL = 2.0
MAX_STATUS_FAILURES = 3

_STOP = object()
_ACTIVE = OrderedDict()
_ACTIVE_MAX_ENTRIES = 512

try:
    from modules.group_id import normalize_group_id as _normalize_group_id
except ImportError:  # pragma: no cover
    def _normalize_group_id(value):
        try:
            return str(int(value))
        except Exception:
            return str(value)


def _key(chat_id):
    return _normalize_group_id(chat_id)


def active_state(chat_id):
    return _ACTIVE.get(_key(chat_id))


def is_running(chat_id) -> bool:
    state = active_state(chat_id)
    return bool(state and state.get("running"))


def active_chats():
    return [key for key, state in list(_ACTIVE.items())
            if state.get("running")]


def reserve(chat_id, category):
    """رزرو هم‌زمانِ per-group پیش از ارسال وضعیت؛ ``None`` یعنی مشغول است."""
    category = texts.category_for_key(category)
    if category is None:
        raise ValueError("دستهٔ رسانه ناشناخته است")
    key = _key(chat_id)
    current = _ACTIVE.get(key)
    if current and current.get("running"):
        return None

    state = {
        "running": True,
        "chat_id": chat_id,
        "category": category,
        "started_at": time.monotonic(),
        "scanned": 0,
        "identified": 0,
        "server_total": None,
        "queued": 0,
        "inflight": 0,
        "deleted": 0,
        "failed": 0,
        "queue": None,
    }
    _ACTIVE[key] = state
    _ACTIVE.move_to_end(key)
    while len(_ACTIVE) > _ACTIVE_MAX_ENTRIES:
        oldest_key, oldest = next(iter(_ACTIVE.items()))
        if oldest.get("running"):
            _ACTIVE.move_to_end(oldest_key)
            break
        _ACTIVE.popitem(last=False)
    return state


def release(chat_id, state=None):
    key = _key(chat_id)
    current = _ACTIVE.get(key)
    if state is not None and current is not state:
        return False
    if current is not None:
        current["running"] = False
        _ACTIVE.pop(key, None)
        return True
    return False


def reset_all(chat_id=None):
    """پاک‌کردنِ وضعیتِ درون‌حافظه‌ای (برای تست/خاموش‌کردن کنترل‌شده)."""
    if chat_id is None:
        _ACTIVE.clear()
    else:
        _ACTIVE.pop(_key(chat_id), None)


def filter_for(category):
    category = texts.category_for_key(category)
    if category is None:
        raise ValueError("دستهٔ رسانه ناشناخته است")
    return FILTER_TYPES[category.key]


def _peer(bot, chat_id):
    """همان InputPeer کش‌شدهٔ گروه، بدون دست‌زدن به صف‌های حذف موجود."""
    cache = getattr(bot, "reply_input_peer_cache", None)
    if cache:
        try:
            peer = cache.get(chat_id)
        except Exception:
            peer = None
        if peer is not None:
            return peer
        wanted = _key(chat_id)
        try:
            for cached_id, cached_peer in list(cache.items()):
                if cached_peer is not None and _key(cached_id) == wanted:
                    return cached_peer
        except Exception:
            pass
    return chat_id


def _log(logger, method, message):
    if logger is None:
        return
    try:
        getattr(logger, method)(message)
    except Exception:
        pass


def flood_seconds(error):
    name = error.__class__.__name__.lower()
    text = str(error).lower()
    if "flood" not in name and "flood" not in text:
        return None
    for attr in ("seconds", "value"):
        raw = getattr(error, attr, None)
        if raw is not None:
            try:
                return max(0.0, float(raw))
            except (TypeError, ValueError):
                break
    return 1.0


def _is_transient(error):
    if flood_seconds(error) is not None:
        return True
    if isinstance(error, (asyncio.TimeoutError, TimeoutError,
                          ConnectionError, OSError)):
        return True
    name = error.__class__.__name__.lower()
    return any(marker in name for marker in ("timeout", "connection", "server", "internal"))


def _blocking_error(error):
    if error is None or flood_seconds(error) is not None:
        return False
    name = error.__class__.__name__.lower()
    text = str(error).lower()
    if any(marker in name or marker in text for marker in (
        "flood", "timeout", "connection", "server", "internal", "network",
    )):
        return False
    return any(marker in name or marker in text for marker in (
        "bad", "invalid", "forbidden", "not_found", "notfound", "unknown",
        "permission", "access", "rpc", "cannot", "can't", "cant", "id",
        "unsupported",
    ))


async def _delete_once(bot, chat_id, ids):
    peer = _peer(bot, chat_id)
    await asyncio.wait_for(
        bot.client.delete_messages(peer, list(ids)),
        timeout=DELETE_RPC_TIMEOUT,
    )


async def _delete_with_retry(bot, chat_id, ids, *, logger=None):
    last_error = None
    for attempt in range(1, MAX_RETRY + 1):
        try:
            await _delete_once(bot, chat_id, ids)
            return True, None
        except asyncio.CancelledError:
            raise
        except Exception as error:
            last_error = error
            _log(logger, "log_error",
                 "MEDIA PURGE DELETE RPC ERROR "
                 f"chat_id={chat_id} count={len(ids)} attempt={attempt} "
                 f"error={error!r}")
            wait = flood_seconds(error)
            if wait is not None:
                if wait <= FLOOD_MAX_WAIT and attempt < MAX_RETRY:
                    await asyncio.sleep(wait + 0.5)
                    continue
                return False, error
            if _is_transient(error) and attempt < MAX_RETRY:
                await asyncio.sleep(min(2.0, 0.25 * (2 ** (attempt - 1))))
                continue
            return False, error
    return False, last_error


async def delete_batch(bot, chat_id, ids, *, logger=None, depth=0):
    """حذف با Retry؛ خطای یک شناسه، باقی دسته را متوقف نمی‌کند."""
    ids = [int(value) for value in ids if value]
    if not ids:
        return 0, []

    ok, error = await _delete_with_retry(bot, chat_id, ids, logger=logger)
    if ok:
        return len(ids), []

    if not _blocking_error(error) or len(ids) <= 1 or depth >= 8:
        _log(logger, "log_error",
             "MEDIA PURGE UNDELETABLE "
             f"chat_id={chat_id} ids={ids[:10]} count={len(ids)} "
             f"error={error!r}")
        return 0, ids

    middle = len(ids) // 2
    deleted_left, failed_left = await delete_batch(
        bot, chat_id, ids[:middle], logger=logger, depth=depth + 1)
    deleted_right, failed_right = await delete_batch(
        bot, chat_id, ids[middle:], logger=logger, depth=depth + 1)
    return deleted_left + deleted_right, failed_left + failed_right


def _message_id(message):
    value = getattr(message, "id", None)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


_LINK_URL_RE = re.compile(
    r"(?i)(?:https?://|www\.)[^\s<>\"']+"
    r"|(?:t\.me|telegram\.me|splus\.ir|sapp\.ir|soroush\.ir)/[^\s<>\"']+"
)


def _attr(message, name):
    try:
        return getattr(message, name, None)
    except Exception:
        return None


def _entity_is_url(message):
    for entity in (_attr(message, "entities") or ()):
        if "url" in type(entity).__name__.lower():
            return True
    return False


def _media_is_webpage(message):
    media = _attr(message, "media")
    return media is not None and "webpage" in type(media).__name__.lower()


def message_matches(message, category):
    """تشخیصِ سمت کلاینتِ همان معنای فیلترهای سمت‌سرور (برای پیمایش جایگزین).

    برای لینک‌ها: entity از نوع URL، پیش‌نمایش وب، یا متنِ حاوی آدرس.
    برای بقیهٔ دسته‌ها: نوع رسانهٔ پیام (سند، گیف، صوتِ غیرصوتی، عکس/ویدیو).
    """
    category = texts.category_for_key(category)
    if category is None:
        raise ValueError("دستهٔ رسانه ناشناخته است")
    key = category.key

    if key == "links":
        if _entity_is_url(message) or _media_is_webpage(message):
            return True
        return bool(_LINK_URL_RE.search(str(_attr(message, "message") or "")))
    if key == "files":
        return _attr(message, "document") is not None
    if key == "gifs":
        return _attr(message, "gif") is not None
    if key == "music":
        # همان‌طور که splusthon می‌گوید، ``.audio`` صداهای غیر وویسی است.
        return _attr(message, "audio") is not None
    if key == "media":
        return (_attr(message, "photo") is not None
                or _attr(message, "video") is not None)
    raise ValueError("دستهٔ رسانه ناشناخته است")


async def _enqueue_batch(queue, state, batch):
    if not batch:
        return
    payload = list(batch)
    await queue.put(payload)
    state["queued"] += len(payload)


async def _produce_filtered(bot, chat_id, category, queue, state,
                            protected_ids, logger):
    """نتیجهٔ فیلترِ سمت‌سرور را دسته‌بندی و در صفِ اختصاصی می‌گذارد."""
    peer = _peer(bot, chat_id)
    iterator = bot.client.iter_messages(
        peer,
        limit=None,
        filter=filter_for(category),
        wait_time=READ_WAIT_TIME,
    )
    iterator = iterator.__aiter__()
    batch = []

    async def _next_message():
        return await asyncio.wait_for(iterator.__anext__(),
                                      timeout=READ_RPC_TIMEOUT)

    try:
        while True:
            try:
                message = await _next_message()
            except StopAsyncIteration:
                break

            raw_total = getattr(iterator, "total", None)
            if raw_total is not None:
                try:
                    state["server_total"] = max(0, int(raw_total))
                except (TypeError, ValueError):
                    pass

            state["scanned"] += 1
            server_total = state.get("server_total")
            state["identified"] = max(
                state["scanned"], server_total or 0)

            message_id = _message_id(message)
            if message_id and message_id not in protected_ids:
                batch.append(message_id)
                if len(batch) >= BATCH_SIZE:
                    await _enqueue_batch(queue, state, batch)
                    batch = []
    except asyncio.CancelledError:
        raise
    except Exception:
        # اگر خواندن در میانهٔ دسته شکست خورد، آنچه از فیلتر دریافت شده
        # همچنان حذف می‌شود و خطای خواندن در نتیجه/لاگ گزارش خواهد شد.
        if batch:
            await _enqueue_batch(queue, state, batch)
        raise
    else:
        if batch:
            await _enqueue_batch(queue, state, batch)

    _log(logger, "log_info",
         "MEDIA PURGE FILTER SCAN FINISHED "
         f"chat_id={chat_id} category={category.key} "
         f"scanned={state['scanned']} identified={state['identified']} "
         f"filter={filter_for(category).__name__}")


async def _produce_history(bot, chat_id, category, queue, state,
                           protected_ids, logger):
    """پیمایش تاریخچه با تشخیص سمت کلاینت؛ فقط وقتی فیلتر سمت‌سرور چیزی نیاورد.

    ``iter_messages`` بدون ``filter`` (یعنی ``GetHistory``) صدا زده می‌شود و هر
    پیام با :func:`message_matches` بررسی می‌شود؛ هیچ جست‌وجوی متنی‌ای در کار
    نیست و شناسه‌های محافظت‌شده حذف نمی‌شوند.
    """
    peer = _peer(bot, chat_id)
    iterator = bot.client.iter_messages(
        peer,
        limit=None,
        wait_time=READ_WAIT_TIME,
    )
    iterator = iterator.__aiter__()
    batch = []

    async def _next_message():
        return await asyncio.wait_for(iterator.__anext__(),
                                      timeout=READ_RPC_TIMEOUT)

    try:
        while True:
            try:
                message = await _next_message()
            except StopAsyncIteration:
                break

            state["scanned"] += 1
            if not message_matches(message, category):
                continue
            state["identified"] += 1

            message_id = _message_id(message)
            if message_id and message_id not in protected_ids:
                batch.append(message_id)
                if len(batch) >= BATCH_SIZE:
                    await _enqueue_batch(queue, state, batch)
                    batch = []
    except asyncio.CancelledError:
        raise
    except Exception:
        if batch:
            await _enqueue_batch(queue, state, batch)
        raise
    else:
        if batch:
            await _enqueue_batch(queue, state, batch)

    _log(logger, "log_info",
         "MEDIA PURGE HISTORY SCAN FINISHED "
         f"chat_id={chat_id} category={category.key} "
         f"scanned={state['scanned']} identified={state['identified']}")


async def _delete_worker(bot, chat_id, queue, state, logger):
    while True:
        batch = await queue.get()
        if batch is _STOP:
            queue.task_done()
            return

        count = len(batch)
        state["queued"] = max(0, state["queued"] - count)
        state["inflight"] += count
        deleted = 0
        failed_ids = []
        try:
            deleted, failed_ids = await delete_batch(
                bot, chat_id, batch, logger=logger)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failed_ids = list(batch)
            _log(logger, "log_error",
                 "MEDIA PURGE DELETE WORKER ERROR "
                 f"chat_id={chat_id} error={error!r}")
        finally:
            state["inflight"] = max(0, state["inflight"] - count)
            state["deleted"] += max(0, int(deleted or 0))
            state["failed"] += len(failed_ids or ())
            queue.task_done()


async def _status_ticker(status, state, started_at):
    while True:
        await asyncio.sleep(STATUS_INTERVAL)
        try:
            await status.maybe_update(
                state,
                duration=max(0.0, time.monotonic() - started_at),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            # پیام وضعیت جانبی است؛ شکستِ ویرایش نباید صف حذف را متوقف کند.
            pass


async def run(bot, chat_id, category, *, status=None, logger=None,
              protect_ids=(), state=None, clock=time.monotonic):
    """پاکسازی یک دسته با producer، صفِ محدود و چهار کارگرِ مستقل.

    ``iter_messages`` همیشه با فیلتر نوع رسانه/URL صدا زده می‌شود و هیچ‌گاه
    ``get_messages`` یا ``search=...`` برای پیمایش پیام‌های عادی استفاده
    نمی‌شود؛ فقط وقتی فیلتر سمت‌سرور چیزی برنگرداند، یک پیمایشِ تاریخچه با
    تشخیصِ سمت کلاینت جایگزین می‌شود. دسته‌های مختلف و گروه‌های دیگر
    state/queue مستقل دارند.
    """
    category = texts.category_for_key(category)
    if category is None:
        raise ValueError("دستهٔ رسانه ناشناخته است")

    if state is None:
        state = reserve(chat_id, category)
        if state is None:
            return {"deleted": 0, "reason": "already_running"}
    elif active_state(chat_id) is not state:
        return {"deleted": 0, "reason": "reservation_lost"}

    started_at = clock()
    state["started_at"] = started_at
    state["category"] = category
    state["queue"] = asyncio.Queue(maxsize=MAX_QUEUED_BATCHES)
    queue = state["queue"]
    protected = set()
    for value in protect_ids or ():
        try:
            value = int(value)
        except (TypeError, ValueError):
            continue
        if value > 0:
            protected.add(value)

    worker_tasks = [
        asyncio.create_task(
            _delete_worker(bot, chat_id, queue, state, logger),
            name=f"media-purge-delete:{_key(chat_id)}:{index}",
        )
        for index in range(DELETE_WORKERS)
    ]
    ticker = None
    if status is not None:
        ticker = asyncio.create_task(
            _status_ticker(status, state, started_at),
            name=f"media-purge-status:{_key(chat_id)}",
        )

    producer = asyncio.create_task(
        _produce_filtered(bot, chat_id, category, queue, state,
                          protected, logger),
        name=f"media-purge-scan:{_key(chat_id)}",
    )
    reason = None
    cancelled = False
    scan_error = None
    try:
        try:
            await producer
        except asyncio.CancelledError:
            cancelled = True
            reason = "cancelled"
        except Exception as error:
            scan_error = error
            _log(logger, "log_error",
                 "MEDIA PURGE FILTER SCAN FAILED "
                 f"chat_id={chat_id} category={category.key} error={error!r}")

        # فیلتر سمت‌سرور چیزی برنگرداند (یا همان اول شکست خورد)؛ پیمایشِ
        # تاریخچه با تشخیصِ سمت کلاینت ادامه می‌یابد تا پاکسازی واقعاً انجام
        # شود. تا این لحظه هیچ شناسه‌ای در صف نرفته، پس تکراری پیش نمی‌آید.
        if not cancelled and not state["scanned"]:
            _log(
                logger, "log_info",
                "MEDIA PURGE HISTORY FALLBACK STARTED "
                f"chat_id={chat_id} category={category.key} "
                f"cause={'filter_error' if scan_error is not None else 'empty_filter'}",
            )
            state["fallback"] = True
            fallback = asyncio.create_task(
                _produce_history(bot, chat_id, category, queue, state,
                                 protected, logger),
                name=f"media-purge-history:{_key(chat_id)}",
            )
            try:
                await fallback
                scan_error = None
            except asyncio.CancelledError:
                cancelled = True
                reason = "cancelled"
                fallback.cancel()
            except Exception as error:
                scan_error = error
                _log(logger, "log_error",
                     "MEDIA PURGE HISTORY FALLBACK FAILED "
                     f"chat_id={chat_id} category={category.key} error={error!r}")

        if scan_error is not None and reason is None:
            reason = f"read_error:{scan_error.__class__.__name__}"

        if cancelled:
            producer.cancel()
            for task in worker_tasks:
                task.cancel()
        else:
            # همهٔ دسته‌های موجود در صف تمام شوند، سپس workerها متوقف شوند.
            await queue.join()
            for _ in worker_tasks:
                await queue.put(_STOP)

        worker_results = await asyncio.gather(*worker_tasks,
                                              return_exceptions=True)
        for worker_result in worker_results:
            if isinstance(worker_result, BaseException) and not isinstance(
                    worker_result, asyncio.CancelledError):
                reason = reason or (
                    f"delete_worker_error:{worker_result.__class__.__name__}"
                )
                _log(logger, "log_error",
                     "MEDIA PURGE WORKER CRASHED "
                     f"chat_id={chat_id} error={worker_result!r}")
    except asyncio.CancelledError:
        cancelled = True
        reason = "cancelled"
        producer.cancel()
        for task in worker_tasks:
            task.cancel()
        await asyncio.gather(producer, *worker_tasks, return_exceptions=True)
    except Exception as error:
        reason = reason or f"queue_error:{error.__class__.__name__}"
        _log(logger, "log_error",
             "MEDIA PURGE QUEUE FAILED "
             f"chat_id={chat_id} error={error!r}")
        producer.cancel()
        for task in worker_tasks:
            task.cancel()
        await asyncio.gather(producer, *worker_tasks, return_exceptions=True)
    finally:
        if cancelled or reason and state["queued"]:
            # در لغو/خطای صف، شناسه‌هایی که workerها نگه نداشته‌اند در
            # شمارندهٔ صف باقی نمی‌مانند و queue.join قبلاً منتظرشان نمی‌ماند.
            while True:
                try:
                    leftover = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if leftover is not _STOP:
                    state["queued"] = max(0, state["queued"] - len(leftover))
                queue.task_done()

        if ticker is not None:
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)

        elapsed = max(0.0, clock() - started_at)
        if state["failed"] and reason is None:
            reason = "delete_failed"
        if reason == "cancelled":
            final_state = "failed" if not state["deleted"] else "partial"
        elif reason is not None:
            final_state = "failed" if not state["deleted"] else "partial"
        elif state["failed"]:
            final_state = "partial"
        else:
            final_state = "done"

        if status is not None:
            try:
                await status.maybe_update(
                    state,
                    duration=elapsed,
                    final_state=final_state,
                    force=True,
                )
            except asyncio.CancelledError:
                cancelled = True
                reason = "cancelled"
            except Exception as error:
                _log(logger, "log_error",
                     "MEDIA PURGE FINAL STATUS FAILED "
                     f"chat_id={chat_id} error={error!r}")

        result = {
            "deleted": int(state["deleted"]),
            "failed": int(state["failed"]),
            "identified": int(state["identified"]),
            "scanned": int(state["scanned"]),
            "reason": reason,
            "elapsed": elapsed,
            "category": category.key,
            "filter": filter_for(category).__name__,
            "fallback": bool(state.get("fallback")),
        }
        _log(logger, "log_info",
             "MEDIA PURGE FINISHED "
             f"chat_id={chat_id} category={category.key} "
             f"deleted={result['deleted']} failed={result['failed']} "
             f"identified={result['identified']} scanned={result['scanned']} "
             f"elapsed_ms={int(elapsed * 1000)} reason={reason!r}")
        release(chat_id, state)

    if cancelled:
        raise asyncio.CancelledError()
    return result
