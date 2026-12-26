"""تنظیماتِ قابل‌تغییرِ اسپمِ عادی — فقط مقادیر، بدون هیچ متنِ نمایشی.

حالتِ عادیِ ربات از همین مقادیر خوانده می‌شود:
* متنِ تکراری: ``is_repeat`` در ``spam_history`` (سپر اضطراری همچنان
  مقادیرِ خودش را دارد و حالتِ عادی نیست).
* گیفِ پیاپی: ``GIF_THRESHOLD`` در ``gif_spam_detector``.
* ویدیو در پنجره: ضداسپمِ تازهٔ ویدیو در ``video_spam_detector``.

تنظیمات روی دیسک ذخیره می‌شوند تا با ری‌استارت هم بمانند؛ مسیر از
``runtime_paths`` می‌آید تا هر instance (Foxora / Foxora2) فایلِ خودش را
داشته باشد.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from modules.atomic_write import write_json
from modules.runtime_paths import runtime_db_file

GIF_MUTE_SECONDS = 10800
VIDEO_MUTE_SECONDS = 10800

_DEFAULTS = {
    "text_limit": 3,
    "text_window": 30,
    "gif_limit": 6,
    "video_limit": 3,
    "video_window": 30,
}

MIN_LIMIT = 2
MAX_LIMIT = 100
MIN_WINDOW = 5
MAX_WINDOW = 3600

_LOCK = threading.RLock()
_STATE = dict(_DEFAULTS)
_PATH = None
_LOADED = False


def _path() -> Path:
    global _PATH
    if _PATH is None:
        _PATH = runtime_db_file("spam_settings.json")
    return _PATH


def _clamp(value, low, high, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def clamp_limit(value, default):
    return _clamp(value, MIN_LIMIT, MAX_LIMIT, default)


def clamp_window(value, default):
    return _clamp(value, MIN_WINDOW, MAX_WINDOW, default)


def _ensure_loaded():
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        _LOADED = True
        try:
            data = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        _STATE["text_limit"] = clamp_limit(
            data.get("text_limit"), _DEFAULTS["text_limit"])
        _STATE["text_window"] = clamp_window(
            data.get("text_window"), _DEFAULTS["text_window"])
        _STATE["gif_limit"] = clamp_limit(
            data.get("gif_limit"), _DEFAULTS["gif_limit"])
        _STATE["video_limit"] = clamp_limit(
            data.get("video_limit"), _DEFAULTS["video_limit"])
        _STATE["video_window"] = clamp_window(
            data.get("video_window"), _DEFAULTS["video_window"])


def _save_locked():
    try:
        write_json(_path(), dict(_STATE), indent=2)
    except Exception:
        pass


def snapshot():
    _ensure_loaded()
    with _LOCK:
        return dict(_STATE)


def get_text():
    _ensure_loaded()
    with _LOCK:
        return _STATE["text_limit"], _STATE["text_window"]


def get_gif_limit():
    _ensure_loaded()
    with _LOCK:
        return _STATE["gif_limit"]


def get_video():
    _ensure_loaded()
    with _LOCK:
        return _STATE["video_limit"], _STATE["video_window"]


def set_text(limit, window):
    _ensure_loaded()
    with _LOCK:
        _STATE["text_limit"] = clamp_limit(limit, _DEFAULTS["text_limit"])
        _STATE["text_window"] = clamp_window(window, _DEFAULTS["text_window"])
        _save_locked()
        return _STATE["text_limit"], _STATE["text_window"]


def set_gif(limit):
    _ensure_loaded()
    with _LOCK:
        _STATE["gif_limit"] = clamp_limit(limit, _DEFAULTS["gif_limit"])
        _save_locked()
        return _STATE["gif_limit"]


def set_video(limit, window):
    _ensure_loaded()
    with _LOCK:
        _STATE["video_limit"] = clamp_limit(limit, _DEFAULTS["video_limit"])
        _STATE["video_window"] = clamp_window(window, _DEFAULTS["video_window"])
        _save_locked()
        return _STATE["video_limit"], _STATE["video_window"]


def _reset_for_test(path=None):
    """تست‌ها مسیرِ موقت می‌دهند تا فایلِ واقعیِ ربات دست نخورد."""
    global _PATH, _LOADED
    with _LOCK:
        _PATH = Path(path) if path else None
        _STATE.clear()
        _STATE.update(_DEFAULTS)
        _LOADED = False
    _ensure_loaded()
    return _path()
