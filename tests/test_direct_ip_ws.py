#!/usr/bin/env python3
"""تست‌های اتصال مستقیم به IP (``modules/direct_ip_ws.py``) — Foxora.

اجرا::

    python3 tests/test_direct_ip_ws.py

دسته‌های تست
-----------
A) واحد: resolver پین‌شده + کلیدهای فعال/غیرفعال (بدون شبکه)
B) آماده‌سازی سشنِ پین‌شده و کش سشنِ خودِ کتابخانه (بدون شبکه)
C) fallback خودکار به دامنه هنگام شکستِ IP (aiohttp قلابی، بدون شبکه)
D) TLS/WSS واقعی روی localhost: اثبات اینکه TCP به IPِ پین‌شده می‌رود
   ولی SNI / اعتبارسنجی گواهی / Host / Origin دامنه می‌ماند + رفت‌وبرگشت
   واقعیِ یک پیام روی همان اتصال (پورت 443 → در user/net namespace)
E) تست‌های زنده (نیاز به شبکهٔ واقعی + سشن): ``tools/test_direct_ip_live.py``

نکته: گواهی‌های تستی با ``openssl`` ساخته می‌شوند و CA آن‌ها فقط برای همین
فرایند از طریق ``SSL_CERT_FILE`` معتبر می‌شود؛ هیچ گواهی‌ای به سیستم
اضافه نمی‌شود.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HOST = "im-server.splus.ir"
PINNED_IP_FOR_TEST = "127.0.0.1"   # در تست‌ها به‌جای IP واقعی، localhost

PASSED = 0
FAILED = 0
SKIPPED = 0


def check(name, condition, detail=""):
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  ok  {name}")
    else:
        FAILED += 1
        print(f"FAIL  {name} {detail}")


def skip(name, why):
    global SKIPPED
    SKIPPED += 1
    print(f"SKIP  {name} ({why})")


# ===========================================================================
# لاگِ قابلِ خواندن برای ادعاها
# ===========================================================================
class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        try:
            self.lines.append(record.getMessage())
        except Exception:
            self.lines.append(str(record))


class _Loggers(dict):
    """همان قراردادی که کتابخانه از ``loggers[...]`` می‌خواهد."""

    def __init__(self, logger):
        super().__init__()
        self._logger = logger

    def __missing__(self, key):
        self[key] = self._logger
        return self._logger


def make_logger(capture):
    logger = logging.getLogger(f"foxora.test.directip.{id(capture)}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.handlers = [capture]
    return logger


# ===========================================================================
# گواهی‌های تستی (پیش از import aiohttp باید آماده شوند)
# ===========================================================================
def _openssl(args):
    return subprocess.run(
        ["openssl", *args], capture_output=True, text=True, timeout=60
    )


def bootstrap_certs(tmp: Path):
    """CA + گواهیِ درست (SAN=im-server.splus.ir) + گواهیِ غلط (wrong.example)."""
    if not shutil.which("openssl"):
        return None, None, None
    try:
        ca_key, ca_pem = tmp / "ca.key", tmp / "ca.pem"
        r = _openssl([
            "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(ca_key), "-out", str(ca_pem),
            "-days", "3650", "-subj", "/CN=Foxora DirectIP Test CA",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-addext", "subjectKeyIdentifier=hash",
        ])
        if r.returncode != 0:
            return None, None, None

        def leaf(name, san, subject):
            key, csr, pem, ext = (tmp / f"{name}.key", tmp / f"{name}.csr",
                                  tmp / f"{name}.pem", tmp / f"{name}.ext")
            ext.write_text(
                f"subjectAltName={san}\n"
                "basicConstraints=CA:FALSE\n"
                "keyUsage=digitalSignature,keyEncipherment\n"
                "extendedKeyUsage=serverAuth\n"
            )
            r1 = _openssl([
                "req", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(key), "-out", str(csr), "-subj", subject,
            ])
            r2 = _openssl([
                "x509", "-req", "-in", str(csr), "-CA", str(ca_pem),
                "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(pem),
                "-days", "3650", "-extfile", str(ext),
            ])
            if r1.returncode != 0 or r2.returncode != 0:
                return None, None
            return pem, key

        good = leaf("good", "DNS:im-server.splus.ir", "/CN=im-server.splus.ir")
        bad = leaf("bad", "DNS:wrong.example", "/CN=wrong.example")
        if good[0] is None or bad[0] is None:
            return None, None, None
        return ca_pem, good, bad
    except Exception:
        return None, None, None


# ===========================================================================
# سرور WSS محلی
# ===========================================================================
class LocalWssServer:
    """سرور WebSocket روی TLS محلی؛ SNI/Host/Origin/peer را ثبت می‌کند."""

    def __init__(self, cert, key, handler, state, host="127.0.0.1", port=0):
        from aiohttp import web

        self._web = web
        self.state = state
        self.port = port
        self.host = host
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))

        def sni_callback(sslobj, servername, sslctx):
            state["sni"] = servername

        ctx.sni_callback = sni_callback
        self._ctx = ctx
        self._handler = handler
        self._runner = None
        self._site = None

    async def start(self):
        from aiohttp import web

        app = web.Application()
        app.router.add_get("/apiws", self._route)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port,
                                 ssl_context=self._ctx)
        await self._site.start()
        sockets = self._site._server.sockets
        self.port = sockets[0].getsockname()[1]
        return self

    async def _route(self, request):
        state = self.state
        state["host_header"] = request.headers.get("Host")
        state["origin"] = request.headers.get("Origin")
        state["peer"] = request.transport.get_extra_info("peername")
        state["path"] = request.path
        ws = self._web.WebSocketResponse(protocols=("binary",))
        await ws.prepare(request)
        state["ws"] = ws
        try:
            await self._handler(ws, state)
        except Exception as error:  # ثبتِ خطای سمت سرور برای دیباگ
            state["handler_error"] = repr(error)
        return ws

    async def stop(self):
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None


async def _echo_handler(ws, state):
    """فقط handshake را ثبت می‌کند (برای تست C1)."""
    try:
        msg = await asyncio.wait_for(ws.receive(), timeout=5)
        state["first_frame_len"] = len(msg.data or b"")
    except Exception:
        state["first_frame_len"] = -1
    await asyncio.sleep(0.2)


async def _obfuscated_echo_handler(ws, state):
    """هدر obfuscated را باز می‌کند و یک پیام abridged را echo می‌کند.

    دقیقاً همان الگوریتمِ ``WebSocketObfuscatedIO._init_header`` را برعکس
    اجرا می‌کند تا رفت‌وبرگشت واقعیِ پیام بدون سرور واقعی سروش قابلِ تست
    باشد.
    """
    from splusthon.crypto import AESModeCTR
    from splusthon.network.connection.tcpabridged import AbridgedPacketCodec

    msg = await asyncio.wait_for(ws.receive(), timeout=10)
    raw = bytes(msg.data or b"")
    if len(raw) < 64:
        state["header_len"] = len(raw)
        return
    hdr, stream = raw[:64], raw[64:]
    state["header_len"] = 64
    # بایت‌های 56:64 روی wire رمزنگاری‌شده‌اند؛ برای دیدن تگ، باید
    # همان‌طور که کلاینت ساخته‌شان، رمزگشایی می‌کنیم.
    state["header_tag"] = AESModeCTR(hdr[8:40], hdr[40:56]).encrypt(hdr)[56:60]

    decryptor = AESModeCTR(hdr[8:40], hdr[40:56])
    decryptor.encrypt(b"\x00" * 64)          # همان burn سمت کلاینت
    reversed_ = hdr[55:7:-1]
    encryptor = AESModeCTR(reversed_[:32], reversed_[32:48])

    buf = bytearray(decryptor.encrypt(stream)) if stream else bytearray()
    codec = AbridgedPacketCodec(None)

    def parse(buffer):
        if not buffer:
            return None
        first = buffer[0]
        if first >= 127:
            if len(buffer) < 4:
                return None
            length = int.from_bytes(bytes(buffer[1:4]), "little")
            header_len = 4
        else:
            length = first
            header_len = 1
        total = header_len + (length << 2)
        if len(buffer) < total:
            return None
        payload = bytes(buffer[header_len:total])
        del buffer[:total]
        return payload

    payload = parse(buf)
    while payload is None:
        msg = await asyncio.wait_for(ws.receive(), timeout=10)
        if msg.type.name not in ("BINARY", "TEXT"):
            state["closed_early"] = True
            return
        data = msg.data.encode() if isinstance(msg.data, str) else msg.data
        buf += decryptor.encrypt(data)
        payload = parse(buf)

    state["received_payload"] = payload
    # echo با همان طول (باید مضربِ 4 باشد تا abridged درست باشد)
    echo = b"PONG" + payload[4:]
    await ws.send_bytes(encryptor.encrypt(codec.encode_packet(echo)))
    state["sent_echo"] = echo
    try:
        while True:
            await asyncio.wait_for(ws.receive(), timeout=5)
    except Exception:
        pass


# ===========================================================================
# re-exec در user/net namespace تا پورت 443 قابل bind شود
# ===========================================================================
def can_bind_443() -> bool:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 443))
        return True
    except OSError:
        return False
    finally:
        s.close()


def reexec_in_netns():
    """``None`` یعنی نتوانستیم؛ وگرنه کدِ خروجِ فرایند فرزند."""
    if os.environ.get("_FOXORA_DIRECT_IP_NETNS") == "1":
        return None
    if not (shutil.which("unshare") and shutil.which("ip")):
        return None
    os.environ["_FOXORA_DIRECT_IP_NETNS"] = "1"
    script = os.path.abspath(__file__)
    cmd = [
        "unshare", "-Urn", "--map-root-user", "bash", "-c",
        'ip link set lo up >/dev/null 2>&1; exec "$0" "$@"',
        sys.executable, script,
    ]
    print("  (پورت 443 bind نمی‌شود → اجرای دوباره در user/net namespace)")
    return subprocess.call(cmd)


# ===========================================================================
# A) resolver + تنظیمات
# ===========================================================================
async def test_a_resolver_and_settings(dw):
    print("\n[A] resolver و تنظیمات")

    # مقادیر پیش‌فرض دقیقاً همان‌هایی هستند که درخواست شده
    old = {k: os.environ.pop(k, None)
           for k in ("SPLUS_DIRECT_IP", "SPLUS_DIRECT_IP_ADDR",
                     "SPLUS_DIRECT_IP_HOST", "SPLUS_DIRECT_IP_RETRY_S")}
    try:
        check("پیش‌فرض: فعال", dw.is_enabled() is True)
        check("IP پیش‌فرض 185.60.137.29",
              dw.direct_ip_address() == "185.60.137.29",
              dw.direct_ip_address())
        check("میزبان پیش‌فرض im-server.splus.ir",
              dw.direct_ip_host() == HOST, dw.direct_ip_host())
        check("مسیر WebSocket /apiws", dw.WS_PATH == "/apiws", dw.WS_PATH)
        check("پورت 443", dw.DEFAULT_PORT == 443)
        check("Origin دست‌نخورده (https://web.splus.ir)",
              dw.WS_ORIGIN == "https://web.splus.ir", dw.WS_ORIGIN)

        cfg_path = ROOT / "config" / "config.json"
        cfg_enabled = bool(json.loads(cfg_path.read_text(encoding="utf-8"))
                           .get("direct_ip_enabled", True))
        check(f"config.json direct_ip_enabled خوانده می‌شود ({cfg_enabled})",
              dw.is_enabled() == cfg_enabled)

        os.environ["SPLUS_DIRECT_IP"] = "0"
        check("SPLUS_DIRECT_IP=0 → غیرفعال", dw.is_enabled() is False)
        os.environ["SPLUS_DIRECT_IP"] = "false"
        check("SPLUS_DIRECT_IP=false → غیرفعال", dw.is_enabled() is False)
        os.environ["SPLUS_DIRECT_IP"] = "1"
        check("SPLUS_DIRECT_IP=1 → فعال", dw.is_enabled() is True)

        os.environ["SPLUS_DIRECT_IP_ADDR"] = "10.9.8.7"
        check("SPLUS_DIRECT_IP_ADDR override",
              dw.direct_ip_address() == "10.9.8.7")
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # resolver: میزبان هدف پین می‌شود، بقیه به fallback سپرده می‌شود
    calls = []

    class FakeFallback:
        async def resolve(self, host, port=0, family=socket.AF_INET):
            calls.append((host, port, family))
            return [{"hostname": host, "host": "203.0.113.9", "port": port,
                     "family": socket.AF_INET, "proto": 6, "flags": 0}]

        async def close(self):
            calls.append(("close",))

    resolver = dw.DirectIPResolver({HOST: "185.60.137.29"},
                                   fallback=FakeFallback())
    pinned = await resolver.resolve(HOST, 443)
    check("resolver برای میزبان هدف IP پین‌شده را برمی‌گرداند",
          pinned and pinned[0]["host"] == "185.60.137.29", pinned)
    check("نام میزبان در خروجی resolver عوض نمی‌شود",
          pinned and pinned[0]["hostname"] == HOST, pinned)
    check("پورت در خروجی resolver حفظ می‌شود",
          pinned and pinned[0]["port"] == 443, pinned)

    delegated = await resolver.resolve("other.example", 8443,
                                       family=socket.AF_INET)
    check("میزبانِ غیر هدف به resolver قبلی سپرده می‌شود",
          calls and calls[0] == ("other.example", 8443, socket.AF_INET),
          calls)
    check("خروجی resolver قبلی دست‌نخورده برمی‌گردد",
          delegated and delegated[0]["host"] == "203.0.113.9", delegated)

    ip_literal = await resolver.resolve("185.60.137.29", 443)
    check("آدرس IPِ خودِ میزبان هم به fallback می‌رود (هیچ پینی لازم نیست)",
          calls and calls[-1][0] == "185.60.137.29", calls)


# ===========================================================================
# B) آماده‌سازی سشن پین‌شده
# ===========================================================================
async def test_b_pinned_session(dw):
    print("\n[B] سشن پین‌شده و کش سشن کتابخانه")
    capture = _Capture()
    conn = dw.DirectIPWebSocket(HOST, 443, 3,
                                loggers=_Loggers(make_logger(capture)))
    try:
        ok = await conn._prepare_pinned_session(5)
        check("_prepare_pinned_session برای connection server True می‌دهد",
              ok is True)
        session = conn._cached_session
        check("سشن در کشِ سشنِ خودِ کتابخانه گذاشته شده",
              session is not None and conn._cached_session_key
              == conn._session_key())
        check("سشن همان سشن پین‌شده است",
              session is conn._direct_ip_pinned_session)

        resolver = session.connector._resolver
        result = await resolver.resolve(HOST, 443)
        check("resolver سشن، میزبان را به IP پین‌شده می‌برد",
              result and result[0]["host"] == dw.direct_ip_address(), result)
        check("SNI/نام میزبان در resolver دست‌نخورده می‌ماند",
              result and result[0]["hostname"] == HOST, result)

        again = await conn._prepare_pinned_session(5)
        check("فراخوانی دوباره سشن سالم را نگه می‌دارد (بدون ساخت جدید)",
              again is True and conn._cached_session is session)

        await conn._clear_pinned_session()
        check("clear سشن را می‌بندد و کش را خالی می‌کند",
              session.closed and conn._cached_session is None
              and conn._direct_ip_pinned_session is None)

        # میزبان غیر از connection server (media/CDN DC) پین نمی‌شود
        other = dw.DirectIPWebSocket("media.example", 443, 3,
                                     loggers=_Loggers(make_logger(capture)))
        ok_other = await other._prepare_pinned_session(5)
        check("media/CDN DC هرگز پین نمی‌شود", ok_other is False)
        check("برای media/DC هیچ سشن پین‌شده‌ای ساخته نمی‌شود",
              other._direct_ip_pinned_session is None)
        await other._clear_pinned_session()
    finally:
        await conn._clear_pinned_session()


# ===========================================================================
# C) fallback خودکار به دامنه (aiohttp قلابی)
# ===========================================================================
async def test_c_fallback(dw):
    print("\n[C] fallback خودکار به دامنه هنگام شکست IP")
    import aiohttp as real_aiohttp
    import splusthon.network.connection.websocket as ws_mod

    class FakeMsgType:
        CLOSE, CLOSING, CLOSED, ERROR, TEXT, BINARY = 1, 2, 3, 4, 5, 6

    class FakeWebSocket:
        def __init__(self):
            self.sent = []
            self._closed = False
            self._never = asyncio.Event()

        async def send_bytes(self, data):
            self.sent.append(bytes(data))

        async def receive(self):
            await self._never.wait()   # تا لغو شدن منتظر می‌ماند

        async def close(self):
            self._closed = True
            self._never.set()

    class FakeSession:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.ws = FakeWebSocket()
            self.closed = False

        async def ws_connect(self, url, **kwargs):
            # فقط مسیر دامنه به این‌جا می‌رسد (تلاشِ IP واقعی است و بدون
            # شبکهٔ قلابی شکست می‌خورد) → همیشه موفق.
            FakeSession.calls.append((url, kwargs, self))
            self.url = url
            return self.ws

        async def close(self):
            self.closed = True

    FakeSession.calls = []

    class FakeTimeout:
        def __init__(self, total=None):
            self.total = total

    class FakeAiohttp:
        ClientSession = FakeSession
        ClientTimeout = FakeTimeout
        WSMsgType = FakeMsgType

    # شمارندهٔ سشن‌های واقعی که خودِ ماژول ما می‌سازد
    real_sessions = []
    real_cs = real_aiohttp.ClientSession

    def counting_cs(*args, **kwargs):
        session = real_cs(*args, **kwargs)
        real_sessions.append(session)
        return session

    old_env = {k: os.environ.get(k) for k in
               ("SPLUS_DIRECT_IP", "SPLUS_DIRECT_IP_ADDR")}
    old_fake = ws_mod.aiohttp
    old_cs = real_aiohttp.ClientSession
    capture = _Capture()
    conn = dw.DirectIPWebSocket(HOST, 443, 3,
                                loggers=_Loggers(make_logger(capture)))
    try:
        # تلاشِ واقعیِ IP باید حتماً شکست بخورد:
        #  - اگر پورت 443 روی localhost آزاد است → 127.0.0.1 (فوراً refused)
        #  - وگرنه آدرسِ TEST-NET (قطعیِ قطعی، حداکثر تا timeout)
        pinned_ip = "127.0.0.1" if can_bind_443() else "192.0.2.1"
        os.environ["SPLUS_DIRECT_IP"] = "1"
        os.environ["SPLUS_DIRECT_IP_ADDR"] = pinned_ip
        ws_mod.aiohttp = FakeAiohttp
        real_aiohttp.ClientSession = counting_cs

        await conn.connect(timeout=5)

        check("اتصال در نهایت برقرار می‌شود (پس از fallback)",
              conn._connected is True)
        check("دقیقاً یک سشن پین‌شدهٔ واقعی ساخته شده",
              len(real_sessions) == 1, len(real_sessions))
        check("تلاشِ IP واقعی بود (لاگ، IP پین‌شده را نشان می‌دهد)",
              any(f"ip={pinned_ip}" in line for line in capture.lines),
              [line for line in capture.lines if "DIRECT_IP" in line][:2])
        check("فقط یک بار مسیر دامنه (قلابی) استفاده شده",
              len(FakeSession.calls) == 1, len(FakeSession.calls))
        check("پس از fallback دیگر سشن پین‌شده‌ای باقی نمی‌ماند",
              conn._direct_ip_pinned_session is None)
        check("پنجرهٔ cooldown برای امتحان دوبارهٔ IP فعال شده",
              conn._in_failure_cooldown() is True)
        check("لاگِ شکستِ IP ثبت شده",
              any("DIRECT_IP connect failed" in line
                  for line in capture.lines), capture.lines[-3:])
        check("لاگِ برگشت به دامنه ثبت شده",
              any("falling back to domain" in line for line in capture.lines),
              capture.lines[-3:])
        check("هدر اولیهٔ obfuscated (۶۴ بایت) ارسال شده",
              any(len(frame) >= 64
                  for _, _, sess in FakeSession.calls
                  for frame in sess.ws.sent),
              [len(frame) for _, _, sess in FakeSession.calls
               for frame in sess.ws.sent])
        check("URL کتابخانه دست‌نخورده است (wss و مسیر /apiws)",
              FakeSession.calls[-1][0] == f"wss://{HOST}:443/apiws",
              FakeSession.calls[-1][0])
        check("Origin کتابخانه دست‌نخورده است",
              FakeSession.calls[-1][1].get("headers", {}).get("Origin")
              == dw.WS_ORIGIN,
              FakeSession.calls[-1][1].get("headers"))
        check("Host کتابخانه دست‌نخورده است (دامنه، نه IP)",
              (FakeSession.calls[-1][1].get("headers", {}).get("Host")
               in (None, f"{HOST}:443", HOST))
              and pinned_ip not in str(
                  FakeSession.calls[-1][1].get("headers", {})),
              FakeSession.calls[-1][1].get("headers"))

        # در پنجرهٔ cooldown نباید دوباره IP امتحان شود
        await conn._connect(timeout=5)
        check("در cooldown فقط همان مسیر دامنه می‌رود (بدون ساخت سشن پین‌شده)",
              len(real_sessions) == 1 and conn._direct_ip_pinned_session is None,
              len(real_sessions))
        check("cooldown یک سشن دامنهٔ دیگر ساخته", len(FakeSession.calls) == 2,
              len(FakeSession.calls))

        # غیرفعال‌سازی کامل: هیچ سشن پین‌شده‌ای در کار نیست
        os.environ["SPLUS_DIRECT_IP"] = "0"
        await conn._connect(timeout=5)
        check("SPLUS_DIRECT_IP=0 → بدون ساخت سشن پین‌شده (رفتار کتابخانه)",
              len(real_sessions) == 1 and conn._direct_ip_pinned_session is None)
        check("SPLUS_DIRECT_IP=0 → فقط مسیر کتابخانه",
              len(FakeSession.calls) == 3, len(FakeSession.calls))

        await conn.disconnect()
        check("سشن دامنه برای استفادهٔ بعدی در کش می‌ماند (رفتار اصلی کتابخانه)",
              conn._cached_session is FakeSession.calls[-1][2])
    finally:
        ws_mod.aiohttp = old_fake
        real_aiohttp.ClientSession = old_cs
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            await conn.disconnect()
        except Exception:
            pass
        for session in real_sessions:
            try:
                await session.close()
            except Exception:
                pass


# ===========================================================================
# D) TLS/WSS واقعی: پین + SNI + گواهی + Host/Origin + رفت‌وبرگشت پیام
# ===========================================================================
def _trust_local_ca(ca_pem):
    """aiohttp قبل از import هم ممکن است context ساخته باشد → بازسازی."""
    try:
        import aiohttp.connector as _conn_mod

        os.environ["SSL_CERT_FILE"] = str(ca_pem)
        _conn_mod._SSL_CONTEXT_VERIFIED = ssl.create_default_context()
        return True
    except Exception:
        return False


async def test_d1_local_wss_pinning(dw, certs):
    ca, good, bad = certs
    print("\n[D1] TLS/WSS محلی: TCP به IP پین‌شده، SNI/گواهی/Host دامنه")
    if ca is None:
        skip("D1", "openssl در دسترس نیست")
        return
    _trust_local_ca(ca)
    import aiohttp

    # --- سرور درست ---
    state_good = {}
    server_good = LocalWssServer(good[0], good[1], _echo_handler, state_good)
    await server_good.start()
    try:
        resolver = dw.DirectIPResolver({HOST: PINNED_IP_FOR_TEST})
        session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(resolver=resolver))
        try:
            ws = await session.ws_connect(
                f"wss://{HOST}:{server_good.port}/apiws",
                headers={"Origin": dw.WS_ORIGIN},
                protocols=["binary"],
            )
            connected = True
        except Exception as error:
            connected = False
            ws = None
            state_good["connect_error"] = repr(error)
        check("اتصال WSS به گواهیِ درست برقرار می‌شود",
              connected, state_good.get("connect_error"))
        if connected:
            await asyncio.sleep(0.3)
            check("TCP دقیقاً به IP پین‌شده (127.0.0.1) رفته است",
                  state_good.get("peer")
                  and state_good["peer"][0] == PINNED_IP_FOR_TEST,
                  state_good.get("peer"))
            check("SNI برابر دامنه است (نه IP)",
                  state_good.get("sni") == HOST, state_good.get("sni"))
            host_hdr = state_good.get("host_header") or ""
            check("Host برابر دامنه است و IP داخل آن نیست",
                  host_hdr.split(":")[0] == HOST
                  and PINNED_IP_FOR_TEST not in host_hdr
                  and "185.60.137.29" not in host_hdr, host_hdr)
            check("Origin دست‌نخورده مانده",
                  state_good.get("origin") == dw.WS_ORIGIN,
                  state_good.get("origin"))
            check("مسیر WebSocket دقیقاً /apiws است",
                  state_good.get("path") == "/apiws",
                  state_good.get("path"))
            check("زیرپروتکل binary پذیرفته شده",
                  ws.protocol == "binary", str(ws.protocol))
            try:
                ssl_obj = ws._response.connection.transport.get_extra_info(
                    "ssl_object")
                sans = (ssl_obj.getpeercert() or {}).get("subjectAltName", ())
                names = [value for kind, value in sans if kind == "DNS"]
                check("گواهیِ دریافتی برای im-server.splus.ir است",
                      HOST in names, names)
            except Exception as error:
                check("گواهیِ دریافتی برای im-server.splus.ir است",
                      False, repr(error))
            await ws.close()
        await session.close()
    finally:
        await server_good.stop()

    # --- سرور با گواهیِ غلط: باید رد شود ---
    state_bad = {}
    server_bad = LocalWssServer(bad[0], bad[1], _echo_handler, state_bad)
    await server_bad.start()
    try:
        resolver = dw.DirectIPResolver({HOST: PINNED_IP_FOR_TEST})
        session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(resolver=resolver))
        error = None
        try:
            await session.ws_connect(
                f"wss://{HOST}:{server_bad.port}/apiws",
                headers={"Origin": dw.WS_ORIGIN},
                protocols=["binary"],
            )
        except Exception as exc:
            error = exc
        check("گواهیِ غلط رد می‌شود (verify غیرفعال نیست)",
              error is not None, "اتصال برقرار شد!")
        if error is not None:
            chain = " ".join(type(e).__name__ for e in
                             [error, getattr(error, "__cause__", None)])
            check("خطا از نوع اعتبارسنجی گواهی است",
                  "Certificate" in chain or "SSL" in chain.upper()
                  or "CERTIFICATE" in str(error).upper(), chain)
        await session.close()
    finally:
        await server_bad.stop()


async def test_d2_full_connection(dw, certs):
    ca, good, bad = certs
    print("\n[D2] کلاس اتصال کامل روی پورت 443 + رفت‌وبرگشت پیام")
    if ca is None:
        skip("D2", "openssl در دسترس نیست")
        return
    if not can_bind_443():
        skip("D2", "پورت 443 bind نمی‌شود (بدون unshare/net namespace)")
        return
    _trust_local_ca(ca)

    old_env = {k: os.environ.get(k) for k in
               ("SPLUS_DIRECT_IP", "SPLUS_DIRECT_IP_ADDR")}
    capture = _Capture()
    logger = make_logger(capture)
    conn = dw.DirectIPWebSocket(HOST, 443, 3, loggers=_Loggers(logger))
    server = None
    try:
        os.environ["SPLUS_DIRECT_IP"] = "1"
        os.environ["SPLUS_DIRECT_IP_ADDR"] = PINNED_IP_FOR_TEST

        # ---- فاز ۱: اتصال سالم + رفت‌وبرگشت پیام ----
        state = {}
        server = LocalWssServer(good[0], good[1],
                                _obfuscated_echo_handler, state,
                                port=443)
        await server.start()
        check("سرور محلی روی 127.0.0.1:443 بالا آمد", server.port == 443)

        await conn.connect(timeout=10)
        check("اتصال کامل DirectIPWebSocket برقرار شد", conn._connected)
        check("سشن استفاده‌شده همان سشن پین‌شده است",
              conn._cached_session is conn._direct_ip_pinned_session)
        await asyncio.sleep(0.3)
        check("TCP به IP پین‌شده رفته (peer=127.0.0.1)",
              state.get("peer") and state["peer"][0] == PINNED_IP_FOR_TEST,
              state.get("peer"))
        check("SNI برابر im-server.splus.ir است",
              state.get("sni") == HOST, state.get("sni"))
        host_hdr = state.get("host_header") or ""
        check("Host برابر دامنه است (IP داخل Host نیست)",
              host_hdr.split(":")[0] == HOST
              and "127.0.0.1" not in host_hdr
              and "185.60.137.29" not in host_hdr, host_hdr)
        check("Origin دست‌نخورده مانده",
              state.get("origin") == dw.WS_ORIGIN, state.get("origin"))
        check("مسیر /apiws", state.get("path") == "/apiws",
              state.get("path"))
        check("هدر obfuscated ۶۴ بایتی دریافت شده",
              state.get("header_len") == 64, state.get("header_len"))
        check("تگ obfuscation درست است (efefefef)",
              state.get("header_tag") == b"\xef\xef\xef\xef",
              state.get("header_tag"))

        payload = b"PING" + b"0" * 16     # مضرب 4 (الزام abridged)
        await conn.send(payload)
        reply = await asyncio.wait_for(conn.recv(), timeout=10)
        check("پیام واقعی روی این اتصال ارسال شد",
              state.get("received_payload") == payload,
              state.get("received_payload"))
        check("پیام واقعی روی این اتصال دریافت شد (echo)",
              reply == b"PONG" + payload[4:], reply)

        await conn.disconnect()
        check("قطعِ تمیز اتصال", conn._connected is False)
        await server.stop()
        server = None

        # ---- فاز ۲: گواهیِ غلط → شکستِ IP و fallback به دامنه ----
        capture.lines.clear()
        conn2 = dw.DirectIPWebSocket(HOST, 443, 3,
                                     loggers=_Loggers(logger))
        state_bad = {}
        server = LocalWssServer(bad[0], bad[1], _echo_handler, state_bad,
                                port=443)
        await server.start()
        error = None
        try:
            await conn2.connect(timeout=5)
        except Exception as exc:
            error = exc
        check("با گواهیِ غلط اتصال IP رد می‌شود", error is not None,
              "اتصال برقرار شد!")
        check("سشن پین‌شده پس از شکست بسته می‌شود",
              conn2._direct_ip_pinned_session is None)
        check("پنجرهٔ fallback فعال می‌شود", conn2._in_failure_cooldown())
        cert_lines = [line for line in capture.lines
                      if "DIRECT_IP connect failed" in line]
        check("لاگِ شکستِ IP با علت گواهی ثبت شده",
              bool(cert_lines) and ("CERTIFICATE" in cert_lines[0].upper()
                                    or "SSL" in cert_lines[0].upper()),
              cert_lines[:1])
        check("لاگِ fallback به دامنه ثبت شده",
              any("falling back to domain" in line
                  for line in capture.lines), capture.lines[-3:])
        if error is not None:
            check("خطای نهایی از مسیر دامنه می‌آید (نه خطای گواهی IP)",
                  "CERTIFICATE" not in str(error).upper()
                  and "Certificate" not in type(error).__name__,
                  f"{type(error).__name__}: {error}")
        try:
            await conn2.disconnect()
        except Exception:
            pass
    finally:
        if server is not None:
            await server.stop()
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            await conn.disconnect()
        except Exception:
            pass


# ===========================================================================
# F) سازگاری با وصلهٔ connection_guard روی کلاس پایه
# ===========================================================================
async def test_f_connection_guard_compat(dw):
    print("\n[F] سازگاری با connection_guard (وصلهٔ _connect کتابخانه)")
    from splusthon import helpers
    from splusthon.network.connection.websocket import ConnectionWebSocket
    from modules.connection_guard import install_periodic_reset_fix

    # زنجیرهٔ super(): DirectIPWebSocket._connect → ConnectionWebSocket._connect
    mro = dw.DirectIPWebSocket.__mro__
    index = mro.index(dw.DirectIPWebSocket)
    base_with_connect = next(c for c in mro[index + 1:]
                             if "_connect" in c.__dict__)
    check("زنجیرهٔ super به کلاس پایه (کتابخانه/وصله) می‌رسد",
          base_with_connect is ConnectionWebSocket,
          base_with_connect)

    install_periodic_reset_fix(ConnectionWebSocket, helpers, None)
    check("صلهٔ connection_guard روی کلاس پایه نصب است",
          getattr(ConnectionWebSocket._connect, "_connection_guard_safe_loop",
                  False) is True)
    check("DirectIPWebSocket همچنان _connect اختصاصی خودش را دارد",
          dw.DirectIPWebSocket._connect is not ConnectionWebSocket._connect)

    # حالا یک اتصال کامل با همان ترفندهای تست C (IP خراب → fallback دامنه)
    import aiohttp as real_aiohttp
    import splusthon.network.connection.websocket as ws_mod

    class FakeMsgType:
        CLOSE, CLOSING, CLOSED, ERROR, TEXT, BINARY = 1, 2, 3, 4, 5, 6

    class FakeWS:
        def __init__(self):
            self.sent = []
            self._never = asyncio.Event()

        async def send_bytes(self, data):
            self.sent.append(bytes(data))

        async def receive(self):
            await self._never.wait()

        async def close(self):
            self._never.set()

    class FakeSession:
        calls = []

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.ws = FakeWS()
            self.closed = False

        async def ws_connect(self, url, **kwargs):
            FakeSession.calls.append((url, kwargs, self))
            return self.ws

        async def close(self):
            self.closed = True

    class FakeTimeout:
        def __init__(self, total=None):
            self.total = total

    class FakeAiohttp:
        ClientSession = FakeSession
        ClientTimeout = FakeTimeout
        WSMsgType = FakeMsgType

    old_fake = ws_mod.aiohttp
    old_env = os.environ.get("SPLUS_DIRECT_IP")
    pinned_ip = "127.0.0.1" if can_bind_443() else "192.0.2.1"
    capture = _Capture()
    conn = dw.DirectIPWebSocket(HOST, 443, 3,
                                loggers=_Loggers(make_logger(capture)))
    try:
        ws_mod.aiohttp = FakeAiohttp
        os.environ["SPLUS_DIRECT_IP"] = "1"
        os.environ["SPLUS_DIRECT_IP_ADDR"] = pinned_ip
        await conn.connect(timeout=5)
        check("اتصال با وجود وصلهٔ connection_guard هم برقرار می‌شود",
              conn._connected is True)
        check("فلگ inhibit پس از اتصال ریست شده",
              getattr(conn, "_connection_guard_inhibit_loop", None) is False)
        _task = getattr(conn, "_reconnect_task", None)
        check("حلقهٔ reconnect متعلق به connection_guard است (دارای مارک)",
              _task is not None and getattr(
                  _task, "_connection_guard_safe_loop", False) is True,
              _task)
        check("fallback به دامنه با وصله هم کار می‌کند",
              any("falling back to domain" in line for line in capture.lines),
              capture.lines[-3:])
        await conn.disconnect()
        check("قطع اتصال با وصلهٔ connection_guard سالم است",
              conn._connected is False)
    finally:
        ws_mod.aiohttp = old_fake
        if old_env is None:
            os.environ.pop("SPLUS_DIRECT_IP", None)
        else:
            os.environ["SPLUS_DIRECT_IP"] = old_env
        try:
            await conn.disconnect()
        except Exception:
            pass


# ===========================================================================
# main
# ===========================================================================
def main():
    global PASSED, FAILED, SKIPPED

    # اگر پورت 443 bind نمی‌شود، کل تست را در user/net namespace اجرا کن
    if not can_bind_443():
        child_rc = reexec_in_netns()
        if child_rc is not None:
            return child_rc

    tmp = Path(tempfile.mkdtemp(prefix="foxora_direct_ip_"))
    certs = bootstrap_certs(tmp)
    if certs[0] is not None:
        os.environ["SSL_CERT_FILE"] = str(certs[0])

    # importها بعد از تنظیم SSL_CERT_FILE (aiohttp باید CA محلی را ببیند)
    import modules.direct_ip_ws as dw
    import modules.runtime_paths  # noqa: F401  (.env یک‌بار لود شود)

    # تست‌ها خودشان env را کنترل می‌کنند؛ تا .env مزاحم نشود
    for _key in ("SPLUS_DIRECT_IP", "SPLUS_DIRECT_IP_ADDR",
                 "SPLUS_DIRECT_IP_HOST", "SPLUS_DIRECT_IP_RETRY_S"):
        os.environ.pop(_key, None)

    # بی‌صدا کردن لاگ‌های بی‌ربط
    for name in ("splusthon", "aiohttp", "asyncio"):
        logging.getLogger(name).setLevel(logging.CRITICAL)

    async def run():
        await test_a_resolver_and_settings(dw)
        await test_b_pinned_session(dw)
        await test_c_fallback(dw)
        await test_d1_local_wss_pinning(dw, certs)
        await test_d2_full_connection(dw, certs)
        await test_f_connection_guard_compat(dw)

    asyncio.run(run())

    print("\n[E] تست‌های زنده (ورود Session / ارسال و دریافت پیام واقعی)")
    print("    → در این شبکه به سرور سروش دسترسی نیست؛ از "
          "`python3 tools/test_direct_ip_live.py` روی سرور/گوشی خودتان "
          "استفاده کنید (نیاز به SOROUSH_SESSION_STRING).")
    skip("E", "نیاز به شبکهٔ واقعی و سشن معتبر دارد")

    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\npassed={PASSED} failed={FAILED} skipped={SKIPPED}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
