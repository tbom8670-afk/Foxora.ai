#!/usr/bin/env python3
"""تست زندهٔ اتصال مستقیم به IP سروش‌پلاس (Foxora / Foxora2).

این ابزار باید روی دستگاهی اجرا شود که به سرور سروش دسترسی دارد
(سرور یا گوشی شما)؛ در شبکه‌هایی که به سرور سروش راه ندارند فقط
بخش‌های شبکه‌ای آن شکست می‌خورند.

    python3 tools/test_direct_ip_live.py                # شبکه + سشن (اگر env باشد)
    python3 tools/test_direct_ip_live.py --net-only     # فقط TLS/WS بدون سشن
    python3 tools/test_direct_ip_live.py --chat 12345   # ارسال/دریافت پیام واقعی
    python3 tools/test_direct_ip_live.py --failover     # اثبات برگشت خودکار به دامنه

چه چیزی بررسی می‌شود
-------------------
1) DNS دامنه و مقایسه با IP پین‌شده
2) اتصال TCP مستقیم به ``185.60.137.29:443``
3) دست‌دادنِ TLS با SNI=``im-server.splus.ir`` و اعتبارسنجی گواهی روی همان IP
4) handshake واقعی WebSocket (``wss://im-server.splus.ir:443/apiws``) با
   resolver پین‌شده + ثبت peer واقعی سوکت
5) ورود Session + ``get_me`` + چند Ping (RTT) — با IP مستقیم و بعد با دامنه
   (برای مقایسهٔ تأخیر)
6) ارسال و دریافت پیام واقعی (فقط با ``--chat <chat_id>``)
7) ``--failover``: شکست عمدیِ IP و اثبات برگشتِ خودکار به دامنه
"""
from __future__ import annotations

import argparse
import asyncio
import os
import socket
import ssl
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HOST = "im-server.splus.ir"
IP = "185.60.137.29"
PORT = 443
PATH_WS = "/apiws"
ORIGIN = "https://web.splus.ir"

PASSED = 0
FAILED = 0


def check(name, condition, detail=""):
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  ok  {name}")
    else:
        FAILED += 1
        print(f"FAIL  {name} {detail}")


def load_env():
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env", override=False)
    except Exception:
        pass


def session_string():
    instance = os.environ.get("BOT_INSTANCE", "").strip()
    return (
        (os.environ.get(f"SOROUSH_SESSION_STRING_{instance.upper()}")
         if instance else None)
        or os.environ.get("SOROUSH_SESSION_STRING")
        or ""
    ).strip()


# ---------------------------------------------------------------------------
# بخش شبکه (بدون سشن)
# ---------------------------------------------------------------------------
def net_tests():
    print("\n[1] DNS دامنه")
    t0 = time.perf_counter()
    try:
        infos = socket.getaddrinfo(HOST, PORT, type=socket.SOCK_STREAM)
        dns_ms = (time.perf_counter() - t0) * 1000
        addresses = sorted({i[4][0] for i in infos})
        print(f"      {HOST} -> {', '.join(addresses)}  ({dns_ms:.1f} ms)")
        check("DNS جواب می‌دهد", bool(addresses))
        check(f"نتیجهٔ DNS همان IP پین‌شده است ({IP})",
              IP in addresses, addresses)
    except Exception as error:
        check("DNS جواب می‌دهد", False, repr(error))
        addresses = []

    print("\n[2] اتصال TCP مستقیم به IP")
    for target in (IP, HOST):
        times = []
        ok = False
        for _ in range(3):
            t0 = time.perf_counter()
            try:
                sock = socket.create_connection((target, PORT), timeout=8)
                sock.close()
                ok = True
                times.append((time.perf_counter() - t0) * 1000)
            except Exception as error:
                last = repr(error)
        check(f"TCP به {target}:{PORT}",
              ok, locals().get("last", "") if not ok else "")
        if ok:
            print(f"      min={min(times):.1f} ms  avg="
                  f"{sum(times) / len(times):.1f} ms")

    print("\n[3] دست‌دادن TLS با SNI دامنه (اعتبارسنجی گواهی)")
    for target in (IP, HOST):
        t0 = time.perf_counter()
        try:
            ctx = ssl.create_default_context()
            with socket.create_connection((target, PORT), timeout=10) as sock:
                with ctx.wrap_socket(sock, server_hostname=HOST) as tls:
                    ms = (time.perf_counter() - t0) * 1000
                    cert = tls.getpeercert() or {}
                    sans = [v for k, v in cert.get("subjectAltName", ())
                            if k == "DNS"]
                    check(f"TLS به {target} با SNI={HOST} (verify روشن)",
                          True)
                    print(f"      {tls.version()} / {tls.cipher()[0]} / "
                          f"{ms:.1f} ms / SAN={sans}")
                    check("گواهی برای دامنهٔ مورد انتظار است",
                          HOST in sans, sans)
        except Exception as error:
            check(f"TLS به {target} با SNI={HOST} (verify روشن)",
                  False, repr(error))

    print("\n[4] handshake واقعی WebSocket با resolver پین‌شده")
    asyncio.run(ws_handshake_test())


