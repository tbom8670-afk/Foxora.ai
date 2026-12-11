"""Fair bot-level admission control for SPlusthon application RPCs.

SPlusthon uses one shared WebSocket/sender for sends, deletes, moderation and
entity/history reads.  Per-chat queues keep handlers isolated, but without a
connection-wide budget dozens of independent chats can still create a large
``_pending_state`` at once.  ``RpcGovernor`` applies backpressure immediately
before the active low-level ``client._call`` and never drops a request/result.

The governor deliberately sits *outside* the per-request RPC timeout:
time spent waiting for admission is reported separately and does not consume
network response time. A permit is released by the caller's ``finally`` on
success, error, timeout or cancellation.  Retry/FloodWait sleeps performed by
our queues happen after ``_call`` has returned/raised and therefore hold no
permit.
"""

import asyncio
import contextvars
from contextlib import contextmanager
import os
import time
from collections import defaultdict, deque
from dataclasses import dataclass

try:
    from modules.group_id import normalize_group_id
except ImportError:  # pragma: no cover - standalone compatibility
    def normalize_group_id(value):
        try:
            return str(int(value))
        except Exception:
            return str(value)


_INTERACTIVE_ADMIN = contextvars.ContextVar("interactive_admin_rpc", default=False)
_INTERACTIVE_READS = frozenset({
    "GetFullChannelRequest", "GetFullChatRequest", "GetChannelsRequest",
    "GetChatsRequest", "GetExportedChatInvitesRequest", "GetFileRequest",
    "SaveFilePartRequest", "SaveBigFilePartRequest",
})


@contextmanager
def interactive_admin():
    """Use only after validating this group's owner; never for background scans."""
    token = _INTERACTIVE_ADMIN.set(True)
    try:
        yield
    finally:
        _INTERACTIVE_ADMIN.reset(token)


def clear_interactive_admin():
    _INTERACTIVE_ADMIN.set(False)


P0_CRITICAL = 0
P1_DELETE = 1
P2_SEND = 2
P3_HEAVY = 3

_PRIORITY_LABELS = {
    P0_CRITICAL: "P0",
    P1_DELETE: "P1",
    P2_SEND: "P2",
    P3_HEAVY: "P3",
}

# Native role checks and synchronization requests must remain responsive.
_CRITICAL_REQUESTS = frozenset({
    "EditChatAboutRequest",
    "EditTitleRequest",
    "EditChatTitleRequest",
    "EditPhotoRequest",
    "EditChatPhotoRequest",
    "ToggleParticipantsHiddenRequest",
    "SetChatAvailableReactionsRequest",
    "ExportChatInviteRequest",
    "EditBannedRequest",
    "EditAdminRequest",
    "EditChatDefaultBannedRightsRequest",
    "DeleteChatUserRequest",
    "GetParticipantRequest",
    "GetStateRequest",
    "GetDifferenceRequest",
    "GetChannelDifferenceRequest",
    "GetConfigRequest",
    "PingRequest",
    "DestroySessionRequest",
    "ExportAuthorizationRequest",
    "ImportAuthorizationRequest",
})
_DELETE_REQUESTS = frozenset({
    "DeleteMessagesRequest",
    "DeleteHistoryRequest",
})
_SEND_REQUESTS = frozenset({
    "SendMessageRequest",
    "SendMediaRequest",
    "SendMultiMediaRequest",
    "ForwardMessagesRequest",
    "SendInlineBotResultRequest",
    "SaveFilePartRequest",
    "SaveBigFilePartRequest",
})
_HEAVY_REQUESTS = frozenset({
    "GetHistoryRequest",
    "GetMessagesRequest",
    "GetFullChannelRequest",
    "GetFullChatRequest",
    "GetChannelsRequest",
    "GetChatsRequest",
    "GetUsersRequest",
    # 📄 خواندنِ پروفایل (GetFullUserRequest) قبلاً با باکتِ «other» و سقفِ
    # send_limit=1 می‌رفت؛ یعنی یک خواندنِ پروفایل می‌توانست جای «ارسال پیام»
    # را بگیرد (لاگ: RPC GOVERNOR WAIT GetFullUserRequest wait_ms=412.7 و بعد
    # ERROR PERF WARNING stage=RECEIVE elapsed_ms=1218.02). حالا در لِینِ
    # heavy است و با send/notice قاطی نمی‌شود.
    "GetFullUserRequest",
})

# 🔁 «نظرسنجی» (polling) فهرست اعضا: همان اولویتِ پایینِ heavy، ولی باکتِ
# مستقل تا با خواندن‌های سنگینِ تاریخچه/کانال سهمیهٔ مشترک نداشته باشد
# (لاگ: ۱۳ فراخوانیِ GetParticipants با bucket=heavy که باکت را اشباع کرد).
_POLL_REQUESTS = frozenset({"GetParticipantsRequest"})
# Username resolution can touch the network and is particularly prone to
# hanging when a username is stale/unreachable. Keep it in its own lane so a
# stuck ResolveUsernameRequest cannot head-block a different P3 bucket.
_RESOLVE_REQUESTS = frozenset({"ResolveUsernameRequest"})


@dataclass(frozen=True)
class RpcAdmission:
    priority: int
    bucket: str
    request_name: str
    chat_key: str


@dataclass
class _Waiter:
    priority: int
    bucket: str
    request_name: str
    chat_key: str
    future: object
    enqueued_at: float
    sequence: int
    admitted: bool = False
    owner_task: object = None


@dataclass
class _Holder:
    request_name: str
    bucket: str
    chat_key: str
    priority: int
    acquired_at: float
    sequence: int
    watch: object = None
    watchdog: object = None
    owner_task: object = None
    watchdog_after: float = 0.0
    watchdog_expired: bool = False
    permit: object = None


KEEPALIVE_REQUESTS = frozenset({
    "PingRequest",
    "PingDelayDisconnectRequest",
    "MsgsAck",
    "HttpWait",
    "Pong",
})
GOVERNOR_BLOCKED_MS = 500.0

# 🛡️ Lookups that decide whether a user is breaking the rules (bio link,
# profile guard).  They keep bucket=heavy (same timeout, same P3 label) but get
# their own single lane, so an unrelated read (history, group info, member
# list) can no longer make a violation check wait.
_GUARD_REQUESTS = frozenset({"GetFullUserRequest"})


def is_guard_request(request_name):
    return str(request_name or "") in _GUARD_REQUESTS


class RpcOverloadError(RuntimeError):
    """A disposable low-priority RPC was rejected before it could backlog."""


class RpcAdmissionTimeoutError(asyncio.TimeoutError):
    """An application request expired while waiting for a governor permit."""


class RpcPermit:
    """One governor admission. ``release`` is idempotent."""

    __slots__ = (
        "_governor", "priority", "bucket", "shadow", "released", "holder",
    )

    def __init__(self, governor, priority, bucket, *, shadow=False, holder=None):
        self._governor = governor
        self.priority = int(priority)
        self.bucket = str(bucket)
        self.shadow = bool(shadow)
        self.released = False
        self.holder = holder

    def release(self):
        if self.released:
            return False
        self.released = True
        self._governor._release(self.priority, self.bucket, holder=self.holder)
        return True

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb):
        self.release()


def _env_bool(name, default):
    value = os.getenv(name)
    if value is None or not str(value).strip():
        return bool(default)
    return str(value).strip().lower() not in {"0", "false", "no", "off"}


