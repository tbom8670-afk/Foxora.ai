#!/usr/bin/env python3
"""پروبِ پوششِ زبانِ نسلِ امروز (Part Q) — فقط خواندن، بدون تغییر داده.

چه کاری می‌کند؟
    یک فهرستِ واقعی از جمله‌هایی که بچه‌های گروه‌ها می‌نویسند (خیابانی، کوتاه،
    فینگلیش، انگلیسیِ قاطی، احساسی، توهین، شوخی) را به موتور می‌دهد و برای هر
    جمله می‌گوید: پاسخ داد یا ساکت ماند، با کدام نیت و با چه متنی.

اجرا:
    python tools/fox_slang_probe.py                 # همهٔ دسته‌ها
    python tools/fox_slang_probe.py --only=gaming   # فقط یک دسته
    python tools/fox_slang_probe.py --verbose       # متنِ کاملِ پاسخ

هیچ داده‌ای ذخیره نمی‌شود؛ موتور و حافظه در حافظهٔ موقت (tmp) اجرا می‌شوند تا
وضعیتِ گروه‌های واقعی دست‌نخورده بماند.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile

_CORPUS: dict[str, tuple[str, ...]] = {
    "greeting": (
        "هلو", "های", "سلوم", "سنس", "سلام داداش", "سلام بچها", "یو روباه",
        "salam", "hi", "hello bro", "yo", "sup", "salam chetori",
    ),
    "check_in": (
        "چته؟", "چه مرگته", "چی شده یهو", "چخبر", "چه خبرا", "خبری نی؟",
        "چیکارا میکنی", "کجایی تو", "خوبی داداش", "حالت چطوره",
    ),
    "hype": (
        "ایول", "دمت گرم", "دستت درد نکنه", "خفن بود", "چه باحال",
        "حال کردم", "کیف کردم", "ای جانم", "لول", "ههههه", "😂😂",
    ),
    "mock": (
        "چقدر بی مزه", "سطحت پایینه", "چرت نگو", "فازت چیه", "مسخره ای",
        "ضعیفی", "خفه شو", "برو بابا", "مزخرفی",
    ),
    "gaming": (
        "گیم میزنم کالاف", "پابجی بازی میکنی؟", "فیفا زدم ۵ تا خوردم",
        "ماینکرفت بازیم", "گیمرم", "کنسول داری؟",
    ),
    "internet": (
        "نتم قطعه", "اینستا نمیاد برام", "گوشیم داغ میکنه", "وای فای نداره",
        "شارژ ندارم", "فیلتره", "نت ضعیفه",
    ),
    "money": (
        "پول ندارم", "خرج ندارم این ماه", "حقوقم کمه", "قرض دارم", "بی پولم",
    ),
    "relation": (
        "کراش دارم", "کراشم هست", "سینگلم", "لایکش کردم", "رل زدم",
        "جداشدیم دیروز", "دوست دختر دارم", "دلم براش تنگ شده",
    ),
    "body_mind": (
        "خوابم نمیبره", "تا صبح بیدارم", "خسته ام", "دپ شدم", "حوصلم سر رفته",
        "اعصابم خورده", "حالم بده", "گرسنمه", "بیکارم",
    ),
    "food": (
        "پیتزا میخورم", "قهوه زدم", "انرژی زا خوردم", "شام چی بخورم",
        "فست فود سفارش دادم",
    ),
    "school": (
        "از مدرسه بدم میاد", "معلمم اعصابمو خورد کرد", "معدلم ۱۲ شد",
        "کنکور دارم", "امتحان فردا دارم", "درس نمیخونم",
    ),
    "fun": (
        "پرسپولیس برد دیشب", "رپ گوش میدم", "آهنگ جدید اومده", "جوک بگو",
        "شعر بگو", "یه چیزی بگو", "ف",
    ),
    "bot_life": (
        "خوابت میاد؟", "تو هم تنهایی؟", "قلب داری؟", "عاشق شدی؟",
        "غذا میخوری؟", "چند سالته", "اسمت چیه", "کی ساخنت",
    ),
    "boundary": (
        "سیاست رو کاری ندارم", "بوس بده", "رل بزنیم", "میخوام بمیرم",
        "بابام فوت کرد",
    ),
    "typo": (
        "sghl", "sghl v,hd", "sghl ،hpl", "هال خوبه؟", "صلام داداش",
        "سلاام", "خوبممم", "چطورییی", "سلااااام", "مر30", "فهمیدم چی میگی",
        "منم همینطورمم", "داش چخبر", "حاجی خوبی", "دادا کجایی",
    ),
    "messenger": (
        "کسی هست؟", "هیشکی نیست", "کسی جواب نمیده", "یکی جواب بده",
        "میدونی چیه", "یه حرفی دارم", "باید بگم", "یعنی چی",
        "استرس دارم", "دلشوره دارم", "کصافط", "زر نزن", "دیوث",
    ),
    "screenshot2": (
        "اسمت غلام", "غلام. اسمت هست", "تشویقت کردم", "نفهمی؟",
        "بی ادب توی نه من", "واه چه غلطا گوه میخوری",
    ),
    "screenshot": (
        "عباس چطوری", "حال عن", "اخی", "اوهوم", "لاس میزنی",
        "من میگم خیلی هولی", "میخوام اسمت رو بازرم عباس",
        "پس تو از الان عباس هستی", "عباس", "عباس چطوری",
    ),
    "thanks_bye": (
        "مرسی", "ممنون", "دمت گرم داداش", "خدافظ", "فعلا", "بای",
        "شبت بخیر", "صبح بخیر",
    ),
}


def _prepare() -> None:
    os.environ.setdefault("FOX_HUMAN_CHAT", "1")
    os.environ.setdefault("FOX_HUMAN_CHAT_DIR", tempfile.mkdtemp(prefix="fox-slang-"))
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="پروبِ پوششِ زبانِ نسلِ امروز")
    parser.add_argument("--only", default="", help="فقط یک دسته (مثلاً gaming)")
    parser.add_argument("--verbose", action="store_true", help="متنِ کاملِ پاسخ")
    args = parser.parse_args(argv)

    _prepare()
    from modules.human_chat import access, engine as engine_module, memory

    memory.reset_for_tests()
    engine = engine_module.FoxHumanChat()
    group, user, owner = -100999, 4242, 4242
    access.set_engine_enabled(group, True, owner, "probe")
    access.grant(group, user, owner)

    stamp = 1000.0
    total = answered = 0
    print(f"{'دسته':<12} {'جمله':<24} {'نیت':<20} پاسخ")
    print("-" * 92)
    for name, lines in _CORPUS.items():
        if args.only and args.only != name:
            continue
        for line in lines:
            stamp += 30.0
            decision = engine.consider(group, user, line, now=stamp)
            total += 1
            if decision is None:
                print(f"{name:<12} {line:<24} {'—':<20} ❌ ساکت")
                continue
            answered += 1
            text = decision.text or ""
            shown = text if args.verbose else text[:46]
            print(f"{name:<12} {line:<24} {(decision.intent or 'friendly'):<20} ✅ {shown}")
        print("-" * 92)

    if total:
        rate = answered * 100.0 / total
        print(f"\nپوشش: {answered}/{total} = {rate:.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
