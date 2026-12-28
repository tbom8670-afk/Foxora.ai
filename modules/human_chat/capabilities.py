"""پاسخ به «چه کارهایی بلدی؟» / «چه دستوراتی داری؟» — از خودِ کدِ پروژه.

هیچ فهرستِ دستیِ دستورها این‌جا نوشته نمی‌شود: ``modules.manage_features.
command_registry`` فهرستِ واقعیِ دستورهای مدیریتی را در زمان اجرا از ASTِ
هندلرها می‌سازد. یک بار در ``warmup`` خوانده و در حافظه نگه داشته می‌شود،
پس مسیر پیام هیچ کار سنگینی انجام نمی‌دهد.

خروجی همیشه کوتاه است (سقفِ نویسه) تا پاسخِ ربات به «دیوارِ متن» تبدیل نشود.
"""
from __future__ import annotations

import threading

_MAX_COMMANDS = 14
_MAX_CHARS = 420
_LOCK = threading.RLock()
_CACHE: dict | None = None

#: توضیحِ کوتاهِ بخش‌ها بر اساسِ نامِ هندلر (نه فهرستِ دستیِ دستورها).
_SECTIONS = (
    ("group_admin", "مدیریت گروه (اخراج، سکوت، بن، پاک‌سازی)"),
    ("admin", "مدیریت ادمین‌ها و اختیارات"),
    ("lock", "قفل و باز کردن گروه"),
    ("warn", "اخطار و مجازات"),
    ("spam", "ضد اسپم و ضد تبلیغ"),
    ("filter", "فیلتر کلمات و لینک"),
    ("economy", "اقتصاد، سکه و فروشگاه"),
    ("game", "بازی‌ها (حدس ایموجی، اسم فامیل، چیستان…)"),
    ("music", "گالری موسیقی"),
    ("photo", "دانلود عکس و رسانه"),
    ("chat", "گپِ دوستانه و جواب دادن به سؤال‌ها"),
)


def _load_registry():
    global _CACHE
    with _LOCK:
        if _CACHE is not None:
            return _CACHE
        commands: list[str] = []
        handlers: dict[str, int] = {}
        try:
            from modules.manage_features import command_registry

            registry = command_registry.load()
            for item in (getattr(registry, "commands", {}) or {}).values():
                name = str(item.get("name") or "").strip()
                if not name or name in commands:
                    continue
                commands.append(name)
                handler = str(item.get("handler") or "")
                if handler:
                    handlers[handler] = handlers.get(handler, 0) + 1
        except Exception:
            commands, handlers = [], {}
        commands.sort(key=lambda value: (len(value), value))
        _CACHE = {"commands": commands, "handlers": handlers}
        return _CACHE


def warmup() -> bool:
    """گرم‌کردن فهرست در پس‌زمینه (هنگام روشن‌کردن موتور توسط مالک)."""
    try:
        _load_registry()
        return True
    except Exception:
        return False


def command_count() -> int:
    return len(_load_registry()["commands"])


def _sample_commands(limit: int = _MAX_COMMANDS) -> list[str]:
    """نمونهٔ کوتاه و متنوع از دستورهای واقعی (کوتاه‌ترین‌ها، بدون تکرارِ ریشه)."""
    commands = _load_registry()["commands"]
    picked: list[str] = []
    seen_roots: set[str] = set()
    for name in commands:
        root = name.split(" ")[0]
        if root in seen_roots:
            continue
        seen_roots.add(root)
        picked.append(name)
        if len(picked) >= limit:
            break
    return picked


def summary() -> str:
    """«چه کارهایی بلدی؟» — کوتاه، واقعی و بدون فهرستِ طولانی."""
    count = command_count()
    sample = _sample_commands()
    body = "، ".join(sample[:10]) if sample else "قفل و باز، اخراج، سکوت، اخطار"
    shown = count if count else 40
    text = (
        "من یه روباهِ گروه‌دارم 🦊 کارم مدیریتِ گروه و گپ با بچه‌هاست.\n"
        f"حدود {shown} دستور دارم؛ نمونه: {body}.\n"
        "هر دستور یه کار مشخص می‌کنه؛ فهرستِ کامل و کارِ هر کدوم با «لیست ادمینی» میاد."
    )
    return text[:_MAX_CHARS]


def sections() -> str:
    """توضیحِ بخش‌ها: هر دستور چه کاری می‌کند (بدون فهرستِ ۱۰۰تایی)."""
    stats = _load_registry()["handlers"]
    lines = ["🦊 کارهایی که بلدم:"]
    for key, label in _SECTIONS:
        hits = sum(number for handler, number in stats.items() if key in handler.lower())
        if hits:
            lines.append(f"• {label}")
    if len(lines) == 1:
        lines.append("• مدیریت گروه، اقتصاد، بازی‌ها و گپِ دوستانه")
    lines.append("برای دیدنِ دستورها بنویس: لیست ادمینی")
    return "\n".join(lines)[:_MAX_CHARS]


def explain_command(name: str) -> str | None:
    """«دستور قفل چیکار می‌کنه؟» — توضیح بر اساس هندلرِ واقعیِ همان دستور."""
    try:
        from modules.manage_features import command_registry

        command_id = command_registry.load().resolve_name(name)
        if not command_id:
            return None
        item = command_registry.load().get(command_id) or {}
    except Exception:
        return None
    handler = str(item.get("handler") or "")
    label = "بخشِ مدیریتی"
    for key, text in _SECTIONS:
        if key in handler.lower():
            label = text
            break
    args = item.get("args")
    tail = " و آرگومان می‌گیرد" if args else ""
    return (
        f"دستورِ «{item.get('name') or name}» از {label}{tail}.\n"
        "همهٔ دستورهایی که کارِ مشابه می‌کنند با «لیست ادمینی» دیده می‌شوند."
    )[:_MAX_CHARS]


def find_command_in(text: str) -> str | None:
    """نامِ یک دستورِ واقعیِ داخلِ جمله (طولانی‌ترین برنده) یا ``None``."""
    flat = " ".join(str(text or "").replace("\u200c", " ").replace("ي", "ی")
                     .replace("ك", "ک").split()).lower()
    if not flat:
        return None
    best = None
    for name in _load_registry()["commands"]:
        probe = name.lower()
        if len(probe) < 2:
            continue
        if probe in flat and (best is None or len(probe) > len(best)):
            best = name
    return best


def reset_for_tests() -> None:
    global _CACHE
    with _LOCK:
        _CACHE = None
