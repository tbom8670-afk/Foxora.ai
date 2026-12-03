# -*- coding: utf-8 -*-
"""🎯 «ربات ریکت زن» — اخراج خودکارِ کاربرانِ فیلترشده به‌محض ریکت روی پیام.

قابلیت **سراسری و کاملاً خودکار**: هر کاربری که در گروه روی پیامی ریکت بزند
و یکی از این سه فیلترِ سراسری را داشته باشد، همان لحظه و مستقیم **اخراج**
(بن) می‌شود — حتی اگر حالت مجازاتِ گروه روی «سکوت» باشد:

  ۱) لیست نام فیلترشدهٔ سراسری  → ``modules/ad_name_detector``
     (شاملِ ایموجی‌های جنسیِ لب/قلب/آب‌دهن در نام)
  ۲) بیوگرافی سراسری             → ``config/profile_bio_sentences.txt``
  ۳) لینک در بیوگرافی             → ``modules/bio_link`` (بدون RPC)
  ۴) فیلتر کپشن استوری سراسری    → ``modules/profile_guard/story_guard``

قواعد کلیدی (خواست کارفرما):

* **ریکت‌زن دقیقاً شناسایی می‌شود، حدس نمی‌زنیم.** منبعِ ریکت‌زن
  ``recent_reactions`` رویدادِ خام است؛ اگر سرور آن را ندهد، فهرستِ واقعیِ
  ریکت‌زن‌های همان پیام با یک درخواست خوانده می‌شود. ریکتِ قدیمی، ریکتِ
  برداشته‌شده و ریکتِ تکراری هرگز «ریکتِ تازه» حساب نمی‌شوند؛ پس هیچ
  کاربری به اشتباه مجازات نمی‌شود.
* **کمترین مصرف، فقط یک‌بار شناسایی.** نتیجهٔ شناساییِ هر کاربر کش می‌شود،
  ترتیبِ بررسی از منبعِ بی‌هزینه به پرهزینه است (نام ← بیو ← استوری) و به
  اولین تطبیق بسنده می‌شود. همهٔ کارها در صفِ اختصاصیِ هر گروه انجام می‌شوند.
* **معافیت‌ها** (مالک، ادمین ثبت‌شده، ادمین بومی، VIP، خودِ ربات) پیش از
  مجازات دوباره بررسی می‌شوند؛ خطای بررسیِ معافیت یعنی «معاف».
* گروه‌های غیرفعال/منقضی، چت خصوصی و ریکت‌های کانالی نادیده گرفته می‌شوند.
* پیامِ اعلان فقط **بعد از اخراجِ موفق** فرستاده می‌شود.

هیچ متنِ بیوگرافی یا کپشنی در لاگ/فایل ذخیره نمی‌شود.

کلیدهای محیطی (همه اختیاری)::

    REACTION_GUARD_ENABLED=1          # کلید خاموش/روشن سراسری
    REACTION_GUARD_FRESH=120          # ریکتِ قدیمی‌تر از این (ثانیه) تازه نیست
    REACTION_GUARD_TTL=300            # عمرِ نتیجهٔ «سالم» (ثانیه)
    REACTION_GUARD_MATCHED_TTL=86400  # عمرِ نتیجهٔ «متخلف»
    REACTION_GUARD_DONE_TTL=300       # فاصلهٔ بررسیِ دوبارهٔ کاربرِ اخراج‌شده
    REACTION_GUARD_NOTICE_TTL=60      # حذف خودکار پیام اعلان؛ ۰ = بماند
    REACTION_GUARD_BIO_LINK=1         # لینک در بیوگرافی = تطبیق
    REACTION_GUARD_DEBUG=0            # لاگِ پرجزئیاتِ تصمیم‌ها
    REACTION_GUARD_TRACE=0            # لاگِ نوعِ رویدادهای خامِ رسیده
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import OrderedDict
from datetime import datetime, timezone

from modules.group_id import normalize_group_id
from modules.manage_features.queue import PerGroupQueue, QueueFull
from modules.profile_guard.texts import u16

try:  # pragma: no cover — در محیط بدونِ کتابخانه هم ماژول باید ایمپورت شود
    from splusthon.tl.types import MessageEntityBlockquote, MessageEntityBold
except ImportError:  # pragma: no cover
    class MessageEntityBlockquote:  # type: ignore[no-redef]
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length

    class MessageEntityBold:  # type: ignore[no-redef]
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length


# ---------------------------------------------------------------------------
#  تنظیمات
# ---------------------------------------------------------------------------
def _env_int(name: str, default: int, minimum: int = 0,
             maximum: int = 10_000_000) -> int:
    try:
        return max(minimum, min(maximum, int(str(os.getenv(name, default)).strip())))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float, minimum: float = 0.0,
               maximum: float = 3600.0) -> float:
    try:
        return max(minimum, min(maximum, float(str(os.getenv(name, default)).strip())))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    """کلیدِ خاموش/روشنِ سراسری (پیش‌فرض: روشن)."""
    raw = str(os.getenv("REACTION_GUARD_ENABLED", "1") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def fresh_seconds() -> int:
    """ریکتی که تاریخش قدیمی‌تر از این باشد «تازه» نیست (ثانیه)."""
    return _env_int("REACTION_GUARD_FRESH", 120, 5, 3600)


def ttl_seconds() -> int:
    """عمرِ نتیجهٔ «سالم» در کشِ شناسایی (ثانیه)."""
    return _env_int("REACTION_GUARD_TTL", 300, 10, 86400)


def matched_ttl_seconds() -> int:
    """عمرِ نتیجهٔ «متخلف» در کشِ شناسایی (ثانیه)."""
    return _env_int("REACTION_GUARD_MATCHED_TTL", 86400, 60, 30 * 86400)


def done_ttl_seconds() -> int:
    """تا این مدت، کاربرِ اخراج‌شده دوباره پردازش نمی‌شود (ثانیه).

    فقط برای جلوگیری از پردازشِ دوبارهٔ همان ریکت‌های پشت‌سرهم است؛ اگر
    ادمین کاربر را دستی برگرداند و دوباره ریکت زد، بعد از این مدت دوباره
    بررسی (و در صورت تطبیق، دوباره اخراج) می‌شود.
    """
    return _env_int("REACTION_GUARD_DONE_TTL", 300, 10, 30 * 86400)


def fetch_timeout() -> float:
    return _env_float("REACTION_GUARD_FETCH_TIMEOUT", 12.0, 2.0, 60.0)


def rpc_min_interval() -> float:
    return _env_float("REACTION_GUARD_RPC_MIN_INTERVAL", 0.35, 0.0, 10.0)


def list_interval() -> float:
    """حداقل فاصلهٔ دو بار خواندنِ فهرست ریکت‌زن‌های یک پیام (ثانیه)."""
    return _env_float("REACTION_GUARD_LIST_INTERVAL", 5.0, 0.0, 300.0)


def notice_ttl() -> int:
    """عمرِ پیامِ اعلان در گروه (پیش‌فرض ۶۰ ثانیه)؛ ``0`` یعنی بماند."""
    return _env_int("REACTION_GUARD_NOTICE_TTL", 60, 0, 86400)


def bio_link_enabled() -> bool:
    """آیا «لینک در بیوگرافی» به‌تنهایی تطبیق حساب می‌شود؟ (پیش‌فرض: بله)"""
    raw = str(os.getenv("REACTION_GUARD_BIO_LINK", "1") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _env_flag(name: str) -> bool:
    raw = str(os.getenv(name, "") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def debug() -> bool:
    """لاگِ پرجزئیاتِ تصمیم‌ها (برای عیب‌یابی)؛ پیش‌فرض: خاموش."""
    return _env_flag("REACTION_GUARD_DEBUG")


def trace() -> bool:
    """لاگِ رویدادهای خامِ رسیده (کشفِ نوعِ رویدادِ ریکت)؛ پیش‌فرض: خاموش."""
    return _env_flag("REACTION_GUARD_TRACE")


# ---------------------------------------------------------------------------
#  قالب پیام — عیناً طبق دستور کارفرما (بدون هیچ تغییر در فاصله‌ها)
# ---------------------------------------------------------------------------
#: تنها دلیلِ مجاز در پیام.
REASON = "ربات ریکت زن"

#: خطِ اول: «⊜ کاربر : @username » — کلِ خط داخل نقل‌قول و واژهٔ «کاربر» بولد.
HEADER_SYMBOL = "⊜ "
HEADER_LABEL = "کاربر"
HEADER_PREFIX = HEADER_SYMBOL + HEADER_LABEL + " : "
HEADER_SUFFIX = " "

#: بین نقل‌قول و اخطارِ زیرِ آن **هیچ فاصله‌ای نیست**: نه خطِ خالی و نه خطِ
#: دو فاصله‌ای؛ اخطار بلافاصله در خطِ بعدی (درست زیرِ نقل‌قول) می‌آید.
LINE_GAP = "\n"

#: خطِ دوم: کاملاً بولد.
BODY_TEXT = "اخراج خودکار شد | دلیل : ربات ریکت زن"
BODY_SUFFIX = "  "


def notice(label: str) -> tuple[str, list]:
    """متن + entityهای پیامِ اخراج.

    ``label`` همان چیزی است که جلوی «کاربر :» می‌آید (``@username`` یا نام).
    """
    header = HEADER_PREFIX + str(label) + HEADER_SUFFIX
    text = header + LINE_GAP + BODY_TEXT + BODY_SUFFIX
    entities = [
        # کلِ خطِ اول داخل نقل‌قول
        MessageEntityBlockquote(offset=0, length=u16(header)),
        # فقط واژهٔ «کاربر» بولد است
        MessageEntityBold(offset=u16(HEADER_SYMBOL), length=u16(HEADER_LABEL)),
        # خطِ دوم کاملاً بولد
        MessageEntityBold(offset=u16(header + LINE_GAP), length=u16(BODY_TEXT)),
    ]
    return text, entities


# ---------------------------------------------------------------------------
#  وضعیتِ درون‌حافظه‌ای (صف، کش‌ها، محدودکننده‌ها)
# ---------------------------------------------------------------------------
QUEUE = PerGroupQueue("reaction_guard", max_pending_per_key=32,
                      max_pending_total=128, max_keys=128, task_timeout=90.0)

#: سقفِ تعداد پیام‌هایی که وضعیتِ ریکت‌هایشان نگه داشته می‌شود.
MAX_MESSAGES = 4096
#: سقفِ تعداد ریکت‌های ثبت‌شده برای هر پیام.
MAX_ENTRIES_PER_MESSAGE = 512
#: سقفِ کشِ نتیجهٔ شناسایی (کاربر).
MAX_VERDICTS = 4096
#: سقفِ کشِ «اخراج‌شده‌ها».
MAX_DONE = 4096

#: ``(chat_key, msg_id)`` → ``{"reactions": {(user_id, rkey): ts|None},
#:                           "counts": {rkey: n}}``
_seen: "OrderedDict[tuple, dict]" = OrderedDict()
#: ``(chat_key, user_key)``‌هایی که همین حالا در صف/در حال اجرا هستند.
_inflight: set = set()
#: ``(chat_key, user_key)`` → زمانِ پایانِ اعتبار (monotonic).
_done: dict = {}
#: ``user_key`` → ``(monotonic, kind|None, user)``
_verdicts: "OrderedDict[str, tuple]" = OrderedDict()
#: ``(chat_key, msg_id)`` → نوبتِ بعدیِ مجاز برای خواندنِ فهرست ریکت‌زن‌ها.
_list_next: dict = {}
_tasks: set = set()
#: نامِ کلاس‌های رویدادِ خامی که در حالت trace دیده شده‌اند.
_trace_seen: set = set()
_last_rpc = 0.0
_flood_until = 0.0


def reset_for_tests() -> None:
    """پاک‌سازی کاملِ وضعیت (فقط برای تست)."""
    global _last_rpc, _flood_until
    _seen.clear()
    _inflight.clear()
    _done.clear()
    _verdicts.clear()
    _list_next.clear()
    _tasks.clear()
    _trace_seen.clear()
    _last_rpc = 0.0
    _flood_until = 0.0


# ---------------------------------------------------------------------------
#  ابزارهای کوچک
# ---------------------------------------------------------------------------
def _log(bot, message: str, *, error: bool = False) -> None:
    logger = getattr(bot, "logger", None)
    try:
        (logger.log_error if error else logger.log_info)(
            f"REACTION GUARD {message}"
        )
    except Exception:
        pass


def _debug(bot, message: str) -> None:
    if debug():
        _log(bot, f"DEBUG {message}")


def _group_key(chat_id) -> str:
    return str(normalize_group_id(chat_id))


def _user_key(user_id) -> str:
    try:
        return str(int(user_id))
    except (TypeError, ValueError):
        return str(user_id)


def _is_self(bot, user_id) -> bool:
    own = getattr(bot, "bot_account_id", None)
    if own is None:
        own = getattr(getattr(bot, "client", None), "_self_id", None)
    return own is not None and str(own) == str(user_id)


def _group_ok(chat_id) -> bool:
    """گروه فعال و منقضی‌نشده است؟ (همان گیتِ اشتراکِ هستهٔ ربات)"""
    try:
        from modules.group_storage import is_active
        if not is_active(chat_id):
            return False
    except Exception:
        return False
    try:
        from modules import group_expiry
        if group_expiry.is_expired(chat_id):
            return False
    except Exception:
        return False
    return True


def _clean(value) -> str:
    return " ".join(str(value or "").replace("\n", " ").replace("\r", " ").split())


def _label(user) -> str:
    """چیزی که جلوی «کاربر :» می‌آید: ``@username``، سپس نام، سپس شناسه."""
    if user is None:
        return "نامشخص"
    username = _clean(getattr(user, "username", None)).lstrip("@")
    if username:
        return "@" + username
    name = _clean(" ".join(part for part in (
        getattr(user, "first_name", None), getattr(user, "last_name", None),
    ) if part))
    return name or str(getattr(user, "id", "") or "نامشخص")


async def _throttle() -> None:
    """فاصلهٔ حداقلی بین RPCها + احترام به پنجرهٔ FloodWait."""
    global _last_rpc
    wait = rpc_min_interval() - (time.monotonic() - _last_rpc)
    if wait > 0:
        await asyncio.sleep(wait)
    now = time.monotonic()
    if _flood_until > now:
        await asyncio.sleep(min(_flood_until - now, 30.0))
    _last_rpc = time.monotonic()


def _note_flood(error) -> None:
    global _flood_until
    name = type(error).__name__.lower()
    text = str(error).lower()
    if ("flood" not in name and "flood" not in text
            and "too many requests" not in text):
        return
    try:
        seconds = int(getattr(error, "seconds", None) or 30)
    except (TypeError, ValueError):
        seconds = 30
    seconds = max(1, min(3600, seconds))
    _flood_until = max(_flood_until, time.monotonic() + seconds)


# ---------------------------------------------------------------------------
#  خواندنِ رویدادِ خام (منطق خالص، بدون I/O)
# ---------------------------------------------------------------------------
_MESSAGE_UPDATES = frozenset({
    "UpdateEditMessage", "UpdateEditChannelMessage",
})


def _chat_id(peer):
    """``Peer`` گروه → شناسهٔ استاندارد (``-100…`` کانال / ``-id`` چت)."""
    name = type(peer).__name__
    try:
        if name == "PeerChannel":
            return -1_000_000_000_000 - int(peer.channel_id)
        if name == "PeerChat":
            return -int(peer.chat_id)
    except (TypeError, ValueError):
        return None
    return None


def _peer_user_id(peer):
    if type(peer).__name__ != "PeerUser":
        return None
    try:
        return int(peer.user_id)
    except (TypeError, ValueError):
        return None


def _reaction_key(reaction) -> tuple:
    name = type(reaction).__name__
    if name == "ReactionEmoji":
        return ("e", str(getattr(reaction, "emoticon", "")))
    if name == "ReactionCustomEmoji":
        return ("c", str(getattr(reaction, "document_id", "")))
    return ("x", name)


def _date_ts(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _entries_from_items(items) -> list:
    """فهرستِ ``MessagePeerReaction`` → ``[(user_id, rkey, ts, reaction)]``."""
    out = []
    for item in items or ():
        user_id = _peer_user_id(getattr(item, "peer_id", None))
        if user_id is None or getattr(item, "my", False):
            continue
        reaction = getattr(item, "reaction", None)
        out.append((user_id, _reaction_key(reaction),
                    _date_ts(getattr(item, "date", None)), reaction))
    return out


def _entries(reactions) -> list:
    """``MessageReactions.recent_reactions`` → فهرستِ ریکت‌زن‌ها."""
    return _entries_from_items(
        getattr(reactions, "recent_reactions", None))


def _counts(reactions) -> tuple[dict, dict]:
    """``results`` → ``(counts, reaction_objects)``."""
    counts: dict = {}
    objects: dict = {}
    for item in getattr(reactions, "results", None) or ():
        reaction = getattr(item, "reaction", None)
        key = _reaction_key(reaction)
        try:
            counts[key] = int(getattr(item, "count", 0) or 0)
        except (TypeError, ValueError):
            counts[key] = 0
        objects[key] = reaction
    return counts, objects


def parse_update(update):
    """رویداد خام → ``dict`` یا ``None`` (خصوصی/بی‌ربط/ناقص)."""
    name = type(update).__name__
    is_reaction_update = name == "UpdateMessageReactions"
    if is_reaction_update:
        peer = getattr(update, "peer", None)
        msg_id = getattr(update, "msg_id", None)
        reactions = getattr(update, "reactions", None)
    elif name in _MESSAGE_UPDATES:
        message = getattr(update, "message", None)
        reactions = getattr(message, "reactions", None)
        if reactions is None:
            return None
        peer = getattr(message, "peer_id", None)
        msg_id = getattr(message, "id", None)
    else:
        return None
    if peer is None or msg_id is None or reactions is None:
        return None
    chat_id = _chat_id(peer)
    if chat_id is None:
        return None
    try:
        msg_id = int(msg_id)
    except (TypeError, ValueError):
        return None
    counts, objects = _counts(reactions)
    return {
        "chat_id": chat_id,
        "msg_id": msg_id,
        "entries": _entries(reactions),
        "counts": counts,
        "reaction_objects": objects,
        "is_reaction_update": is_reaction_update,
    }


def _new_entries(previous, entries, *, allow_undated: bool = False) -> list:
    """ریکت‌های واقعاً تازه.

    ``previous`` وضعیتِ ثبت‌شدهٔ قبلیِ همان پیام است (``None`` = اولین‌بار).
    ریکتی تازه است که (۱) قبلاً ثبت نشده باشد و (۲) اگر تاریخ دارد، در پنجرهٔ
    ``fresh_seconds`` باشد.

    بدون تاریخ (بعضی سرورها تاریخِ ریکت را نمی‌فرستند) ریکت وقتی «تازه» فرض
    می‌شود که یا وضعیتِ قبلیِ پیام را داشته باشیم (ریکتِ تازه = ریکتی که قبلاً
    ثبت نشده) یا ``allow_undated=True`` باشد؛ این پرچم فقط وقتی داده می‌شود که
    خودِ رویداد ثابت کند همین حالا ریکتی تغییر کرده است (رویدادِ ریکت، یا
    افزایشِ شمارندهٔ ریکت). در نتیجه ویرایشِ پیامِ قدیمی با ریکت‌های بی‌تاریخ
    هیچ اقدامی ایجاد نمی‌کند.
    """
    now = time.time()
    limit = fresh_seconds()
    out = []
    for user_id, rkey, ts, reaction in entries:
        key = (user_id, rkey)
        if previous is not None and key in previous:
            continue
        if ts is None:
            if not allow_undated and previous is None:
                continue
        elif now - ts > limit:
            continue
        out.append((user_id, rkey, ts, reaction))
    return out


def _remember(mkey, entries, counts) -> None:
    state = _seen.get(mkey)
    if state is None:
        state = {"reactions": {}, "counts": {}}
        _seen[mkey] = state
    _seen.move_to_end(mkey)
    reactions = state["reactions"]
    for user_id, rkey, ts, _reaction in entries:
        reactions.setdefault((user_id, rkey), ts)
    if len(reactions) > MAX_ENTRIES_PER_MESSAGE:
        for old in list(reactions)[:len(reactions) - MAX_ENTRIES_PER_MESSAGE]:
            reactions.pop(old, None)
    if counts is not None:
        state["counts"] = dict(counts)
    while len(_seen) > MAX_MESSAGES:
        _seen.popitem(last=False)
    if len(_list_next) > MAX_MESSAGES:
        _list_next.clear()


def _needs_list(previous_counts, counts) -> bool:
    """آیا برای فهمیدنِ ریکت‌زن باید فهرستِ ریکت‌زن‌های پیام خوانده شود؟"""
    if not counts or max(counts.values(), default=0) <= 0:
        return False
    if previous_counts is None:
        return True
    return any(count > int(previous_counts.get(key, 0) or 0)
               for key, count in counts.items())


# ---------------------------------------------------------------------------
#  ورودیِ رویداد و زمان‌بندی
# ---------------------------------------------------------------------------
async def handle_update(bot, update) -> None:
    """نقطهٔ ورودِ رویدادِ خام؛ سبک و بدون RPC (فقط زمان‌بندی می‌کند)."""
    try:
        if not enabled():
            return
        parsed = parse_update(update)
        if parsed is None:
            _debug(bot, f"update ignored type={type(update).__name__}")
            return
        chat_id = parsed["chat_id"]
        msg_id = parsed["msg_id"]
        if not _group_ok(chat_id):
            _log(bot, f"skip chat_id={chat_id} msg_id={msg_id} "
                      f"reason=group-inactive")
            return
        mkey = (_group_key(chat_id), msg_id)
        previous = _seen.get(mkey)
        previous_reactions = previous["reactions"] if previous else None
        previous_counts = previous["counts"] if previous else None
        new = _new_entries(previous_reactions, parsed["entries"],
                           allow_undated=parsed["is_reaction_update"])
        _remember(mkey, parsed["entries"], parsed["counts"])
        scheduled = time.monotonic()
        entries = parsed["entries"]
        dated = sum(1 for entry in entries if entry[2] is not None)
        need_list = (not entries and parsed["is_reaction_update"]
                     and _needs_list(previous_counts, parsed["counts"]))
        _log(bot, f"update chat_id={chat_id} msg_id={msg_id} "
                  f"type={type(update).__name__} reactors={len(entries)} "
                  f"dated={dated} counts={sum(parsed['counts'].values())} "
                  f"new={len(new)} list={'yes' if need_list else 'no'}")
        for user_id, _rkey, _ts, reaction in new:
            _schedule(bot, chat_id, user_id, msg_id, reaction, None, scheduled)
        if need_list:
            _schedule_list_lookup(bot, chat_id, msg_id, scheduled)
    except Exception as error:  # noqa: BLE001 — هیچ خطایی نباید مسیر آپدیت را بشکند
        _log(bot, f"update failed error={type(error).__name__}", error=True)


def _track(task) -> None:
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _schedule(bot, chat_id, user_id, msg_id, reaction, hint_user,
              scheduled) -> bool:
    """کارِ بررسیِ یک ریکت‌زن را (بدون RPC) به صف می‌فرستد."""
    if not chat_id or not user_id:
        return False
    if _is_self(bot, user_id):
        _debug(bot, f"skip chat_id={chat_id} user_id={user_id} reason=self")
        return False
    key = (_group_key(chat_id), _user_key(user_id))
    now = time.monotonic()
    if key in _inflight:
        _debug(bot, f"skip chat_id={chat_id} user_id={user_id} "
                    f"reason=inflight")
        return False
    if _done.get(key, 0) > now:
        _debug(bot, f"skip chat_id={chat_id} user_id={user_id} reason=done")
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    _inflight.add(key)
    _track(loop.create_task(_submit(
        bot, chat_id, user_id, msg_id, reaction, hint_user, scheduled, key,
    )))
    return True


def _schedule_list_lookup(bot, chat_id, msg_id, scheduled) -> bool:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    _track(loop.create_task(_list_job(bot, chat_id, msg_id, scheduled)))
    return True


async def _submit(bot, chat_id, user_id, msg_id, reaction, hint_user,
                  scheduled, key) -> None:
    try:
        future = await QUEUE.submit(
            chat_id,
            lambda: _run(bot, chat_id, user_id, msg_id, reaction, hint_user,
                         scheduled),
            dedupe_key=_user_key(user_id),
            logger=getattr(bot, "logger", None),
        )
        await future
    except QueueFull:
        _log(bot, f"queue full chat_id={chat_id} user_id={user_id}", error=True)
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001
        _log(bot, f"queue error chat_id={chat_id} user_id={user_id} "
                  f"error={type(error).__name__}", error=True)
    finally:
        _inflight.discard(key)


async def _list_job(bot, chat_id, msg_id, scheduled) -> None:
    """وقتی سرور ریکت‌زن‌ها را در رویداد نداد: فهرستِ واقعی را می‌خواند."""
    mkey = (_group_key(chat_id), msg_id)
    try:
        now = time.monotonic()
        if _list_next.get(mkey, 0) > now:
            return
        _list_next[mkey] = now + list_interval()
        if not _group_ok(chat_id):
            return
        entries, users = await _fetch_reactors(bot, chat_id, msg_id, None)
        if entries is None:
            return
        previous = _seen.get(mkey)
        previous_reactions = previous["reactions"] if previous else None
        # این مسیر فقط با رویدادِ ریکت و افزایشِ شمارنده باز می‌شود، پس
        # رکوردهای بی‌تاریخ هم «تازه» حساب می‌شوند.
        new = _new_entries(previous_reactions, entries, allow_undated=True)
        _remember(mkey, entries, None)
        dated = sum(1 for entry in entries if entry[2] is not None)
        _log(bot, f"list chat_id={chat_id} msg_id={msg_id} "
                  f"reactors={len(entries)} dated={dated} new={len(new)}")
        for user_id, _rkey, _ts, reaction in new:
            _schedule(bot, chat_id, user_id, msg_id, reaction,
                      users.get(user_id), scheduled)
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001
        _log(bot, f"list job failed chat_id={chat_id} msg_id={msg_id} "
                  f"error={type(error).__name__}", error=True)


# ---------------------------------------------------------------------------
#  شناسایی (کم‌هزینه)
# ---------------------------------------------------------------------------
def _user_from_full(full, user_id):
    for candidate in getattr(full, "users", None) or ():
        if type(candidate).__name__ != "User":
            continue
        if str(getattr(candidate, "id", None)) == str(user_id):
            return candidate
    return None


def _about_from_full(full):
    about = getattr(getattr(full, "full_user", None), "about", None)
    return str(about) if about else None


async def _fetch_reactors(bot, chat_id, msg_id, reaction, limit: int = 100):
    """فهرستِ واقعیِ ریکت‌زن‌های یک پیام.

    خروجی: ``(entries, users)``؛ ``entries=None`` یعنی خطا/عدم دسترسی.
    """
    client = getattr(bot, "client", None)
    if client is None:
        return None, {}
    try:
        from splusthon.tl.functions.messages import (
            GetMessageReactionsListRequest,
        )
    except Exception:  # pragma: no cover — کتابخانه نصب نیست
        return None, {}
    try:
        await _throttle()
        peer = None
        try:
            from modules.manage_features import peers
            peer = peers.group_peer(bot, chat_id)
        except Exception:
            peer = None
        peer = await asyncio.wait_for(
            client.get_input_entity(peer if peer is not None else chat_id),
            timeout=fetch_timeout(),
        )
        result = await asyncio.wait_for(
            client(GetMessageReactionsListRequest(
                peer=peer, id=int(msg_id), limit=int(limit),
                reaction=reaction,
            )),
            timeout=fetch_timeout(),
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        _note_flood(error)
        _log(bot, f"reactions list failed chat_id={chat_id} "
                  f"msg_id={msg_id} error={type(error).__name__}", error=True)
        return None, {}
    users = {}
    for candidate in getattr(result, "users", None) or ():
        if type(candidate).__name__ != "User":
            continue
        try:
            users[int(candidate.id)] = candidate
        except (TypeError, ValueError):
            continue
    # ``messages.MessageReactionsList.reactions`` فهرستِ رکوردهاست.
    return _entries_from_items(getattr(result, "reactions", None)), users


async def _identify(bot, chat_id, user_id, msg_id, reaction, hint_user):
    """یک‌بار شناساییِ کاربر: ``(user, about, complete)``.

    ``getFullUser`` در یک درخواست هم نام/یوزرنیم و هم بیوگرافی را می‌دهد و
    با «لینک بیو»/«پروفایل‌گارد» مشترک است. اگر نشد، فهرست ریکت‌زن‌های همان
    پیام به‌عنوان راهِ دوم استفاده می‌شود. ``user=None`` یعنی نامشخص و
    ``complete=False`` یعنی بیوگرافی خوانده نشده است.
    """
    client = getattr(bot, "client", None)
    if client is None:
        return None, None, False
    full = None
    try:
        from splusthon.tl.functions.users import GetFullUserRequest
        from splusthon.tl.types import PeerUser
        from modules import full_user_shared
        target = hint_user if hint_user is not None else PeerUser(int(user_id))
        await _throttle()
        full = await full_user_shared.get_full_user(
            client, lambda: GetFullUserRequest(target), user_id,
            timeout=fetch_timeout(),
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        _note_flood(error)
        _log(bot, f"full user failed user_id={user_id} "
                  f"error={type(error).__name__}", error=True)
    user = _user_from_full(full, user_id)
    about = _about_from_full(full)
    if user is None:
        user = hint_user
    if user is None:
        entries, users = await _fetch_reactors(bot, chat_id, msg_id, reaction)
        if entries is not None:
            user = users.get(int(user_id))
    _debug(bot, f"identify user_id={user_id} full={'yes' if full else 'no'} "
                f"user={'yes' if user else 'no'} about={'yes' if about else 'no'}")
    return user, about, full is not None


def _match_name(bot, user):
    """لیست نام فیلترشدهٔ سراسری (بدون RPC)."""
    try:
        from modules import ad_name_detector
        return "name" if ad_name_detector.reason(user) else None
    except Exception as error:  # noqa: BLE001
        _log(bot, f"name check failed error={type(error).__name__}", error=True)
        return None


def _match_bio(bot, about):
    """بیوگرافی سراسری (بدون RPC؛ از همان اسنپ‌شات)."""
    if not about:
        return None
    try:
        from modules.profile_guard import filters, matcher
        return "bio" if matcher.find_match(
            about, matcher.build(filters.bio_sentences())) else None
    except Exception as error:  # noqa: BLE001
        _log(bot, f"bio check failed error={type(error).__name__}", error=True)
        return None


def _match_bio_link(bot, about):
    """لینک در بیوگرافی (بدون RPC؛ از همان اسنپ‌شاتِ پروفایل)."""
    if not about or not bio_link_enabled():
        return None
    try:
        from modules import bio_link
        return "bio-link" if bio_link.has_link(about) else None
    except Exception as error:  # noqa: BLE001
        _log(bot, f"bio link check failed error={type(error).__name__}",
             error=True)
        return None


async def _match_story(bot, user, scheduled):
    """فیلتر کپشن استوری سراسری. ``None`` یعنی نامشخص (خطا)."""
    try:
        from modules.profile_guard import story_guard
        result = await story_guard._fetch_caption(bot, user, scheduled)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        _note_flood(error)
        _log(bot, f"story check failed user_id={getattr(user, 'id', None)} "
                  f"error={type(error).__name__}", error=True)
        return None
    caption = result[0] if isinstance(result, (tuple, list)) and result else None
    return bool(caption)


def _remember_verdict(user_key: str, kind, user) -> None:
    _verdicts[user_key] = (time.monotonic(), kind, user)
    _verdicts.move_to_end(user_key)
    while len(_verdicts) > MAX_VERDICTS:
        _verdicts.popitem(last=False)


async def _verdict(bot, chat_id, user_id, msg_id, reaction, hint_user,
                   scheduled):
    """نتیجهٔ شناساییِ کاربر: ``(kind, user)``؛ ``kind=None`` سالم/نامشخص."""
    user_key = _user_key(user_id)
    cached = _verdicts.get(user_key)
    if cached is not None:
        stamp, kind, user = cached
        limit = matched_ttl_seconds() if kind else ttl_seconds()
        if time.monotonic() - stamp < limit:
            _verdicts.move_to_end(user_key)
            _debug(bot, f"verdict cached user_id={user_id} kind={kind}")
            return kind, user
        _verdicts.pop(user_key, None)
    if time.monotonic() < _flood_until:
        _log(bot, f"skip user_id={user_id} reason=flood-wait", error=True)
        return None, None
    user, about, complete = await _identify(bot, chat_id, user_id, msg_id,
                                            reaction, hint_user)
    if user is None:
        return None, None
    kind = (_match_name(bot, user) or _match_bio(bot, about)
            or _match_bio_link(bot, about))
    if kind is None:
        story = await _match_story(bot, user, scheduled)
        if story is None:
            return None, None
        kind = "story" if story else None
    # اگر بیوگرافی خوانده نشده باشد، «سالم» بودن قطعی نیست ⇒ کش نمی‌شود.
    if kind is not None or complete:
        _remember_verdict(user_key, kind, user)
    return kind, user


# ---------------------------------------------------------------------------
#  معافیت‌ها و اقدام
# ---------------------------------------------------------------------------
def _local_exempt(chat_id, user_id, username=None) -> bool:
    """معافیت‌های بی‌هزینه: مالک سراسری، مالک/ادمین ثبت‌شده، VIP."""
    try:
        from modules.owner_check import is_global_owner
        if is_global_owner(user_id):
            return True
    except Exception:
        pass
    try:
        from modules import bio_link_service
        if bio_link_service.local_exemption(chat_id, user_id, username):
            return True
    except Exception:
        pass
    return False


async def _exempt(bot, chat_id, user_id, user) -> bool:
    """معافیتِ ادمین بومی (نیازمند RPC). خطای بررسی ⇒ معاف."""
    try:
        from modules import native_admin_exemption
        if (native_admin_exemption.enabled()
                and await native_admin_exemption.is_native_admin(
                    bot, chat_id, user_id, user, fresh=True)):
            return True
    except asyncio.CancelledError:
        raise
    except Exception as error:
        _log(bot, f"exemption check failed chat_id={chat_id} "
                  f"user_id={user_id} error={type(error).__name__}", error=True)
        return True
    return False


async def _kick(bot, chat_id, user_id, user) -> bool:
    """اخراجِ مستقیم — حتی اگر حالت مجازات گروه «سکوت» باشد."""
    actions = getattr(bot, "admin_actions", None)
    if actions is None:
        _log(bot, f"kick skipped chat_id={chat_id} user_id={user_id} "
                  f"reason=no_admin_actions", error=True)
        return False
    try:
        force = getattr(actions, "force_ban_user", None)
        if callable(force):
            return bool(await force(chat_id, user_id, reason=REASON, user=user))
        rpc = getattr(actions, "_ban_user_rpc", None)
        if callable(rpc):
            return bool(await rpc(chat_id, user_id, reason=REASON, user=user))
        return bool(await actions.ban_user(chat_id, user_id, reason=REASON,
                                           user=user))
    except asyncio.CancelledError:
        raise
    except Exception as error:
        _log(bot, f"kick failed chat_id={chat_id} user_id={user_id} "
                  f"error={type(error).__name__}", error=True)
        return False


def _schedule_notice_cleanup(bot, chat_id, sent, text: str, ttl: int) -> None:
    """ثبتِ پیامِ اعلان برای حذفِ خودکار پس از ``ttl`` ثانیه.

    مثل بقیهٔ اعلان‌های گاردها، دو مسیرِ مستقل ثبت می‌شود: تایمرِ اختصاصی
    (``profile_guard.cleanup``؛ اگر شناسهٔ پیام از نتیجهٔ ارسال درنیاید، همان
    لحظه با متن پیدایش می‌کند) و سرویسِ عمومیِ ربات به‌عنوان پشتیبان.
    """
    try:
        from modules.profile_guard import cleanup
        cleanup.schedule(bot, chat_id, sent, ttl=ttl, text=text)
    except Exception as error:  # noqa: BLE001
        _log(bot, f"notice cleanup schedule failed chat_id={chat_id} "
                  f"error={type(error).__name__}", error=True)
    if sent is None:
        return
    try:
        service = getattr(bot, "notice_cleanup", None)
        if service is not None:
            service.schedule(chat_id, sent, ttl=ttl)
    except Exception as error:  # noqa: BLE001
        _log(bot, f"notice cleanup backup failed chat_id={chat_id} "
                  f"error={type(error).__name__}", error=True)


async def _send_notice(bot, chat_id, user) -> bool:
    """پیامِ اعلان با قالبِ دقیقِ کارفرما."""
    client = getattr(bot, "client", None)
    if client is None:
        return False
    text, entities = notice(_label(user))
    try:
        from modules.manage_features import peers
        target = peers.group_peer(bot, chat_id)
    except Exception:
        target = None
    for candidate in (target, chat_id):
        if candidate is None:
            continue
        try:
            sent = await asyncio.wait_for(
                client.send_message(candidate, text,
                                    formatting_entities=entities),
                timeout=fetch_timeout(),
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _log(bot, f"notice send failed chat_id={chat_id} "
                      f"error={type(error).__name__}", error=True)
            continue
        ttl = notice_ttl()
        if ttl > 0:
            _schedule_notice_cleanup(bot, chat_id, sent, text, ttl)
        return True
    return False


async def _run(bot, chat_id, user_id, msg_id, reaction, hint_user,
               scheduled) -> None:
    key = (_group_key(chat_id), _user_key(user_id))
    try:
        if not enabled() or not _group_ok(chat_id):
            _debug(bot, f"skip chat_id={chat_id} user_id={user_id} "
                        f"reason=disabled-or-inactive")
            return
        if _is_self(bot, user_id):
            return
        if _local_exempt(chat_id, user_id,
                         getattr(hint_user, "username", None)):
            _log(bot, f"skip chat_id={chat_id} user_id={user_id} "
                      f"reason=local-exempt")
            return
        kind, user = await _verdict(bot, chat_id, user_id, msg_id, reaction,
                                    hint_user, scheduled)
        if kind is None:
            _log(bot, f"skip chat_id={chat_id} user_id={user_id} "
                      f"reason={'clean' if user is not None else 'unknown'}")
            return
        _log(bot, f"match chat_id={chat_id} user_id={user_id} kind={kind}")
        # تنظیمات و معافیت‌ها ممکن است در مدتِ انتظار عوض شده باشند.
        if not enabled() or not _group_ok(chat_id):
            return
        if _local_exempt(chat_id, user_id, getattr(user, "username", None)):
            _log(bot, f"skip chat_id={chat_id} user_id={user_id} "
                      f"reason=local-exempt")
            return
        if await _exempt(bot, chat_id, user_id, user):
            _log(bot, f"skip chat_id={chat_id} user_id={user_id} "
                      f"reason=native-admin-exempt")
            return
        if not await _kick(bot, chat_id, user_id, user):
            _log(bot, f"kick failed chat_id={chat_id} user_id={user_id} "
                      f"kind={kind} (no notice sent)", error=True)
            return
        _done[key] = time.monotonic() + done_ttl_seconds()
        if len(_done) > MAX_DONE:
            now = time.monotonic()
            for old in [item for item, until in _done.items() if until <= now]:
                _done.pop(old, None)
        await _send_notice(bot, chat_id, user)
        _log(bot, f"kicked chat_id={chat_id} user_id={user_id} kind={kind}")
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001
        _log(bot, f"job failed chat_id={chat_id} user_id={user_id} "
                  f"error={type(error).__name__}", error=True)
    finally:
        _inflight.discard(key)


# ---------------------------------------------------------------------------
#  ثبتِ هندلر
# ---------------------------------------------------------------------------
def register(bot) -> bool:
    """هندلرِ رویدادِ خامِ ریکت را روی کلاینتِ ربات نصب می‌کند."""
    client = getattr(bot, "client", None)
    if client is None or not callable(getattr(client, "on", None)):
        return False
    try:
        from splusthon import events
        from splusthon.tl import types
    except Exception as error:  # pragma: no cover
        _log(bot, f"library unavailable error={type(error).__name__}",
             error=True)
        return False
    update_types = [
        getattr(types, name, None) for name in (
            "UpdateMessageReactions", "UpdateEditMessage",
            "UpdateEditChannelMessage",
        )
    ]
    update_types = [item for item in update_types if item is not None]
    if not update_types:
        _log(bot, "reaction update type unavailable", error=True)
        return False

    @client.on(events.Raw(tuple(update_types)))
    async def reaction_guard_raw(update):
        await handle_update(bot, update)

    if trace():
        # حالتِ عیب‌یابی: نامِ هر نوع رویدادِ خام یک‌بار لاگ می‌شود و هر
        # رویدادی که ریکت همراه دارد با جزئیاتِ کامل — تا اگر سرور رویدادِ
        # ریکت را با شکلِ دیگری بفرستد، همان‌جا دیده شود.
        @client.on(events.Raw())
        async def reaction_guard_trace(update):
            name = type(update).__name__
            if name not in _trace_seen:
                _trace_seen.add(name)
                _log(bot, f"trace new update type={name}")
            reactions = getattr(update, "reactions", None)
            message = getattr(update, "message", None)
            if reactions is None and message is not None:
                reactions = getattr(message, "reactions", None)
            if reactions is not None or "reaction" in name.lower():
                recent = getattr(reactions, "recent_reactions", None)
                results = getattr(reactions, "results", None) or ()
                dated = sum(1 for item in (recent or ())
                            if getattr(item, "date", None) is not None)
                _log(bot, f"trace update type={name} "
                          f"peer={type(getattr(update, 'peer', None)).__name__} "
                          f"results={len(results)} recent={len(recent or ())} "
                          f"dated={dated}")

    _log(bot, "registered" + (" trace=on" if trace() else ""))
    return True


__all__ = [
    "REASON", "HEADER_SYMBOL", "HEADER_PREFIX", "HEADER_LABEL",
    "HEADER_SUFFIX", "LINE_GAP",
    "BODY_TEXT", "BODY_SUFFIX", "notice", "parse_update", "handle_update",
    "register", "reset_for_tests", "enabled", "fresh_seconds", "ttl_seconds",
    "matched_ttl_seconds", "done_ttl_seconds", "fetch_timeout",
    "rpc_min_interval", "list_interval", "notice_ttl", "bio_link_enabled",
    "debug", "trace", "QUEUE",
]
