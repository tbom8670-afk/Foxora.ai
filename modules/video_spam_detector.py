"""ضداسپمِ ویدیو — مستقل از گیف و فوروارد.

ویدیویِ عادی (آپلودشده، نه فوروارد و نه انیمیشن/GIF) در پنجرهٔ زمانیِ
تنظیمات شمرده می‌شود؛ با رسیدن به آستانه، کلِ دسته برای حذف برگردانده
می‌شود و شمارنده پاک می‌شود. فوروارد و گیف تشخیصِ خودشان را دارند و به
اینجا نمی‌رسند (ویدیوی فورواردی در هندلر فوروارد حذف شده، و انیمیشن
همان مسیرِ گیف است).
"""
from __future__ import annotations

import time
from collections import defaultdict, deque

from modules.gif_spam_detector import is_gif_message

_COUNTERS = defaultdict(deque)  # (chat_id, user_id) -> deque[(stamp, message_id)]


def _settings():
    try:
        from modules import spam_settings
        return spam_settings.get_video()
    except Exception:
        return 3, 30


def _now():
    return time.monotonic()


def _document_from_message(message):
    return (
        getattr(message, "document", None)
        or getattr(getattr(message, "media", None), "document", None)
    )


def is_video_message(message):
    """ویدیویِ عادی؛ انیمیشن/GIF و پیامِ بی‌سند ویدیو نیست."""
    if message is None or is_gif_message(message):
        return False
    if getattr(message, "video", None):
        return True
    document = _document_from_message(message)
    if document is None:
        return False
    mime_type = (getattr(document, "mime_type", None) or "").lower()
    return mime_type.startswith("video/")


def track_video(chat_id, user_id, message_id, now=None):
    """ثبتِ یک ویدیو؛ خروجی ``(ids, triggered)`` مثلِ مسیرِ گیف است."""
    if message_id is None:
        return [], False
    limit, window = _settings()
    stamp = _now() if now is None else now
    key = (chat_id, user_id)
    history = _COUNTERS[key]
    if any(mid == message_id for _stamp, mid in history):
        return [], False
    while history and stamp - history[0][0] > window:
        history.popleft()
    history.append((stamp, message_id))
    if len(history) >= limit:
        batch = [mid for _stamp, mid in history]
        _COUNTERS.pop(key, None)
        return batch, True
    return [], False


def clear_user(chat_id, user_id):
    _COUNTERS.pop((chat_id, user_id), None)


def reset_all_counters():
    _COUNTERS.clear()


def cleanup_expired(now=None):
    _limit, window = _settings()
    stamp = _now() if now is None else now
    removed = 0
    for key in list(_COUNTERS.keys()):
        rows = _COUNTERS.get(key)
        if not rows:
            _COUNTERS.pop(key, None)
            continue
        fresh = deque(
            (ts, mid) for ts, mid in rows if stamp - ts <= window)
        if fresh:
            _COUNTERS[key] = fresh
        else:
            _COUNTERS.pop(key, None)
            removed += 1
    return removed
