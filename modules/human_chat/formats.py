"""ارسال قالب‌ها با نقل‌قول (blockquote) و Bold واقعی سروش.

قالب‌های «هوش روباه» در سروش/تلگرام باید **بلوکِ نقل‌قول** باشند؛ همان چیزی که
در اسکرین‌شاتِ مالک دیده می‌شود: هر بلوک با ``❝ … ❞`` و نوارِ رنگیِ سمتِ چپ،
بینِ بلوک‌ها هیچ خطِ خالی نیست، و ردیف‌های اطلاعاتی (``⏣``) بیرون از نقل‌قول
می‌مانند.

این ماژول هیچ وابستگی‌ای به splusthon ندارد؛ اگر کتابخانه در دسترس نباشد
(تست/محیط بدون کلاینت) متن بدون موجودیت فرستاده می‌شود تا هیچ مسیری نشکند.
"""
from __future__ import annotations

import logging

_LOG = logging.getLogger(__name__)

#: نشانهٔ آغاز/پایانِ هر بلوکِ نقل‌قول در متنِ قالب‌ها.
QUOTE_OPEN = "\u275d"   # ❝
QUOTE_CLOSE = "\u275e"  # ❞


def utf16_length(value: str) -> int:
    return len(str(value or "").encode("utf-16-le")) // 2


def quote_blocks(text: str) -> list[tuple[int, int]]:
    """بازهٔ هر بلوکِ ``❝ … ❞`` را بر مبنای نویسه (نه UTF-16) برمی‌گرداند.

    هر خطی که با ``❝`` شروع و با ``❞`` تمام شود یک بلوک است؛ خط‌های دیگر
    (مثلِ ردیف‌های ``⏣`` و متنِ توضیحِ مجوز) بیرون از نقل‌قول می‌مانند.
    """
    blocks: list[tuple[int, int]] = []
    offset = 0
    for line in str(text or "").split("\n"):
        stripped = line.strip()
        if stripped.startswith(QUOTE_OPEN) and stripped.endswith(QUOTE_CLOSE) \
                and len(stripped) > 2:
            start = offset + line.find(stripped)
            blocks.append((start, len(stripped)))
        offset += len(line) + 1
    return blocks


def _stub_classes():
    class MessageEntityBold:  # type: ignore[no-redef]
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length

    class MessageEntityBlockquote:  # type: ignore[no-redef]
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length

    return MessageEntityBlockquote, MessageEntityBold


def _entity_classes():
    """کلاس‌های واقعیِ سروش، یا ``(None, None)`` اگر نقل‌قول پشتیبانی نشود.

    * کتابخانه نصب نیست (تست‌ها) → کلاس‌های ساختگی تا آفست‌ها قابلِ بررسی باشند.
    * کتابخانه هست ولی ``MessageEntityBlockquote`` ندارد → ``None`` تا متنِ
      ساده فرستاده شود و هرگز موجودیتِ ناشناخته به کلاینت نرود.
    """
    import importlib

    try:
        importlib.import_module("splusthon")
    except Exception:  # pragma: no cover - محیط بدون splusthon
        return _stub_classes()
    try:
        types = importlib.import_module("splusthon.tl.types")
        return types.MessageEntityBlockquote, types.MessageEntityBold
    except Exception:  # pragma: no cover - نسخهٔ قدیمیِ کتابخانه
        return None, None


def card_entities(text: str):
    """موجودیت‌های کارت: Bold برای کلِ متن + نقل‌قول برای هر بلوکِ ``❝ … ❞``."""
    if not text:
        return None
    MessageEntityBlockquote, MessageEntityBold = _entity_classes()
    if MessageEntityBlockquote is None or MessageEntityBold is None:
        return None
    entities = [MessageEntityBold(offset=0, length=utf16_length(text))]
    for start, length in quote_blocks(text):
        offset = utf16_length(text[:start])
        entities.append(MessageEntityBlockquote(
            offset=offset, length=utf16_length(text[start:start + length])))
    return entities


def bold_entities(text: str):
    """موجودیت Bold برای کل متن، یا ``None`` اگر کتابخانه در دسترس نباشد."""
    if not text:
        return None
    try:
        from splusthon.tl import types as _types

        return [_types.MessageEntityBold(offset=0, length=utf16_length(text))]
    except Exception:  # pragma: no cover - محیط بدون splusthon
        return None


def _remember_sent(event, sent) -> None:
    """ثبتِ شناسهٔ پیامِ ارسالیِ روباه تا «فقط ریپلای روی روباه» دقیق بماند.

    بهترین تلاش: هیچ خطایی مسیرِ ارسال را نمی‌شکند و I/O هم ندارد.
    """
    try:
        from . import threads

        message_id = None
        for attr in ("id", "message_id"):
            value = getattr(sent, attr, None)
            if value is not None:
                message_id = value
                break
        if message_id is None:
            return
        chat_id = getattr(event, "chat_id", None)
        if chat_id is None:
            chat_id = getattr(getattr(sent, "chat", None), "id", None)
        threads.register_bot_message(chat_id, message_id)
    except Exception:  # noqa: BLE001
        pass


async def reply_card(event, text: str):
    """پاسخ با کارتِ قالب‌شده (Bold + نقل‌قولِ هر بلوک)."""
    entities = card_entities(text)
    sent = None
    try:
        if entities:
            sent = await event.reply(text, formatting_entities=entities)
    except TypeError:
        # نسخه‌ای که formatting_entities را نمی‌شناسد
        pass
    except Exception as error:  # noqa: BLE001
        _LOG.warning("fox human chat card send failed: %r", error)
    if sent is None:
        sent = await event.reply(text)
    _remember_sent(event, sent)
    return sent


async def reply_bold(event, text: str):
    """پاسخ به پیام با کل متنِ Bold (سازگاری با فراخوانی‌های قبلی)."""
    return await reply_card(event, text)
