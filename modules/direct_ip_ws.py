"""اتصال مستقیم به IP سرور سروش‌پلاس با حفظ کاملِ SNI / گواهی / Host / Origin.

مشکل
----
لایهٔ شبکهٔ SPlusthon نشانی ``im-server.splus.ir`` را مستقیم به ``aiohttp``
می‌دهد تا DNS انجام شود. هر بارِ ساختِ سشن (اولین اتصال، هر reconnect،
exported sender های media/DC) یک ``getaddrinfo`` کامل می‌گیرد که روی
Termux/موبایل گاهی صدها میلی‌ثانیه طول می‌کشد و اگر DNS شکست بخورد یا
آدرسِ غلط برگرداند، کل اتصال می‌افتد.

راه‌حلِ سازگار با معماری کتابخانه
----------------------------------
کتابخانه روی ``aiohttp`` سوار است و نقطهٔ توسعهٔ رسمیِ aiohttp برای
«اتصال به IPِ معین بدون دست زدن به نام میزبان» همان
``TCPConnector(resolver=...)`` است. این ماژول:

* نشانی URL را **دست نمی‌زند**: همچنان
  ``wss://im-server.splus.ir:443/apiws`` ساخته می‌شود؛
* پس **SNI**، **اعتبارسنجی گواهی SSL** (برابرِ نام دامنه)، هدرِ **Host**
  (``im-server.splus.ir:443``) و هدرِ **Origin** (``https://web.splus.ir``
  که خودِ کتابخانه می‌فرستد) دقیقاً مثل حالتِ دامنه می‌مانند؛
* فقط «لایهٔ TCP» را به‌جای نتیجهٔ DNS، مستقیم به
  ``185.60.137.29:443`` می‌برد.

هیچ راه‌حل غیرمعمول یا غیرامنی (جعلِ SNI، غیرفعال‌کردنِ verify، یا
اتصال به IP با ``ssl=False``) اینجا وجود ندارد.

قطعیِ خودکار به دامنه (Fallback)
---------------------------------
اگر اتصالِ پین‌شده به IP ناموفق شود، همان لحظه بدونِ پین به
``super()._connect()`` یعنی مسیرِ اصلیِ کتابخانه (دامنهٔ
``im-server.splus.ir`` با DNS) برمی‌گردیم. یک کلیدِ قابلِ تغییر هم هست:

* ``SPLUS_DIRECT_IP=0``  → اتصال مستقیم IP کاملاً خاموش (رفتار بایت‌به‌بایت
  مثل کتابخانه؛ سشنِ پین‌شده هم بسته می‌شود).
* ``SPLUS_DIRECT_IP=1``  → فعال (پیش‌فرض).
* ``config/config.json`` کلید ``direct_ip_enabled`` → وقتی متغیر محیطی
  تنظیم نشده باشد.

متغیرهای محیطیِ دیگر:
* ``SPLUS_DIRECT_IP_ADDR``      آدرسِ IP پیش‌فرض ``185.60.137.29``
* ``SPLUS_DIRECT_IP_HOST``      میزبانِ شاملِ پین، پیش‌فرض ``im-server.splus.ir``
* ``SPLUS_DIRECT_IP_RETRY_S``   پنجرهٔ آرامشِ قبل از دوباره‌امتحان‌کردنِ IP
                                (پیش‌فرض ``300`` ثانیه؛ ``0`` یعنی همیشه
                                دوباره امتحان کن)

نکتهٔ ایمنیِ مهم: فقط میزبانِ اصلیِ «connection server» پین می‌شود.
میزبان‌های دیگر (media DC / CDN که از config سرور می‌آیند) هرگز پین
نمی‌شوند تا ترافیک فایل به سرورِ اشتباه نرود.

استفاده در ربات::

    from modules.direct_ip_ws import DirectIPWebSocket

    client = SoroushClient(session, api_id, api_hash,
                           connection=DirectIPWebSocket)
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import time

try:
    import aiohttp
    from aiohttp.abc import AbstractResolver as _AbstractResolver
except ImportError:  # pragma: no cover - کتابخانه خودش هم همین را raise می‌کند
    aiohttp = None
    _AbstractResolver = object

from splusthon.network.connection.websocket import ConnectionWebSocket

# aiohttp ≥ 3.10 خروجی resolver را به‌صورت دیکشنری ``ResolveResult``
# می‌خواهد؛ نسخه‌های قدیمی‌تر 4-tuple می‌خواهند.
_HAS_RESOLVE_RESULT = bool(
    aiohttp is not None and hasattr(getattr(aiohttp, "abc", None), "ResolveResult")
)

# ---------------------------------------------------------------------------
# مقادیر پیش‌فرض (همان‌هایی که درخواست شده)
# ---------------------------------------------------------------------------
DEFAULT_HOST = "im-server.splus.ir"
DEFAULT_IP = "185.60.137.29"
DEFAULT_PORT = 443
WS_PATH = "/apiws"          # فقط برای گزارش/تست؛ خودِ کتابخانه مسیر را می‌سازد
WS_ORIGIN = "https://web.splus.ir"   # هدر Origin که کتابخانه می‌فرستد (دست‌نخورده)
DEFAULT_RETRY_S = 300.0

ENV_ENABLED = "SPLUS_DIRECT_IP"
ENV_IP = "SPLUS_DIRECT_IP_ADDR"
ENV_HOST = "SPLUS_DIRECT_IP_HOST"
ENV_RETRY = "SPLUS_DIRECT_IP_RETRY_S"
CONFIG_KEY = "direct_ip_enabled"

_STATUS_LOGGED = False


# ---------------------------------------------------------------------------
# تنظیمات
# ---------------------------------------------------------------------------
def _env_number(name, default):
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return float(default)
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return float(default)


def _env_flag(name):
    """``None`` وقتی متغیر تنظیم نشده، وگرنه ``bool``."""
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return None
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


_config_cache = {"mtime": None, "value": True}


def _config_flag() -> bool:
    """خواندن ``direct_ip_enabled`` از ``config/config.json`` (با کش mtime)."""
    try:
        from modules.runtime_paths import PROJECT_ROOT

        path = PROJECT_ROOT / "config" / "config.json"
        mtime = path.stat().st_mtime_ns
    except Exception:
        return True
    if _config_cache["mtime"] != mtime:
        value = True
        try:
            with open(path, "r", encoding="utf-8") as handle:
                value = bool(json.load(handle).get(CONFIG_KEY, True))
        except Exception:
            value = True
        _config_cache["mtime"] = mtime
        _config_cache["value"] = value
    return _config_cache["value"]


def is_enabled() -> bool:
    """آیا اتصال مستقیم به IP فعال است؟ (env > config.json > پیش‌فرض روشن)"""
    flag = _env_flag(ENV_ENABLED)
    if flag is not None:
        return flag
    return _config_flag()


def direct_ip_address() -> str:
    return str(os.getenv(ENV_IP) or DEFAULT_IP).strip() or DEFAULT_IP


def direct_ip_host() -> str:
    """فقط این میزبانِ اجازهٔ پین‌شدن دارد (connection server)."""
    return str(os.getenv(ENV_HOST) or DEFAULT_HOST).strip() or DEFAULT_HOST


def retry_after_s() -> float:
    return max(0.0, _env_number(ENV_RETRY, DEFAULT_RETRY_S))


def status_line() -> str:
    return (
        f"DIRECT_IP enabled={is_enabled()} host={direct_ip_host()} "
        f"ip={direct_ip_address()} port={DEFAULT_PORT} path={WS_PATH} "
        f"retry_after_s={retry_after_s():g}"
    )


def _is_ip_literal(host: str) -> bool:
    try:
        socket.inet_pton(
            socket.AF_INET6 if ":" in host else socket.AF_INET, host
        )
        return True
    except (OSError, ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Resolver: تنها نقطه‌ای که نام میزبان → IP تغییر می‌کند
# ---------------------------------------------------------------------------
class DirectIPResolver(_AbstractResolver):
    """برای میزبانِ پین‌شده همیشه IPِ ثابت برمی‌گرداند؛ بقیه مثل قبل.

    نام میزبانِ درخواستی (``host``) هرگز عوض نمی‌شود، بنابراین aiohttp همان
    نام را در SNI، در بررسی گواهی و در هدر Host استفاده می‌کند.
    """

    __slots__ = ("_pinned", "_fallback")

    def __init__(self, pinned, fallback=None):
        self._pinned = {str(k).lower(): str(v) for k, v in (pinned or {}).items()}
        if fallback is None:
            fallback = aiohttp.resolver.ThreadedResolver()
        self._fallback = fallback

    async def resolve(self, host, port=0, family=socket.AF_INET):
        ip = self._pinned.get(str(host).lower())
        if ip:
            resolved_family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            # aiohttp ≥ 3.10 دیکشنری ``ResolveResult`` می‌خواهد؛ نسخه‌های
            # قدیمی‌تر 4-tuple. هر دو را پشتیبانی می‌کنیم.
            if _HAS_RESOLVE_RESULT:
                return [
                    {
                        "hostname": host,
                        "host": ip,
                        "port": port,
                        "family": resolved_family,
                        "proto": socket.IPPROTO_TCP,
                        "flags": 0,
                    }
                ]
            return [(ip, resolved_family, socket.IPPROTO_TCP, 0)]
        return await self._fallback.resolve(host, port, family=family)

    async def close(self):
        close = getattr(self._fallback, "close", None)
        if close is not None:
            await close()


# ---------------------------------------------------------------------------
# کلاس اتصال
# ---------------------------------------------------------------------------
class DirectIPWebSocket(ConnectionWebSocket):
    """مثل ``ConnectionWebSocket`` کتابخانه، با TCPِ پین‌شده به IP.

    کل منطقِ سشن/قفل/heartbeat/reconnect خودِ کتابخانه است؛ ما فقط
    «سشنِ آمادهٔ aiohttp» را از قبل با resolverِ پین‌شده می‌سازیم و در
    کشِ سشنِ خودِ کتابخانه می‌گذاریم. کتابخانه همان سشن را برمی‌دارد و
    بقیهٔ کار (URL، هدرها، obfuscation، codec، reconnect) را بدونِ تغییر
    انجام می‌دهد.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._direct_ip_pinned_session = None
        self._direct_ip_failed_at = 0.0

    # -- helpers ----------------------------------------------------------
    def _session_key(self):
        # دقیقاً همان فرمولِ ConnectionWebSocket._connect
        return (self._ip, self._port, self._proxy,
                getattr(self, "_local_addr", None))

    def _in_failure_cooldown(self) -> bool:
        if not self._direct_ip_failed_at:
            return False
        window = retry_after_s()
        if window <= 0:
            return False
        return (time.monotonic() - self._direct_ip_failed_at) < window

    async def _clear_pinned_session(self):
        """بستن و فراموش‌کردنِ سشنِ پین‌شده (اگر هنوز ساخته شده)."""
        session = self._direct_ip_pinned_session
        self._direct_ip_pinned_session = None
        if session is None:
            return
        if self._cached_session is session:
            self._cached_session = None
            self._cached_session_key = None
        try:
            await asyncio.wait_for(session.close(), timeout=5)
        except Exception:
            pass

    async def _prepare_pinned_session(self, timeout) -> bool:
        """سشنِ aiohttp با resolverِ پین‌شده در کشِ سشنِ کتابخانه می‌گذارد.

        ``False`` یعنی این میزبان نباید پین شود (مثلاً media/CDN DC) و
        باید دقیقاً مسیرِ کتابخانه برود.
        """
        host = direct_ip_host()
        if self._ip != host or _is_ip_literal(self._ip):
            # میزبانِ دیگر (media/CDN DC) را هرگز پین نمی‌کنیم.
            await self._clear_pinned_session()
            return False

        key = self._session_key()
        if (self._cached_session is not None
                and self._cached_session_key == key
                and self._cached_session is self._direct_ip_pinned_session):
            return True  # سشن پین‌شدهٔ سالم از اتصال قبلی

        # هر سشن قبلی (پین‌شده یا معمولی) جایگزین می‌شود → اول بسته شود.
        old = self._cached_session
        self._cached_session = None
        self._cached_session_key = None
        if old is not None:
            if old is self._direct_ip_pinned_session:
                self._direct_ip_pinned_session = None
            try:
                await asyncio.wait_for(old.close(), timeout=5)
            except Exception:
                pass
        else:
            self._direct_ip_pinned_session = None

        connector = aiohttp.TCPConnector(
            resolver=DirectIPResolver({host: direct_ip_address()}),
        )
        session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout) if timeout else None,
            connector=connector,
        )
        # کلید باید دقیقاً همان چیزی باشد که کتابخانه می‌سازد تا سشنِ ما
        # همان سشنی باشد که در مسیر عادی استفاده می‌شود.
        self._cached_session = session
        self._cached_session_key = key
        self._direct_ip_pinned_session = session
        return True

    # -- اتصال -----------------------------------------------------------
    async def _connect(self, timeout=None, ssl=None):
        global _STATUS_LOGGED
        if aiohttp is None:
            # پیام خطای دقیقاً مثل کتابخانه از super می‌آید.
            return await super()._connect(timeout, ssl)

        if not _STATUS_LOGGED:
            _STATUS_LOGGED = True
            try:
                self._log.info(status_line())
            except Exception:
                pass

        use_pinned = False
        if not is_enabled():
            # حالت خاموش: دقیقاً رفتار کتابخانه؛ سشن پین‌شده هم باید برود.
            await self._clear_pinned_session()
        elif self._in_failure_cooldown():
            await self._clear_pinned_session()
        else:
            try:
                use_pinned = await self._prepare_pinned_session(timeout)
            except Exception as error:
                self._direct_ip_failed_at = time.monotonic()
                await self._clear_pinned_session()
                try:
                    self._log.warning(
                        "DIRECT_IP prepare failed host=%s ip=%s error=%r; "
                        "falling back to domain",
                        self._ip, direct_ip_address(), error,
                    )
                except Exception:
                    pass

        if not use_pinned:
            return await super()._connect(timeout, ssl)

        try:
            await super()._connect(timeout, ssl)
        except Exception as error:
            # (بند ۸) شکستِ IP → همان لحظه برگشت به دامنهٔ اصلی.
            self._direct_ip_failed_at = time.monotonic()
            await self._clear_pinned_session()
            try:
                self._log.warning(
                    "DIRECT_IP connect failed host=%s ip=%s port=%s error=%r; "
                    "falling back to domain %s",
                    self._ip, direct_ip_address(), self._port, error,
                    direct_ip_host(),
                )
            except Exception:
                pass
            return await super()._connect(timeout, ssl)

        self._direct_ip_failed_at = 0.0
        try:
            self._log.info(
                "DIRECT_IP connected ip=%s host=%s port=%s path=%s sni=%s",
                direct_ip_address(), self._ip, self._port, WS_PATH, self._ip,
            )
        except Exception:
            pass


def connection_class():
    """کلاسی که باید به ``SoroushClient(connection=...)`` داده شود."""
    return DirectIPWebSocket
