#!/usr/bin/env python3
"""مقایسهٔ سرعتِ موتور با لایهٔ مغزِ روشن و خاموش (Part U).

    python tools/bench_brain.py 3000

برای هر حالت p50/p95/p99 و میانگینِ میکروثانیه را چاپ می‌کند و سهمِ پاسخ‌های
مفهوم‌محور/ساخته‌شده را نشان می‌دهد. هیچ داده‌ای روی دیسک نوشته نمی‌شود
(پوشهٔ داده مؤقت است).
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
import tempfile
import time

_SENTENCES = (
    "سلام", "چه خبر", "چطوری", "خسته ام", "حوصلم سر رفته", "دعام کن",
    "شعر بگو", "اعصابم داغونه", "کمرم درد میکنه", "با رئیسم دعوا کردم",
    "حالم گرفته از این هفته", "خوابم نمیبره", "پول ندارم", "کراش دارم",
    "گیم میزنم کالاف", "نتم قطعه", "ایول دمت گرم", "لاس میزنی", "اخی",
    "قورمه سبزی پختم", "بلانسب", "دیشب بیدار موندم", "میخوام اسمت رو بذارم عباس",
)


def _run(rounds: int, brain_on: bool) -> tuple[list, dict]:
    from modules.human_chat import access, brain, config, engine as engine_module, memory

    config.BRAIN_ENABLED = brain_on
    memory.reset_for_tests()
    brain.reset_for_tests()
    engine = engine_module.FoxHumanChat()
    group, user = -100900, 99001
    access.set_engine_enabled(group, True, 1, "probe")
    access.grant(group, user, 1)

    timings: list = []
    kinds = {"semantic": 0, "compose": 0, "other": 0}
    stamp = 1000.0
    for _ in range(rounds):
        for text in _SENTENCES:
            stamp += 30.0
            start = time.perf_counter()
            engine.consider(group, user, text, now=stamp)
            timings.append((time.perf_counter() - start) * 1000.0)
    return timings, engine.stats


def _summary(name: str, timings: list) -> None:
    ordered = sorted(timings)
    def pct(value: float) -> float:
        index = min(len(ordered) - 1, int(round(value * (len(ordered) - 1))))
        return ordered[index]
    mean = statistics.fmean(ordered)
    print(f"{name:<10} n={len(ordered):>6}  mean={mean:6.3f} ms  "
          f"p50={pct(0.50):6.3f}  p95={pct(0.95):6.3f}  p99={pct(0.99):6.3f}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="بنچِ لایهٔ مغز")
    parser.add_argument("rounds", nargs="?", type=int, default=200)
    args = parser.parse_args(argv)

    os.environ.setdefault("FOX_HUMAN_CHAT", "1")
    os.environ.setdefault("FOX_HUMAN_CHAT_DIR", tempfile.mkdtemp(prefix="fox-bench-"))
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    off, _stats_off = _run(args.rounds, False)
    on, _stats_on = _run(args.rounds, True)

    print("\nترتیب: هر خط = یک پیامِ کامل از دریافت تا تصمیم (بدون ارسال/دیسک)\n")
    _summary("خاموش", off)
    _summary("روشن", on)
    delta = (statistics.fmean(on) - statistics.fmean(off)) / max(statistics.fmean(off), 1e-9) * 100
    print(f"\nاختلافِ میانگین: {delta:+.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
