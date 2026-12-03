"""🩺 چرا این گروه فرق دارد؟ — گزارشِ فقط‌خواندنیِ «حالتِ حفاظتی» هر گروه.

**مسئله‌ای که حل می‌کند:** بخشی از رفتارِ ربات عمداً «حفاظتی» است: وقتی سرور
خطای مجوز/پشتیبانی‌نشدن/FloodWait بدهد، کشِ منفی می‌سازیم تا RPCِ محکوم‌به‌شکست
تکرار نشود. این طراحی درست است، ولی **بی‌صدا** است: مالک فقط می‌بیند «در این
گروه فلان دستور کار نمی‌کند» و هیچ راهی برای دیدنِ دلیل ندارد. همین باعث می‌شود
باگ‌های گروه‌محور «رازآلود» به‌نظر برسند.

این ماژول هیچ RPC ای نمی‌زند و هیچ وضعیتی را تغییر نمی‌دهد؛ فقط وضعیتِ فعلیِ
کش‌ها/گیت‌ها را برای یک گروه جمع می‌کند.

استفاده::

    from modules import group_diagnostics
    text = group_diagnostics.describe(bot, chat_id)

``describe`` همیشه یک رشته برمی‌گرداند (حتی اگر همهٔ زیرسیستم‌ها خطا بدهند).
"""
from __future__ import annotations

from modules.group_id import normalize_group_id


def _chat_key(chat_id):
    try:
        return normalize_group_id(chat_id)
    except Exception:
        return str(chat_id)


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _active_group(chat_id) -> str:
    from modules import group_storage
    key = _chat_key(chat_id)
    active = _safe(lambda: group_storage.is_active(chat_id))
    if active:
        return "✅ فعال"
    title = ""
    data = _safe(lambda: group_storage.load_groups(), {}) or {}
    for candidate in (str(chat_id), key, "-" + key):
        record = data.get(candidate)
        if isinstance(record, dict):
            title = record.get("title") or ""
            break
    suffix = f" ({title})" if title else ""
    return f"⛔ غیرفعال{suffix} — تا «فعال» فرستاده نشود هیچ کاری نمی‌کند"


def _expiry(chat_id) -> str:
    from modules import group_expiry
    expired = _safe(lambda: group_expiry.is_expired(chat_id))
    if expired is None:
        return "• نامعلوم (ماژول انقضا در دسترس نیست)"
    return "⛔ منقضی" if expired else "✅ منقضی نشده"


def _circuit(chat_id) -> str:
    from modules.cache_manager import PermissionCircuitBreaker
    breaker = PermissionCircuitBreaker.get_default()
    if _safe(lambda: breaker.is_open(chat_id), False):
        return "⛔ باز (خطای مجوز اخیر) — تا پایان cooldown دستورهای ادمینی fail-fast می‌شوند"
    return "✅ بسته"


def _not_supported(chat_id) -> str:
    from modules import rpc_unsupported_cache
    if not _safe(lambda: rpc_unsupported_cache.enabled(), False):
        return "• غیرفعال (RPC_NOT_SUPPORTED_CACHE_ENABLED=0)"
    snap = _safe(lambda: rpc_unsupported_cache.snapshot(), {}) or {}
    rows = snap.get("entries") or {}
    key = _chat_key(chat_id)
    hits = {}
    for item, ttl in rows.items():
        try:
            name, chat = item.split("|", 1)
        except ValueError:
            continue
        if chat == key:
            hits[name] = ttl
    if not hits:
        return "✅ چیزی کش نشده"
    parts = ", ".join(f"{name}≈{ttl:g}s" for name, ttl in sorted(hits.items()))
    return f"⚠️ کشِ «پشتیبانی نمی‌شود»: {parts}"


def _bio_link(chat_id) -> str:
    from modules import bio_link_storage
    enabled = _safe(lambda: bio_link_storage.is_enabled(chat_id))
    if enabled is None:
        return "• نامعلوم"
    return "✅ روشن" if enabled else "• خاموش"


