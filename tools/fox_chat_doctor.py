#!/usr/bin/env python3
"""🦊 دکترِ هوش روباه — چرا در یک گروه کار نمی‌کند؟

اجرا روی همان سروری که ربات است (همان کاربر/محیط، وگرنه فایل وضعیتِ دیگری
خوانده می‌شود)::

    python3 tools/fox_chat_doctor.py                 # فهرست همهٔ گروه‌ها
    python3 tools/fox_chat_doctor.py -1001234567890  # یک گروه خاص
    python3 tools/fox_chat_doctor.py -1001234567890 987654321   # + بررسی مجوز یک کاربر

هیچ چیزی تغییر نمی‌دهد؛ فقط می‌خواند و گزارش می‌دهد.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _fmt(ok: bool) -> str:
    return "✅" if ok else "❌"


def main() -> int:
    # شناسهٔ گروه‌های سروش با منفی شروع می‌شوند؛ پس فقط «فلگ»ها حذف می‌شوند
    argv = [a for a in sys.argv[1:] if not (a.startswith("-") and not a.lstrip("-").isdigit())]
    chat = argv[0] if argv else None
    user = argv[1] if len(argv) > 1 else None

    from modules.human_chat import access, config, storage, threads

    state_path = storage.state_store.path
    print("🦊 دکترِ هوش روباه")
    print(f"• پوشهٔ داده : {state_path.parent}")
    print(f"• فایل وضعیت: {state_path}  ({'هست' if state_path.exists() else 'نیست'})")
    print(f"• FOX_HUMAN_CHAT : {os.getenv('FOX_HUMAN_CHAT', '(تنظیم نشده → پیش‌فرض روشن)')}")
    print(f"• BOT_INSTANCE   : {os.getenv('BOT_INSTANCE', '(تنظیم نشده)')}")

    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        probe = state_path.parent / ".write_probe"
        probe.write_text("1", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except Exception as error:  # noqa: BLE001
        writable = False
        print(f"  ⚠️ نوشتن در پوشهٔ داده ممکن نیست: {error!r}")

    print(f"{_fmt(config.feature_available())} کلید سراسری قابلیت")
    print(f"{_fmt(writable)} قابلِ نوشتن بودنِ پوشهٔ داده")
    print(f"{_fmt(config.REPLY_ONLY)} فقط با ریپلای روی پیام روباه")
    print(f"• شناسهٔ روباه (از محیط، اگر باشد): {threads.bot_id() or 'نامعلوم'}")

    data = storage.state_store.read() or {}
    groups = data.get("groups") if isinstance(data.get("groups"), dict) else {}
    print(f"\n• گروه‌های ذخیره‌شده: {len(groups)}")

    if chat is None:
        enabled = [g for g, e in groups.items() if isinstance(e, dict) and e.get("enabled")]
        print(f"• گروه‌های روشن: {len(enabled)}")
        for gid in sorted(enabled)[:50]:
            print(f"   ✅ {gid}")
        if not enabled:
            print("   ⚠️ هیچ گروهی روشن نیست: «هوش روباه روشن» را از طرف مالک بفرستید")
        print("\nبرای بررسیِ یک گروه:  python3 tools/fox_chat_doctor.py <chat_id> [user_id]")
        return 0

    from modules.group_id import normalize_group_id

    gid = normalize_group_id(chat)
    entry = groups.get(gid) if isinstance(groups.get(gid), dict) else {}
    allowed = access.allowed_users(chat)
    owner = access.registered_group_owner(chat)

    print(f"\n— گروه {gid} —")
    print(f"{_fmt(bool(entry.get('enabled')))} روشن بودنِ هوش روباه")
    print(f"• مالکِ ثبت‌شدهٔ گروه: {owner if owner else 'ندارد (فقط مالک سراسری می‌تواند روشن کند)'}")
    print(f"• کاربران مجاز: {len(allowed)}")
    if user:
        print(f"{_fmt(access.is_allowed(chat, user))} مجوز کاربر {user}")
        print(f"{_fmt(access.is_owner_actor(chat, user))} مالک بودنِ {user}")

    problems = []
    if not config.feature_available():
        problems.append("کلید سراسری FOX_HUMAN_CHAT خاموش است → در .env روی 1 بگذارید")
    if not writable:
        problems.append("پوشهٔ داده قابل نوشتن نیست → تنظیم روشن ذخیره نمی‌شود")
    if not entry.get("enabled"):
        problems.append("گروه روشن نیست → مالک بنویسد: هوش روباه روشن")
    if entry.get("enabled") and not allowed and not owner:
        problems.append("هیچ کاربر مجازی نیست → روی پیام کاربر ریپلای کنید و بنویسید: fox")
    if entry.get("enabled") and owner is None:
        problems.append("مالک گروه ثبت نشده → دستورِ روشن/خاموش فقط از مالک سراسری پذیرفته می‌شود")
    if config.REPLY_ONLY:
        problems.append("یادآوری: روباه فقط به ریپلای روی پیام خودش جواب می‌دهد")

    if problems:
        print("\n🔎 نتیجه:")
        for item in problems:
            print(f"   • {item}")
    else:
        print("\n✅ همهٔ شرط‌ها درست است؛ اگر باز جواب نداد لاگ ربات را ببینید.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
