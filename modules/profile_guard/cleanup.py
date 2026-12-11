"""🧹 حذفِ خودکارِ پیام‌های هشدارِ «ضد کانال و بیوگرافی» پس از ۶۰ ثانیه.

این مسیر **مستقل** از سرویسِ عمومیِ ``modules/notice_cleanup`` است: بعضی
گروه‌ها/نسخه‌ها پیامِ ثبت‌شده در آن سرویس را پاک نمی‌کنند، پس این قابلیت
تایمر و کارگرِ خودش را دارد و پیام را با همان روشی پاک می‌کند که حذفِ
پیامِ متخلف در همین بسته انجام می‌شود:

    ``bot.client.delete_messages(chat_id, [message_id])``

ویژگی‌ها:

* زمان‌بندی در حافظه + ردیفِ پایدار روی دیسک (ری‌استارت ⇒ حذف از دست نمی‌رود).
* تلاشِ دوباره (۳ بار، ۳ ثانیه فاصله) و بعد رها کردنِ ردیف.
* هیچ await در مسیر پیام نیست؛ فقط یک ``asyncio.Task`` سبک ساخته می‌شود.
* سقفِ ۵۰۰ ردیف و حذفِ ردیف‌های خیلی کهنه (۶ ساعت) تا فایل باد نکند.

فایل: ``~/.{INSTANCE}/config/profile_guard_cleanup.json``
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Optional

from modules.atomic_write import write_json
from modules.runtime_paths import runtime_config_file

FILE = runtime_config_file("profile_guard_cleanup.json")

DEFAULT_TTL_SECONDS = 60
MAX_ROWS = 500
RETRIES = 3
RETRY_DELAY = 3.0
#: ردیفی که بیشتر از این مدت گذشته، دیگر تلاش نمی‌شود (شناسهٔ کهنه).
STALE_SECONDS = 6 * 3600


def ttl_seconds() -> int:
    """مهلتِ پاک‌سازی (پیش‌فرض ۶۰ ثانیه)."""
    try:
        return max(5, min(86400, int(str(
            os.getenv("PROFILE_GUARD_NOTICE_TTL", DEFAULT_TTL_SECONDS)
        ).strip())))
    except (TypeError, ValueError):
        return DEFAULT_TTL_SECONDS


def _log(bot, message: str, *, error: bool = False) -> None:
    logger = getattr(bot, "logger", None)
    try:
        (logger.log_error if error else logger.log_info)(
            f"PROFILE GUARD CLEANUP {message}"
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# شناسهٔ پیام از نتیجهٔ ارسال
# ---------------------------------------------------------------------------
def message_id_of(sent) -> Optional[int]:
    """شناسهٔ پیام از خروجیِ ``send_message``/``reply`` (یا ``None``)."""
    try:
        from modules.notice_cleanup import extract_sent_id
        found = extract_sent_id(sent)
        if found:
            return int(found)
    except Exception:
        pass
    for attr in ("id", "message_id"):
        value = getattr(sent, attr, None)
        if isinstance(value, int) and value > 0:
            return value
    return None


# ---------------------------------------------------------------------------
# ردیف‌های پایدار
# ---------------------------------------------------------------------------
def _load() -> list[dict]:
    try:
        import json
        with open(FILE, "r", encoding="utf-8") as stream:
            raw = json.load(stream)
        rows = raw.get("rows") if isinstance(raw, dict) else raw
        return [dict(row) for row in (rows or []) if isinstance(row, dict)]
    except Exception:
        return []


def _save(rows: list[dict]) -> None:
    now = time.time()
    clean = [row for row in rows
             if float(row.get("due") or 0) + STALE_SECONDS >= now]
    clean = clean[-MAX_ROWS:]
    try:
        write_json(FILE, {"version": 1, "rows": clean}, indent=2)
    except Exception:
        pass


def _forget(chat_id, message_id=None, text=None) -> None:
    rows = []
    for row in _load():
        same_chat = str(row.get("chat_id")) == str(chat_id)
        same_id = message_id and str(row.get("message_id")) == str(message_id)
        same_text = text and _same_text(row.get("text"), text)
        if same_chat and (same_id or same_text):
            continue
        rows.append(row)
    _save(rows)


# ---------------------------------------------------------------------------
# کارِ حذف
# ---------------------------------------------------------------------------
def _chat_target(bot, chat_id):
    """peerِ گروهِ مقصد (اگر ربات بتواند بسازد) وگرنه شناسهٔ خام."""
    try:
        from modules.manage_features import peers
        target = peers.group_peer(bot, chat_id)
        if target is not None:
            return target
    except Exception:
        pass
    return chat_id


def _targets(bot, chat_id):
    """Only group-safe peers; positive storage IDs resolve as users in SPlusthon."""
    peer = _chat_target(bot, chat_id)
    try:
        if isinstance(peer, int) and peer > 0:
            from modules.manage_features.peers import CHANNEL_ID_OFFSET
            peer = -(CHANNEL_ID_OFFSET + peer)
    except (TypeError, ValueError):
        pass
    return [peer] if peer is not None else []


def _same_text(left, right) -> bool:
    if left is None or right is None:
        return False
    return str(left).strip() == str(right).strip()


#: پنجره‌های تاریخچه برای پیدا‌کردنِ پیام وقتی شناسه نداریم. اول پنجرهٔ کوچک
#: (ارزان)، بعد پنجرهٔ بزرگ‌تر: در گروه‌های شلوغ کارت تا ۶۰ ثانیه بعد از ۲۰
#: پیامِ آخر بیرون می‌افتد و همین باعث می‌شد حذف انجام نشود.
LOCATE_LIMITS = (20, 50, 100)
HISTORY_TIMEOUT_SECONDS = 8.0


async def _locate_by_text_unlocked(bot, chat_id, text) -> Optional[int]:
    """پیامِ خودِ ربات را در انتهای همین گروه پیدا می‌کند (وقتی شناسه نداریم)."""
    client = getattr(bot, "client", None)
    if client is None or not text:
        return None
    wanted = str(text).strip()
    last_error = None
    for limit in LOCATE_LIMITS:
        for target in _targets(bot, chat_id)[:2]:
            try:
                history = await client.get_messages(target, limit=limit)
            except Exception as error:  # noqa: BLE001
                last_error = error
                continue
            # ``get_messages`` در بعضی نسخه‌ها یک ``Message`` تنها می‌دهد.
            if history is None:
                continue
            if not isinstance(history, (list, tuple)):
                history = [history]
            for message in history:
                body = (getattr(message, "message", None)
                        or getattr(message, "text", None))
                if not _same_text(body, wanted):
                    continue
                found = getattr(message, "id", None)
                if isinstance(found, int) and found > 0:
                    _resolved[_resolved_key(chat_id, text)] = found
                    while len(_resolved) > MAX_ROWS:
                        _resolved.pop(next(iter(_resolved)))
                    return found
    if last_error is not None:
        _log(bot, f"history lookup failed chat_id={chat_id} "
                  f"error={type(last_error).__name__}: "
                  f"{str(last_error)[:120]}", error=True)
    return None


async def _locate_by_text(bot, chat_id, text) -> Optional[int]:
    # Legacy text-only rows can number in the hundreds after a restart. Keep
    # at most one history scan active, and bound admission + network time.
    lock = getattr(bot, "_profile_cleanup_lookup_lock", None)
    if lock is None:
        lock = bot._profile_cleanup_lookup_lock = asyncio.Lock()
    async with lock:
        from modules.outgoing_sender import DISPATCH_ACTIVE_VAR, _SEND_PRIORITY
        from modules.rpc_governor import _INTERACTIVE_ADMIN
        dispatch = DISPATCH_ACTIVE_VAR.set(False)
        priority = _SEND_PRIORITY.set(2)
        interactive = _INTERACTIVE_ADMIN.set(False)
        try:
            async with asyncio.timeout(HISTORY_TIMEOUT_SECONDS):
                return await _locate_by_text_unlocked(bot, chat_id, text)
        except TimeoutError:
            _log(bot, "history lookup deadline reached", error=True)
            return None
        finally:
            _INTERACTIVE_ADMIN.reset(interactive)
            _SEND_PRIORITY.reset(priority)
            DISPATCH_ACTIVE_VAR.reset(dispatch)


async def _delete_now(bot, chat_id, message_id=None, text=None) -> bool:
    """حذفِ پیام — همهٔ شکل‌های مقصد/شناسه امتحان می‌شود و خطا کامل لاگ می‌شود."""
    client = getattr(bot, "client", None)
    if client is None:
        return False
    target_id = message_id or await _locate_by_text(bot, chat_id, text)
    if not target_id:
        _log(bot, f"no message id chat_id={chat_id} "
                  f"text={'yes' if text else 'no'}", error=True)
        return False
    errors = []
    for target in _targets(bot, chat_id):
        try:
            await client.delete_messages(target, [int(target_id)])
            return True
        except Exception as error:  # noqa: BLE001
            # پیام از قبل پاک شده باشد ⇒ خطا نیست.
            name = type(error).__name__.lower()
            raw = str(error).lower()
            if "notfound" in name or "message_ids_empty" in raw:
                return True
            errors.append(f"{type(target).__name__}:{type(error).__name__}:"
                          f"{str(error)[:80]}")
    _log(bot, f"delete failed chat_id={chat_id} id={target_id} "
              f"tries={len(errors)} errors={' | '.join(errors)[:300]}",
         error=True)
    return False


#: شناسه‌هایی که همین حالا پیدا شده‌اند (تا مسیرِ حذف دوباره تاریخچه نخواند).
_resolved: dict = {}


def _resolved_key(chat_id, text) -> tuple:
    return (str(chat_id), str(text or "").strip())


async def _delete_after(bot, chat_id, message_id=None, delay: float = 0.0,
                        text=None) -> None:
    if delay > 0:
        await asyncio.sleep(delay)
    target_id = message_id or _resolved.get(_resolved_key(chat_id, text))
    for attempt in range(1, RETRIES + 1):
        if await _delete_now(bot, chat_id, target_id, text):
            _forget(chat_id, target_id, text)
            _log(bot, f"deleted chat_id={chat_id} "
                      f"id={target_id or '(by text)'} attempt={attempt}")
            return
        if target_id is None:
            target_id = _resolved.get(_resolved_key(chat_id, text))
        if attempt < RETRIES:
            await asyncio.sleep(RETRY_DELAY)
    # ردیف را نگه می‌داریم تا جاروی دوره‌ای (``sweep_loop``) دوباره تلاش کند؛
    # فقط اگر واقعاً متن هم نداشته باشیم رها می‌شود.
    if text:
        _log(bot, f"retry later chat_id={chat_id} "
                  f"id={target_id} (sweeper will try again)", error=True)
        return
    _forget(chat_id, target_id, text)
    _log(bot, f"gave up chat_id={chat_id} id={target_id} text=no", error=True)


# ---------------------------------------------------------------------------
# جاروی دوره‌ای — تضمینِ آخر
# ---------------------------------------------------------------------------
SWEEP_INTERVAL = 20.0
#: جارو فقط ردیف‌هایی را می‌گیرد که از موعدشان این‌قدر گذشته باشد؛ وگرنه
#: هم‌زمان با تایمرِ اصلی همان پیام را دوباره حذف می‌کرد.
SWEEP_GRACE = 25.0
_sweeper_task = None


MAX_ACTIVE_CLEANUPS = 4


def _pending_tasks(bot):
    tasks = getattr(bot, "_profile_cleanup_tasks", None)
    if tasks is None:
        tasks = bot._profile_cleanup_tasks = {}
    for key, task in list(tasks.items()):
        if task.done():
            tasks.pop(key, None)
    return tasks


def _start_cleanup(bot, chat_id, message_id, delay, text):
    tasks = _pending_tasks(bot)
    key = (str(chat_id), str(message_id)) if message_id else _resolved_key(chat_id, text)
    if key in tasks:
        return tasks[key]
    if len(tasks) >= MAX_ACTIVE_CLEANUPS:
        return None  # durable row remains; sequential sweeper will process it
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(_delete_after(bot, chat_id, message_id, delay, text))
    tasks[key] = task
    return task


async def sweep(bot) -> int:
    """ردیف‌های سررسیده‌ای که پاک نشده‌اند را دوباره حذف می‌کند."""
    rows = _load()
    if not rows:
        return 0
    now = time.time()
    deleted = 0
    attempted = 0
    for row in list(rows):
        try:
            due = float(row.get("due") or 0)
        except (TypeError, ValueError):
            continue
        if due + SWEEP_GRACE > now:
            continue
        try:
            chat_id = int(row.get("chat_id"))
        except (TypeError, ValueError):
            continue
        try:
            message_id = int(row.get("message_id") or 0) or None
        except (TypeError, ValueError):
            message_id = None
        text = row.get("text")
        if not message_id and not text:
            _forget(chat_id, None, None)
            continue
        key = ((str(chat_id), str(message_id)) if message_id
               else _resolved_key(chat_id, text))
        if key in _pending_tasks(bot):
            continue
        if attempted >= MAX_ACTIVE_CLEANUPS:
            break
        attempted += 1
        if await _delete_now(bot, chat_id, message_id, text):
            _forget(chat_id, message_id, text)
            deleted += 1
        else:
            current = _load()
            if row in current:
                current.remove(row)
                current.append(row)
                _save(current)
    return deleted


async def sweep_loop(bot, logger=None, interval: float = SWEEP_INTERVAL) -> None:
    """حلقهٔ جارو: هر ۲۰ ثانیه ردیف‌های جامانده را پاک می‌کند."""
    _log(bot, f"notice sweeper started interval={interval:g}s")
    while True:
        try:
            count = await sweep(bot)
            if count:
                _log(bot, f"swept pending notices count={count}")
        except asyncio.CancelledError:  # pragma: no cover
            raise
        except Exception as error:  # noqa: BLE001
            _log(bot, f"sweep failed error={type(error).__name__}: "
                      f"{str(error)[:120]}", error=True)
        await asyncio.sleep(interval)


def start_sweeper(bot) -> None:
    """جارو را یک‌بار (و فقط یک‌بار) برای این پروسه بالا می‌آورد."""
    global _sweeper_task
    if _sweeper_task is not None and not _sweeper_task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    try:
        _sweeper_task = loop.create_task(sweep_loop(bot))
    except Exception:
        _sweeper_task = None


def schedule(bot, chat_id, sent, *, ttl: Optional[float] = None,
             text: Optional[str] = None) -> Optional["asyncio.Task"]:
    """پیامِ هشدار را برای حذف پس از ``ttl`` (پیش‌فرض ۶۰ ثانیه) ثبت می‌کند.

    فراخوان باید نتیجهٔ واقعی ارسال را بدهد، نه نتیجهٔ پذیرش در صف.
    ردیف‌های قدیمیِ بدون شناسه با جست‌وجوی محدود در زمان حذف بازیابی می‌شوند؛
    برای هر پیام، جست‌وجوی موازیِ جداگانه ایجاد نمی‌شود.

    بدون await؛ یک تسکِ سبک برمی‌گرداند (برای تست) یا ``None``.
    """
    if chat_id is None:
        return None
    message_id = message_id_of(sent)
    if not message_id and not text:
        _log(bot, f"cannot schedule: no message id and no text "
                  f"(sent_type={type(sent).__name__})", error=True)
        return None
    delay = float(ttl_seconds() if ttl is None else ttl)
    _log(bot, f"scheduled chat_id={chat_id} "
              f"id={message_id or '(by text)'} ttl={delay:g}s")
    try:
        rows = _load()
        rows.append({"chat_id": int(chat_id), "message_id": int(message_id or 0),
                     "text": (str(text)[:400] if text else None),
                     "due": time.time() + delay})
        _save(rows)
    except Exception:
        pass
    start_sweeper(bot)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:                      # خارج از لوپ (تست/استارتاپ)
        return None
    return _start_cleanup(bot, chat_id, message_id, delay, text)


def recover(bot, logger=None) -> int:
    """پس از ری‌استارت، ردیف‌های باقی‌مانده را دوباره زمان‌بندی می‌کند."""
    rows = _load()
    # 🔎 نشانگرِ زنده‌بودنِ همین مسیر در استارتاپ (برای عیب‌یابی از روی لاگ)
    _log(bot, f"ready ttl={ttl_seconds()}s pending={len(rows)}")
    start_sweeper(bot)
    if not rows:
        return 0
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    now = time.time()
    started = 0
    for row in rows:
        try:
            chat_id = int(row.get("chat_id"))
        except (TypeError, ValueError):
            continue
        try:
            message_id = int(row.get("message_id") or 0) or None
        except (TypeError, ValueError):
            message_id = None
        due = float(row.get("due") or 0)
        if due + STALE_SECONDS < now:
            continue
        task = _start_cleanup(bot, chat_id, message_id,
                              max(0.0, due - now), row.get("text"))
        if task is not None:
            started += 1
    _log(bot, f"scheduled after restart count={started} total={len(rows)}")
    return started


__all__ = ["FILE", "DEFAULT_TTL_SECONDS", "ttl_seconds", "message_id_of",
           "schedule", "recover", "sweep", "sweep_loop", "start_sweeper",
           "LOCATE_LIMITS"]
