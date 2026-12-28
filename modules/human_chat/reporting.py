"""ارسالِ گزارش خطا و راه‌حل به پیوی مالکِ سراسری.

قاعدهٔ محصول: اگر هوش روباه در گروهی **روشن** بود ولی نتوانست جواب بدهد
(خطای ارسال، خطای ذخیره‌سازی، خطای موتور، ریپلایِ نامشخص و…)، همان لحظه یک
پیامِ خصوصی برای مالکِ سراسری می‌رود که شاملِ:

* گروه و شناسهٔ آن،
* شرحِ کوتاهِ مشکل و متنِ خطا،
* **راه‌حلِ پیشنهادی** به زبانِ ساده.

اصول طراحی
----------
* هرگز مسیرِ پیام را نمی‌شکند: همه‌چیز در ``try/except`` است و ارسال به‌صورتِ
  fire-and-forget (بدونِ انتظار در مسیرِ داغ) انجام می‌شود.
* ضدِ سیل: برای هر (گروه، نوعِ خطا) حداکثر یک گزارش در ``REPORT_COOLDOWN``
  ثانیه، و سقفِ کلی ``MAX_REPORTS`` تا صندوقِ مالک پر نشود.
* متن با همان سبکِ کارت‌های روباه (``❝ … ❞`` و ``⏣``) ساخته می‌شود تا
  ``formats.reply_card``/``card_entities`` هم بتواند Bold و نقل‌قول بگذارد.
"""
from __future__ import annotations

import logging
import time

_LOG = logging.getLogger(__name__)

#: حداقل فاصلهٔ دو گزارشِ هم‌نوع برای یک گروه (ثانیه)
REPORT_COOLDOWN = 600.0
#: سقفِ گزارش‌های نگه‌داری‌شده در حافظه (ضد Memory Leak)
MAX_TRACKED = 500
#: سقفِ گزارش در هر ساعت برای هر مالک
MAX_REPORTS_PER_HOUR = 30

_sent: dict = {}
_hour_window: list = []

#: مشکل‌های شناخته‌شده → راه‌حلِ کوتاهِ فارسی
SOLUTIONS = {
    "send_failed": "اتصالِ ربات به سروش و توکن/سشن را بررسی کنید؛ اگر تکرار شد لاگِ ربات را ببینید",
    "storage_failed": "پوشهٔ دادهٔ ربات (یا FOX_HUMAN_CHAT_DIR) قابل نوشتن نیست؛ فضا و دسترسیِ پوشه را درست کنید",
    "engine_failed": "خطای داخلیِ موتور؛ نسخهٔ کد و لاگِ ربات را بررسی کنید و ربات را یک‌بار ری‌استارت کنید",
    "resolve_failed": "کلاینت نتوانست پیامِ نقل‌شده را بخواند؛ اتصال را بررسی کنید (یا FOX_CHAT_RESOLVE_QUOTED=0)",
    "queue_failed": "صفِ ارسالِ گروه پر/خراب شده؛ ربات را ری‌استارت کنید",
    "no_grant": "هیچ کاربر مجازی در این گروه نیست؛ روی پیامِ کاربر ریپلای بزنید و بنویسید: fox",
    "engine_off": "گروه خاموش است؛ مالک بنویسد: هوش روباه روشن",
    "feature_off": "کلید سراسری خاموش است؛ در محیط FOX_HUMAN_CHAT=1 بگذارید",
    "unknown": "اگر تکرار شد لاگِ ربات را برای پشتیبانی بفرستید",
}

TITLES = {
    "send_failed": "ارسالِ پاسخ در گروه ناموفق بود",
    "storage_failed": "ذخیرهٔ وضعیتِ هوش روباه ناموفق بود",
    "engine_failed": "خطای داخلیِ موتورِ گفتگو",
    "resolve_failed": "خواندنِ پیامِ نقل‌شده ناموفق بود",
    "queue_failed": "صفِ ارسالِ پاسخِ گروه مشکل پیدا کرد",
    "no_grant": "کاربرِ مجاز ندارد (پاسخ داده نشد)",
    "engine_off": "گروه روشن نیست",
    "feature_off": "قابلیتِ هوش روباه خاموش است",
    "unknown": "مشکلِ نامشخص در هوش روباه",
}


def _now() -> float:
    return time.monotonic()