async def ws_handshake_test():
    import aiohttp
    from modules.direct_ip_ws import DirectIPResolver, WS_ORIGIN, WS_PATH

    resolver = DirectIPResolver({HOST: IP})
    session = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(resolver=resolver))
    peer = None
    try:
        t0 = time.perf_counter()
        ws = await session.ws_connect(
            f"wss://{HOST}:{PORT}{PATH_WS}",
            headers={"Origin": WS_ORIGIN},
            protocols=["binary"],
            heartbeat=30,
        )
        ms = (time.perf_counter() - t0) * 1000
        check("اتصال WebSocket واقعی برقرار شد (HTTP 101)", True)
        print(f"      {ms:.1f} ms  protocol={ws.protocol}")
        try:
            transport = ws._response.connection.transport
            peer = transport.get_extra_info("peername")
        except Exception:
            peer = None
        check(f"سوکت واقعاً به IP پین‌شده ({IP}) وصل است",
              bool(peer) and peer[0] == IP, peer)
        await ws.close()
    except Exception as error:
        check("اتصال WebSocket واقعی برقرار شد (HTTP 101)",
              False, repr(error))
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# بخش سشن (ورود + پینگ + پیام)
# ---------------------------------------------------------------------------
async def session_tests(args):
    from splusthon import SoroushClient
    from splusthon.sessions import StringSession
    from splusthon.tl import functions
    from modules.direct_ip_ws import DirectIPWebSocket

    session_value = session_string()
    if not session_value:
        check("SOROUSH_SESSION_STRING تنظیم شده", False,
              "در .env یا env سشن نیست — تست سشن رد شد")
        return

    api_id = os.environ.get("API_ID")
    api_hash = os.environ.get("API_HASH")
    chat_id = args.chat or os.environ.get("DIRECT_IP_TEST_CHAT")

    async def run_one(label, direct_ip):
        os.environ["SPLUS_DIRECT_IP"] = "1" if direct_ip else "0"
        print(f"\n[5-{label}] ورود Session "
              f"({'IP مستقیم' if direct_ip else 'دامنهٔ اصلی'})")
        client = SoroushClient(
            StringSession(session_value),
            int(api_id), api_hash,
            connection=DirectIPWebSocket,
        ) if api_id and api_hash else SoroushClient(
            StringSession(session_value),
            connection=DirectIPWebSocket,
        )
        result = {"label": label, "connect_ms": None, "pings": [],
                  "sent": False, "received": False}
        try:
            t0 = time.perf_counter()
            await asyncio.wait_for(client.connect(), timeout=60)
            result["connect_ms"] = (time.perf_counter() - t0) * 1000
            check(f"[{label}] ورود Session موفق", True)
            print(f"      connect = {result['connect_ms']:.1f} ms")

            t0 = time.perf_counter()
            me = await asyncio.wait_for(client.get_me(), timeout=30)
            print(f"      get_me  = {(time.perf_counter() - t0) * 1000:.1f} ms"
                  f"  (id={getattr(me, 'id', '?')})")
            check(f"[{label}] get_me جواب داد", me is not None)

            for i in range(5):
                t0 = time.perf_counter()
                await asyncio.wait_for(
                    client(functions.PingRequest(ping_id=i + 1)), timeout=20)
                result["pings"].append((time.perf_counter() - t0) * 1000)
            avg = sum(result["pings"]) / len(result["pings"])
            check(f"[{label}] ۵ بار Ping موفق", True)
            print(f"      ping   = avg {avg:.1f} ms  "
                  f"({', '.join(f'{p:.1f}' for p in result['pings'])})")

            if chat_id and direct_ip:
                text = (f"Foxora direct-IP test {time.strftime('%H:%M:%S')} "
                        f"— {os.environ.get('SPLUS_DIRECT_IP_ADDR', IP)}")
                t0 = time.perf_counter()
                sent = await asyncio.wait_for(
                    client.send_message(int(chat_id), text), timeout=30)
                send_ms = (time.perf_counter() - t0) * 1000
                result["sent"] = sent is not None
                check(f"[{label}] ارسال پیام واقعی موفق",
                      result["sent"], f"{send_ms:.1f} ms")
                print(f"      send   = {send_ms:.1f} ms")

                await asyncio.sleep(2)
                got = await asyncio.wait_for(
                    client.get_messages(int(chat_id), limit=3), timeout=30)
                texts = [getattr(m, "message", None) or "" for m in
                         (got if isinstance(got, list) else [got])]
                result["received"] = any(text in t for t in texts)
                check(f"[{label}] دریافت همان پیام از سرور", result["received"],
                      texts[:3])
        except Exception as error:
            check(f"[{label}] ورود Session موفق", False, repr(error))
        finally:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=20)
            except Exception:
                pass
        return result

    direct = await run_one("IP", True)
    domain = await run_one("DOMAIN", False)

    print("\n[6] مقایسهٔ تأخیر")
    if direct["connect_ms"] is not None and domain["connect_ms"] is not None:
        print(f"      connect : IP {direct['connect_ms']:.1f} ms  vs  "
              f"دامنه {domain['connect_ms']:.1f} ms")
    if direct["pings"] and domain["pings"]:
        da = sum(direct["pings"]) / len(direct["pings"])
        ba = sum(domain["pings"]) / len(domain["pings"])
        print(f"      ping    : IP {da:.1f} ms  vs  دامنه {ba:.1f} ms")
        check("IP مستقیم از دامنه کندتر نیست", da <= ba + 5,
              f"{da:.1f} > {ba:.1f}")
    os.environ.pop("SPLUS_DIRECT_IP", None)