def _env_int(name, default, minimum=1, maximum=None):
    try:
        value = max(int(minimum), int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        value = int(default)
    return min(maximum, value) if maximum is not None else value


def _env_float(name, default, minimum=0.0):
    try:
        return max(float(minimum), float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return float(default)


def _unwrap_requests(request):
    """Yield real TL requests through list/Invoke wrappers without mutation."""
    pending = deque([request])
    seen = set()
    while pending:
        current = pending.popleft()
        if current is None:
            continue
        if isinstance(current, (list, tuple)):
            pending.extend(current)
            continue
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)
        inner = getattr(current, "query", None)
        if inner is not None:
            pending.appendleft(inner)
            continue
        yield current


def is_keepalive_request(request):
    names = [type(item).__name__ for item in _unwrap_requests(request)]
    if not names:
        names = [type(request).__name__]
    return bool(set(names).intersection(KEEPALIVE_REQUESTS))


def _request_chat(request):
    for current in _unwrap_requests(request):
        for attr in ("peer", "channel", "entity", "chat_id"):
            value = getattr(current, attr, None)
            if value is None:
                continue
            for nested in ("channel_id", "chat_id", "user_id", "id"):
                found = getattr(value, nested, None)
                if found is not None:
                    return found
            if isinstance(value, (int, str)):
                return value
    return None


def _stable_chat_key(value):
    if value is None:
        return "global"
    try:
        return normalize_group_id(value)
    except Exception:
        try:
            return str(value)
        except Exception:
            return "global"


# ---------------------------------------------------------------------------
# 🚦 رجیستری Governor فعال + هوک FloodWait
# ---------------------------------------------------------------------------
# ``rpc_resilience`` بیرونی‌ترین لایه است و FloodWait را همان‌جا می‌بیند؛ برای
# اینکه حالتِ auto بتواند خودش را محافظه‌کار کند، فقط کافی است Governor فعال
# را اینجا ثبت کنیم و از آن لایه خبر بدهیم.
_ACTIVE_GOVERNOR = [None]

_DELETE_REQUEST_HINTS = (
    "deletemessages", "deletechannelmessages", "deletehistory",
    "deleteparticipanthistory", "deletephonenumber",
)


def register_active(governor):
    """ثبت Governor فعال پروسه (برای هوکِ FloodWait)."""
    _ACTIVE_GOVERNOR[0] = governor
    return governor


def active_governor():
    return _ACTIVE_GOVERNOR[0]


def bucket_for_request_name(request_name):
    """نگاشتِ سریعِ نام درخواست به باکت (بدون ساختن شیء درخواست)."""
    name = str(request_name or "").replace("_", "").lower()
    for hint in _DELETE_REQUEST_HINTS:
        if hint in name:
            return "delete"
    return "send"


def note_flood_wait(request_name=None, bucket=None, seconds=0.0):
    """لایهٔ بیرونی وقتی FloodWait دید اینجا خبر می‌دهد."""
    governor = _ACTIVE_GOVERNOR[0]
    if governor is None:
        return False
    target = bucket or bucket_for_request_name(request_name)
    try:
        governor.note_flood_wait(target, seconds=seconds)
        return True
    except Exception:
        return False


#: 🧪 پیشنهاد (پیش‌فرض = رفتارِ فعلی): GetParticipantRequest یک خواندنِ
#: تک‌کاربره است و اگر در باکتِ ``poll`` برود، دو اسلاتِ ``critical`` را
#: نمی‌تواند ۸ تا ۲۰ ثانیه اشغال کند. با ``BOT_RPC_GET_PARTICIPANT_BUCKET=poll``
#: فعال می‌شود؛ پیش‌فرض ``critical`` یعنی رفتارِ قبلی دست‌نخورده.
_POLL_BUCKET_CACHE = [None, False]


def _get_participant_in_poll() -> bool:
    """آیا GetParticipantRequest در باکتِ poll برود؟ (خواندنِ تنبلِ env)"""
    raw = os.getenv("BOT_RPC_GET_PARTICIPANT_BUCKET", "critical").strip().lower()
    if _POLL_BUCKET_CACHE[0] != raw:
        _POLL_BUCKET_CACHE[0] = raw
        _POLL_BUCKET_CACHE[1] = (raw == "poll")
    return _POLL_BUCKET_CACHE[1]


def classify_request(request, *, urgent_send=False, critical_context=False,
                     channel="main"):
    """Classify a SPlusthon TL request using names stable across versions.

    ``channel="notice"`` puts cosmetic auto-notices in their own bucket: they
    are still sends on the same socket, but they can no longer consume the
    (single) ordinary ``send`` slot that user-facing replies need.
    """
    names = [type(item).__name__ for item in _unwrap_requests(request)]
    if not names:
        names = [type(request).__name__]

    name_set = set(names)
    if _get_participant_in_poll() and "GetParticipantRequest" in name_set:
        # خواندنِ تک‌کاربره در لِینِ poll (سقفِ جدا، پایین‌ترین اولویت).
        return RpcAdmission(
            priority=P3_HEAVY,
            bucket="poll",
            request_name="+".join(names[:3]),
            chat_key=_stable_chat_key(_request_chat(request)),
        )
    interactive = _INTERACTIVE_ADMIN.get() and channel != "notice"
    urgent_send = urgent_send or interactive
    if interactive and name_set.intersection(_INTERACTIVE_READS):
        priority, bucket = P0_CRITICAL, "critical"
    elif name_set.intersection(_CRITICAL_REQUESTS):
        priority, bucket = P0_CRITICAL, "critical"
    elif name_set.intersection(_DELETE_REQUESTS):
        # Even a manual/admin delete stays P1. Queue workers inherit the
        # context in which they were created; allowing that inherited context
        # to turn a long deletion wave into P0 would defeat the reserved slots.
        priority, bucket = P1_DELETE, "delete"
    elif name_set.intersection(_SEND_REQUESTS):
        # Command/admin text replies share P1 with deletion work, but are
        # selected first with a bounded burst so a delete wave cannot hold up
        # an essential reply and continuous replies cannot starve deletes.
        # Cosmetic notices and media/file sends stay in their original lanes.
        urgent_text = (
            urgent_send
            and channel != "notice"
            and "SendMessageRequest" in name_set
        )
        if urgent_text:
            priority, bucket = P1_DELETE, "urgent_send"
        else:
            priority = P2_SEND
            bucket = "notice" if channel == "notice" else "send"
    # Name lookup has its own bounded lane and timeout: it should not occupy
    # the generic heavy-read slot or block another request in the same class.
    elif name_set.intersection(_RESOLVE_REQUESTS):
        priority, bucket = P3_HEAVY, "resolve"
    # فهرستِ اعضا (polling) لِینِ جدا با سقفِ جدا دارد؛ پایین‌ترین اولویت است
    # و هنگامِ بودنِ delete/notice/send در صف، شروع نمی‌شود (پایین‌تر:
    # ``_urgent_waiting``).
    elif name_set.intersection(_POLL_REQUESTS):
        priority, bucket = P3_HEAVY, "poll"
    # Reads are never promoted by a command's dispatch context.  A native
    # admin lookup (GetParticipants/GetFullChannel) is expensive and was
    # filling every P0 slot ahead of the actual mute/ban RPC.
    elif name_set.intersection(_HEAVY_REQUESTS) or any(
        name.startswith(("Get", "Search")) for name in names
    ):
        priority, bucket = P3_HEAVY, "heavy"
    elif critical_context:
        priority, bucket = P0_CRITICAL, "critical"
    else:
        # Unknown application calls are limited by the combined noncritical
        # budget, but do not inherit the strict heavy-read cap.
        priority, bucket = P2_SEND, "other"

    return RpcAdmission(
        priority=priority,
        bucket=bucket,
        request_name="+".join(names[:3]),
        chat_key=_stable_chat_key(_request_chat(request)),
    )


class RpcGovernor:
    """Fixed-limit, priority-aware and per-chat-fair RPC admission control."""

    # Strict order: P0, then P1 (delete/antispam), then P2, then P3.
    # A weighted mix previously let GetParticipants (P3) take a free slot
    # while DeleteMessages (P1) was already waiting.

    def __init__(
        self,
        *,
        total_limit=2,
        noncritical_limit=None,
        delete_limit=None,
        send_limit=None,
        heavy_limit=None,
        notice_limit=None,
        poll_limit=None,
        resolve_limit=1,
        critical_reserve=0,
        resolve_timeout_seconds=8.0,
        queue_timeout_seconds=30.0,
        read_watchdog_seconds=25.0,
        watchdog_timeout_seconds=90.0,
        watchdog_grace_seconds=0.25,
        enabled=True,
        shadow=False,
        logger=None,
        wait_log_ms=20.0,
        max_send_waiters=32,
        min_interval_seconds=0.0,
        auto_delete=False,
        flood_cooldown_s=60.0,
        adaptive_extra=0,
        adaptive_healthy_ms=500.0,
    ):
        self.total_limit = max(1, int(total_limit))
        isolated_default = noncritical_limit is None
        if delete_limit is None:
            delete_limit = 1 if isolated_default else max(1, int(noncritical_limit) // 2)
        if send_limit is None:
            if isolated_default:
                send_limit = 1
            else:
                send_limit = (
                    max(1, (int(noncritical_limit) // 2) - 1)
                    if int(noncritical_limit) > 3
                    else 1
                )
        if heavy_limit is None:
            heavy_limit = 1
        self.class_limits = {
            "delete": max(1, int(delete_limit)),
            # لِینِ نظرسنجیِ فهرستِ اعضا؛ پیش‌فرض ۱ = یک GetParticipants
            # هم‌زمان در کلِ پروسه (سقفِ مستقل از heavy).
            "urgent_send": max(1, int(send_limit)),
            "poll": max(1, int(poll_limit if poll_limit is not None else 1)),
            "send": max(1, int(send_limit)),
            "heavy": max(1, int(heavy_limit)),
            "resolve": max(1, int(resolve_limit)),
            "notice": max(1, int(notice_limit or 1)),
            "other": 1,
        }
        # Optional extra slot usable ONLY by P0 moderation/connection RPCs.
        # Direct construction defaults to 0; from_environment defaults to 1
        # so a slow send/read wave cannot make EditBanned wait for a permit.
        self.critical_reserve = max(0, int(critical_reserve))
        self.queue_timeout_seconds = max(0.01, min(300.0, float(queue_timeout_seconds)))
        self.read_watchdog_seconds = max(0.01, min(300.0, float(read_watchdog_seconds)))
        # Resolve requests get both a short queue-admission deadline and a
        # short hold watchdog. The ordinary watchdog is a last-resort safety
        # net for RPCs whose normal connection timeout was not installed.
        self.resolve_timeout_seconds = max(
            0.0, min(60.0, float(resolve_timeout_seconds))
        )
        self.watchdog_timeout_seconds = max(
            0.0, min(600.0, float(watchdog_timeout_seconds))
        )
        self.watchdog_grace_seconds = max(
            0.0, min(5.0, float(watchdog_grace_seconds))
        )
        if isolated_default:
            # Send and delete each have their own cap. They share the
            # connection budget, not one mutex.
            noncritical_limit = min(
                self.total_limit,
                self.class_limits["delete"] + self.class_limits["send"],
            )
        self.noncritical_limit = max(
            1, min(int(noncritical_limit), self.total_limit)
        )
        self.enabled = bool(enabled)
        self.shadow = bool(shadow)
        # حالتِ auto برای delete: سقف ۲ ولی با نگهبانِ FloodWait.
        self.auto_delete = bool(auto_delete)
        self.flood_cooldown_s = max(0.0, float(flood_cooldown_s))
        self._flood_until = {}
        self.logger = logger
        self.wait_log_ms = max(0.0, float(wait_log_ms))
        self.max_send_waiters = max(0, int(max_send_waiters))
        # Cosmetic notices are shed earlier than user-facing replies.
        self.max_notice_waiters = max(4, self.max_send_waiters // 2)
        # Preserved Foxora pacing feature (RPC_MIN_INTERVAL_SECONDS): optional
        # minimum spacing between RPC call starts. 0.0 keeps the B2 behavior
        # bit-for-bit; a positive value serializes starts like the Foxora
        # SerialRpcQueue did, without merging or dropping any request.
        self.min_interval_seconds = max(0.0, min(60.0, float(min_interval_seconds)))
        self._next_start_at = 0.0
        self._pace_lock = asyncio.Lock()
        self._urgent_send_streak = 0
        # 🛣️ Express lane: one extra in-flight slot, opened only while Soroush
        # is answering quickly, and only for moderation work (P0/P1) and
        # violation lookups.  Base limits are never lowered: when the server
        # is slow or a FloodWait was seen, behaviour is exactly the fixed
        # limits above.  0 = off (constructor default; runtime default is 1).
        self.adaptive_extra = max(0, min(1, int(adaptive_extra)))
        self.adaptive_healthy_ms = max(50.0, float(adaptive_healthy_ms))
        self._latency_ema = None
        self._latency_samples = 0
        self._express_is_open = False
        self._express_block_until = 0.0

        self._active_total = 0
        self._active_noncritical = 0
        self._active_by_bucket = defaultdict(int)
        self._queues = {priority: {} for priority in range(4)}
        self._chat_rounds = {priority: deque() for priority in range(4)}
        self._sequence = 0
        self._waiting = 0
        self._max_waiting = 0
        self._backlog_started = None
        self._burst_max_waiting = 0
        self._observe_sender = None
        self._holders = []
        self.stats = {
            "admitted": 0,
            "released": 0,
            "waited": 0,
            "cancelled_waiters": 0,
            "expired_waiters": 0,
            "watchdog_cancelled": 0,
            "watchdog_forced_releases": 0,
            "shadow_would_wait": 0,
        }

    @classmethod
    def from_environment(cls, logger=None):
        """Build conservative fixed limits after the project's .env is loaded."""
        # Three normal slots let one slow resolve, one user-facing send and
        # one delete coexist. P0 gets its own small reserve below.
        total_limit = min(3, max(2, _env_int("BOT_RPC_TOTAL_LIMIT", 3)))
        # BOT_RPC_DELETE_LIMIT=auto → سقف ۲ برای bucket=delete، ولی «مشروط»:
        # به‌محضِ دیدن یک FloodWait روی همین باکت، تا پایانِ cooldown به ۱
        # برمی‌گردد (پایین‌تر: note_flood_wait/_delete_cap).
        delete_raw = str(os.environ.get("BOT_RPC_DELETE_LIMIT", "auto")).strip().lower()
        auto_delete = delete_raw in {"auto", "خودکار"}
        if auto_delete:
            delete_limit = 2 if total_limit >= 3 else 1
        else:
            try:
                delete_limit = min(2, max(1, int(delete_raw)))
            except (TypeError, ValueError):
                delete_limit = 1
        send_limit = min(2, max(1, _env_int("BOT_RPC_SEND_LIMIT", 1)))
        heavy_limit = min(1, max(1, _env_int("BOT_RPC_HEAVY_LIMIT", 1)))
        isolated = min(total_limit, delete_limit + send_limit)
        noncritical_limit = min(
            total_limit,
            max(1, _env_int("BOT_RPC_NONCRITICAL_LIMIT", isolated)),
        )
        return cls(
            # Peak in-flight stays at total_limit. Send and delete no longer
            # share one noncritical mutex; P0 still wins the next free slot.
            total_limit=total_limit,
            noncritical_limit=noncritical_limit,
            delete_limit=delete_limit,
            send_limit=send_limit,
            heavy_limit=heavy_limit,
            enabled=_env_bool("BOT_RPC_GOVERNOR_ENABLED", True),
            shadow=_env_bool("BOT_RPC_GOVERNOR_SHADOW", False),
            logger=logger,
            wait_log_ms=_env_float("BOT_RPC_WAIT_LOG_MS", 20.0),
            # Bounded send queue allows public commands and help replies to wait
            # without letting cosmetic/game flooding starve moderation.
            notice_limit=min(2, max(1, _env_int("BOT_RPC_NOTICE_LIMIT", 1))),
            # سقفِ مستقلِ لِینِ GetParticipants (جدا از heavy و total).
            poll_limit=min(2, max(1, _env_int("BOT_RPC_POLL_LIMIT", 1))),
            resolve_limit=min(2, max(1, _env_int("BOT_RPC_RESOLVE_LIMIT", 1))),
            # Reserve one extra slot for moderation/connection-critical work;
            # a stuck lookup or send wave must never starve a ban/sync RPC.
            critical_reserve=_env_int("BOT_RPC_CRITICAL_RESERVE", 1, 0, 2),
            queue_timeout_seconds=_env_float("BOT_RPC_QUEUE_TIMEOUT_S", 30.0, 0.01),
            read_watchdog_seconds=_env_float(
                "BOT_RPC_READ_WATCHDOG_S",
                _env_float("BOT_RPC_READ_TIMEOUT_S", 20.0) + 5.0, 0.01),
            resolve_timeout_seconds=min(
                60.0, _env_float("BOT_RPC_RESOLVE_TIMEOUT_S", 8.0)
            ),
            watchdog_timeout_seconds=min(
                600.0, _env_float("BOT_RPC_GOVERNOR_WATCHDOG_S", 90.0)
            ),
            watchdog_grace_seconds=min(
                5.0, _env_float("BOT_RPC_GOVERNOR_WATCHDOG_GRACE_S", 0.25)
            ),
            max_send_waiters=max(8, _env_int("BOT_RPC_MAX_SEND_WAITERS", 32)),
            # فاصلهٔ اختیاری بین شروع RPCها؛ knob محفوظ Foxora
            # (RPC_MIN_INTERVAL_SECONDS، پیش‌فرض off تا رفتار B2 حفظ شود).
            min_interval_seconds=min(
                60.0, _env_float("RPC_MIN_INTERVAL_SECONDS", 0.0)
            ),
            auto_delete=auto_delete,
            flood_cooldown_s=_env_float("BOT_RPC_FLOOD_GUARD_S", 60.0),
            adaptive_extra=_env_int("BOT_RPC_ADAPTIVE_EXTRA", 1, 0, 1),
            adaptive_healthy_ms=_env_float(
                "BOT_RPC_ADAPTIVE_HEALTHY_MS", 500.0, 50.0
            ),
        )

    # ------------------------------------------------------------------
    # 🚦 حالتِ «auto» برای bucket=delete
    # ------------------------------------------------------------------
    # مقایسه (جزئیات در docs/RPC_TUNING.md):
    #   (الف) delete_limit=2 ساده: انتظارِ Governor برای حذف نصف می‌شود، ولی
    #         تعداد فراخوانیِ هم‌زمانِ delete_messages دو برابر است و اگر سروش
    #         فشار را زیاد ببیند FLOOD_WAIT می‌دهد؛ در آن حالت همهٔ حذف‌ها
    #         (از جمله پاک‌سازی خودکار) عقب می‌افتند.
    #   (ب) auto: در حالتِ سالم ۲ می‌شود، و به‌محضِ یک FloodWait روی delete
    #         تا پایانِ cooldown (پیش‌فرض ۶۰ ثانیه) به ۱ برمی‌گردد.
    # حالتِ auto همان (الف) است ولی ریسکِ FLOOD_WAIT را خودش مهار می‌کند؛
    # پیش‌فرضِ runtime حالتِ auto است؛ با سقف کل ۲، cap همچنان ۱ می‌ماند.
    def note_flood_wait(self, bucket=None, seconds=0.0, cooldown=None):
        """ثبتِ FloodWait روی یک باکت؛ حالتِ auto را محافظه‌کار می‌کند."""
        bucket = str(bucket or "delete")
        cooldown = self.flood_cooldown_s if cooldown is None else float(cooldown)
        until = time.monotonic() + max(0.0, min(600.0, cooldown))
        self._flood_until[bucket] = until
        # Any FloodWait closes the express lane for at least five minutes.
        self._express_block_until = time.monotonic() + max(300.0, cooldown)
        if self._express_is_open:
            self._express_is_open = False
            self._log_warn("GOVERNOR EXPRESS CLOSED reason=flood_wait")
        try:
            self._log_warn(
                "GOVERNOR FLOOD GUARD "
                f"bucket={bucket} wait_s={float(seconds or 0.0):.1f} "
                f"cooldown_s={cooldown:g} delete_limit={self._delete_cap()}"
            )
        except Exception:
            pass

    def _log_warn(self, message):
        if self.logger is None:
            return
        try:
            self.logger.log_info(message)
        except Exception:
            pass

    def _delete_cap(self):
        """سقفِ مؤثرِ delete (با احتساب حالتِ auto و cooldown)."""
        cap = self.class_limits.get("delete", 1)
        if not self.auto_delete:
            return cap
        until = self._flood_until.get("delete", 0.0)
        if until and time.monotonic() < until:
            return 1
        return cap

    # ------------------------------------------------------------------
    # 🛣️ Express lane (adaptive extra slot)
    # ------------------------------------------------------------------
    def _note_latency(self, hold_ms):
        try:
            value = float(hold_ms)
        except (TypeError, ValueError):
            return
        if value <= 0.0:
            return
        if self._latency_ema is None:
            self._latency_ema = value
        else:
            self._latency_ema = 0.8 * self._latency_ema + 0.2 * value
        self._latency_samples += 1

    def _express_open(self):
        """True while the extra moderation slot may be used."""
        if self.adaptive_extra <= 0 or not self.enabled or self.shadow:
            return False
        ema = self._latency_ema
        healthy = (
            ema is not None
            and self._latency_samples >= 8
            and time.monotonic() >= self._express_block_until
            # hysteresis: open below the threshold, stay open up to 1.5x
            and ema <= self.adaptive_healthy_ms * (
                1.5 if self._express_is_open else 1.0
            )
        )
        if healthy != self._express_is_open:
            self._express_is_open = healthy
            self._log_warn(
                f"GOVERNOR EXPRESS {'OPEN' if healthy else 'CLOSED'} "
                f"rpc_ms={0.0 if ema is None else ema:.0f} "
                f"healthy_ms={self.adaptive_healthy_ms:g}"
            )
        return healthy

    def _active_guard(self):
        return sum(
            1 for holder in self._holders
            if is_guard_request(holder.request_name)
        )

    @property
    def active(self):
        return self._active_total

    @property
    def waiting(self):
        return self._waiting

    def _urgent_waiting(self, include_p2=True):
        """True when a higher-priority waiter is queued (even if capped).

        🎯 دلیلِ تغییر (لاگ 22:54:08.716): قبلاً فقط P0/P1 باعثِ yield می‌شد،
        پس یک ``GetParticipantsRequest`` (P3/heavy) در حالِ اجرا اجازه می‌داد
        که خواندن‌های سنگینِ بعدی هم پشتِ‌سرِهم شروع شوند و ``notice``/``delete``
        (P2/P1) ۵۰۰ms در صف بمانند. حالا صفِ send/notice هم باعثِ yield
        می‌شود؛ با ``BOT_RPC_HEAVY_YIELD_P2=0`` قابلِ برگشت است.
        """
        priorities = [P0_CRITICAL, P1_DELETE]
        if include_p2 and _env_bool("BOT_RPC_HEAVY_YIELD_P2", True):
            priorities.append(P2_SEND)
        for priority in priorities:
            groups = self._queues.get(priority) or {}
            for group in groups.values():
                for waiter in group:
                    if not waiter.future.done():
                        return True
        return False

    def _queue_timeout_for(self, admission):
        """Bound admission separately from network time; preserve update catch-up."""
        if (admission.bucket == "resolve"
                and self.resolve_timeout_seconds > 0.0):
            return self.resolve_timeout_seconds
        if admission.request_name in {"GetDifferenceRequest", "GetChannelDifferenceRequest"}:
            return None
        return self.queue_timeout_seconds

    def _hold_timeout_for(self, bucket):
        """Return a fallback cancellation deadline for an admitted RPC."""
        if bucket == "resolve":
            if self.resolve_timeout_seconds <= 0.0:
                return 0.0
            # Normally connection_guard raises at exactly resolve_timeout;
            # this slightly-later timer is a fallback if that wrapper was not
            # installed or the library swallowed its timeout.
            return self.resolve_timeout_seconds + self.watchdog_grace_seconds
        if bucket in {"heavy", "poll"} and self.watchdog_timeout_seconds > 0:
            return min(self.watchdog_timeout_seconds, self.read_watchdog_seconds)
        return self.watchdog_timeout_seconds

    def _eligible(self, priority, bucket, request_name=None):
        guard = bucket == "heavy" and is_guard_request(request_name)
        limit = self.total_limit
        if priority == P0_CRITICAL:
            limit += self.critical_reserve
        express = (
            self.adaptive_extra > 0
            and (priority <= P1_DELETE or guard)
            and self._active_total >= limit
            and self._express_open()
        )
        if express:
            # Never stacked on the P0 reserve: the peak in flight stays at
            # total_limit + max(critical_reserve, adaptive_extra).
            limit = max(limit, self.total_limit + self.adaptive_extra)
        if self._active_total >= limit:
            return False
        if priority == P0_CRITICAL:
            return True
        if bucket in {"send", "urgent_send"}:
            # Urgent text replies get queue priority, not a second send slot.
            # Keep the configured aggregate send ceiling unchanged.
            cap = self.class_limits.get("send")
            active_sends = (
                int(self._active_by_bucket.get("send") or 0)
                + int(self._active_by_bucket.get("urgent_send") or 0)
            )
        else:
            cap = self.class_limits.get(bucket)
            if bucket == "delete":
                cap = self._delete_cap()
            active_sends = 0
        if cap is not None:
            if bucket in {"send", "urgent_send"}:
                active = active_sends
            elif bucket == "heavy":
                # Violation lookups and other reads: one lane each.
                guard_active = self._active_guard()
                if guard:
                    cap, active = 1, guard_active
                else:
                    active = max(
                        0, self._active_by_bucket[bucket] - guard_active
                    )
            else:
                active = self._active_by_bucket[bucket]
            if active >= cap:
                return False
        # Long reads/lookups are accounted as noncritical for background
        # backpressure, but do not consume the admission budget reserved for a
        # user-facing send or delete. Keep the configured total_limit as the
        # final hard ceiling (P0 has its own reserve).
        read_active = (
            int(self._active_by_bucket.get("heavy") or 0)
            + int(self._active_by_bucket.get("poll") or 0)
            + int(self._active_by_bucket.get("resolve") or 0)
        )
        # All background read buckets together leave one normal slot free.
        # Merely giving sends queue priority cannot help if every slot is held.
        if priority >= P3_HEAVY and read_active >= max(1, self.total_limit - 1):
            return False
        nonread_occupied = max(0, self._active_noncritical - read_active)
        if priority <= P1_DELETE or (
            priority == P2_SEND and bucket == "send"
        ):
            return nonread_occupied < (
                self.noncritical_limit + read_active
                + (self.adaptive_extra if express else 0)
            )
        # 🎯 readهای سنگین (heavy/poll/resolve) نباید سهمِ send/notice/other را
        # بخورند. قبلاً همین شرط با ``_active_noncritical`` خام سنجیده می‌شد،
        # پس یک GetParticipantsِ در جریان + یک delete، همهٔ سهم را پر می‌کرد و
        # ``notice`` ~۵۰۳ms در صف می‌ماند (GOVERNOR HOLD SLOW bucket=notice).
        if nonread_occupied >= (
            self.noncritical_limit + (self.adaptive_extra if express else 0)
        ):
            return False
        if guard:
            # A violation check waits only for moderation itself (P0/P1),
            # never for ordinary replies.
            return not self._urgent_waiting(include_p2=False)
        if priority >= P3_HEAVY and self._urgent_waiting():
            return False
        return True

    def _increment_active(
        self, priority, bucket, *, request_name="?", chat_key="?", sequence=0,
        owner_task=None, watchdog_after=0.0,
    ):
        self._active_total += 1
        if priority != P0_CRITICAL:
            self._active_noncritical += 1
        self._active_by_bucket[bucket] += 1
        self.stats["admitted"] += 1
        holder = _Holder(
            request_name=str(request_name or "?"),
            bucket=str(bucket),
            chat_key=str(chat_key or "global"),
            priority=int(priority),
            acquired_at=time.perf_counter(),
            sequence=int(sequence or 0),
            owner_task=owner_task,
            watchdog_after=max(0.0, float(watchdog_after or 0.0)),
        )
        self._holders.append(holder)
        if self.enabled and not self.shadow:
            try:
                loop = asyncio.get_running_loop()
                if self.logger is not None:
                    holder.watch = loop.create_task(
                        self._emit_hold_if_slow(holder)
                    )
                if holder.watchdog_after > 0.0:
                    holder.watchdog = loop.create_task(
                        self._watch_stuck_holder(holder)
                    )
            except RuntimeError:
                holder.watch = None
                holder.watchdog = None
        return holder

    def format_holders(self, now=None):
        now = time.perf_counter() if now is None else float(now)
        parts = []
        for holder in self._holders:
            held_ms = max(0.0, (now - holder.acquired_at) * 1000.0)
            parts.append(
                f"{holder.bucket}:{holder.request_name}"
                f":chat={holder.chat_key}:held_ms={held_ms:.0f}"
                f":watchdog_s={holder.watchdog_after:g}"
            )
        return parts

    def culprit_for(self, holder=None):
        """کندترین holderِ **دیگر** — چه چیزی صف/سِندر را گرفته است؟

        🎯 دلیلِ افزودن: در لاگ، ``reason=rpc_in_flight`` می‌گفت «یک RPC در
        جریان است» ولی نمی‌گفت کدام. با ``culprit=`` معلوم می‌شود مثلاً
        ``heavy:GetParticipantsRequest:chat=…:held_ms=612`` باعثِ ۵۰۳ms
        ماندنِ ``notice``/``delete`` بوده است.
        """
        now = time.perf_counter()
        best = None
        for other in self._holders:
            if other is holder:
                continue
            age = max(0.0, now - other.acquired_at)
            if best is None or age > best[0]:
                best = (age, other)
        if best is None:
            return "-"
        age, other = best
        return (
            f"{other.bucket}:{other.request_name}"
            f":chat={other.chat_key}:held_ms={age * 1000:.0f}"
        )

    def format_active_by_bucket(self):
        buckets = {"critical": 0, "delete": 0, "urgent_send": 0, "send": 0, "heavy": 0,
                   "poll": 0, "resolve": 0, "notice": 0, "other": 0}
        buckets.update(dict(self._active_by_bucket))
        return ",".join(f"{name}:{int(count)}" for name, count in buckets.items() if count)

    def _enqueue(self, waiter):
        groups = self._queues[waiter.priority]
        group = groups.get(waiter.chat_key)
        if group is None:
            group = groups[waiter.chat_key] = deque()
            self._chat_rounds[waiter.priority].append(waiter.chat_key)
        group.append(waiter)
        self._waiting += 1
        self._max_waiting = max(self._max_waiting, self._waiting)
        if self._waiting == 1:
            self._backlog_started = time.perf_counter()
            self._burst_max_waiting = 1
        else:
            self._burst_max_waiting = max(self._burst_max_waiting, self._waiting)

    def _pop_priority(self, priority, preferred_bucket=None, guard_only=False):
        """Pop an eligible waiter round-robin across chats and buckets.

        A preferred bucket can pass a P1 command reply ahead of delete work;
        FIFO is still preserved among replies in each chat.
        """
        rounds = self._chat_rounds[priority]
        groups = self._queues[priority]
        checks = len(rounds)
        for _ in range(checks):
            chat_key = rounds.popleft()
            group = groups.get(chat_key)
            if group is None:
                continue
            live = [waiter for waiter in group if not waiter.future.done()]
            removed = len(group) - len(live)
            if removed:
                group.clear()
                group.extend(live)
                self._waiting = max(0, self._waiting - removed)
            if not group:
                groups.pop(chat_key, None)
                continue

            eligible_index = None
            for index, waiter in enumerate(group):
                if guard_only and not (
                    waiter.bucket == "heavy"
                    and is_guard_request(waiter.request_name)
                ):
                    continue
                if (preferred_bucket is None or waiter.bucket == preferred_bucket) and \
                        self._eligible(
                            waiter.priority, waiter.bucket, waiter.request_name
                        ):
                    eligible_index = index
                    break
            if eligible_index is None:
                rounds.append(chat_key)
                continue

            waiter = group[eligible_index]
            del group[eligible_index]
            self._waiting = max(0, self._waiting - 1)
            if group:
                rounds.append(chat_key)
            else:
                groups.pop(chat_key, None)
            return waiter
        return None

    def _pop_next(self):
        """Admit by priority, with bounded reply bursts ahead of deletes."""
        waiter = self._pop_priority(P0_CRITICAL)
        if waiter is not None:
            return waiter
        if self._urgent_send_streak < 3:
            waiter = self._pop_priority(P1_DELETE, preferred_bucket="urgent_send")
            if waiter is not None:
                self._urgent_send_streak += 1
                return waiter
        waiter = self._pop_priority(P1_DELETE, preferred_bucket="delete")
        if waiter is not None:
            self._urgent_send_streak = 0
            return waiter
        waiter = self._pop_priority(P1_DELETE, preferred_bucket="urgent_send")
        if waiter is not None:
            self._urgent_send_streak = min(3, self._urgent_send_streak + 1)
            return waiter
        waiter = self._pop_priority(P1_DELETE)
        if waiter is not None:
            self._urgent_send_streak = 0
            return waiter
        # Violation lookups go ahead of ordinary replies and other reads.
        waiter = self._pop_priority(P3_HEAVY, guard_only=True)
        if waiter is not None:
            return waiter
        for priority in (P2_SEND, P3_HEAVY):
            waiter = self._pop_priority(priority)
            if waiter is not None:
                return waiter
        return None

    def _drain(self):
        previous_waiting = self._waiting
        try:
            if not self.enabled or self.shadow:
                return
            while True:
                # _pop_next -> _eligible already enforces total_limit (plus
                # the P0-only reserve).  Looping on eligibility instead of a
                # raw counter keeps the reserve usable after it is enabled.
                waiter = self._pop_next()
                if waiter is None:
                    return
                if waiter.future.done():
                    continue
                waiter.admitted = True
                holder = self._increment_active(
                    waiter.priority,
                    waiter.bucket,
                    request_name=waiter.request_name,
                    chat_key=waiter.chat_key,
                    sequence=waiter.sequence,
                    owner_task=waiter.owner_task,
                    watchdog_after=self._hold_timeout_for(waiter.bucket),
                )
                permit = RpcPermit(
                    self, waiter.priority, waiter.bucket, holder=holder
                )
                holder.permit = permit
                waiter.future.set_result(permit)
        finally:
            self._emit_drain_if_cleared(previous_waiting)

    async def acquire(self, admission):
        """Wait for admission, or only observe limits in shadow mode."""
        if not isinstance(admission, RpcAdmission):
            raise TypeError("admission must be RpcAdmission")
        # Sending a cosmetic/game response after it sat behind five RPCs is
        # worse than dropping it: it prolongs the backlog and delays mute/ban.
        # Only shed queued sends at the configured backlog bound. Urgent
        # command text shares the send bound, but Governor priority still puts
        # it ahead of ordinary sends/deletes when a slot opens.
        if (not self.shadow and admission.bucket in ("send", "urgent_send", "notice")
                and admission.priority != P0_CRITICAL):
            cap = (
                self.max_notice_waiters
                if admission.bucket == "notice"
                else self.max_send_waiters
            )
            if self._waiting >= cap:
                raise RpcOverloadError("outgoing send backlog is full")

        if not self.enabled and not self.shadow:
            # Wrapper normally bypasses this mode. Keep direct use harmless.
            holder = self._increment_active(
                admission.priority,
                admission.bucket,
                request_name=admission.request_name,
                chat_key=admission.chat_key,
            )
            return RpcPermit(
                self, admission.priority, admission.bucket, holder=holder
            )

        if self.shadow:
            if not self._eligible(
                admission.priority, admission.bucket, admission.request_name
            ):
                self.stats["shadow_would_wait"] += 1
            holder = self._increment_active(
                admission.priority,
                admission.bucket,
                request_name=admission.request_name,
                chat_key=admission.chat_key,
            )
            return RpcPermit(
                self, admission.priority, admission.bucket, shadow=True, holder=holder
            )

        loop = asyncio.get_running_loop()
        self._sequence += 1
        waiter = _Waiter(
            priority=admission.priority,
            bucket=admission.bucket,
            request_name=admission.request_name,
            chat_key=admission.chat_key,
            future=loop.create_future(),
            enqueued_at=time.perf_counter(),
            sequence=self._sequence,
            owner_task=asyncio.current_task(),
        )
        self._enqueue(waiter)
        self._drain()
        watch = None
        if self.logger is not None and not waiter.future.done():
            watch = asyncio.create_task(
                self._emit_blocked_if_waiting(admission, waiter)
            )
        queue_timeout = self._queue_timeout_for(admission)
        try:
            if queue_timeout is None:
                permit = await waiter.future
            else:
                # shield keeps wait_for from cancelling the future before we
                # can account for an admission/timeout race below.
                permit = await asyncio.wait_for(
                    asyncio.shield(waiter.future), timeout=queue_timeout
                )
        except asyncio.TimeoutError:
            self.stats["expired_waiters"] += 1
            if waiter.admitted:
                # Admission may win on the same event-loop tick as the queue
                # deadline. Never leak the transferred permit in that race.
                try:
                    waiter.future.result().release()
                except Exception:
                    pass
            else:
                if not waiter.future.done():
                    waiter.future.cancel()
                self._drain()
            if self.logger is not None:
                try:
                    self.logger.log_error(
                        "RPC GOVERNOR QUEUE TIMEOUT "
                        f"request={admission.request_name} "
                        f"bucket={admission.bucket} "
                        f"timeout_s={queue_timeout:g} "
                        f"chat={admission.chat_key}"
                    )
                except Exception:
                    pass
            raise RpcAdmissionTimeoutError(
                f"{admission.request_name} expired waiting for governor admission "
                f"after {queue_timeout:g}s"
            ) from None
        except asyncio.CancelledError:
            self.stats["cancelled_waiters"] += 1
            if waiter.admitted:
                # Cancellation can land after set_result but before this task
                # resumes. Return the transferred slot immediately.
                try:
                    waiter.future.result().release()
                except Exception:
                    pass
            elif not waiter.future.done():
                waiter.future.cancel()
            self._drain()
            raise
        finally:
            if watch is not None:
                watch.cancel()

        wait_ms = (time.perf_counter() - waiter.enqueued_at) * 1000
        if wait_ms >= self.wait_log_ms:
            self.stats["waited"] += 1
            if self.logger is not None:
                self.logger.log_info(
                    "RPC GOVERNOR WAIT "
                    f"request={admission.request_name} "
                    f"priority={_PRIORITY_LABELS[admission.priority]} "
                    f"bucket={admission.bucket} chat={admission.chat_key} "
                    f"wait_ms={wait_ms:.1f} active={self._active_total} "
                    f"waiting={self._waiting} "
                    f"holders=[{','.join(self.format_holders()) or '-'}]"
                )
                self.logger.log_info(
                    "GOVERNOR ACQUIRE "
                    f"request={admission.request_name} "
                    f"bucket={admission.bucket} "
                    f"wait_ms={wait_ms:.1f} "
                    f"active={self._active_total} "
                    f"active_by_bucket={self.format_active_by_bucket() or '-'} "
                    f"waiting={self._waiting}"
                )
        try:
            await self._pace_start()
        except BaseException:
            permit.release()
            raise
        return permit

    async def _pace_start(self):
        """Optional minimum spacing between RPC call starts.

        Preserved Foxora pacing feature: when ``min_interval_seconds`` is
        positive, every granted permit waits until the pacing chain allows a
        new start. The pacing delay happens while holding the permit, so
        backpressure stays honest: queued requests are still independent
        network operations (nothing is merged or dropped by this pacing —
        the Soroush Plus server simply sees them slightly later).
        """
        interval = self.min_interval_seconds
        if interval <= 0.0 or not self.enabled or self.shadow:
            return
        async with self._pace_lock:
            now = time.monotonic()
            wait_for = max(0.0, self._next_start_at - now)
            if wait_for > 0.0:
                await asyncio.sleep(wait_for)
            # Reserve only once this caller reaches its slot; cancellation
            # cannot leave an empty pacing gap for later requests.
            self._next_start_at = time.monotonic() + interval

    def format_waiting_by_bucket(self):
        counts = {
            "critical": 0, "delete": 0, "urgent_send": 0, "send": 0, "heavy": 0,
            "poll": 0, "resolve": 0, "notice": 0, "other": 0,
        }
        for groups in self._queues.values():
            for group in groups.values():
                for waiter in group:
                    if waiter.future.done():
                        continue
                    bucket = str(getattr(waiter, "bucket", "other") or "other")
                    counts[bucket] = counts.get(bucket, 0) + 1
        return ",".join(
            f"{name}:{counts[name]}"
            for name in ("critical", "delete", "send", "heavy", "resolve",
                         "notice", "other")
            if counts.get(name)
        )

    def _pending_brief(self):
        """Read-only sender pending view. Never mutates RPC/queue state."""
        sender = getattr(self, "_observe_sender", None)
        ping_age = 0.0
        sender_pending = 0
        by_type = "-"
        try:
            from modules.outgoing_profiler import pending_rpc_snapshot
            snapshot = pending_rpc_snapshot(sender)
            sender_pending = int(snapshot.get("sender_pending") or 0)
            type_map = snapshot.get("sender_pending_by_type") or {}
            by_type = ",".join(
                f"{key}:{value}" for key, value in type_map.items() if value
            ) or "-"
            for row in snapshot.get("sender_pending_rows") or ():
                name = str(row.get("request_type") or "")
                if row.get("is_keepalive") or "Ping" in name:
                    ping_age = max(ping_age, float(row.get("age_ms") or 0.0))
        except Exception:
            pass
        return ping_age, sender_pending, by_type

    def _bucket_limit(self, priority, bucket):
        if priority == P0_CRITICAL:
            return self.total_limit + self.critical_reserve
        return self.class_limits.get(bucket, self.noncritical_limit)

    def _cancel_holder_watch(self, holder):
        if holder is None:
            return
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        for attribute in ("watch", "watchdog"):
            task = getattr(holder, attribute, None)
            setattr(holder, attribute, None)
            if task is not None and not task.done() and task is not current:
                task.cancel()

    def _emit_drain_if_cleared(self, previous_waiting):
        if self._waiting != 0:
            return
        started = self._backlog_started
        burst_max = self._burst_max_waiting
        self._backlog_started = None
        self._burst_max_waiting = 0
        if previous_waiting <= 0 or started is None or self.logger is None:
            return
        burst_ms = (time.perf_counter() - started) * 1000.0
        if burst_ms < GOVERNOR_BLOCKED_MS and burst_max < 2:
            return
        ping_age, sender_pending, by_type = self._pending_brief()
        try:
            self.logger.log_info(
                "GOVERNOR DRAIN "
                f"waiting=0 burst_ms={burst_ms:.1f} "
                f"max_waiting={burst_max} active={self._active_total} "
                f"active_by_bucket={self.format_active_by_bucket() or '-'} "
                f"sender_pending={sender_pending} ping_age_ms={ping_age:.0f} "
                f"pending_by_type={by_type}"
            )
        except Exception:
            pass

    async def _emit_hold_if_slow(self, holder):
        try:
            await asyncio.sleep(max(0.001, GOVERNOR_BLOCKED_MS / 1000.0))
        except asyncio.CancelledError:
            return
        if self.logger is None or holder not in self._holders:
            return
        held_ms = max(0.0, (time.perf_counter() - holder.acquired_at) * 1000.0)
        ping_age, sender_pending, by_type = self._pending_brief()
        holders = self.format_holders()
        try:
            self.logger.log_error(
                "GOVERNOR HOLD SLOW "
                f"bucket={holder.bucket} request={holder.request_name} "
                f"chat={holder.chat_key} held_ms={held_ms:.1f} "
                f"reason=rpc_in_flight "
                f"culprit={self.culprit_for(holder)} "
                f"active={self._active_total} waiting={self._waiting} "
                f"active_by_bucket={self.format_active_by_bucket() or '-'} "
                f"waiting_by_bucket={self.format_waiting_by_bucket() or '-'} "
                f"limit={self._bucket_limit(holder.priority, holder.bucket)} "
                f"total_limit={self.total_limit} "
                f"sender_pending={sender_pending} ping_age_ms={ping_age:.0f} "
                f"pending_by_type={by_type} "
                f"holders=[{','.join(holders) if holders else '-'}]"
            )
        except Exception:
            pass

    async def _watch_stuck_holder(self, holder):
        """Cancel a hung owner task, then release its permit as a last resort.

        Normal RPC timeouts should fire first. This is a safety net for a
        missing/ineffective network timeout, not a substitute for cancelling
        the underlying request. Permit.release() is idempotent, so the owner's
        ``finally`` can still run after the watchdog.
        """
        try:
            deadline = max(0.001, float(holder.watchdog_after or 0.0))
            await asyncio.sleep(deadline)
            if holder not in self._holders:
                return

            held_ms = max(
                0.0, (time.perf_counter() - holder.acquired_at) * 1000.0
            )
            holder.watchdog_expired = True
            self.stats["watchdog_cancelled"] += 1
            if self.logger is not None:
                try:
                    self.logger.log_error(
                        "GOVERNOR WATCHDOG TIMEOUT "
                        f"bucket={holder.bucket} request={holder.request_name} "
                        f"chat={holder.chat_key} held_ms={held_ms:.1f} "
                        f"timeout_s={deadline:g} action=cancel_owner_task"
                    )
                except Exception:
                    pass

            owner = holder.owner_task
            try:
                current = asyncio.current_task()
            except RuntimeError:
                current = None
            if owner is not None and owner is not current and not owner.done():
                owner.cancel()

            if self.watchdog_grace_seconds > 0.0:
                await asyncio.sleep(self.watchdog_grace_seconds)
            if holder not in self._holders:
                return

            # The owner ignored cancellation or did not execute its finally.
            # Free the accounting slot exactly once and make the event visible.
            self.stats["watchdog_forced_releases"] += 1
            if self.logger is not None:
                try:
                    self.logger.log_error(
                        "GOVERNOR WATCHDOG FORCE RELEASE "
                        f"bucket={holder.bucket} request={holder.request_name} "
                        f"chat={holder.chat_key} held_ms="
                        f"{(time.perf_counter() - holder.acquired_at) * 1000.0:.1f} "
                        "action=release_permit"
                    )
                except Exception:
                    pass
            permit = holder.permit
            if permit is not None:
                permit.release()
            else:
                self._release(holder.priority, holder.bucket, holder=holder)
        except asyncio.CancelledError:
            return
        except Exception as error:
            if self.logger is not None:
                try:
                    self.logger.log_error(
                        "GOVERNOR WATCHDOG FAILED "
                        f"request={holder.request_name} error={error!r}"
                    )
                except Exception:
                    pass

    async def _emit_blocked_if_waiting(self, admission, waiter):
        try:
            await asyncio.sleep(GOVERNOR_BLOCKED_MS / 1000.0)
        except asyncio.CancelledError:
            return
        if waiter.future.done() or waiter.admitted or self.logger is None:
            return
        wait_ms = (time.perf_counter() - waiter.enqueued_at) * 1000.0
        bucket_limit = self._bucket_limit(admission.priority, admission.bucket)
        holders = self.format_holders()
        ping_age, sender_pending, by_type = self._pending_brief()
        self.logger.log_error(
            "GOVERNOR BLOCKED "
            f"bucket={admission.bucket} "
            f"request={admission.request_name} "
            f"wait_ms={wait_ms:.1f} "
            f"active={self._active_total} "
            f"limit={bucket_limit} "
            f"total_limit={self.total_limit} "
            f"noncritical_limit={self.noncritical_limit} "
            f"active_by_bucket={self.format_active_by_bucket() or '-'} "
            f"waiting={self._waiting} "
            f"waiting_by_bucket={self.format_waiting_by_bucket() or '-'} "
            f"sender_pending={sender_pending} ping_age_ms={ping_age:.0f} "
            f"pending_by_type={by_type} "
            f"holders=[{','.join(holders) if holders else '-'}]"
        )

    def _release(self, priority, bucket, holder=None):
        # Release one concrete holder only. Falling back to another permit in
        # the same bucket after a stale/double release corrupts the counters and
        # can leave a live request without a slot.
        if holder is None:
            holder = next((
                item for item in self._holders
                if item.priority == priority and item.bucket == bucket
            ), None)
        if holder is None or holder not in self._holders:
            return False

        priority = holder.priority
        bucket = holder.bucket
        hold_ms = max(
            0.0, (time.perf_counter() - holder.acquired_at) * 1000.0
        )
        self._cancel_holder_watch(holder)
        self._holders.remove(holder)
        self._active_total = max(0, self._active_total - 1)
        if priority != P0_CRITICAL:
            self._active_noncritical = max(0, self._active_noncritical - 1)
        if self._active_by_bucket.get(bucket, 0) > 0:
            self._active_by_bucket[bucket] -= 1
        self.stats["released"] += 1
        self._note_latency(hold_ms)
        if hold_ms >= GOVERNOR_BLOCKED_MS and self.logger is not None:
            try:
                ping_age, sender_pending, by_type = self._pending_brief()
                self.logger.log_info(
                    "GOVERNOR RELEASE "
                    f"request={holder.request_name} bucket={bucket} "
                    f"hold_ms={hold_ms:.1f} reason=rpc_in_flight "
                    f"culprit={self.culprit_for(holder)} "
                    f"active={self._active_total} waiting={self._waiting} "
                    f"waiting_by_bucket={self.format_waiting_by_bucket() or '-'} "
                    f"sender_pending={sender_pending} ping_age_ms={ping_age:.0f} "
                    f"pending_by_type={by_type}"
                )
            except Exception:
                pass
        self._drain()
        return True

    def snapshot(self):
        waiting_by_priority = {}
        waiting_by_bucket = {
            "critical": 0, "delete": 0, "urgent_send": 0, "send": 0, "heavy": 0,
            "resolve": 0, "notice": 0, "other": 0,
        }
        for priority, groups in self._queues.items():
            waiting_by_priority[_PRIORITY_LABELS[priority]] = sum(
                sum(1 for waiter in group if not waiter.future.done())
                for group in groups.values()
            )
            for group in groups.values():
                for waiter in group:
                    if waiter.future.done():
                        continue
                    bucket = str(getattr(waiter, "bucket", "other") or "other")
                    waiting_by_bucket[bucket] = waiting_by_bucket.get(bucket, 0) + 1
        return {
            "enabled": self.enabled,
            "shadow": self.shadow,
            "total_limit": self.total_limit,
            "critical_reserve": self.critical_reserve,
            "resolve_timeout_seconds": self.resolve_timeout_seconds,
            "watchdog_timeout_seconds": self.watchdog_timeout_seconds,
            "noncritical_limit": self.noncritical_limit,
            "active": self._active_total,
            "active_noncritical": self._active_noncritical,
            "active_by_bucket": dict(self._active_by_bucket),
            "waiting": sum(waiting_by_priority.values()),
            "waiting_by_priority": waiting_by_priority,
            "waiting_by_bucket": waiting_by_bucket,
            "max_waiting": self._max_waiting,
            "holders": self.format_holders(),
            "stats": dict(self.stats),
        }

    def mode_label(self):
        if self.shadow:
            return "shadow"
        return "enabled" if self.enabled else "disabled"
