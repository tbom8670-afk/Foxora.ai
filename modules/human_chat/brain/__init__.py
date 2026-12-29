"""لایهٔ افزونه‌ایِ «مغز» برای موتور گفت‌وگوی روباه (Part U).

این بسته **هیچ چیزِ موجودی را جایگزین نمی‌کند**: نه نیت‌ها، نه پاسخ‌ها، نه
حافظه، نه تنظیمات. فقط چند قابلیتِ افزودنی روی همان موتور سوار می‌شود و هر
کدام کلیدِ خاموش/روشنِ مستقل دارد:

====================  ==========================  =========================
قابلیت                ماژول                       کلیدِ محیط
====================  ==========================  =========================
کلیدِ اصلی            —                           ``FOX_CHAT_BRAIN``
سازندهٔ پاسخِ محتوامحور ``compose``                ``FOX_CHAT_COMPOSE``
درکِ مفهومی            ``semantics``               ``FOX_CHAT_SEMANTICS``
حافظهٔ موضوع           ``topic``                   ``FOX_CHAT_TOPIC``
یادگیریِ کنترل‌شده      ``learn``                   ``FOX_CHAT_LEARN``
تحلیلِ محتوا          ``reading``                 (زیرساخت)
کنترلِ کیفیت           ``quality``                 (زیرساخت)
====================  ==========================  =========================

اگر ``FOX_CHAT_BRAIN=0`` باشد، هیچ‌کدام از این ماژول‌ها حتی import هم نمی‌شوند
و رفتار دقیقاً همان نسخهٔ قبل است.
"""
from __future__ import annotations

import importlib

from .. import config

#: زیرماژول‌هایی که تنبل import می‌شوند (``state``/``concepts`` زیرساخت‌اند)
_MODULES = ("compose", "semantics", "topic", "learn", "concepts", "state",
            "reading", "quality", "morph", "plan", "realize", "dialogue",
            "offers")

#: قابلیت‌هایی که هر کدام کلیدِ خاموش/روشنِ مستقل دارند
FEATURES = ("compose", "semantics", "topic", "learn")


def __getattr__(name):
    """دسترسیِ تنبل: زیرماژول فقط وقتی واقعاً لازم شد import می‌شود."""
    if name in _MODULES:
        module = importlib.import_module(f"{__name__}.{name}")
        globals()[name] = module
        return module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def enabled(name: str) -> bool:
    """آیا این قابلیتِ افزودنی روشن است؟"""
    if not getattr(config, "BRAIN_ENABLED", False):
        return False
    return {
        "compose": bool(getattr(config, "COMPOSE_ENABLED", False)),
        "semantics": bool(getattr(config, "SEMANTIC_ENABLED", False)),
        "topic": bool(getattr(config, "TOPIC_ENABLED", False)),
        "learn": bool(getattr(config, "LEARN_ENABLED", False)),
        "planner": bool(getattr(config, "PLANNER_ENABLED", False)),
        "dialogue": bool(getattr(config, "DIALOGUE_ENABLED", False)),
    }.get(name, False)


def enabled_features() -> dict:
    """نگاشتِ نامِ قابلیت → روشن/خاموش."""
    return {name: enabled(name) for name in FEATURES}


def stats() -> dict:
    """خلاصهٔ وضعیتِ مغز (برای ابزارها و `/status`)."""
    from . import state

    return {
        "brain": bool(getattr(config, "BRAIN_ENABLED", False)),
        "enabled": enabled_features(),
        #: لایهٔ Part W جدا گزارش می‌شود تا شکلِ خروجیِ قبلی نشکند
        "planner": enabled("planner"),
        "dialogue": enabled("dialogue"),
        "state": state.stats(),
    }


def persist_all() -> int:
    """وضعیت‌های «کثیف» همهٔ زیرسیستم‌ها را روی دیسک بنویس (خاموشیِ امن)."""
    saved = 0
    for name in _MODULES:
        try:
            module = getattr(__import__(__name__, fromlist=["_"]), name)
        except Exception:
            continue
        if module is None:
            continue
        func = getattr(module, "persist_all", None)
        if callable(func):
            try:
                saved += int(func() or 0)
            except Exception:
                continue
    return saved


def reset_for_tests() -> None:
    """پاک‌سازیِ کاملِ حافظهٔ مغز (تست‌ها و ابزارها)."""
    for name in ("state", "learn", "topic", "dialogue", "offers"):
        module = __getattr__(name)
        hook = getattr(module, "reset_for_tests", None)
        if callable(hook):
            hook()