async def failover_test():
    print("\n[7] آزمون fallback: IP خراب عمدی → برگشت به دامنه")
    from splusthon import SoroushClient
    from splusthon.sessions import StringSession
    from modules.direct_ip_ws import DirectIPWebSocket

    session_value = session_string()
    if not session_value:
        check("fallback با سشن", False, "سشن در دسترس نیست")
        return
    api_id = os.environ.get("API_ID")
    api_hash = os.environ.get("API_HASH")
    os.environ["SPLUS_DIRECT_IP"] = "1"
    os.environ["SPLUS_DIRECT_IP_ADDR"] = "192.0.2.1"   # TEST-NET: قطعی
    client = (
        SoroushClient(StringSession(session_value), int(api_id), api_hash,
                      connection=DirectIPWebSocket)
        if api_id and api_hash
        else SoroushClient(StringSession(session_value),
                           connection=DirectIPWebSocket)
    )
    try:
        t0 = time.perf_counter()
        await asyncio.wait_for(client.connect(), timeout=90)
        ms = (time.perf_counter() - t0) * 1000
        check("با IP خراب، اتصال خودکار از دامنه برقرار شد", True)
        print(f"      connect = {ms:.1f} ms (شامل یک تلاشِ شکست‌خوردهٔ IP)")
        me = await asyncio.wait_for(client.get_me(), timeout=30)
        check("ورود Session بعد از fallback هم سالم است", me is not None)
    except Exception as error:
        check("با IP خراب، اتصال خودکار از دامنه برقرار شد",
              False, repr(error))
    finally:
        try:
            await asyncio.wait_for(client.disconnect(), timeout=20)
        except Exception:
            pass
        os.environ["SPLUS_DIRECT_IP_ADDR"] = IP


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--net-only", action="store_true",
                        help="فقط تست‌های شبکه/TLS/WS بدون سشن")
    parser.add_argument("--chat", type=str, default=None,
                        help="chat_id برای ارسال/دریافت پیام واقعی")
    parser.add_argument("--failover", action="store_true",
                        help="اثبات برگشت خودکار به دامنه با IP خراب")
    args = parser.parse_args()

    load_env()
    print(f"هدف: {HOST}:{PORT}{PATH_WS}   IP پین‌شده: {IP}")
    from modules.direct_ip_ws import status_line
    print(status_line())

    net_tests()

    if args.net_only:
        print("\n(بخش سشن با --net-only رد شد)")
    else:
        asyncio.run(session_tests(args))
        if args.failover:
            asyncio.run(failover_test())

    print(f"\npassed={PASSED} failed={FAILED}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
