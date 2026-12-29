#!/usr/bin/env python3
"""مقایسهٔ سرعتِ سه حالتِ موتور (Part V).

    python tools/bench_brain.py 120

سه حالت، هر سه با همان مجموعهٔ پیام و **درهم‌آمیخته** (برای اینکه گرم/سرد
شدنِ ماشین نتیجه را خراب نکند):

* ``خاموش``   — ``FOX_CHAT_BRAIN=0``: رفتارِ پیش از Part U/V
* ``Part U``  — مغز روشن، پاسخ‌سازِ محتوامحور خاموش (``FOX_CHAT_COMPOSE=0``)
* ``Part V``  — همه روشن (تحلیلِ محتوا + پاسخِ محتوامحور)
* ``Part W``  — Part V + لایهٔ «طراحِ پاسخ + جمله‌ساز» (``FOX_CHAT_PLANNER``)
* ``Part X``  — Part W + لایهٔ «وضعیتِ مکالمه/تعهدها» (``FOX_CHAT_DIALOGUE``)

خروجی: میانگین/میانه/p95/p99 برای هر حالت و درصدِ اختلاف.
هیچ داده‌ای روی دیسک نوشته نمی‌شود (پوشهٔ داده مؤقت است).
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
    "قورمه سبزی پختم", "بلانسب", "دیشب بیدار موندم", "امروز فیلم دیدم",
    "اینترستلار", "آره خیلی جالب بود", "داستانش خوب بود", "زربلاخ قرمزی",
)

MODES = (
    ("خاموش", {"BRAIN_ENABLED": False, "COMPOSE_ENABLED": True,
               "PLANNER_ENABLED": False, "DIALOGUE_ENABLED": False}),
    ("Part U", {"BRAIN_ENABLED": True, "COMPOSE_ENABLED": False,
                "PLANNER_ENABLED": False, "DIALOGUE_ENABLED": False}),
    ("Part V", {"BRAIN_ENABLED": True, "COMPOSE_ENABLED": True,
                "PLANNER_ENABLED": False, "DIALOGUE_ENABLED": False}),
    ("Part W", {"BRAIN_ENABLED": True, "COMPOSE_ENABLED": True,
                "PLANNER_ENABLED": True, "DIALOGUE_ENABLED": False}),
    ("Part X", {"BRAIN_ENABLED": True, "COMPOSE_ENABLED": True,
                "PLANNER_ENABLED": True, "DIALOGUE_ENABLED": True}),
)


def _run(rounds: int, flags: dict) -> list:
    import tracemalloc

    from modules.human_chat import access, brain, config, engine as engine_module, memory

    for key, value in flags.items():
        setattr(config, key, value)
    memory.reset_for_tests()
    brain.reset_for_tests()
    engine = engine_module.FoxHumanChat()
    group, user = -100900, 99001
    access.set_engine_enabled(group, True, 1, "probe")
    access.grant(group, user, 1)

    timings = []
    stamp = 1000.0
    for _ in range(rounds):
        for text in _SENTENCES:
            stamp += 30.0
            start = time.perf_counter()
            engine.consider(group, user, text, now=stamp)
            timings.append((time.perf_counter() - start) * 1000.0)
    return timings


def _memory(rounds: int, flags: dict) -> tuple:
    """پیکِ حافظهٔ لایه در همان بارِ کاری (KB)."""
    import tracemalloc

    from modules.human_chat import access, brain, config, engine as engine_module, memory

    for key, value in flags.items():
        setattr(config, key, value)
    memory.reset_for_tests()
    brain.reset_for_tests()
    engine = engine_module.FoxHumanChat()
    group, user = -100901, 99002
    access.set_engine_enabled(group, True, 1, "probe")
    access.grant(group, user, 1)
    stamp = 1000.0
    for text in _SENTENCES:  # گرم‌کردنِ کش‌ها و importها
        stamp += 30.0
        engine.consider(group, user, text, now=stamp)
    if flags.get("PLANNER_ENABLED"):
        # import و ساختِ جدول‌های صرف یک‌بار برای همیشه است؛ اگر داخلِ بازهٔ
        # سنجش بیفتد، عددِ حافظه را الکی بزرگ نشان می‌دهد.
        from modules.human_chat.brain import plan as _plan, reading as _reading
        _reply = _plan.best(_reading.read("چرا؟"), thread={"concept": "media"})
        if _reply is not None:
            from modules.human_chat.brain import realize as _realize
            _realize.best(_reply)
    tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    for _ in range(max(1, rounds // 4)):
        for text in _SENTENCES:
            stamp += 30.0
            engine.consider(group, user, text, now=stamp)
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return (peak - before) / 1024.0, (current - before) / 1024.0


def _summary(name: str, timings: list) -> dict:
    ordered = sorted(timings)

    def pct(value: float) -> float:
        index = min(len(ordered) - 1, int(round(value * (len(ordered) - 1))))
        return ordered[index]

    result = {
        "mean": statistics.fmean(ordered),
        "p50": pct(0.50),
        "p95": pct(0.95),
        "p99": pct(0.99),
    }
    print(f"{name:<10} n={len(ordered):>6}  mean={result['mean']:6.3f}  "
          f"p50={result['p50']:6.3f}  p95={result['p95']:6.3f}  "
          f"p99={result['p99']:6.3f}  (ms)")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="بنچِ سه‌حالتهٔ مغز")
    parser.add_argument("rounds", nargs="?", type=int, default=120)
    parser.add_argument("--passes", type=int, default=3,
                        help="چند بار هر حالت اجرا شود (درهم‌آمیخته)")
    args = parser.parse_args(argv)

    os.environ.setdefault("FOX_HUMAN_CHAT", "1")
    os.environ.setdefault("FOX_HUMAN_CHAT_DIR", tempfile.mkdtemp(prefix="fox-bench-"))
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    samples = {name: [] for name, _flags in MODES}
    for _pass in range(max(1, args.passes)):
        for name, flags in MODES:
            samples[name].extend(_run(args.rounds, flags))

    print(f"\nهر خط = یک پیامِ کامل از دریافت تا تصمیم (بدونِ ارسال/دیسک) — "
          f"{len(_SENTENCES)} جمله × {args.rounds} دور × {args.passes} پاس\n")
    results = {name: _summary(name, timings) for name, timings in samples.items()}
    base = results["خاموش"]["mean"]
    for name in ("Part U", "Part V", "Part W", "Part X"):
        delta = (results[name]["mean"] - base) / max(base, 1e-9) * 100
        print(f"اختلافِ میانگینِ {name} با خاموش: {delta:+.1f}%")
    delta_vu = (results["Part V"]["mean"] - results["Part U"]["mean"]) / max(
        results["Part U"]["mean"], 1e-9) * 100
    print(f"اختلافِ Part V با Part U (اثرِ همین مرحله): {delta_vu:+.1f}%")
    delta_wv = (results["Part W"]["mean"] - results["Part V"]["mean"]) / max(
        results["Part V"]["mean"], 1e-9) * 100
    print(f"اختلافِ Part W با Part V (اثرِ نقشه‌ساز): {delta_wv:+.1f}%")
    delta_xw = (results["Part X"]["mean"] - results["Part W"]["mean"]) / max(
        results["Part W"]["mean"], 1e-9) * 100
    print(f"اختلافِ Part X با Part W (اثرِ وضعیتِ مکالمه): {delta_xw:+.1f}%")

    print("\nحافظهٔ لایه (tracemalloc، بعد از گرم‌کردن):")
    for name, flags in MODES:
        peak, current = _memory(args.rounds, flags)
        print(f"{name:<10} peak={peak:8.1f} KB  current={current:8.1f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
