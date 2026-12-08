"""Owner-only measurement of an actual outgoing message, not ICMP ping."""
import asyncio
import time

from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
from modules.owner_check import is_global_owner


async def handle_ping(event, user_id, text):
    if text.strip() != "پینگ":
        return False
    if not is_global_owner(user_id):
        return True

    # OutgoingSender normally returns as soon as a reply is enqueued. For this
    # explicit owner probe we need the real completion, not a fake queue time.
    token = DISPATCH_ACTIVE_VAR.set(False)
    try:
        start = time.perf_counter()
        try:
            sent = await asyncio.wait_for(event.reply("🏓 در حال اندازه‌گیری زمان ارسال پیام..."), 15)
        except Exception:
            return True  # No reliable result if the send failed or timed out.
        elapsed = (time.perf_counter() - start) * 1000
        report = (
            "🏓 پینگ ربات\n\n"
            f"📤 زمان ارسال پیام و دریافت پاسخ سروش: {elapsed:.0f} میلی‌ثانیه\n"
            "ℹ️ این عدد زمان یک ارسال واقعی است (شامل انتظار داخلی و شبکه)، نه پینگ ICMP."
        )
        try:
            if sent is not None and callable(getattr(sent, "edit", None)):
                await asyncio.wait_for(sent.edit(report), 15)
            else:
                await asyncio.wait_for(event.reply(report), 15)
        except Exception:
            # If editing is unsupported, try a separate report. Never claim a
            # successful measurement when the initial send did not complete.
            try:
                await asyncio.wait_for(event.reply(report), 15)
            except Exception:
                pass
        return True
    finally:
        DISPATCH_ACTIVE_VAR.reset(token)
