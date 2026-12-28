"""ارسال قالب‌ها با Bold واقعی سروش.

کل متن یک موجودیت Bold می‌گیرد (مثل همان کاری که ``modules/tikka_kalam.py``
و «اصلم» در ``handlers/message_handler.py`` انجام می‌دهند). آفست/طول بر مبنای
UTF-16 محاسبه می‌شود، چون سروش/تلگرام همین واحد را می‌شناسد.

اگر کتابخانهٔ ``splusthon`` در دسترس نباشد (تست‌ها/محیط بدون کلاینت)، متن
بدون موجودیت فرستاده می‌شود تا هیچ مسیری نشکند.
"""
from __future__ import annotations

import logging

_LOG = logging.getLogger(__name__)


def utf16_length(value: str) -> int:
    return len(str(value or "").encode("utf-16-le")) // 2


def bold_entities(text: str):
    """موجودیت Bold برای کل متن، یا ``None`` اگر کتابخانه در دسترس نباشد."""
    if not text:
        return None
    try:
        from splusthon.tl import types as _types

        return [_types.MessageEntityBold(offset=0, length=utf16_length(text))]
    except Exception:  # pragma: no cover - محیط بدون splusthon
        return None


async def reply_bold(event, text: str):
    """پاسخ به پیام با کل متنِ Bold."""
    entities = bold_entities(text)
    try:
        if entities:
            return await event.reply(text, formatting_entities=entities)
    except TypeError:
        # نسخه‌ای که formatting_entities را نمی‌شناسد
        pass
    except Exception as error:  # noqa: BLE001
        _LOG.warning("fox human chat bold send failed: %r", error)
    return await event.reply(text)