def owner_ids() -> list:
    """شناسهٔ مالکِ سراسری (و هم‌مالکِ پشتیبانی) برای ارسالِ گزارش."""
    ids: list = []
    try:
        from modules.owner_check import get_owner_ids

        for value in get_owner_ids() or ():
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number > 0 and number not in ids:
                ids.append(number)
    except Exception:  # pragma: no cover - چیدمانِ متفاوت
        try:
            from modules.owner_check import get_owner

            number = int((get_owner() or {}).get("user_id") or 0)
            if number > 0:
                ids.append(number)
        except Exception:
            pass
    return ids


def _hour_ok(now: float) -> bool:
    global _hour_window
    _hour_window = [stamp for stamp in _hour_window if now - stamp < 3600.0]
    return len(_hour_window) < MAX_REPORTS_PER_HOUR


def build_report(*, group: str, chat_id, problem: str, detail: str = "",
                 moment=None) -> str:
    """متنِ گزارش: مشکل + خطا + راه‌حل (با همان سبکِ کارت‌های روباه)."""
    key = str(problem or "unknown")
    title = TITLES.get(key, TITLES["unknown"])
    solution = SOLUTIONS.get(key, SOLUTIONS["unknown"])
    rows = [
        "❝ 🦊 گزارش خطای هوش روباه ❞",
        f"⏣ گروه : {group or 'نامعلوم'}",
        f"⏣ شناسه گروه : {chat_id}",
        f"❝ ◾️ مشکل : {title} ❞",
    ]
    if detail:
        clean = " ".join(str(detail).split())[:280]
        rows.append(f"❝ ◾️ خطا : {clean} ❞")
    rows.append(f"❝ ◾️ راه حل : {solution} ❞")
    return "\n".join(rows)


def should_send(chat_id, problem: str, *, now: float | None = None) -> bool:
    """آیا این گزارش باید فرستاده شود؟ (ضد سیل، حافظه‌ای)"""
    stamp = _now() if now is None else now
    key = (str(chat_id), str(problem or "unknown"))
    last = _sent.get(key)
    if last is not None and stamp - last < REPORT_COOLDOWN:
        return False
    if not _hour_ok(stamp):
        return False
    return True


def _remember(chat_id, problem: str, stamp: float) -> None:
    key = (str(chat_id), str(problem or "unknown"))
    _sent[key] = stamp
    _hour_window.append(stamp)
    if len(_sent) > MAX_TRACKED:
        oldest = min(_sent, key=lambda item: _sent[item])
        _sent.pop(oldest, None)


async def send_report(bot, *, chat_id, problem: str, group: str = "",
                      detail: str = "", force: bool = False) -> bool:
    """ارسالِ گزارش به پیوی مالک. هیچ خطایی بیرون نمی‌دهد."""
    try:
        from . import config

        if not config.REPORT_TO_OWNER and not force:
            return False
        stamp = _now()
        if not force and not should_send(chat_id, problem, now=stamp):
            return False
        targets = owner_ids()
        if not targets:
            _LOG.warning("fox human chat report skipped: global owner unknown")
            return False
        text = build_report(group=group, chat_id=chat_id, problem=problem,
                            detail=detail)
        client = getattr(bot, "client", None)
        if client is None:
            return False
        from . import formats

        sent = False
        for owner in targets:
            try:
                entities = formats.card_entities(text)
                try:
                    if entities:
                        await client.send_message(
                            owner, text, formatting_entities=entities
                        )
                    else:
                        await client.send_message(owner, text)
                except TypeError:
                    await client.send_message(owner, text)
                sent = True
            except Exception as error:  # noqa: BLE001
                _LOG.warning(
                    "fox human chat report send failed owner=%s error=%r", owner, error
                )
        if sent:
            _remember(chat_id, problem, stamp)
            _LOG.info(
                "fox human chat report sent chat_id=%s problem=%s", chat_id, problem
            )
        return sent
    except Exception as error:  # noqa: BLE001 - هرگز مسیرِ پیام را نمی‌شکند
        _LOG.warning("fox human chat report failed error=%r", error)
        return False


def report_soon(bot, *, chat_id, problem: str, group: str = "",
                detail: str = "") -> None:
    """نسخهٔ fire-and-forget برای مسیرهای همگام."""
    try:
        import asyncio

        loop = asyncio.get_running_loop()
    except Exception:
        return
    try:
        loop.create_task(
            send_report(bot, chat_id=chat_id, problem=problem, group=group,
                        detail=detail),
            name=f"fox-report:{chat_id}",
        )
    except Exception:
        pass


def stats() -> dict:
    return {"tracked": len(_sent), "last_hour": len(_hour_window)}


def reset_for_tests() -> None:
    _sent.clear()
    _hour_window.clear()
