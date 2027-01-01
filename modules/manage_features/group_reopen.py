# -*- coding: utf-8 -*-
"""🌕 «بازگشایی گروه» — زمان‌بند مرکزیِ پایدار برای باز کردن خودکار گروه.

این قابلیت آینهٔ دقیقِ «خاموشی گروه» (``group_shutdown``) است، با این تفاوت که
در زمانِ تعیین‌شده گروه را **باز** می‌کند و فقط زمانی دست به کار می‌شود که گروه
واقعاً قفل باشد.

ویژگی‌های معماری (همان معماریِ اثبات‌شدهٔ خاموشی):

1. **دسترسی برای مالک سراسری، مالک ثبت‌شده و ادمین‌های همان گروه**.
   ادمین بومی گروه با استعلام نقش فعلی تأیید می‌شود و مالک/ادمینِ یک گروه هرگز
   به گروهِ دیگر دسترسی ندارد (منطقِ احراز هویت از ``group_shutdown`` بازاستفاده
   می‌شود تا هر دو قابلیت همیشه یکسان بمانند).
2. **زمان‌بند مرکزیِ پایدار (Single Central Scheduler)** مستقل از هندلر پیام‌ها:
   بدون تسک ``sleep`` جداگانه به ازای هر گروه، محاسبهٔ زمان با ساعت واقعی
   (Unix ``timestamp``) و اجرای هر گروه در صف مستقلِ خودش
   (``PerGroupQueue("group_reopen")``).
3. **درِ امنِ «فقط اگر واقعاً قفل باشد»**: قبل از هر کاری وضعیت واقعی
   ``default_banned_rights`` از سرور خوانده می‌شود.
   * اگر گروه باز باشد -> هیچ RPC ای زده نمی‌شود، وضعیت ``already_open`` ثبت
     می‌شود و پیام «❗ گروه شما در حال حاضر باز است» فرستاده می‌شود.
   * اگر گروه قفل باشد -> ``GroupActions.unlock_group`` (همان سیستم قفلِ ربات)
     فراخوانی و نتیجه از سرور راستی‌آزمایی می‌شود.
   همین بررسی پیش از ثبتِ زمان‌بندی هم انجام می‌شود؛ یعنی دستور روی گروهِ باز
   اصلاً زمان‌بندی نمی‌کند.
4. **پایداری و بازیابی کامل پس از ری‌استارت (``recover``)**:
   همهٔ زمان‌بندی‌ها در جدول SQLite ``group_reopen_schedules`` ذخیره می‌شوند و
   پس از راه‌اندازی مجدد، سررسیدهای گذشته بلافاصله اجرا می‌شوند.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from modules import admin_tools, runtime_db
from modules.group_actions import text_is_banned
from modules.group_id import CHANNEL_ID_OFFSET, normalize_group_id
from modules.manage_features import peers, texts
from modules.manage_features import group_shutdown as _shutdown
from modules.manage_features.queue import PerGroupQueue, QueueFull, reset_queue
from modules.manage_features.rpc import flood_seconds, is_transient

# ---------------------------------------------------------------------------
#  بازاستفادهٔ مستقیم از منطقِ مشترکِ «خاموشی گروه»
# ---------------------------------------------------------------------------
#: تجزیهٔ زمان، نرمال‌سازی متن، خطاهای دامنه و احراز هویت دقیقاً همان‌هایی است
#: که «خاموشی گروه» استفاده می‌کند؛ یک منبعِ واحد = رفتار یکسان و بدون واگرایی.
normalize_text = _shutdown.normalize_text
parse_duration_seconds = _shutdown.parse_duration_seconds
GroupShutdownError = _shutdown.GroupShutdownError
InvalidDurationError = _shutdown.InvalidDurationError
DurationTooLongError = _shutdown.DurationTooLongError
UnauthorizedOwnerError = _shutdown.UnauthorizedOwnerError
MIN_DURATION_SECONDS = _shutdown.MIN_DURATION_SECONDS
MAX_DURATION_SECONDS = _shutdown.MAX_DURATION_SECONDS
is_authorized_owner = _shutdown.is_authorized_owner
is_authorized = _shutdown.is_authorized


# ---------------------------------------------------------------------------
#  ثابت‌ها و وضعیت‌ها
# ---------------------------------------------------------------------------
STATUS_SCHEDULED = "scheduled"
STATUS_EXECUTING = "executing"
STATUS_RETRY_PENDING = "retry_pending"
STATUS_EXECUTED = "executed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

ACTIVE_STATUSES = frozenset({
    STATUS_SCHEDULED,
    STATUS_EXECUTING,
    STATUS_RETRY_PENDING,
})

OPEN_PENDING = "pending"
OPEN_OPENED = "opened"
OPEN_ALREADY_OPEN = "already_open"
OPEN_FAILED = "failed"

#: بیشینهٔ بازهٔ بیدار شدن حلقهٔ زمان‌بند مرکزی (ثانیه) برای دقت زیرثانیه.
MAX_SCHEDULER_TICK = 0.5
#: سقف تلاش مجدد برای خطاهای گذرای شبکه/FloodWait.
MAX_EXEC_RETRIES = 3
#: سقف زمانی هر فراخوانی RPC باز کردن گروه.
REOPEN_RPC_TIMEOUT = 25.0
#: سقف زمانی خواندن وضعیت قفل از سرور برای بررسیِ پیش از زمان‌بندی.
LOCK_CHECK_TIMEOUT = 15.0

#: صف اختصاصی اجرای بازگشایی به تفکیک هر گروه.
QUEUE = PerGroupQueue(
    "group_reopen",
    max_pending_per_key=8,
    max_pending_total=256,
    max_keys=256,
    task_timeout=120.0,
)


# ---------------------------------------------------------------------------
#  وضعیت زمان‌بند مرکزی
# ---------------------------------------------------------------------------
_STATE_LOCK = threading.RLock()
_READY_CONN_ID: Optional[int] = None
#: group_key -> dict رکورد زمان‌بندی فعال (scheduled / executing / retry_pending)
_ACTIVE_SCHEDULES: Dict[str, dict] = {}

_SCHEDULER_TASK: Optional[asyncio.Task] = None
_SCHEDULER_LOOP: Optional[asyncio.AbstractEventLoop] = None
_WAKE_EVENT: Optional[asyncio.Event] = None
_BOUND_BOT = None
_BOUND_LOGGER = None
_CLOCK_FN: Callable[[], float] = time.time

_SCHEMA = """
CREATE TABLE IF NOT EXISTS group_reopen_schedules (
    group_id TEXT PRIMARY KEY,
    raw_chat_id INTEGER NOT NULL,
    owner_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    duration_seconds INTEGER NOT NULL CHECK(duration_seconds > 0),
    duration_raw TEXT NOT NULL,
    reopen_ts REAL NOT NULL,
    schedule_id INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'scheduled',
    open_status TEXT NOT NULL DEFAULT 'pending',
    executed_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_ts REAL,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_group_reopen_status_ts
    ON group_reopen_schedules(status, reopen_ts);
"""


def _gkey(chat_id) -> str:
    return normalize_group_id(chat_id)


def _canonical_chat_id(chat_id) -> int:
    """شناسهٔ عددیِ منفیِ معتبر SPlusthon برای گروه/سوپرگروه."""
    raw_val = int(chat_id)
    if raw_val < 0:
        return raw_val
    short_id = int(normalize_group_id(chat_id))
    return -(CHANNEL_ID_OFFSET + abs(short_id))


def _row_to_dict(row) -> dict:
    return {
        "group_id": str(row["group_id"]),
        "raw_chat_id": int(row["raw_chat_id"]),
        "owner_id": str(row["owner_id"]),
        "created_at": float(row["created_at"]),
        "duration_seconds": int(row["duration_seconds"]),
        "duration_raw": str(row["duration_raw"]),
        "reopen_ts": float(row["reopen_ts"]),
        "schedule_id": int(row["schedule_id"]),
        "status": str(row["status"]),
        "open_status": str(row["open_status"]),
        "executed_at": (
            float(row["executed_at"]) if row["executed_at"] is not None else None
        ),
        "attempts": int(row["attempts"] or 0),
        "next_attempt_ts": (
            float(row["next_attempt_ts"])
            if row["next_attempt_ts"] is not None
            else None
        ),
        "last_error": row["last_error"],
    }


def _ensure_loaded(*, force: bool = False, reset_interrupted: bool = False) -> None:
    """ایجاد جدول در صورت نیاز و همگام‌سازی ایندکس زمان‌بندی‌های فعال."""
    global _READY_CONN_ID
    conn = runtime_db.connection()
    with _STATE_LOCK:
        if not force and not reset_interrupted and _READY_CONN_ID == id(conn):
            return
        with runtime_db._LOCK:
            conn.executescript(_SCHEMA)
            if reset_interrupted:
                conn.execute(
                    "UPDATE group_reopen_schedules SET status = ? WHERE status = ?",
                    (STATUS_SCHEDULED, STATUS_EXECUTING),
                )
            conn.commit()
            rows = conn.execute(
                """
                SELECT * FROM group_reopen_schedules
                WHERE status IN (?, ?, ?)
                """,
                (STATUS_SCHEDULED, STATUS_EXECUTING, STATUS_RETRY_PENDING),
            ).fetchall()
        _ACTIVE_SCHEDULES.clear()
        for row in rows:
            rec = _row_to_dict(row)
            _ACTIVE_SCHEDULES[rec["group_id"]] = rec
        _READY_CONN_ID = id(conn)


def _wake_scheduler() -> None:
    """بیدار کردن فوری حلقهٔ زمان‌بند مرکزی به‌صورت thread-safe / loop-safe."""
    ev = _WAKE_EVENT
    loop = _SCHEDULER_LOOP
    if ev is None or loop is None or loop.is_closed():
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        ev.set()
    else:
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass


def set_clock_for_tests(clock_fn: Optional[Callable[[], float]]) -> None:
    """تنظیم تابع ساعت برای تست‌های قطعی (در حالت عادی ``time.time``)."""
    global _CLOCK_FN
    _CLOCK_FN = clock_fn if callable(clock_fn) else time.time
    _wake_scheduler()


def now_timestamp() -> float:
    return float(_CLOCK_FN())


# ---------------------------------------------------------------------------
#  بررسی وضعیت واقعیِ قفل گروه (درِ «فقط اگر واقعاً قفل باشد»)
# ---------------------------------------------------------------------------
def _get_group_actions(bot, logger=None):
    return _shutdown._get_group_actions(bot, logger)


async def group_lock_state(bot, chat_id, *, logger=None) -> bool:
    """آیا گروه همین حالا برای اعضای عادی قفل است؟ (پاسخ مستقیم از سرور)

    این تابع عمداً از کشِ کوتاه‌مدتِ ``peers`` نمی‌خواند تا تصمیمِ «اصلاً کاری
    نکن» بر اساس وضعیتِ واقعی گرفته شود؛ نتیجه برای استفادهٔ بقیهٔ مسیرها در
    همان کش تازه می‌شود.
    """
    actions = _get_group_actions(bot, logger)
    peer = await asyncio.wait_for(
        actions._group_peer(chat_id), timeout=LOCK_CHECK_TIMEOUT
    )
    rights, _source = await asyncio.wait_for(
        actions._fetch_default_banned_rights(chat_id, peer),
        timeout=LOCK_CHECK_TIMEOUT,
    )
    locked = bool(text_is_banned(rights))
    peers.remember_lock_state(chat_id, locked)
    return locked


# ---------------------------------------------------------------------------
#  خواندن، ثبت و لغو زمان‌بندی در دیتابیس
# ---------------------------------------------------------------------------
def get_schedule(chat_id) -> Optional[dict]:
    """دریافت آخرین رکورد ذخیره‌شدهٔ گروه از دیتابیس (فعال یا پایان‌یافته)."""
    _ensure_loaded()
    gkey = _gkey(chat_id)
    with _STATE_LOCK:
        cached = _ACTIVE_SCHEDULES.get(gkey)
        if cached is not None:
            return dict(cached)
        conn = runtime_db.connection()
        with runtime_db._LOCK:
            row = conn.execute(
                "SELECT * FROM group_reopen_schedules WHERE group_id = ?",
                (gkey,),
            ).fetchone()
    return _row_to_dict(row) if row is not None else None


def get_active_schedule(chat_id) -> Optional[dict]:
    """دریافت زمان‌بندی فعال گروه در حافظه (O(1))."""
    _ensure_loaded()
    gkey = _gkey(chat_id)
    with _STATE_LOCK:
        rec = _ACTIVE_SCHEDULES.get(gkey)
        return dict(rec) if rec is not None else None


def list_active_schedules() -> List[dict]:
    _ensure_loaded()
    with _STATE_LOCK:
        return [dict(rec) for rec in _ACTIVE_SCHEDULES.values()]


async def schedule_reopen(
    bot,
    chat_id,
    owner_id,
    duration_raw: str,
    *,
    duration_seconds: Optional[int] = None,
    created_at: Optional[float] = None,
    logger=None,
    actor=None,
    resolved_chat=None,
) -> dict:
    """ثبت یا جایگزینی اتمیک زمان‌بندی بازگشایی توسط مدیر مجاز همان گروه."""
    if not await is_authorized(
        bot, chat_id, owner_id, actor=actor, resolved_chat=resolved_chat
    ):
        raise UnauthorizedOwnerError("actor is not an authorized group manager")

    secs = (
        int(duration_seconds)
        if duration_seconds is not None
        else parse_duration_seconds(duration_raw)
    )
    if secs < MIN_DURATION_SECONDS:
        raise InvalidDurationError("non_positive")
    if secs > MAX_DURATION_SECONDS:
        raise DurationTooLongError(secs, MAX_DURATION_SECONDS)

    _ensure_loaded()
    gkey = _gkey(chat_id)
    raw_cid = _canonical_chat_id(chat_id)
    start_ts = float(now_timestamp() if created_at is None else created_at)
    target_ts = start_ts + float(secs)
    clean_raw = normalize_text(duration_raw) or f"{secs}s"

    with _STATE_LOCK:
        with runtime_db.transaction(immediate=True) as conn:
            prev = conn.execute(
                "SELECT schedule_id FROM group_reopen_schedules WHERE group_id = ?",
                (gkey,),
            ).fetchone()
            next_schedule_id = (int(prev["schedule_id"]) + 1) if prev is not None else 1
            conn.execute(
                """
                INSERT INTO group_reopen_schedules (
                    group_id, raw_chat_id, owner_id, created_at,
                    duration_seconds, duration_raw, reopen_ts,
                    schedule_id, status, open_status,
                    executed_at, attempts, next_attempt_ts, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, NULL, NULL)
                ON CONFLICT(group_id) DO UPDATE SET
                    raw_chat_id = excluded.raw_chat_id,
                    owner_id = excluded.owner_id,
                    created_at = excluded.created_at,
                    duration_seconds = excluded.duration_seconds,
                    duration_raw = excluded.duration_raw,
                    reopen_ts = excluded.reopen_ts,
                    schedule_id = excluded.schedule_id,
                    status = excluded.status,
                    open_status = excluded.open_status,
                    executed_at = NULL,
                    attempts = 0,
                    next_attempt_ts = NULL,
                    last_error = NULL
                """,
                (
                    gkey,
                    raw_cid,
                    str(int(owner_id)),
                    start_ts,
                    secs,
                    clean_raw,
                    target_ts,
                    next_schedule_id,
                    STATUS_SCHEDULED,
                    OPEN_PENDING,
                ),
            )
            row = conn.execute(
                "SELECT * FROM group_reopen_schedules WHERE group_id = ?",
                (gkey,),
            ).fetchone()
        rec = _row_to_dict(row)
        _ACTIVE_SCHEDULES[gkey] = rec

    if logger and hasattr(logger, "log_info"):
        logger.log_info(
            f"[GROUP_REOPEN] زمان‌بندی ثبت شد chat={raw_cid} owner={owner_id} "
            f"duration={secs}s reopen_ts={target_ts:.3f} "
            f"schedule_id={rec['schedule_id']}"
        )

    ensure_scheduler(bot, logger=logger or getattr(bot, "logger", None))
    _wake_scheduler()
    return dict(rec)


async def cancel_reopen_for_user(
    bot, chat_id, user_id, *, actor=None, resolved_chat=None, logger=None
):
    """Authorize a cancellation, including a freshly verified native admin."""
    if not await is_authorized(
        bot, chat_id, user_id, actor=actor, resolved_chat=resolved_chat
    ):
        raise UnauthorizedOwnerError("actor is not an authorized group manager")
    return cancel_reopen(chat_id, logger=logger)


def cancel_reopen(chat_id, *, owner_id=None, logger=None) -> bool:
    """لغو زمان‌بندی فعال گروه (با بررسی مدیر ثبت‌شده در صورت ارسال ``owner_id``)."""
    if owner_id is not None and not is_authorized_owner(owner_id, chat_id):
        raise UnauthorizedOwnerError("actor is not an authorized group manager")

    _ensure_loaded()
    gkey = _gkey(chat_id)
    with _STATE_LOCK:
        with runtime_db.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT * FROM group_reopen_schedules WHERE group_id = ?",
                (gkey,),
            ).fetchone()
            if row is None or str(row["status"]) not in ACTIVE_STATUSES:
                _ACTIVE_SCHEDULES.pop(gkey, None)
                return False
            new_sid = int(row["schedule_id"]) + 1
            conn.execute(
                """
                UPDATE group_reopen_schedules
                SET status = ?, schedule_id = ?, next_attempt_ts = NULL
                WHERE group_id = ?
                """,
                (STATUS_CANCELLED, new_sid, gkey),
            )
        _ACTIVE_SCHEDULES.pop(gkey, None)

    _wake_scheduler()
    if logger and hasattr(logger, "log_info"):
        logger.log_info(f"[GROUP_REOPEN] زمان‌بندی لغو شد group={gkey}")
    return True


# ---------------------------------------------------------------------------
#  اجرای بازگشایی خودکار گروه
# ---------------------------------------------------------------------------
def _is_permanent_lock_error(exc: BaseException) -> bool:
    return _shutdown._is_permanent_lock_error(exc)


async def _send_group_notification(
    bot,
    chat_id: int,
    peer,
    text: str,
    entities: list,
    logger=None,
) -> bool:
    """ارسال پیام اعلان بازگشایی در گروه با حفظ دقیق formatting_entities."""
    client = getattr(bot, "client", None)
    if client is None or not hasattr(client, "send_message"):
        return False
    target = peer if peer is not None else chat_id
    for attempt in range(2):
        try:
            await asyncio.wait_for(
                client.send_message(
                    target,
                    text,
                    formatting_entities=list(entities) if entities else None,
                ),
                timeout=15.0,
            )
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            wait_s = flood_seconds(exc)
            if attempt == 0 and wait_s is not None and 0 < wait_s <= 5.0:
                await asyncio.sleep(float(wait_s))
                continue
            if logger and hasattr(logger, "log_error"):
                logger.log_error(
                    f"[GROUP_REOPEN] خطا در ارسال اعلان بازگشایی chat={chat_id}: {exc!r}"
                )
            return False
    return False


async def _execute_group_reopen(
    bot,
    gkey: str,
    expected_schedule_id: int,
    logger=None,
) -> dict:
    """اجرای واقعی بازگشایی یک گروه داخل کارگر اختصاصیِ همان گروه.

    مراحل:
    1. بازخوانی رکورد و اطمینان از معتبر بودن ``schedule_id`` (جلوگیری قطعی از
       اجرای تکراری).
    2. بررسی وضعیت فعلی قفل گروه مستقیماً از سرور.
    3. اگر گروه باز است -> هیچ RPC ای انجام نمی‌شود؛ وضعیت ``already_open``
       ثبت و پیام «❗ گروه شما در حال حاضر باز است» فرستاده می‌شود.
    4. اگر گروه قفل است -> بازگشایی واقعی با ``GroupActions.unlock_group``
       (حفظ سایر دسترسی‌ها) + ثبت ``opened`` + پیام
       ``texts.group_reopen_executed()``.
    """
    log = logger or getattr(bot, "logger", None)

    with _STATE_LOCK:
        conn = runtime_db.connection()
        with runtime_db._LOCK:
            row = conn.execute(
                "SELECT * FROM group_reopen_schedules WHERE group_id = ?",
                (gkey,),
            ).fetchone()
        if row is None:
            _ACTIVE_SCHEDULES.pop(gkey, None)
            return {"ok": False, "reason": "missing"}
        rec = _row_to_dict(row)
        if (
            rec["schedule_id"] != int(expected_schedule_id)
            or rec["status"] in {STATUS_EXECUTED, STATUS_CANCELLED, STATUS_FAILED}
        ):
            return {"ok": False, "reason": "stale_or_completed"}

    raw_chat_id = rec["raw_chat_id"]
    actions = _get_group_actions(bot, log)
    peer = None

    try:
        peer = await asyncio.wait_for(
            actions._group_peer(raw_chat_id),
            timeout=REOPEN_RPC_TIMEOUT,
        )
        current_rights, rights_source = await asyncio.wait_for(
            actions._fetch_default_banned_rights(raw_chat_id, peer),
            timeout=REOPEN_RPC_TIMEOUT,
        )
        is_locked = bool(text_is_banned(current_rights))

        # درِ امن: اگر گروه واقعاً قفل نیست، هیچ RPC ای زده نمی‌شود.
        if not is_locked:
            peers.remember_lock_state(raw_chat_id, False)
            exec_ts = now_timestamp()
            with _STATE_LOCK:
                with runtime_db.transaction(immediate=True) as conn:
                    cur = conn.execute(
                        """
                        UPDATE group_reopen_schedules
                        SET status = ?, open_status = ?, executed_at = ?,
                            next_attempt_ts = NULL, last_error = NULL
                        WHERE group_id = ? AND schedule_id = ? AND status != ?
                        """,
                        (
                            STATUS_EXECUTED,
                            OPEN_ALREADY_OPEN,
                            exec_ts,
                            gkey,
                            int(expected_schedule_id),
                            STATUS_EXECUTED,
                        ),
                    )
                    committed = cur.rowcount > 0
                _ACTIVE_SCHEDULES.pop(gkey, None)

            if committed:
                if log and hasattr(log, "log_info"):
                    log.log_info(
                        f"[GROUP_REOPEN] گروه از قبل باز بود (بدون هیچ عملیاتی) "
                        f"chat={raw_chat_id} source={rights_source} "
                        f"schedule_id={expected_schedule_id}"
                    )
                msg_text, msg_entities = texts.group_reopen_already_open()
                await _send_group_notification(
                    bot, raw_chat_id, peer, msg_text, msg_entities, log
                )
            return {"ok": True, "open_status": OPEN_ALREADY_OPEN}

        # گروه قفل است -> بازگشایی واقعی از طریق همان سیستم GroupActions ربات
        await asyncio.wait_for(
            actions.unlock_group(raw_chat_id),
            timeout=REOPEN_RPC_TIMEOUT,
        )
        peers.remember_lock_state(raw_chat_id, False)

        exec_ts = now_timestamp()
        with _STATE_LOCK:
            with runtime_db.transaction(immediate=True) as conn:
                cur = conn.execute(
                    """
                    UPDATE group_reopen_schedules
                    SET status = ?, open_status = ?, executed_at = ?,
                        next_attempt_ts = NULL, last_error = NULL
                    WHERE group_id = ? AND schedule_id = ? AND status != ?
                    """,
                    (
                        STATUS_EXECUTED,
                        OPEN_OPENED,
                        exec_ts,
                        gkey,
                        int(expected_schedule_id),
                        STATUS_EXECUTED,
                    ),
                )
                committed = cur.rowcount > 0
            _ACTIVE_SCHEDULES.pop(gkey, None)

        if not committed:
            return {"ok": False, "reason": "superseded"}

        try:
            admin_tools.log_action(
                raw_chat_id,
                {"id": int(rec["owner_id"]), "first_name": "مدیر گروه"},
                "بازگشایی خودکار زمان‌بندی‌شده گروه",
            )
        except Exception:  # noqa: BLE001
            pass

        msg_text, msg_entities = texts.group_reopen_executed()
        await _send_group_notification(
            bot, raw_chat_id, peer, msg_text, msg_entities, log
        )

        if log and hasattr(log, "log_info"):
            log.log_info(
                f"[GROUP_REOPEN] بازگشایی خودکار با موفقیت اجرا شد "
                f"chat={raw_chat_id} schedule_id={expected_schedule_id}"
            )
        return {"ok": True, "open_status": OPEN_OPENED}

    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        err_text = f"{type(exc).__name__}: {exc}"
        attempts = int(rec.get("attempts") or 0) + 1
        permanent = _is_permanent_lock_error(exc)
        wait_s = flood_seconds(exc)
        transient = (not permanent) and (
            wait_s is not None
            or is_transient(exc)
            or isinstance(exc, asyncio.TimeoutError)
        )

        if transient and attempts < MAX_EXEC_RETRIES:
            retry_delay = (
                float(wait_s)
                if (wait_s is not None and wait_s > 0)
                else min(15.0, 2.0 ** attempts)
            )
            next_ts = now_timestamp() + retry_delay
            with _STATE_LOCK:
                with runtime_db.transaction(immediate=True) as conn:
                    conn.execute(
                        """
                        UPDATE group_reopen_schedules
                        SET status = ?, attempts = ?, next_attempt_ts = ?, last_error = ?
                        WHERE group_id = ? AND schedule_id = ?
                        """,
                        (
                            STATUS_RETRY_PENDING,
                            attempts,
                            next_ts,
                            err_text,
                            gkey,
                            int(expected_schedule_id),
                        ),
                    )
                    row = conn.execute(
                        "SELECT * FROM group_reopen_schedules WHERE group_id = ?",
                        (gkey,),
                    ).fetchone()
                if row is not None and str(row["status"]) in ACTIVE_STATUSES:
                    _ACTIVE_SCHEDULES[gkey] = _row_to_dict(row)
            _wake_scheduler()
            if log and hasattr(log, "log_error"):
                log.log_error(
                    f"[GROUP_REOPEN] خطای موقت در بازگشایی خودکار chat={raw_chat_id} "
                    f"(تلاش {attempts}/{MAX_EXEC_RETRIES}، تلاش بعدی تا "
                    f"{retry_delay:.1f}s): {err_text}"
                )
            return {"ok": False, "reason": "retry_scheduled", "error": err_text}

        with _STATE_LOCK:
            with runtime_db.transaction(immediate=True) as conn:
                conn.execute(
                    """
                    UPDATE group_reopen_schedules
                    SET status = ?, open_status = ?, attempts = ?,
                        next_attempt_ts = NULL, last_error = ?
                    WHERE group_id = ? AND schedule_id = ?
                    """,
                    (
                        STATUS_FAILED,
                        OPEN_FAILED,
                        attempts,
                        err_text,
                        gkey,
                        int(expected_schedule_id),
                    ),
                )
            _ACTIVE_SCHEDULES.pop(gkey, None)

        if log and hasattr(log, "log_error"):
            log.log_error(
                f"[GROUP_REOPEN] بازگشایی واقعی گروه توسط API ممکن نشد "
                f"chat={raw_chat_id}: {err_text}"
            )
        template = texts.group_reopen_optional_template(
            "api_error", chat_id=raw_chat_id, error=err_text
        )
        if template:
            text, entities = (
                template if isinstance(template, tuple) else (str(template), [])
            )
            await _send_group_notification(
                bot, raw_chat_id, peer, text, entities, log
            )
        return {"ok": False, "reason": "api_failed", "error": err_text}


# ---------------------------------------------------------------------------
#  حلقهٔ زمان‌بند مرکزی پایدار (Single Central Scheduler)
# ---------------------------------------------------------------------------
def _collect_due_and_next_wake(
    now_ts: float,
) -> Tuple[List[Tuple[str, int]], Optional[float]]:
    """استخراج اتمیک سررسیدها و محاسبهٔ نزدیک‌ترین سررسید بعدی."""
    due: List[Tuple[str, int]] = []
    earliest_next: Optional[float] = None

    with _STATE_LOCK:
        for gkey, rec in list(_ACTIVE_SCHEDULES.items()):
            st = rec.get("status")
            if st == STATUS_EXECUTING:
                continue
            due_ts = (
                rec["next_attempt_ts"]
                if (
                    st == STATUS_RETRY_PENDING
                    and rec.get("next_attempt_ts") is not None
                )
                else rec["reopen_ts"]
            )
            if now_ts >= float(due_ts):
                sid = int(rec["schedule_id"])
                with runtime_db.transaction(immediate=True) as conn:
                    cur = conn.execute(
                        """
                        UPDATE group_reopen_schedules
                        SET status = ?
                        WHERE group_id = ? AND schedule_id = ? AND status IN (?, ?)
                        """,
                        (
                            STATUS_EXECUTING,
                            gkey,
                            sid,
                            STATUS_SCHEDULED,
                            STATUS_RETRY_PENDING,
                        ),
                    )
                    if cur.rowcount > 0:
                        rec["status"] = STATUS_EXECUTING
                        due.append((gkey, sid))
            else:
                if earliest_next is None or float(due_ts) < earliest_next:
                    earliest_next = float(due_ts)

    return due, earliest_next


def _consume_queue_result(future) -> None:
    # زمان‌بند مرکزی عمداً منتظر کارگر گروه‌ها نمی‌ماند؛ استثناها همین‌جا
    # مصرف می‌شوند تا «Future exception was never retrieved» رخ ندهد.
    if not future.cancelled():
        future.exception()


async def _queue_execution_failed(bot, gkey, schedule_id, error, logger=None):
    """ثبت خطاهای بیرونیِ کارگر (مثلاً تایم‌اوت صف) تا رکورد در EXECUTING نماند."""
    log = logger or getattr(bot, "logger", None)
    err_text = f"{type(error).__name__}: {error}"
    with _STATE_LOCK:
        with runtime_db.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT * FROM group_reopen_schedules WHERE group_id = ?",
                (gkey,),
            ).fetchone()
            if (
                row is None
                or int(row["schedule_id"]) != int(schedule_id)
                or row["status"] != STATUS_EXECUTING
            ):
                return
            rec = _row_to_dict(row)
            attempts = rec["attempts"] + 1
            wait_s = flood_seconds(error)
            transient = not _is_permanent_lock_error(error) and (
                wait_s is not None
                or is_transient(error)
                or isinstance(error, asyncio.TimeoutError)
            )
            retry = transient and attempts < MAX_EXEC_RETRIES
            delay = (
                float(wait_s)
                if wait_s is not None and wait_s > 0
                else min(15.0, 2.0 ** attempts)
            )
            status = STATUS_RETRY_PENDING if retry else STATUS_FAILED
            next_ts = now_timestamp() + delay if retry else None
            conn.execute(
                """UPDATE group_reopen_schedules
                   SET status=?, attempts=?, next_attempt_ts=?, last_error=?, open_status=?
                   WHERE group_id=? AND schedule_id=? AND status=?""",
                (
                    status,
                    attempts,
                    next_ts,
                    err_text,
                    rec["open_status"] if retry else OPEN_FAILED,
                    gkey,
                    int(schedule_id),
                    STATUS_EXECUTING,
                ),
            )
            row = conn.execute(
                "SELECT * FROM group_reopen_schedules WHERE group_id=?",
                (gkey,),
            ).fetchone()
        if retry:
            _ACTIVE_SCHEDULES[gkey] = _row_to_dict(row)
        else:
            _ACTIVE_SCHEDULES.pop(gkey, None)
    _wake_scheduler()
    if log and hasattr(log, "log_error"):
        log.log_error(
            f"[GROUP_REOPEN] QUEUE EXECUTION FAILED group={gkey} "
            f"schedule_id={schedule_id} attempts={attempts}/{MAX_EXEC_RETRIES} "
            f"status={status} error={err_text}"
        )
    if not retry:
        template = texts.group_reopen_optional_template(
            "api_error", chat_id=rec["raw_chat_id"], error=err_text
        )
        if template:
            text, entities = (
                template if isinstance(template, tuple) else (str(template), [])
            )
            await _send_group_notification(
                bot, rec["raw_chat_id"], None, text, entities, log
            )


async def run_due_once(bot=None, logger=None) -> int:
    """بررسی فوری همهٔ سررسیدها و ارسال به صف اختصاصی گروه‌ها."""
    active_bot = bot if bot is not None else _BOUND_BOT
    active_log = logger if logger is not None else _BOUND_LOGGER
    if active_bot is None:
        return 0

    _ensure_loaded()
    due_items, _ = _collect_due_and_next_wake(now_timestamp())
    dispatched = 0
    futures = []

    for gkey, sid in due_items:
        try:
            fut = await QUEUE.submit(
                gkey,
                lambda gk=gkey, s=sid: _execute_group_reopen(
                    active_bot, gk, s, logger=active_log
                ),
                dedupe_key=f"reopen:{sid}",
                logger=active_log,
                error_callback=lambda error, gk=gkey, s=sid: _queue_execution_failed(
                    active_bot, gk, s, error, active_log
                ),
            )
            fut.add_done_callback(_consume_queue_result)
            futures.append(fut)
            dispatched += 1
        except QueueFull as q_exc:
            if "duplicate" not in str(q_exc).lower():
                with _STATE_LOCK:
                    with runtime_db.transaction(immediate=True) as conn:
                        conn.execute(
                            """
                            UPDATE group_reopen_schedules
                            SET status = ?
                            WHERE group_id = ? AND schedule_id = ? AND status = ?
                            """,
                            (STATUS_SCHEDULED, gkey, sid, STATUS_EXECUTING),
                        )
                    if (
                        gkey in _ACTIVE_SCHEDULES
                        and _ACTIVE_SCHEDULES[gkey]["schedule_id"] == sid
                    ):
                        _ACTIVE_SCHEDULES[gkey]["status"] = STATUS_SCHEDULED
                if active_log and hasattr(active_log, "log_error"):
                    active_log.log_error(
                        f"[GROUP_REOPEN] صف بازگشایی موقتاً پر است group={gkey}: {q_exc}"
                    )

    if futures:
        await asyncio.gather(*futures, return_exceptions=True)
    return dispatched


async def _central_scheduler_loop() -> None:
    """حلقهٔ واحد زمان‌بند مرکزی: بدون sleep طولانی و مستقل از ترافیک پیام‌ها."""
    global _WAKE_EVENT
    while True:
        try:
            bot = _BOUND_BOT
            logger = _BOUND_LOGGER
            if bot is not None:
                _ensure_loaded()
                due_items, earliest_next = _collect_due_and_next_wake(now_timestamp())
                for gkey, sid in due_items:
                    try:
                        future = await QUEUE.submit(
                            gkey,
                            lambda gk=gkey, s=sid, b=bot, lg=logger: _execute_group_reopen(
                                b, gk, s, logger=lg
                            ),
                            dedupe_key=f"reopen:{sid}",
                            logger=logger,
                            error_callback=lambda error, gk=gkey, s=sid, b=bot, lg=logger: _queue_execution_failed(
                                b, gk, s, error, lg
                            ),
                        )
                        future.add_done_callback(_consume_queue_result)
                    except QueueFull as q_exc:
                        if "duplicate" not in str(q_exc).lower():
                            with _STATE_LOCK:
                                with runtime_db.transaction(immediate=True) as conn:
                                    conn.execute(
                                        """
                                        UPDATE group_reopen_schedules
                                        SET status = ?
                                        WHERE group_id = ? AND schedule_id = ? AND status = ?
                                        """,
                                        (STATUS_SCHEDULED, gkey, sid, STATUS_EXECUTING),
                                    )
                                if (
                                    gkey in _ACTIVE_SCHEDULES
                                    and _ACTIVE_SCHEDULES[gkey]["schedule_id"] == sid
                                ):
                                    _ACTIVE_SCHEDULES[gkey]["status"] = STATUS_SCHEDULED
            else:
                earliest_next = None

            ev = _WAKE_EVENT
            if ev is None:
                ev = _WAKE_EVENT = asyncio.Event()
            ev.clear()

            with _STATE_LOCK:
                now_ts = now_timestamp()
                immediate = any(
                    rec.get("status") in {STATUS_SCHEDULED, STATUS_RETRY_PENDING}
                    and now_ts
                    >= float(
                        rec["next_attempt_ts"]
                        if (
                            rec.get("status") == STATUS_RETRY_PENDING
                            and rec.get("next_attempt_ts") is not None
                        )
                        else rec["reopen_ts"]
                    )
                    for rec in _ACTIVE_SCHEDULES.values()
                )
            if immediate and bot is not None:
                continue

            if earliest_next is None:
                wait_timeout = MAX_SCHEDULER_TICK
            else:
                remaining = earliest_next - now_timestamp()
                wait_timeout = max(0.01, min(remaining, MAX_SCHEDULER_TICK))

            try:
                await asyncio.wait_for(ev.wait(), timeout=wait_timeout)
            except asyncio.TimeoutError:
                pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if _BOUND_LOGGER and hasattr(_BOUND_LOGGER, "log_error"):
                _BOUND_LOGGER.log_error(
                    f"[GROUP_REOPEN] خطا در حلقهٔ زمان‌بند مرکزی: {exc!r}"
                )
            await asyncio.sleep(0.25)


def ensure_scheduler(bot, logger=None) -> Optional[asyncio.Task]:
    """اطمینان از فعال بودن تک‌تسک زمان‌بند مرکزی روی حلقهٔ رویداد جاری."""
    global _BOUND_BOT, _BOUND_LOGGER, _SCHEDULER_TASK, _SCHEDULER_LOOP, _WAKE_EVENT
    _BOUND_BOT = bot
    if logger is not None:
        _BOUND_LOGGER = logger
    elif getattr(bot, "logger", None) is not None:
        _BOUND_LOGGER = bot.logger

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    if (
        _SCHEDULER_TASK is not None
        and not _SCHEDULER_TASK.done()
        and _SCHEDULER_LOOP is loop
    ):
        _wake_scheduler()
        return _SCHEDULER_TASK

    _SCHEDULER_LOOP = loop
    _WAKE_EVENT = asyncio.Event()
    _SCHEDULER_TASK = loop.create_task(
        _central_scheduler_loop(),
        name="foxora-group-reopen-scheduler",
    )
    return _SCHEDULER_TASK


async def stop_scheduler() -> None:
    """توقف تمیز زمان‌بند مرکزی و انتظار برای تخلیهٔ صف."""
    global _SCHEDULER_TASK, _SCHEDULER_LOOP, _WAKE_EVENT
    task = _SCHEDULER_TASK
    _SCHEDULER_TASK = None
    _SCHEDULER_LOOP = None
    _WAKE_EVENT = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    await QUEUE.drain(timeout=5.0)


def recover(bot, logger=None) -> dict:
    """بازیابی زمان‌بندی‌های فعال از دیتابیس پس از ری‌استارت."""
    _ensure_loaded(force=True, reset_interrupted=True)
    now_ts = now_timestamp()
    active_count = 0
    overdue_count = 0

    with _STATE_LOCK:
        for rec in _ACTIVE_SCHEDULES.values():
            active_count += 1
            if now_ts >= float(rec["reopen_ts"]):
                overdue_count += 1

    ensure_scheduler(bot, logger=logger)
    _wake_scheduler()

    log = logger or getattr(bot, "logger", None)
    if log and hasattr(log, "log_info") and active_count > 0:
        log.log_info(
            "[GROUP_REOPEN] بازیابی پس از ری‌استارت: "
            f"active={active_count}, overdue={overdue_count}"
        )
    return {"active": active_count, "overdue": overdue_count}


def reset_runtime_caches() -> None:
    """پاک‌سازی کش‌های حافظه و بازنشانی صف (ویژهٔ شبیه‌سازی ری‌استارت)."""
    global _READY_CONN_ID, _SCHEDULER_TASK, _SCHEDULER_LOOP, _WAKE_EVENT
    global _BOUND_BOT, _BOUND_LOGGER
    if _SCHEDULER_TASK is not None and not _SCHEDULER_TASK.done():
        _SCHEDULER_TASK.cancel()
    _SCHEDULER_TASK = None
    _SCHEDULER_LOOP = None
    _WAKE_EVENT = None
    _BOUND_BOT = None
    _BOUND_LOGGER = None
    with _STATE_LOCK:
        _ACTIVE_SCHEDULES.clear()
        _READY_CONN_ID = None
    reset_queue(QUEUE)
