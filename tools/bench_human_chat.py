#!/usr/bin/env python3
"""بنچمارک واقعی موتور گفت‌وگوی انسانی روباه.

اجرا:

    PYTHONPATH=. python3 tools/bench_human_chat.py            # ۲۰٬۰۰۰ پیام
    PYTHONPATH=. python3 tools/bench_human_chat.py 50000      # سفارشی

چه چیزی اندازه‌گیری می‌شود؟
* زمان کل چرخهٔ تصمیم (نرمال‌سازی → توکن/استم/n-gram → طبقه‌بندی →
  تولید پاسخ → ثبت وضعیت) بدون I/O و بدون ارسال RPC.
* p50 / p90 / p95 / p99 / max + throughput.
* هزینهٔ «اولین پیام» (ساخت بانک واژگان/کش) به‌صورت جداگانه.
* مصرف حافظه: tracemalloc و (اگر در دسترس باشد) RSS واقعی پروسه.

این اسکریپت هیچ پیامی ارسال نمی‌کند و به شبکه دست نمی‌زند.
"""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.human_chat import access, engine as engine_module, memory  # noqa: E402
from modules.human_chat import queue as chat_queue  # noqa: E402

CORPUS = (
    "سلام روباه", "چطوری؟", "چه خبر روباه؟", "روباه چیکار میکنی؟",
    "مشغول چی هستی؟", "حوصلم سر رفته", "امروز خیلی حوصلم سر رفته",
    "ناراحتم", "حالم بده", "عصبانی ام", "خسته ام", "گرسنمه",
    "اسم من امینه", "اسممو یادت هست؟", "من اهل شیرازم", "22 سالمه",
    "کارم برنامه نویسیه", "علاقه دارم به فوتبال", "کی هستی؟", "چیکار بلدی؟",
    "جوک بگو", "یه چیز جالب بگو", "ساعت چنده؟", "ممنون", "قربونت",
    "خداحافظ", "شبت بخیر", "صبح بخیر", "نظرت چیه؟", "چرا؟",
    "بیشتر بگو", "بازی میکنی؟", "آهنگ گوش میدم", "فوتبال دوست دارم",
    "درس میخونم", "سر کارم", "هوا سرده", "تنهام", "خوب نیستم",
    "میخوام بخوابم", "کمکم کن", "این گروه چطوره",
    # پیام‌هایی که عمداً ناشناخته‌اند (مسیر بهبود + سکوت)
    "قرمه سبزی با نان سنگک", "دیشب تا صبح بیدار بودم", "قیمت دلار رفت بالا",
    "farda emtehan daram", "خب دیگه چی بگم", "برنامه ریزی کردم برای سفر",
)

GROUP = -100900000001


def percentile(values, fraction):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))
    return ordered[index]


def main(count: int = 20000) -> int:
    workdir = tempfile.mkdtemp(prefix="fox-chat-bench-")
    os.environ["FOX_HUMAN_CHAT_DIR"] = workdir
    os.environ["FOX_CHAT_MAX_SESSIONS"] = "5000"

    access.set_engine_enabled(GROUP, True, 1)
    engine = engine_module.get_engine()

    # --- هزینهٔ اولین پیام (بارگذاری واژگان و گرم‌کردن کش) -------------
    tracemalloc.start()
    cold_start = time.perf_counter()
    engine.consider(GROUP, 1, "سلام روباه", now=1.0)
    cold_ms = (time.perf_counter() - cold_start) * 1000.0
    memory.reset_for_tests()
    engine_module.reset_for_tests()
    engine = engine_module.get_engine()
    access.set_engine_enabled(GROUP, True, 1)
    # همان کاری که هنگام دستور «هوش روباه روشن» در پس‌زمینه انجام می‌شود
    engine.warmup()

    # --- اندازه‌گیری داغ (درون حلقهٔ asyncio، مثل اجرای واقعی ربات) -------
    baseline, _peak = tracemalloc.get_traced_memory()
    samples: list[float] = []
    answered = 0

    async def measure() -> None:
        nonlocal answered
        clock = 1000.0
        users = 400
        for index in range(count):
            text = CORPUS[index % len(CORPUS)]
            # زمان ساختگی: از محدودیت نرخ (cooldown) عبور می‌کنیم تا خودِ
            # پردازش سنجیده شود، نه محدودیت ضدشلوغی.
            clock += 5.0
            user_id = 100000 + (index % users)
            started = time.perf_counter()
            decision = engine.consider(GROUP, user_id, text, now=clock)
            samples.append((time.perf_counter() - started) * 1000.0)
            if decision is not None:
                answered += 1
            if index % 200 == 0:
                # فرصت به صف پس‌زمینه (نوشتن دیسک) — همان‌طور که در ربات رخ می‌دهد
                await asyncio.sleep(0)
        await chat_queue.drain()

    asyncio.run(measure())

    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    report = {
        "messages": count,
        "answered": answered,
        "silent": count - answered,
        "cold_start_ms": round(cold_ms, 3),
        "p50_ms": round(percentile(samples, 0.50), 4),
        "p90_ms": round(percentile(samples, 0.90), 4),
        "p95_ms": round(percentile(samples, 0.95), 4),
        "p99_ms": round(percentile(samples, 0.99), 4),
        "max_ms": round(max(samples), 4),
        "mean_ms": round(statistics.fmean(samples), 4),
        "messages_per_second": round(1000.0 / max(1e-9, statistics.fmean(samples)), 1),
        "sessions_alive": memory.stats()["sessions"],
        "tracemalloc_current_mb": round((current - baseline) / (1024 * 1024), 3),
        "tracemalloc_peak_mb": round(peak / (1024 * 1024), 3),
    }
    try:
        from modules import memory_guard

        report["rss_mb"] = round(memory_guard.rss_mb(), 2)
    except Exception:
        report["rss_mb"] = None

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print()
    print("─" * 58)
    print(f" پیام‌ها            : {report['messages']} (پاسخ: {report['answered']})")
    print(f" اولین پیام (کش)    : {report['cold_start_ms']:.2f} ms")
    print(f" p50 / p95 / p99    : {report['p50_ms']:.3f} / "
          f"{report['p95_ms']:.3f} / {report['p99_ms']:.3f} ms")
    print(f" میانگین / بیشینه   : {report['mean_ms']:.3f} / {report['max_ms']:.3f} ms")
    print(f" توان پردازش        : ~{report['messages_per_second']:.0f} پیام/ثانیه")
    print(f" نشست‌های فعال       : {report['sessions_alive']}")
    print(f" حافظه (tracemalloc): {report['tracemalloc_current_mb']:.2f} MB "
          f"(peak {report['tracemalloc_peak_mb']:.2f} MB)")
    print(f" RSS پروسه          : {report['rss_mb']} MB")
    print("─" * 58)
    print(f"داده‌ها در: {workdir}")
    return 0


if __name__ == "__main__":
    total = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
    raise SystemExit(main(total))