def _join_service(chat_id) -> str:
    from modules import force_join_storage, force_join_service
    record = _safe(lambda: force_join_storage.get_group(chat_id))
    if not isinstance(record, dict):
        return "• تنظیم نشده"
    if not record.get("force_join_enabled"):
        return "• خاموش"
    keys = _safe(lambda: force_join_service.__dict__.get("_scan_until"), {}) or {}
    try:
        channel_key = force_join_service.channel_key(record.get("channel_id"))
        until = float(keys.get(channel_key, 0.0))
    except Exception:
        until = 0.0
    import time
    remaining = until - time.time()
    if remaining > 0:
        return f"⚠️ روشن — پیمایشِ اعضا تا {remaining:.0f}s در cooldown"
    return "✅ روشن"


def _vip(chat_id) -> str:
    from modules import vip_storage
    entries = _safe(lambda: vip_storage.display_entries(chat_id), []) or []
    if not entries:
        return "• خالی"
    named = sum(1 for _uid, name, username in entries if name or username)
    return f"✅ {len(entries)} کاربر ({named} با نامِ ذخیره‌شده — بقیه در نمایش «کاربر خارج‌شده» می‌شوند)"


def _cleanup(chat_id) -> str:
    from modules import admin_tools
    record = _safe(lambda: admin_tools.get_cleanup(chat_id))
    if not isinstance(record, dict):
        return "• تنظیم نشده"
    return f"✅ تنظیم شده ({record.get('day')} {record.get('time')} — {record.get('count')} پیام)"


def _command_photos(bot) -> str:
    from handlers import command_photo_handler
    configured = _safe(lambda: command_photo_handler.warm_config(), {}) or {}
    alive = bool(getattr(
        getattr(getattr(bot, "client", None), "send_message", None),
        "_command_photo_client_wrapped", False))
    if not configured:
        return "• هیچ عکسی تنظیم نشده"
    state = "✅ لایهٔ ارسالِ عکس فعال" if alive else "⛔ لایهٔ عکس روی client.send_message نیست!"
    return f"{state} — {len(configured)} دستور عکس‌دار"


def _dispatcher(bot, chat_id) -> str:
    dispatcher = getattr(bot, "_group_dispatcher", None) or getattr(bot, "group_dispatcher", None)
    if dispatcher is None:
        return "• مقداردهی نشده (مسیرِ افزایشیافته نمی‌شود)"
    parts = []
    for attr in ("pending_normal", "_normal_pending"):
        value = getattr(dispatcher, attr, None)
        if callable(value):
            value = _safe(value, None)
        if isinstance(value, dict):
            queued = value.get(_chat_key(chat_id))
            if queued is not None:
                parts.append(f"normal_pending={queued}")
    busy = _safe(lambda: dispatcher._lane_busy(chat_id, "normal"), None)
    if busy is not None:
        parts.append(f"normal_busy={'yes' if busy else 'no'}")
    return "✅ " + (" ".join(parts) if parts else "بدون صفِ باقی‌مانده")


def describe(bot, chat_id) -> str:
    """گزارشِ خوانا برای مالک (همیشه متن، هرگز استثنا)."""
    lines = [
        "🩺 وضعیتِ این گروه در ربات",
        f"• شناسه: {normalize_group_id(chat_id)}",
        "",
        f"۰) فعال‌سازی: {_safe(lambda: _active_group(chat_id), '• نامعلوم')}",
        f"۱) مهلتِ اشتراک: {_safe(lambda: _expiry(chat_id), '• نامعلوم')}",
        f"۲) مدارِ مجوز: {_safe(lambda: _circuit(chat_id), '• نامعلوم')}",
        f"۳) RPCهای پشتیبانی‌نشده: {_safe(lambda: _not_supported(chat_id), '• نامعلوم')}",
        f"۴) بررسی بیو: {_safe(lambda: _bio_link(chat_id), '• نامعلوم')}",
        f"۵) عضویت اجباری: {_safe(lambda: _join_service(chat_id), '• نامعلوم')}",
        f"۶) لیست vip: {_safe(lambda: _vip(chat_id), '• نامعلوم')}",
        f"۷) پاکسازی خودکار: {_safe(lambda: _cleanup(chat_id), '• نامعلوم')}",
        f"۸) عکسِ دستورها: {_safe(lambda: _command_photos(bot), '• نامعلوم')}",
        f"۹) صفِ پردازش: {_safe(lambda: _dispatcher(bot, chat_id), '• نامعلوم')}",
        "",
        "هر خطی که با ⚠️ یا ⛔ شروع شود، دلیلِ «کار نکردنِ دستورها» در همین گروه است.",
    ]
    return "\n".join(lines)
