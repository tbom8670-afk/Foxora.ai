"""🖇 سرویس «تشخیص لینک در بیوگرافی» — لایهٔ واقعی API + پایش اعضا.

این ماژول تنها جایی است که با SPlusthon برای خواندن بیوگرافی صحبت می‌کند.

مسیر واقعی API (تأییدشده روی نسخهٔ نصب‌شدهٔ کتابخانه):
    ``users.getFullUser#b60f5918`` → پاسخ ``users.UserFull`` با فیلد
    ``full_user`` از نوع ``UserFull`` که فیلد ``about`` همان بیوگرافی است.

    >>> from splusthon.tl.functions.users import GetFullUserRequest
    >>> full = await client(GetFullUserRequest(input_user))
    >>> about = full.full_user.about

برای گرفتن ``InputUser`` از سبک‌ترین راه استفاده می‌شود:
``splusthon.utils.get_input_user(user)`` که وقتی آبجکت ``User`` (دارای
``access_hash``) در دست است هیچ RPC اضافه‌ای لازم ندارد.

محدودیت‌های واقعی که این ماژول صریح مدیریت می‌کند:
  * بیوی کاربران دیگر تنها وقتی خوانده می‌شود که سرویس سروش اجازه دهد؛ در
    غیر این صورت ``status`` مقدار ``no_access`` می‌گیرد و کاربر مجازات
    نمی‌شود (نبودِ اطلاعات ≠ تخلف).
  * ``channels.getParticipants`` سقف دارد و برای گروه‌های بزرگ صفحه‌بندی
    لازم است؛ بنابراین اسکن با ``limit`` و بودجهٔ زمانی اجرا می‌شود و بین
    درخواست‌ها فاصله می‌گذارد (``BIO_LINK_RPC_DELAY``).
  * FloodWait: به‌جای خوابیدن در مسیر گرم، اسکن همان گروه متوقف و در دور
    بعدی ادامه داده می‌شود.

هیچ متن بیوگرافی، توکن، شماره یا اطلاعات نشست لاگ نمی‌شود.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Optional, Tuple

from modules import bio_link, bio_link_storage, live_profile_checks

# ---------------------------------------------------------------------------
# تنظیمات از محیط (بدون تغییر در فایل‌های حساس)
# ---------------------------------------------------------------------------

STATUS_OK = "ok"
STATUS_EMPTY = "empty"
STATUS_NO_ACCESS = "no_access"
STATUS_ERROR = "error"
STATUS_FLOOD = "flood_wait"


def _env_int(name: str, default: int, minimum: int = 0, maximum: int = 10_000_000) -> int:
    try:
        value = int(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def _env_float(name: str, default: float, minimum: float = 0.0, maximum: float = 3600.0) -> float:
    try:
        value = float(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def scan_limit() -> int:
    return _env_int("BIO_LINK_SCAN_LIMIT", 200, 1, 5000)


def scan_interval() -> int:
    return _env_int("BIO_LINK_SCAN_INTERVAL", 6 * 60 * 60, 300, 7 * 24 * 60 * 60)


def scan_budget() -> float:
    return _env_float("BIO_LINK_SCAN_BUDGET", 120.0, 5.0, 3600.0)


def rpc_delay() -> float:
    return _env_float("BIO_LINK_RPC_DELAY", 0.4, 0.0, 30.0)


def fetch_timeout() -> float:
    return _env_float("BIO_LINK_FETCH_TIMEOUT", 20.0, 2.0, 120.0)


def check_on_message() -> bool:
    return _env_int("BIO_LINK_CHECK_ON_MESSAGE", 1, 0, 1) == 1


def check_on_join() -> bool:
    return _env_int("BIO_LINK_CHECK_ON_JOIN", 1, 0, 1) == 1


def await_first_check() -> bool:
    """آیا مسیرِ پیام برای بررسیِ اولین بیو منتظر بماند؟ (پیش‌فرض: خیر)

    بررسیِ بیو یک RPC خارجی است و حتی ``asyncio.wait_for`` نمی‌تواند تأخیرِ
    واقعی را تضمین کند اگر کلاینت/لایهٔ RPC هنگام لغو دیر پاک‌سازی کند. برای
    همین مسیرِ زنده به‌طور پیش‌فرض فقط کار را صف می‌کند؛ پیام فوری پردازش
    می‌شود و نتیجهٔ تازه ادامهٔ رسیدگی به همان پیام را فعال می‌کند. برای برگشت به
    رفتارِ قبلی باید صریحاً ``BIO_LINK_AWAIT_FIRST_CHECK=1`` تنظیم شود.
    """
    return _env_int("BIO_LINK_AWAIT_FIRST_CHECK", 0, 0, 1) == 1


def refresh_timeout() -> float:
    """سقفِ انتظارِ «شاهدِ تازه» پیش از مجازات (ثانیه).

    ⏱️ راندِ ۱۷: قبلاً ``fetch_timeout()+1`` (~۲۱s) بود — یک مجازات می‌توانست
    مسیرِ پیام را ثانیه‌ها نگه دارد. حالا ۱٫۵s؛ اگر نرسد یعنی شاهد تازه
    نداریم و این پیام مجازات نمی‌شود (جهتِ امن)، پیامِ بعدی تلاش می‌کند.
    """
    return _env_float("BIO_LINK_REFRESH_TIMEOUT", 1.5, 0.05, 30.0)


def await_timeout() -> float:
    """سقف انتظار برای بررسی بیو هنگام اولین پیام (ثانیه).

    ⏱️ راندِ ۱۴: پیش‌فرض از ۸ ثانیه به ۰٫۴۵ ثانیه کاهش یافت — درست زیرِ
    آستانهٔ ۵۰۰ میلی‌ثانیه‌ای گزارشِ کندی. RPCِ سریع (کشِ Governor خالی)
    همان اولین پیام را مجازات می‌کند؛ RPCِ کند همین‌جا قطع می‌شود و به
    پس‌زمینه می‌رود تا مسیرِ پیام بلوکه نماند.
    """
    return _env_float("BIO_LINK_AWAIT_TIMEOUT", 0.45, 0.05, 30.0)


def auto_scan_members() -> bool:
    """اسکن دوره‌ای «همهٔ اعضا» — پیش‌فرض خاموش.

    سیاست پیش‌فرض: فقط کاربرانی که در گروه پیام می‌دهند بررسی می‌شوند.
    اسکن کامل اعضا فقط با دستور «بررسی بیو» یا با روشن کردن این گزینه.
    """
    return _env_int("BIO_LINK_AUTO_SCAN_MEMBERS", 0, 0, 1) == 1


def skip_native_admins() -> bool:
    """ادمین/مالکِ خودِ گروه (نقش سروش) معاف باشد؟ (پیش‌فرض: بله)"""
    return _env_int("BIO_LINK_SKIP_NATIVE_ADMINS", 1, 0, 1) == 1


def start_delay() -> float:
    return _env_float("BIO_LINK_START_DELAY", 120.0, 0.0, 3600.0)


MAX_PENDING = _env_int("BIO_LINK_MAX_PENDING", 400, 10, 5000)

_pending: dict = {}
_jobs: dict = {}
_next_live_start = 0.0
_live_start_lock = None
_inflight: set = set()
# کاربرانی که سرویس برایشان خطا/محدودیت داده است، تا مدتی بررسی نمی‌شوند تا
# پیام‌های پیاپی همان کاربر یک RPC در هر پیام نسازند.
_retry_after: dict = {}
RETRY_AFTER_ERROR_SECONDS = _env_int("BIO_LINK_ERROR_RETRY_SECONDS", 30, 5, 86400)

# «تازگیِ لازم برای مجازات»: تصمیم مجازات هرگز بر پایهٔ رکورد کهنه گرفته
# نمی‌شود. اگر رکورد «لینک دارد» از این مدت قدیمی‌تر باشد، یک‌بار (و فقط
# یک‌بار در هر پنجره) بیو دوباره خوانده می‌شود؛ چون کاربر ممکن است لینک را
# حذف کرده باشد و نباید تا ۶ ساعت (TTL) بابت بیوی قبلی مجازات شود.
# ۱۲۰ ثانیه کوتاه بود: کاربری که لینک را برمی‌داشت، در همان پنجره با سه پیامِ
# پشت‌سرهم بن می‌شد (بازتولیدشده). حالا شاهدِ «دقیقه‌ای» مجازات نمی‌کند و
# خواندنِ زنده هم از کش نمی‌آید.
PUNISH_FRESHNESS_SECONDS = _env_int(
    "BIO_LINK_PUNISH_FRESHNESS_SECONDS", 60, 15, 86400
)
_semaphore: Optional[asyncio.Semaphore] = None
_group_locks: dict = {}
_last_flood_until = 0.0


def _loop_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(2)
    return _semaphore


def _log(bot, message: str, *, error: bool = False):
    """لاگ ایمن: فقط شناسهٔ عددی و وضعیت؛ هرگز متن بیو یا اطلاعات نشست."""
    logger = getattr(bot, "logger", None)
    try:
        if error:
            logger.log_error(f"BIO LINK {message}")
        else:
            logger.log_info(f"BIO LINK {message}")
    except Exception:
        pass


def _display_name(user) -> Optional[str]:
    """نام نمایشی عمومی کاربر برای گزارش؛ بدون RPC و بدون اطلاعات حساس."""
    if user is None:
        return None
    username = getattr(user, "username", None)
    if username:
        return f"@{str(username).lstrip('@')}"
    first = (getattr(user, "first_name", None) or "").strip()
    last = (getattr(user, "last_name", None) or "").strip()
    full = (first + " " + last).strip()
    return full or None


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# لایهٔ API
# ---------------------------------------------------------------------------

def _classify_error(error: Exception) -> str:
    name = type(error).__name__.lower()
    text = str(error).lower()
    if "flood" in name or "floodwait" in text or "too many requests" in text:
        return STATUS_FLOOD
    if "privacy" in name or "privacy" in text or "not enough rights" in text:
        return STATUS_NO_ACCESS
    if "deactivated" in text or "usernotparticipant" in name:
        return STATUS_NO_ACCESS
    return STATUS_ERROR


async def fetch_about(bot, user, *,
                      use_cache: bool = True) -> Tuple[str, Optional[str]]:
    """خواندن بیوگرافی یک کاربر از سرویس.

    خروجی ``(status, about)``؛ ``status`` یکی از ``ok`` ، ``empty`` ،
    ``no_access`` ، ``flood_wait`` ، ``error`` است.
    """
    client = getattr(bot, "client", None)
    if client is None:
        return STATUS_ERROR, None

    try:
        from splusthon.tl.functions.users import GetFullUserRequest
    except Exception:  # pragma: no cover - کتابخانه در محیط تست نصب نیست
        return STATUS_ERROR, None

    request_input = None
    try:
        from splusthon import utils as splus_utils
        request_input = splus_utils.get_input_user(user)
    except Exception:
        request_input = None

    if request_input is None:
        try:
            request_input = await asyncio.wait_for(
                client.get_input_entity(user), timeout=fetch_timeout()
            )
        except asyncio.TimeoutError:
            return STATUS_ERROR, None
        except Exception as error:
            return _classify_error(error), None

    async def _fetch_full_user():
        try:
            # همان RPC با «پروفایل گارد» مشترک است (یک رفت‌وبرگشت برای هر دو).
            from modules import full_user_shared
            full = await full_user_shared.get_full_user(
                client, lambda: GetFullUserRequest(request_input),
                getattr(user, "id", None), timeout=fetch_timeout(),
                fresh=not use_cache,
            )
        except asyncio.TimeoutError:
            return STATUS_ERROR, None
        except asyncio.CancelledError:
            raise
        except Exception as error:
            return _classify_error(error), None

        full_user = getattr(full, "full_user", None)
        if full_user is None:
            return STATUS_NO_ACCESS, None
        response_id = getattr(full_user, 'id', None)
        if response_id is not None and response_id != getattr(user, 'id', None):
            return STATUS_ERROR, None
        about = getattr(full_user, "about", None)
        if about is None or not str(about).strip():
            return STATUS_EMPTY, None
        return STATUS_OK, str(about)

    # 👤 پروفایل یک چیزِ «کاربری» است، نه «گروهی»: بدونِ کش، همان کاربر در
    # چند گروه ⇒ چند GetFullUserRequest پشتِ‌سرِهم (لاگ 22:54:01.834).
    # کشِ ۴۵ ثانیه‌ای + coalescing این تکرار را حذف می‌کند.
    try:
        from modules import user_profile_cache
        user_id = getattr(user, "id", None)
        if user_id is not None and use_cache:
            value = await user_profile_cache.get_about(
                user_id, _fetch_full_user,
                logger=getattr(bot, "logger", None),
                ttl=live_profile_checks.recheck_seconds(), scope=id(client),
            )
            if isinstance(value, (tuple, list)) and len(value) == 2:
                return value[0], value[1]
    except Exception as cache_error:
        _log(bot, f"CACHE FAILED user_id={getattr(user, 'id', None)} "
                  f"error={type(cache_error).__name__}")
    return await _fetch_full_user()


# ---------------------------------------------------------------------------
# معافیت‌ها: مالک ربات، مالک گروه، ادمین ثبت‌شده، ادمین واقعی گروه، VIP
# ---------------------------------------------------------------------------

ADMIN_ROLE_NAMES = ("creator", "admin", "owner")


def local_exemption(chat_id, user_id, username=None) -> Optional[str]:
    """معافیت‌های ارزان و محلی (بدون RPC): مالک/ادمین ثبت‌شده/VIP/مالک ربات."""
    try:
        from modules.admin_tools import has_admin_permission
        if has_admin_permission(chat_id, user_id, username):
            return "admin"
    except Exception:
        pass
    try:
        from modules import vip_storage
        if vip_storage.is_vip(chat_id, user_id):
            return "vip"
    except Exception:
        pass
    return None


def _participant_role_name(participant) -> Optional[str]:
    name = type(participant).__name__.lower()
    for role in ADMIN_ROLE_NAMES:
        if role in name:
            return role
    return None


async def fetch_native_role(bot, chat_id, user) -> Optional[str]:
    """نقش واقعی کاربر در گروه سروش را می‌خواند؛ ``None`` یعنی عضو عادی/نامعلوم.

    فقط یک‌بار در هر TTL برای هر کاربر صدا زده می‌شود (نه در مسیر هر پیام).
    """
    client = getattr(bot, "client", None)
    if client is None or not skip_native_admins():
        return None
    # سریع‌ترین راه: نقش همراه رویداد آمده باشد.
    role = _participant_role_name(getattr(user, "participant", None))
    if role:
        return role
    try:
        from splusthon.tl.functions.channels import GetParticipantRequest
        from splusthon import utils as splus_utils
    except Exception:  # pragma: no cover
        return None
    try:
        from modules.manage_features.peers import group_peer
        channel = group_peer(bot, chat_id)
        participant_input = await asyncio.wait_for(
            client.get_input_entity(user), timeout=fetch_timeout()
        )
        result = await asyncio.wait_for(
            client(
                GetParticipantRequest(
                    channel=channel, participant=participant_input
                )
            ),
            timeout=fetch_timeout(),
        )
        return _participant_role_name(getattr(result, "participant", None))
    except asyncio.CancelledError:
        raise
    except Exception:
        # نبود دسترسی/خطا یعنی «نامعلوم»؛ در این حالت کاربر عادی فرض می‌شود
        # اما هرگز به‌خاطر ندانستن نقش، اخطار اضافه نمی‌گیرد.
        return None


# ---------------------------------------------------------------------------
# مسیر گرم: خواندن سریع و بدون RPC
# ---------------------------------------------------------------------------

def link_state(chat_id, user_id) -> Tuple[bool, Optional[str]]:
    """``(لینک دارد؟، برچسب)`` از حافظه/دیسک — بدون هیچ RPC."""
    if not user_id:
        return False, None
    try:
        record = bio_link_storage.get_user(chat_id, user_id)
    except Exception:
        return False, None
    if not isinstance(record, dict):
        return False, None
    if record.get("exempt"):
        return False, None
    if record.get("link"):
        return True, record.get("label")
    return False, None


def needs_check(chat_id, user_id) -> bool:
    """آیا وضعیت این کاربر قدیمی/ناموجود است و باید تازه شود."""
    record = bio_link_storage.get_user(chat_id, user_id)
    if not isinstance(record, dict):
        return True
    checked_at = float(record.get("checked_at") or 0)
    if (time.time() - checked_at) >= min(bio_link_storage.ttl_seconds(),
                                         live_profile_checks.recheck_seconds()):
        return True
    # خطای API باید دیرتر ولی دوباره بررسی شود (نه هر پیام).
    return record.get("status") in {STATUS_ERROR, STATUS_FLOOD, STATUS_NO_ACCESS}


# ---------------------------------------------------------------------------
# بررسی یک کاربر
# ---------------------------------------------------------------------------

class _FreshEvidenceRequired(Exception):
    """شاهدِ تازه لازم بود ولی سرویس جواب نداد؛ وضعیتِ قبلی نباید مجازات کند."""


async def check_user(bot, chat_id, user, *, force: bool = False,
                     require_live: bool = False) -> Optional[dict]:
    """بیوگرافی یک کاربر را می‌خواند و نتیجه را پایدار ذخیره می‌کند.

    ``require_live=True`` یعنی «فقط خواندنِ زندهٔ الان معتبر است» (مسیرِ
    تصمیم مجازات): اگر پروفایل از کش بیاید یا سرویس خطا بدهد،
    ``_FreshEvidenceRequired`` بالا می‌رود تا فراخوان با شاهدِ کهنه تصمیم
    نگیرد. کشِ ۴۵ ثانیه‌ای اینجا قبلاً باعث می‌شد بیوی *قبلی* دوباره تأیید
    شود و کاربری که لینک را برداشته باز هم اخطار/مجازات بگیرد.
    """
    user_id = _safe_int(getattr(user, "id", user if isinstance(user, int) else 0))
    if not user_id:
        return None
    if not bio_link_storage.is_enabled(chat_id):
        return None
    if not force and not needs_check(chat_id, user_id):
        return bio_link_storage.get_user(chat_id, user_id)

    display_name = _display_name(user)

    # معافیت محلی (مالک/ادمین ثبت‌شده/VIP) — بدون هیچ RPC.
    exempt = local_exemption(chat_id, user_id, getattr(user, "username", None))
    if not exempt and require_live:
        # 🔐 در تصمیمِ مجازات، نقشِ واقعی گروه هم یک‌بار خوانده می‌شود:
        # ادمینِ گروه هرگز نباید بابت بیو اخطار/بن بگیرد.
        try:
            exempt = await fetch_native_role(bot, chat_id, user)
        except Exception:
            exempt = None
    if exempt:
        bio_link_storage.set_user(
            chat_id, user_id, link=False, label=None, status=STATUS_OK,
            bio_len=0, name=display_name, exempt=exempt,
        )
        return bio_link_storage.get_user(chat_id, user_id)

    status, about = await fetch_about(bot, user, use_cache=not require_live)
    if require_live and status not in {STATUS_OK, STATUS_EMPTY}:
        # شاهدِ تازه نداریم (خطا/بدون دسترسی/فلوود) → تصمیم مجازات ممنوع.
        raise _FreshEvidenceRequired(status)
    label = None
    if status == STATUS_OK:
        has, label = bio_link.analyze(
            about, detect_username=bio_link_storage.detect_username(chat_id)
        )
    elif status == STATUS_EMPTY:
        has, label = False, None
    else:
        # نبود دسترسی/خطا: هرگز به‌عنوان تخلف ثبت نمی‌شود.
        bio_link_storage.set_user(
            chat_id, user_id,
            link=False, label=None, status=status, bio_len=0,
            name=display_name,
        )
        if status in {STATUS_ERROR, STATUS_FLOOD, STATUS_NO_ACCESS}:
            _retry_after[(str(chat_id), str(user_id))] = (
                time.time() + RETRY_AFTER_ERROR_SECONDS
            )
        _log(bot, f"CHECK user_id={user_id} chat_id={chat_id} status={status}")
        return bio_link_storage.get_user(chat_id, user_id)

    # ادمین/مالک واقعی گروه: همان لحظه شناسایی و برای همیشه (تا انقضای TTL)
    # معاف ثبت می‌شود تا نه اخطار بگیرد و نه پیامی از او حذف شود.
    if has and not require_live:
        role = await fetch_native_role(bot, chat_id, user)
        if role:
            bio_link_storage.set_user(
                chat_id, user_id, link=True, label=label, status=STATUS_OK,
                bio_len=len(about or ""), name=display_name, exempt=role,
            )
            _log(
                bot,
                f"CHECK user_id={user_id} chat_id={chat_id} link=True "
                f"exempt={role}",
            )
            return bio_link_storage.get_user(chat_id, user_id)

    record = bio_link_storage.set_user(
        chat_id, user_id,
        link=has,
        label=label,
        status=STATUS_OK,
        bio_len=len(about or ""),
        name=display_name,
    )
    _log(
        bot,
        "CHECK "
        f"user_id={user_id} chat_id={chat_id} status={STATUS_OK} "
        f"link={bool(has)} label={label!r} bio_len={len(about or '')}",
    )
    return record



def needs_refresh_before_punish(chat_id, user_id) -> bool:
    """آیا شاهد موجود برای مجازات «کهنه» است و باید تازه شود؟"""
    if not user_id:
        return False
    record = bio_link_storage.get_user(chat_id, user_id)
    if not isinstance(record, dict):
        # رکوردی نیست؛ مسیر عادی (ensure_user_now) تصمیم می‌گیرد.
        return False
    if not record.get("link"):
        return False
    if record.get("exempt"):
        return False
    try:
        checked_at = float(record.get("checked_at") or 0)
    except (TypeError, ValueError):
        return True
    return (time.time() - checked_at) >= min(PUNISH_FRESHNESS_SECONDS,
                                             live_profile_checks.recheck_seconds())


async def refresh_before_punish(bot, chat_id, user) -> Optional[dict]:
    """بیوگرافی را پیش از مجازات تازه می‌کند (حداکثر یک RPC در هر پنجره).

    خروجی ``None`` یعنی «شاهد تازه نداریم» و در این حالت فراخوان **نباید**
    مجازات کند: دادهٔ قدیمی یا خطای API هرگز مدرک تخلف نیست.

    بدون RPC اضافه در مسیر گرم: اگر رکورد تازه باشد، همان رکورد برمی‌گردد.
    """
    user_id = _safe_int(getattr(user, "id", 0))
    if not user_id:
        return None
    try:
        if not bio_link_storage.is_enabled(chat_id):
            return None
    except Exception:
        return None
    if not needs_refresh_before_punish(chat_id, user_id):
        return bio_link_storage.get_user(chat_id, user_id)
    if _safe_int(getattr(bot, "bot_account_id", 0)) == user_id:
        return None
    key = (str(chat_id), str(user_id))
    if time.time() < _retry_after.get(key, 0.0):
        _log(bot, f"REFRESH SKIPPED (retry window) user_id={user_id} "
                  f"chat_id={chat_id}")
        return None
    if key in _inflight:
        # یک بررسی همین حالا در جریان است؛ این پیام با شاهد کهنه مجازات نمی‌شود.
        return None
    _inflight.add(key)
    try:
        # ⏱️ راندِ ۱۷: سقفِ قبلی ``fetch_timeout()+1`` یعنی ~۲۱ ثانیه inline
        # بود (و انتظارِ semaphore هم بیرونِ سقف). حالا سقفِ اختصاصیِ ۱٫۵s
        # (BIO_LINK_REFRESH_TIMEOUT) کلِ «صف + RPC» را می‌پوشاند؛ اگر نرسید،
        # ``None`` برمی‌گردد یعنی «شاهد تازه نداریم» → این پیام مجازات
        # نمی‌شود (جهتِ امن) و پیامِ بعدی دوباره تلاش می‌کند.
        async def _queued_refresh():
            async with _loop_semaphore():
                # 🧊 «شاهدِ تازه» یعنی خواندنِ همین حالا؛ نه کشِ ۴۵ ثانیه‌ای.
                # اگر بیو در همین پنجره عوض شده باشد، فقط این خواندن می‌فهمد.
                return await check_user(
                    bot, chat_id, user, force=True, require_live=True
                )

        record = await asyncio.wait_for(
            _queued_refresh(), timeout=refresh_timeout(),
        )
        fresh = record if isinstance(record, dict) else bio_link_storage.get_user(chat_id, user_id)
        if isinstance(fresh, dict):
            if fresh.get("link"):
                _log(bot, f"REFRESH CONFIRMED user_id={user_id} chat_id={chat_id} "
                          f"label={fresh.get('label')!r}")
            else:
                # 🧹 اصلاح وضعیت تخلف قبلی: رکورد تازه جای رکورد کهنه را
                # می‌گیرد، کاربر از «لیست لینک بیو» بیرون می‌آید و پیام‌های
                # بعدی‌اش دیگر به‌خاطر بیوی قبلی مجازات نمی‌شوند.
                _log(bot, f"REFRESH CLEARED user_id={user_id} chat_id={chat_id} "
                          f"(لینک از بیو حذف شده)")
        return fresh
    except asyncio.CancelledError:
        raise
    except _FreshEvidenceRequired as no_evidence:
        _log(bot, f"REFRESH NO FRESH EVIDENCE user_id={user_id} "
                  f"chat_id={chat_id} status={no_evidence}")
        return None
    except Exception as error:
        _retry_after[key] = time.time() + RETRY_AFTER_ERROR_SECONDS
        _log(
            bot,
            f"REFRESH FAILED user_id={user_id} chat_id={chat_id} "
            f"error={type(error).__name__}",
            error=True,
        )
        return None
    finally:
        _inflight.discard(key)

async def ensure_user_now(bot, chat_id, user) -> Optional[dict]:
    """بیوی کاربر را همین حالا (در حد یک RPC) می‌خواند تا اولین پیام هم بررسی شود.

    اگر وضعیت تازه باشد، هیچ RPC انجام نمی‌شود. اگر سرویس کند/خطا بدهد،
    بررسی به پس‌زمینه منتقل می‌شود و پیام فعلی بدون تخلف پردازش می‌گردد.
    """
    if not check_on_message():
        return None
    user_id = _safe_int(getattr(user, "id", 0))
    if not user_id or user_id == _safe_int(getattr(bot, "bot_account_id", 0)):
        return None
    try:
        if not bio_link_storage.is_enabled(chat_id):
            return None
    except Exception:
        return None
    key = (str(chat_id), str(user_id))
    if time.time() < _retry_after.get(key, 0.0):
        return bio_link_storage.get_user(chat_id, user_id)
    if not needs_check(chat_id, user_id):
        return bio_link_storage.get_user(chat_id, user_id)
    if key in _inflight:
        return bio_link_storage.get_user(chat_id, user_id)
    _inflight.add(key)
    try:
        # ⏱️ راندِ ۱۷: انتظارِ semaphore باید **داخلِ** سقف باشد، نه بیرونِ
        # آن. قبلاً صفِ semaphore + RPC با هم می‌شدند ۵۸۰ تا ۷۰۰ms یعنی
        # بیشتر از سقفِ ۰٫۴۵ (زیرمرحلهٔ bio_check در گزارشِ تجمیعی لو داد).
        # حالا کلِ «صف + RPC» با wait_for سقف‌دار است؛ سرِ سقف → پس‌زمینه.
        async def _queued_check():
            async with _loop_semaphore():
                return await check_user(bot, chat_id, user)

        return await asyncio.wait_for(_queued_check(), timeout=await_timeout())
    except asyncio.TimeoutError:
        _log(bot, f"CHECK TIMEOUT user_id={user_id} chat_id={chat_id}")
        # wait_for has finished cancelling the inline check. Release ownership
        # BEFORE enqueueing: schedule_check rejects keys still in _inflight.
        _inflight.discard(key)
        schedule_check(bot, chat_id, user)
        return bio_link_storage.get_user(chat_id, user_id)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        _log(
            bot,
            f"CHECK FAILED user_id={user_id} chat_id={chat_id} "
            f"error={type(error).__name__}",
            error=True,
        )
        return bio_link_storage.get_user(chat_id, user_id)
    finally:
        _inflight.discard(key)


def schedule_check(bot, chat_id, user):
    """Bounded live check with a joinable task, not one drain task per message."""
    if not check_on_message():
        return False
    user_id = _safe_int(getattr(user, 'id', 0))
    if not user_id or user_id == _safe_int(getattr(bot, 'bot_account_id', 0)):
        return False
    if not bio_link_storage.is_enabled(chat_id):
        return False
    key = (str(chat_id), str(user_id))
    if (time.time() < _retry_after.get(key, 0.0) or not needs_check(chat_id, user_id)
            or key in _inflight or key in _jobs or len(_jobs) >= MAX_PENDING):
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    _pending[key] = (bot, chat_id, user, time.time())

    async def run():
        async def queued():
            global _next_live_start, _live_start_lock
            async with _loop_semaphore():
                # Keep the configured RPC pacing, but do not sleep after a
                # completed result before its source message can be handled.
                if _live_start_lock is None:
                    _live_start_lock = asyncio.Lock()
                async with _live_start_lock:
                    wait = _next_live_start - time.monotonic()
                    if wait > 0:
                        await asyncio.sleep(wait)
                    # Reserve from the actual wake-up time: delayed timers must
                    # not release several previously reserved starts in a burst.
                    _next_live_start = time.monotonic() + rpc_delay()
                _inflight.add(key)
                return await check_user(bot, chat_id, user)
        try:
            return await asyncio.wait_for(queued(), live_profile_checks.JOB_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _retry_after[key] = time.time() + RETRY_AFTER_ERROR_SECONDS
            _log(bot, 'PENDING CHECK FAILED error=' + type(error).__name__, error=True)
            return None
        finally:
            _pending.pop(key, None)
            _inflight.discard(key)
            if _jobs.get(key) is asyncio.current_task():
                _jobs.pop(key, None)
    _jobs[key] = loop.create_task(run(), name='bio-link-check')
    return True


async def wait_for_check(bot, chat_id, user):
    """Wait off the handler for the already scheduled check; never replay it."""
    key = (str(chat_id), str(_safe_int(getattr(user, 'id', 0))))
    task = _jobs.get(key)
    if task is None:
        schedule_check(bot, chat_id, user)
        task = _jobs.get(key)
    if task is not None:
        await asyncio.shield(task)
    record = bio_link_storage.get_user(chat_id, getattr(user, 'id', 0))
    if (not isinstance(record, dict) or record.get('status') not in {STATUS_OK, STATUS_EMPTY}
            or needs_check(chat_id, getattr(user, 'id', 0))
            or needs_refresh_before_punish(chat_id, getattr(user, 'id', 0))):
        return None
    return record


async def _drain_pending():
    # Compatibility for internal/test callers; scheduling is now single-flight.
    tasks = list(_jobs.values())
    if tasks:
        await asyncio.gather(*(asyncio.shield(task) for task in tasks))


# ---------------------------------------------------------------------------
# اسکن اعضای گروه
# ---------------------------------------------------------------------------

def _participant_is_admin(user) -> bool:
    """ادمین/سازندهٔ گروه در نتیجهٔ getParticipants نباید اسکن شود."""
    participant = getattr(user, "participant", None)
    if participant is None:
        return False
    for attr in ("is_admin", "is_creator", "admin_rights"):
        try:
            value = getattr(participant, attr, None)
        except Exception:
            value = None
        if attr == "admin_rights":
            if value is not None:
                return True
        elif value:
            return True
    return False


def _group_lock(key: str) -> asyncio.Lock:
    lock = _group_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _group_locks[key] = lock
    return lock


async def _resolve_chat(bot, chat_id):
    client = getattr(bot, "client", None)
    if client is None:
        return None
    try:
        peer = getattr(bot, "reply_input_peer_cache", {}).get(chat_id)
        if peer is not None:
            return peer
    except Exception:
        pass
    key = _safe_int(chat_id)
    for candidate in (chat_id, key):
        try:
            return await asyncio.wait_for(
                client.get_input_entity(candidate), timeout=fetch_timeout()
            )
        except Exception:
            continue
    return None


async def scan_group(bot, chat_id, *, limit: Optional[int] = None,
                     logger=None, force: bool = False) -> dict:
    """بررسی بیوی اعضای یک گروه با سقف، بودجهٔ زمانی و فاصلهٔ RPC.

    نتیجهٔ اسکن پایدار ذخیره می‌شود تا دور بعد فقط وضعیت‌های کهنه را
    تازه کند (نه همه‌چیز را).
    """
    global _last_flood_until
    summary = {
        "chat_id": chat_id, "checked": 0, "found": 0,
        "skipped": 0, "failed": 0, "status": STATUS_OK,
    }
    if not bio_link_storage.is_enabled(chat_id):
        summary["status"] = "disabled"
        return summary

    client = getattr(bot, "client", None)
    if client is None or not hasattr(client, "iter_participants"):
        summary["status"] = STATUS_ERROR
        return summary

    if time.time() < _last_flood_until:
        summary["status"] = STATUS_FLOOD
        return summary

    lock = _group_lock(str(chat_id))
    if lock.locked():
        summary["status"] = "busy"
        return summary

    async with lock:
        entity = await _resolve_chat(bot, chat_id)
        if entity is None:
            summary["status"] = STATUS_NO_ACCESS
            bio_link_storage.mark_scan(chat_id, status=STATUS_NO_ACCESS)
            _log(bot, f"SCAN chat_id={chat_id} status={STATUS_NO_ACCESS}", error=True)
            return summary

        cap = int(limit or scan_limit())
        budget = scan_budget()
        started = time.monotonic()
        detect_username = bio_link_storage.detect_username(chat_id)

        try:
            async for user in client.iter_participants(entity, limit=cap):
                if user is None:
                    continue
                if time.monotonic() - started > budget:
                    summary["status"] = "partial"
                    break
                if getattr(user, "bot", False) or getattr(user, "is_self", False):
                    summary["skipped"] += 1
                    continue
                user_id = _safe_int(getattr(user, "id", 0))
                if not user_id or user_id == _safe_int(getattr(bot, "bot_account_id", 0)):
                    summary["skipped"] += 1
                    continue
                if _participant_is_admin(user):
                    summary["skipped"] += 1
                    continue
                if not force and not needs_check(chat_id, user_id):
                    summary["skipped"] += 1
                    continue

                display_name = _display_name(user)
                status, about = await fetch_about(bot, user)
                if status == STATUS_FLOOD:
                    # سرویس محدودیت گذاشته؛ اسکن بعدی دیرتر.
                    _last_flood_until = time.time() + 300
                    summary["status"] = STATUS_FLOOD
                    break
                if status in {STATUS_ERROR, STATUS_NO_ACCESS}:
                    summary["failed"] += 1
                    bio_link_storage.set_user(
                        chat_id, user_id, link=False, label=None,
                        status=status, bio_len=0, name=display_name,
                    )
                else:
                    has, label = (
                        bio_link.analyze(about, detect_username=detect_username)
                        if status == STATUS_OK else (False, None)
                    )
                    exempt = local_exemption(
                        chat_id, user_id, getattr(user, "username", None)
                    )
                    if not exempt and has:
                        exempt = _participant_role_name(
                            getattr(user, "participant", None)
                        )
                    bio_link_storage.set_user(
                        chat_id, user_id, link=has, label=label,
                        status=STATUS_OK, bio_len=len(about or ""),
                        name=display_name, exempt=exempt,
                    )
                    summary["checked"] += 1
                    if has:
                        summary["found"] += 1
                delay = rpc_delay()
                if delay:
                    await asyncio.sleep(delay)
        except asyncio.CancelledError:
            bio_link_storage.flush()
            raise
        except Exception as error:
            summary["status"] = _classify_error(error)
            _log(
                bot,
                f"SCAN chat_id={chat_id} failed error={type(error).__name__}",
                error=True,
            )

        bio_link_storage.flush()
        bio_link_storage.mark_scan(
            chat_id,
            checked=summary["checked"],
            found=summary["found"],
            skipped=summary["skipped"],
            failed=summary["failed"],
            status=summary["status"],
        )
        _log(
            bot,
            "SCAN DONE "
            f"chat_id={chat_id} checked={summary['checked']} "
            f"found={summary['found']} skipped={summary['skipped']} "
            f"failed={summary['failed']} status={summary['status']}",
        )
        return summary


# ---------------------------------------------------------------------------
# ناظر دوره‌ای
# ---------------------------------------------------------------------------

def active_groups():
    """شناسهٔ گروه‌های فعالِ ثبت‌شده در ربات."""
    try:
        from modules import group_storage
        data = group_storage.load_groups()
    except Exception:
        return []
    groups = []
    for key, record in (data or {}).items():
        if not isinstance(record, dict):
            continue
        if not record.get("active"):
            continue
        value = _safe_int(key)
        if value:
            groups.append(value)
    return groups


async def watcher(bot, logger=None):
    """اسکن دوره‌ای گروه‌های فعال — سبک، با فاصله و بدون حلقهٔ تنگ."""
    initial = start_delay()
    if initial:
        await asyncio.sleep(initial)
    while True:
        try:
            if not auto_scan_members():
                # سیاست پیش‌فرض: «فقط کسانی که پیام می‌دهند». اسکن کامل اعضا
                # فقط با دستور «بررسی بیو» یا BIO_LINK_AUTO_SCAN_MEMBERS=1.
                await asyncio.sleep(scan_interval())
                continue
            # 🪶 کاهش‌بارِ خودکار: اسکنِ دوره‌ایِ اعضا کم‌اولویت است؛ وقتی
            # اتصال کند یا صف‌ها سنگین شوند این پاس عقب می‌افتد تا مدیریتِ
            # حیاتی و پاسخ‌های ضروری قربانی نشوند. اسکنِ «هنگامِ پیام» و
            # دستورِ دستی «بررسی بیو» از این مسیر عبور نمی‌کنند و دست‌نخورده
            # می‌مانند.
            from modules import load_shedding

            if load_shedding.should_defer(bot, "bio_link.member_scan"):
                await asyncio.sleep(
                    load_shedding.stretch(
                        bot, "bio_link.member_scan", scan_interval()
                    )
                )
                continue
            groups = active_groups()
            for chat_id in groups:
                try:
                    if not bio_link_storage.is_enabled(chat_id):
                        continue
                    await scan_group(bot, chat_id, logger=logger)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    _log(bot, f"WATCHER group={chat_id} error={type(error).__name__}", error=True)
                await asyncio.sleep(max(5.0, rpc_delay()))
            try:
                bio_link_storage.flush()
            except Exception:
                pass
        except asyncio.CancelledError:
            bio_link_storage.flush()
            raise
        except Exception as error:
            _log(bot, f"WATCHER LOOP error={type(error).__name__}", error=True)
        await asyncio.sleep(scan_interval())


def reset_runtime_state():
    """پاک کردن state درون‌حافظه — فقط برای تست."""
    global _semaphore, _last_flood_until, _next_live_start, _live_start_lock
    for task in list(_jobs.values()):
        if not task.done() and task.get_loop().is_running():
            task.cancel()
    _jobs.clear()
    _pending.clear()
    _inflight.clear()
    _retry_after.clear()
    _group_locks.clear()
    _semaphore = None
    _last_flood_until = 0.0
    _next_live_start = 0.0
    _live_start_lock = None

# ---------------------------------------------------------------------------
# دستورهای متنی (فقط ادمین/مالک گروه؛ بررسی مجوز در هندلر انجام می‌شود)
# ---------------------------------------------------------------------------

# ترتیب مهم است: عبارت‌های بلندتر اول تا «لغو فیلتر لینک بیو» با
# «فیلتر لینک بیو» جابه‌جا نشود.
_COMMANDS = (
    ("لغو فیلتر لینک بیو", "disable"),
    ("فیلتر لینک بیو", "enable"),
    ("وضعیت لینک بیو", "status"),
    ("وضعیت فیلتر لینک بیو", "status"),
    ("بررسی بیو", "scan"),
    ("اسکن بیو", "scan"),
    ("لیست لینک بیو", "list"),
    ("پاک لیست لینک بیو", "clear"),
    ("فیلتر آیدی بیو", "username_on"),
    ("لغو فیلتر آیدی بیو", "username_off"),
)


def normalize_text(text: str) -> str:
    """متن دستور را برای مقایسه یکدست می‌کند (پیشوند ! و / و . حذف می‌شود)."""
    value = str(text or "").strip()
    while value[:1] in {"!", "/", "."}:
        value = value[1:].lstrip()
    # نیم‌فاصله و فاصله‌های تکراری
    value = value.replace("\u200c", " ").replace("\u200f", "").replace("\u200e", "")
    return " ".join(value.split())


def match_command(text: str) -> Optional[str]:
    """تشخیص دستور این قابلیت؛ خروجی نام عمل یا ``None``."""
    value = normalize_text(text)
    if not value:
        return None
    for phrase, action in _COMMANDS:
        if value == phrase:
            return action
    return None


def is_command(text: str) -> bool:
    """``True`` اگر متن یکی از دستورهای این قابلیت باشد."""
    return match_command(text) is not None
