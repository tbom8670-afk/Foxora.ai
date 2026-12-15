# -*- coding: utf-8 -*-
"""🧬 «پاکسازی کامل» — هستهٔ حذفِ پیوستهٔ پیام‌های یک گروه.

این ماژول هیچ‌کار با صف‌های حذفِ موجود (``message_delete_queue``،
``fair_delete_queue``، «پاک عدد»، پاکسازیِ خودکار و …) ندارد: صفِ اختصاصیِ
خودش را دارد، قفلِ per-chat خودش را دارد و هر گروه کارگرِ مستقل خودش را.

قواعدِ واقعیِ API (بررسی‌شده روی splusthon 1.1.4):

* ``client.get_messages(entity, limit=n, max_id=…)`` → ``limit`` فقط ظرفیتِ
  هر *درخواست* است، پس با ``max_id`` صفحه‌به‌صفحه از جدید به قدیم می‌خوانیم
  و هیچ سقفی برای «تعداد کل» نداریم.
* ``client.delete_messages(entity, ids)`` یک RPC است؛ سقفِ امنِ دسته
  ``BATCH_SIZE = 100`` شناسه (همان عددی که پروژه برای «پاک عدد» استفاده
  می‌کند). بیشتر از این، سرور سروش درخواست را رد می‌کند.
* حذفِ شناسه‌ای که قبلاً حذف شده خطا نمی‌دهد (بی‌اثر است)، پس شمارندهٔ ما
  فقط «حذف‌های موفقِ RPC» را می‌شمارد.
* ``iter_messages`` هم دارد ولی یک‌بارمصرف است؛ برای ادامهٔ قابل‌کنترل
  (وضعیت‌گذاری بین دسته‌ها) از حلقهٔ ``max_id`` استفاده می‌کنیم.

نتیجه: پاکسازی هیچ سقفِ مصنوعی ندارد و تا وقتی صفحهٔ بعدی پیام دارد ادامه
می‌دهد؛ فقط اگر خودِ API دسترسی به بخشی از تاریخچه را ندهد (گروه‌هایی که
تاریخچه برای ربات مخفی است) همان‌جا با گزارشِ صریح تمام می‌شود.
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict

from modules.full_purge import texts, diagnostics

# ---------------------------------------------------------------------------
# ثابت‌های اجرایی
# ---------------------------------------------------------------------------
BATCH_SIZE = 100            # سقفِ شناسه در یک RPC حذف (سرور سروش)
PAGE_SIZE = 100             # ظرفیتِ هر درخواست خواندنِ تاریخچه
READ_PARALLEL = 2           # خواندنِ چند صفحه هم‌زمان (فقط بعد از صفحهٔ اول)
DELETE_PARALLEL = 4         # چند RPC حذف هم‌زمان برای همین گروه
IO_RPC_TIMEOUT = 75.0      # allow the SDK's built-in <=60s flood wait
RPC_TIMEOUT = 10.0          # سقفِ انتظار هر RPC
MAX_RETRY = 3               # تلاشِ مجدد برای خطاهای موقت
FLOOD_MAX_WAIT = 60.0       # FloodWaitهای کوتاه را صبر می‌کنیم، بلندتر را نه
STATUS_MIN_INTERVAL = 2.0   # کمترین فاصلهٔ دو ویرایشِ پیام وضعیت
STATUS_MIN_DELTA = 25       # کمترین رشدِ شمارنده برای ویرایشِ بعدی
MAX_STATUS_FAILURES = 3     # بعد از این تعداد، ویرایشِ وضعیت کنار گذاشته می‌شود
MAX_PAGES = 100000          # فقط برای جلوگیری از حلقهٔ بی‌نهایت در بدترین حالت
RETRY_ROUNDS = 3            # چند موجِ تلاشِ دوباره برای شناسه‌های ردشده
VERIFY_ROUNDS = 2           # چند بار پس از پایان، «ماندنِ چیزی» را تأیید می‌کنیم

#: قفل‌های مستقلِ هر گروه (Per-Chat Lock).
_ACTIVE: "OrderedDict[str, dict]" = OrderedDict()
_LOCK_MAX_ENTRIES = 512


def _key(chat_id):
    return str(chat_id)


def is_running(chat_id) -> bool:
    state = _ACTIVE.get(_key(chat_id))
    return bool(state and state.get("running"))


def active_chats():
    return [key for key, state in list(_ACTIVE.items()) if state.get("running")]


def _register(chat_id, state):
    key = _key(chat_id)
    _ACTIVE[key] = state
    _ACTIVE.move_to_end(key)
    while len(_ACTIVE) > _LOCK_MAX_ENTRIES:
        oldest_key, oldest = next(iter(_ACTIVE.items()))
        if oldest.get("running"):
            _ACTIVE.move_to_end(oldest_key)
            break
        _ACTIVE.popitem(last=False)


def _unregister(chat_id):
    _ACTIVE.pop(_key(chat_id), None)


def reset_all(chat_id=None):
    """آزادسازیِ state درون‌حافظه (تست/ری‌استارت)."""
    if chat_id is None:
        _ACTIVE.clear()
        return
    _ACTIVE.pop(_key(chat_id), None)


def flood_seconds(error):
    """اگر خطا FloodWait بود، ثانیهٔ انتظار را برمی‌گرداند؛ وگرنه ``None``."""
    name = error.__class__.__name__.lower()
    text = ""
    try:
        text = str(error).lower()
    except Exception:
        text = ""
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
    if isinstance(error, (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError)):
        return True
    name = error.__class__.__name__.lower()
    return any(marker in name for marker in ("timeout", "connection", "server", "internal"))


def _message_id(message):
    value = getattr(message, "id", None)
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _peer(bot, chat_id):
    """Use canonical group keys, never resolve a positive group ID as a user."""
    from modules.manage_features.peers import group_peer
    from modules.group_id import normalize_group_id
    from splusthon.tl import types
    peer = group_peer(bot, chat_id)
    if isinstance(peer, int):
        return peer  # canonical negative group fallback supplied by group_peer
    if isinstance(peer, (types.InputPeerChannel, types.InputChannel)):
        if str(peer.channel_id) == normalize_group_id(chat_id):
            return (peer if isinstance(peer, types.InputPeerChannel) else
                    types.InputPeerChannel(peer.channel_id, peer.access_hash))
    elif isinstance(peer, types.InputPeerChat):
        if peer.chat_id == abs(int(chat_id)):
            return peer
    raise ValueError("purge_group_peer_identity_mismatch")


async def _rpc(coro, *, label, chat_id, logger):
    """اجرای یک RPC با timeout؛ خطا را برمی‌گرداند به‌جای پرتاب."""
    try:
        return await asyncio.wait_for(
            coro, timeout=IO_RPC_TIMEOUT if label in {"get_messages", "delete_messages"}
            else RPC_TIMEOUT), None
    except asyncio.CancelledError:
        raise
    except Exception as error:
        diagnostics.record(label, error)
        if logger is not None:
            try:
                logger.log_error(
                    f"FULL PURGE RPC ERROR label={label} chat_id={chat_id} "
                    f"error={error!r}"
                )
            except Exception:
                pass
        return None, error


async def _fetch_page_once(bot, chat_id, *, max_id=0, page_size=PAGE_SIZE, logger=None):
    """یک صفحهٔ تاریخچه از جدید به قدیم (``id < max_id``).

    خروجی ``(ids, error)``؛ ``ids`` بدونِ تکرار و نزولی است. ``min_id`` برای
    صفحه‌بندی لازم نیست چون خودمان ``max_id`` را عقب می‌بریم.
    """
    peer = _peer(bot, chat_id)
    kwargs = {"limit": page_size}
    if max_id:
        kwargs["max_id"] = int(max_id)
    result, error = await _rpc(
        bot.client.get_messages(peer, **kwargs),
        label="get_messages", chat_id=chat_id, logger=logger,
    )
    if result is None or result is False:
        return [], error or RuntimeError("history_missing_response")
    rows = result if isinstance(result, (list, tuple)) else [result]
    ids = []
    for message in rows:
        if message is None:
            continue
        message_id = _message_id(message)
        if message_id and message_id > 0 and message_id not in ids:
            ids.append(message_id)
    ids.sort(reverse=True)
    if rows and not ids:
        return [], ValueError("history_invalid_response")
    if max_id and any(value >= max_id for value in ids):
        return [], ValueError("history_cursor_not_advancing")
    return ids, None


async def fetch_page(bot, chat_id, *, max_id=0, page_size=PAGE_SIZE, logger=None):
    # Retry the SAME cursor; never mistake a transient failure for end-of-history.
    for attempt in range(MAX_RETRY):
        ids, error = await _fetch_page_once(
            bot, chat_id, max_id=max_id, page_size=page_size, logger=logger)
        if error is None or not _is_transient(error) or attempt + 1 == MAX_RETRY:
            return ids, error
        wait = flood_seconds(error)
        if wait is not None and wait > FLOOD_MAX_WAIT:
            return ids, error
        await asyncio.sleep(wait + 0.5 if wait is not None
                            else min(2.0, 0.25 * (2 ** attempt)))
    return [], RuntimeError("history_retry_exhausted")


async def _delete_once(bot, chat_id, ids, logger=None):
    """یک تلاشِ حذف. خروجی ``(ok, error)``."""
    peer = _peer(bot, chat_id)
    result, error = await _rpc(
        bot.client.delete_messages(peer, list(ids)),
        label="delete_messages", chat_id=chat_id, logger=logger,
    )
    valid = bool(result)
    if isinstance(result, (list, tuple)):
        valid = bool(result) and all(bool(item) for item in result)
    if not valid and error is None:
        diagnostics.record('delete_messages', RuntimeError('missing_ack'))
    return valid and error is None, error


async def _delete_with_retry(bot, chat_id, ids, *, logger=None):
    """حذف با Retry/Backoff برای خطاهای موقت. ``(ok, error)``."""
    attempt = 1
    while attempt <= MAX_RETRY:
        ok, error = await _delete_once(bot, chat_id, ids, logger)
        if ok:
            return True, None
        wait = flood_seconds(error)
        if wait is not None:
            if wait <= FLOOD_MAX_WAIT and attempt < MAX_RETRY:
                await asyncio.sleep(wait + 0.5)
                attempt += 1
                continue
            return False, error
        if _is_transient(error) and attempt < MAX_RETRY:
            await asyncio.sleep(min(2.0, 0.25 * (2 ** (attempt - 1))))
            attempt += 1
            continue
        return False, error
    return False, None


def _blocking_error(error):
    """آیا این خطا یعنی «بعضی شناسه‌های همین دسته قابل حذف نیستند»؟

    سرور سروش کلِ batch را رد می‌کند اگر حتی یک شناسه مشکل داشته باشد
    (پیامِ سرویس، شناسهٔ ناشناخته، پیامِ سرویس‌های سیستمی…). برای همین باید
    دسته را نصف کرد تا فقط شناسهٔ خراب کنار گذاشته شود.
    """
    if error is None:
        return False
    if flood_seconds(error) is not None:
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
    ))


async def delete_batch(bot, chat_id, ids, *, logger=None, _depth=0):
    """حذفِ یک دسته با Retry، و در صورت رد شدن، تقسیم تا شناسهٔ خراب پیدا شود.

    خروجی ``(deleted_count, failed_ids)``. ``failed_ids`` فقط شناسه‌هایی است
    که **تک‌تک هم** رد شدند — نه کلِ دسته.
    """
    ids = [int(value) for value in ids if value]
    if not ids:
        return 0, []
    ok, error = await _delete_with_retry(bot, chat_id, ids, logger=logger)
    if ok:
        return len(ids), []

    if not _blocking_error(error) or len(ids) == 1 or _depth >= 8:
        if logger is not None:
            try:
                logger.log_error(
                    "FULL PURGE UNDELETABLE "
                    f"chat_id={chat_id} ids={ids[:10]} count={len(ids)} "
                    f"depth={_depth} error={error!r}"
                )
            except Exception:
                pass
        return 0, ids

    middle = len(ids) // 2
    deleted_a, failed_a = await delete_batch(
        bot, chat_id, ids[:middle], logger=logger, _depth=_depth + 1)
    deleted_b, failed_b = await delete_batch(
        bot, chat_id, ids[middle:], logger=logger, _depth=_depth + 1)
    return deleted_a + deleted_b, failed_a + failed_b


async def count_remaining(bot, chat_id, *, logger=None, max_pages=MAX_PAGES):
    """Verification must reach history end; read failure is never an empty result."""
    remaining = []
    max_id = 0
    for _ in range(max_pages):
        ids, error = await fetch_page(bot, chat_id, max_id=max_id, logger=logger)
        if error is not None:
            raise error
        if not ids:
            return remaining
        remaining.extend(ids)
        max_id = min(ids)
    raise RuntimeError("history_page_guard_reached")


class StatusEditor:
    """ویرایشِ هوشمندِ *همان* پیام وضعیت (بدونِ پیام جدید).

    ویرایش در تسکِ جدا انجام می‌شود و نتیجه‌اش هرگز مسیرِ حذف را قفل نمی‌کند؛
    اگر ویرایش شکست بخورد فقط لاگ می‌شود و پاکسازی ادامه می‌یابد.
    """

    def __init__(self, bot, chat_id, message, *, logger=None):
        self.bot = bot
        self.chat_id = chat_id
        self.message = message
        self.logger = logger
        self.last_text = None
        self.last_at = 0.0
        self.last_count = 0
        self.failures = 0
        self.edits = 0

    @property
    def available(self) -> bool:
        return self.message is not None and self.failures < MAX_STATUS_FAILURES

    async def maybe_update(self, *, deleted, duration, state="running",
                           remaining=None, total=None, lock_released=False,
                           force=False):
        if self.message is None or (not force and not self.available):
            return False
        now = time.monotonic()
        if not force:
            if now - self.last_at < STATUS_MIN_INTERVAL:
                return False
            if deleted - self.last_count < STATUS_MIN_DELTA:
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
                timeout=RPC_TIMEOUT,
            )
            if sent is None or sent is False:
                raise RuntimeError('status_missing_ack')
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.failures += 1
            if self.logger is not None:
                try:
                    self.logger.log_error(
                        "FULL PURGE STATUS EDIT FAILED "
                        f"chat_id={self.chat_id} failures={self.failures} "
                        f"error={error!r}"
                    )
                except Exception:
                    pass
            return False
        self.last_text = text
        self.last_at = now
        self.last_count = deleted
        self.edits += 1
        return True


# ---------------------------------------------------------------------------
# اجرای کاملِ یک گروه
# ---------------------------------------------------------------------------
async def run(bot, chat_id, *, status: StatusEditor | None = None,
              logger=None, clock=time.monotonic, on_lock=None,
              on_unlock=None, protect_ids=(), verify=True) -> dict:
    """پاکسازیِ کاملِ یک گروه تا آخرین پیامِ قابل‌حذف.

    * ``on_lock``/``on_unlock``: قلاب‌های قفل/بازکردن گروه (بدون وابستگی به
      لایهٔ مدیریتی، تا خالص و تست‌پذیر بماند).
    * ``protect_ids``: شناسه‌هایی که **هرگز** حذف نمی‌شوند (خودِ پیام وضعیت و
      پیام تأییدِ همین دستور). پیش از هر RPC فیلتر می‌شوند.
    * ``verify``: پس از پایان، یک بار دیگر تاریخچه خوانده می‌شود تا مطمئن
      شویم چیزی نمانده؛ اگر مانده بود، یک موجِ دیگر حذف می‌شود و گزارش
      نهایی فقط بر اساس واقعیت است.

    خروجی: ``deleted / scanned / pages / failed / unreachable / remaining /
    cancelled / reason / elapsed / lock_released``.
    """
    if is_running(chat_id):
        return {"deleted": 0, "reason": "already_running"}
    started = clock()
    state = {"running": True, "started_at": started, "deleted": 0}
    _register(chat_id, state)

    protected = {int(value) for value in (protect_ids or ()) if value}
    deleted = 0
    scanned = 0
    pages = 0
    cancelled = False
    reason = None
    locked = False
    pending = []
    undeliverable = set()
    remaining = []
    verified = False
    verifying = False

    async def publish(force=False, state_name="running", **extra):
        if status is None:
            return
        try:
            await status.maybe_update(
                deleted=deleted, duration=clock() - started, state=state_name,
                force=force, **extra,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            diagnostics.record('status', error)
            # A presentation error must not abort deletion or leak the active slot.
            pass

    async def sweep(max_id_start):
        """یک پیمایشِ کامل از جدید به قدیم. خروجی: ``(pages, max_id, error)``."""
        nonlocal deleted, scanned, pages
        max_id = max_id_start
        while pages < MAX_PAGES:
            ids, error = await fetch_page(
                bot, chat_id, max_id=max_id, logger=logger)
            if error is not None:
                return pages, max_id, error
            if not ids:
                return pages, max_id, None
            # Advance on RAW history, even if the entire page is our own status.
            max_id = min(ids)
            pages += 1
            ids = [value for value in ids if value not in protected]
            scanned += len(ids)

            batches = [ids[index:index + BATCH_SIZE]
                       for index in range(0, len(ids), BATCH_SIZE)]
            semaphore = asyncio.Semaphore(DELETE_PARALLEL)

            async def _worker(batch):
                nonlocal deleted
                async with semaphore:
                    ok, failed = await delete_batch(
                        bot, chat_id, batch, logger=logger)
                    deleted += ok
                    for value in failed or ():
                        if value in protected:
                            continue
                        pending.append(value)

            results = await asyncio.gather(*[_worker(batch) for batch in batches],
                                           return_exceptions=True)
            for batch, outcome in zip(batches, results):
                if isinstance(outcome, asyncio.CancelledError):
                    raise outcome
                if isinstance(outcome, BaseException):
                    diagnostics.record('delete_messages', outcome)
                    pending.extend(batch)
            state["deleted"] = deleted
            await publish(total=scanned, remaining=len(pending))
        return pages, max_id, RuntimeError("history_page_guard_reached")

    try:
        if on_lock is not None:
            locked = bool(await on_lock())
        await publish(force=True, state_name="locked")
        await publish(force=True)

        # ---- موجِ اول: از جدیدترین پیام تا قدیمی‌ترین ----
        _pages, last_max_id, error = await sweep(0)
        if error is not None and not scanned and not deleted:
            reason = "history_unavailable"

        # ---- تلاشِ دوباره برای شناسه‌هایی که رد شدند ----
        for _round in range(RETRY_ROUNDS):
            if not pending:
                break
            leftovers = [value for value in dict.fromkeys(pending)
                         if value not in protected]
            pending = []
            for start in range(0, len(leftovers), BATCH_SIZE):
                batch = leftovers[start:start + BATCH_SIZE]
                ok, failed = await delete_batch(bot, chat_id, batch,
                                                logger=logger)
                deleted += ok
                pending.extend(value for value in (failed or ())
                               if value not in protected)
            await publish(total=scanned, remaining=len(pending))

        undeliverable = set(pending)
        # ---- تأییدِ واقعی: چیزی مانده؟ ----
        if error is not None and reason is None:
            reason = f"read_error:{error.__class__.__name__}"
        if verify and not cancelled:
            verifying = True
            for _round in range(VERIFY_ROUNDS):
                remaining = await count_remaining(bot, chat_id, logger=logger)
                remaining = [value for value in remaining
                             if value not in protected]
                if not remaining:
                    break
                # هرچه مانده، یک بار دیگر (دسته‌ای) حذف می‌شود.
                for start in range(0, len(remaining), BATCH_SIZE):
                    batch = remaining[start:start + BATCH_SIZE]
                    ok, _failed = await delete_batch(bot, chat_id, batch,
                                                     logger=logger)
                    deleted += ok
                await publish(total=scanned + len(remaining),
                              remaining=len(remaining))
            remaining = await count_remaining(bot, chat_id, logger=logger)
            remaining = [value for value in remaining if value not in protected]
            undeliverable = set(remaining)
            verified = True
            verifying = False

        if error is not None and reason is None:
            reason = f"read_error:{error.__class__.__name__}"
    except asyncio.CancelledError:
        cancelled = True
        reason = "cancelled"
    except Exception as error:                       # noqa: BLE001
        diagnostics.record('job', error)
        prefix = 'verification_error' if verifying else 'error'
        reason = reason or f"{prefix}:{error.__class__.__name__}"
        if logger is not None:
            try:
                logger.log_error(
                    f"FULL PURGE CRASHED chat_id={chat_id} error={error!r}")
            except Exception:
                pass
    finally:
        elapsed = clock() - started
        released = False
        try:
            if locked and on_unlock is not None:
                try:
                    released = bool(await on_unlock())
                    if not released and reason is None:
                        reason = "unlock_failed"
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    diagnostics.record('unlock', error)
                    if reason is None:
                        reason = "unlock_failed"
            if cancelled or reason:
                final_state = "failed"
            elif undeliverable:
                final_state = "partial"
            else:
                final_state = "done"
            await publish(force=True, state_name=final_state,
                          remaining=len(undeliverable), lock_released=released)
        finally:
            state["running"] = False
            _unregister(chat_id)
        if logger is not None:
            try:
                logger.log_info(
                    "FULL PURGE RESULT "
                    f"chat_id={chat_id} deleted={deleted} scanned={scanned} "
                    f"pages={pages} undeliverable={len(undeliverable)} "
                    f"reason={reason!r} elapsed_ms={int(elapsed * 1000)}"
                )
            except Exception:
                pass

    return {
        "deleted": deleted,
        "scanned": scanned,
        "pages": pages,
        "failed": len(undeliverable),
        "unreachable": len(undeliverable),
        "remaining": len(undeliverable),
        "remaining_ids": sorted(undeliverable)[:20],
        "verified": verified,
        "cancelled": cancelled,
        "reason": reason,
        "elapsed": elapsed,
        "lock_released": released,
    }
