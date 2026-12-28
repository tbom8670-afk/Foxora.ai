"""ذخیره‌سازی پایدار و اتمیک وضعیت موتور گفت‌وگوی انسانی روباه.

دو فایل مستقل در پوشهٔ دادهٔ همین نمونهٔ ربات (``modules/runtime_paths``)
نگهداری می‌شود، پس هیچ داده‌ای بین دو نمونهٔ ربات (Foxora / Foxora2) یا بین
گروه‌ها قاطی نمی‌شود:

* ``human_chat_state.json``  — روشن/خاموش بودن هر گروه + فهرست مجوزها
* ``human_chat_memory.json`` — اطلاعاتی که کاربران به روباه گفته‌اند + خلاصهٔ
  مکالمات

نکات طراحی
----------
* هر نوشتن با ``modules.atomic_write.write_json`` (فایل موقت + ``os.replace``)
  انجام می‌شود؛ نوشتن نیمه‌کاره/خراب ممکن نیست.
* همهٔ تغییرات زیر یک ``threading.RLock`` انجام و در حافظه کیَش می‌شوند تا
  مسیر داغ پیام به دیسک وابسته نباشد.
* خواندن با «تازگی کوتاه» (پیش‌فرض ۱ ثانیه) انجام می‌شود: در یک ثانیه صدها
  پیام فقط یک ``stat`` می‌گیرند.
* سقف تعداد گروه/کاربر/واقعیت اعمال می‌شود تا فایل بی‌نهایت رشد نکند.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from modules.atomic_write import write_json

try:  # مسیر دادهٔ همین نمونهٔ ربات؛ در تست‌ها با FOX_HUMAN_CHAT_DIR جایگزین می‌شود
    from modules.runtime_paths import runtime_config_file as _runtime_config_file
except Exception:  # pragma: no cover - چیدمان عجیب پروژه
    _runtime_config_file = None


_DIR_ENV = "FOX_HUMAN_CHAT_DIR"

_READ_FRESHNESS_SECONDS = 1.0


def _base_dir() -> Path:
    override = os.getenv(_DIR_ENV, "").strip()
    if override:
        path = Path(override).expanduser()
    elif _runtime_config_file is not None:
        # فایل را از runtime_config_file می‌گیریم تا کنار بقیهٔ کانفیگ‌های
        # همین نمونه بنشیند، ولی نامش را خودمان تعیین می‌کنیم.
        probe = _runtime_config_file("human_chat_state.json")
        path = Path(probe).parent
    else:  # pragma: no cover
        path = Path.home() / ".foxora"
    return path


class JsonStore:
    """یک فایل JSON کوچک، اتمیک، با کیَش در حافظه و تازگی کوتاه."""

    def __init__(self, filename: str) -> None:
        self.filename = filename
        self._lock = threading.RLock()
        self._cache: Optional[Dict[str, Any]] = None
        self._mtime: Optional[int] = None
        self._checked_at = 0.0

    # -- مسیر ---------------------------------------------------------------
    @property
    def path(self) -> Path:
        return _base_dir() / self.filename

    # -- خواندن -------------------------------------------------------------
    def _mtime_now(self) -> Optional[int]:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return None

    def read(self) -> Dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if self._cache is not None and (now - self._checked_at) < _READ_FRESHNESS_SECONDS:
                return self._cache
            mtime = self._mtime_now()
            self._checked_at = now
            if self._cache is not None and mtime == self._mtime:
                return self._cache
            data: Dict[str, Any] = {}
            if mtime is not None:
                try:
                    import json

                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data = loaded
                except (OSError, ValueError):
                    # فایل خراب: از حافظهٔ فعلی (یا خالی) کار می‌کنیم و
                    # دفعهٔ بعد بازنویسی سالم انجام می‌شود.
                    data = self._cache or {}
            self._cache = data
            self._mtime = mtime
            return data

    # -- نوشتن --------------------------------------------------------------
    def mutate(self, mutator: Callable[[Dict[str, Any]], Any]) -> Any:
        """تغییر اتمیک: خواندن تازه → mutator → نوشتن اتمیک → کیَش جدید."""
        with self._lock:
            self._checked_at = 0.0  # خواندن بعدی از دیسک انجام شود
            data = dict(self.read())
            result = mutator(data)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, data, indent=2)
            self._cache = data
            self._mtime = self._mtime_now()
            self._checked_at = time.monotonic()
            return result

    # -- تست ----------------------------------------------------------------
    def reset_for_tests(self) -> None:
        with self._lock:
            self._cache = {}
            self._mtime = None
            self._checked_at = 0.0
            try:
                self.path.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# دو انبار مستقل
# ---------------------------------------------------------------------------
state_store = JsonStore("human_chat_state.json")
memory_store = JsonStore("human_chat_memory.json")


def reset_for_tests() -> None:
    """پاک‌سازی کامل وضعیت (فقط برای تست)."""
    state_store.reset_for_tests()
    memory_store.reset_for_tests()
