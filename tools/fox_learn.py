#!/usr/bin/env python3
"""ابزارِ یادگیریِ کنترل‌شدهٔ روباه (Part U).

کار با فهرستِ «پیشنهادِ قاعده»هایی که از پیام‌های فهم‌نشده ساخته می‌شود.
هیچ قاعده‌ای خودکار اعمال نمی‌شود؛ تصمیمِ نهایی همیشه با مالک است.

    python tools/fox_learn.py --report
    python tools/fox_learn.py --propose
    python tools/fox_learn.py --apply قورمه=غذا
    python tools/fox_learn.py --reject بلانسب

پارامترهای مفید:
    --dir PATH      پوشهٔ داده (پیش‌فرض: همان پوشهٔ ربات / FOX_HUMAN_CHAT_DIR)
    --min N         حداقل تکرار برای پیشنهاد (پیش‌فرض: FOX_CHAT_LEARN_MIN_COUNT)
"""
from __future__ import annotations

import argparse
import os
import sys


def _prepare(directory: str | None) -> None:
    if directory:
        os.environ["FOX_HUMAN_CHAT_DIR"] = directory
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="یادگیریِ کنترل‌شدهٔ هوش روباه")
    parser.add_argument("--dir", default="", help="پوشهٔ دادهٔ ربات")
    parser.add_argument("--min", type=int, default=0, help="حداقل تکرار")
    parser.add_argument("--report", action="store_true", help="خلاصهٔ وضعیت")
    parser.add_argument("--propose", action="store_true", help="فهرستِ پیشنهادها")
    parser.add_argument("--apply", default="", metavar="منبع=مقصد",
                        help="اعمالِ یک قاعدهٔ تأییدشده")
    parser.add_argument("--reject", default="", metavar="منبع",
                        help="ردِ یک پیشنهاد")
    args = parser.parse_args(argv)

    _prepare(args.dir or None)
    from modules.human_chat.brain import learn

    if args.apply:
        if "=" not in args.apply:
            print("❌ شکلِ درست: --apply منبع=مقصد  (مثلاً: --apply قورمه=غذا)")
            return 2
        source, target = (part.strip() for part in args.apply.split("=", 1))
        if learn.apply_rule(source, target):
            print(f"✅ قاعده اعمال شد: «{source}» → «{target}»")
            return 0
        print("❌ اعمال نشد (واژه یا مقصد نامعتبر است)")
        return 1

    if args.reject:
        learn.reject(args.reject)
        print(f"✅ پیشنهادِ «{args.reject}» رد شد")
        return 0

    if args.propose:
        items = learn.proposals(args.min or None)
        if not items:
            print("پیشنهادی نیست (هنوز پیامِ فهم‌نشدهٔ تکرارشده ثبت نشده است).")
            return 0
        print(f"{'منبع':<22} {'تکرار':>6}  {'مقصدِ پیشنهادی':<18}")
        print("-" * 54)
        for item in items:
            print(f"{item['source']:<22} {item['count']:>6}  {str(item['target'] or '—'):<18}")
        print("\nبرای اعمال: python tools/fox_learn.py --apply منبع=مقصد")
        return 0

    report = learn.report()
    print("وضعیتِ یادگیری")
    print("-" * 44)
    print(f"روشن                : {'بله' if report['enabled'] else 'خیر'}")
    print(f"نمونه‌های نگه‌داری‌شده  : {report['samples']}")
    print(f"پیشنهادهای آماده     : {report['proposals']}")
    print(f"قاعده‌های اعمال‌شده    : {report['applied']}")
    if report["top"]:
        print("\nپرتکرارترین واژه‌های فهم‌نشده:")
        for word, count in report["top"]:
            print(f"  {word:<20} {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
