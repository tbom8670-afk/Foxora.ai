"""Per-group, persistent switch for unsolicited public small-talk replies."""
from __future__ import annotations

import json
import os

from modules.atomic_write import write_json
from modules.group_id import normalize_group_id
from modules.runtime_paths import runtime_config_file

COMMAND_ENABLE = "سخنگو روشن"
COMMAND_DISABLE = "سخنگو خاموش"
COMMANDS = frozenset({COMMAND_ENABLE, COMMAND_DISABLE})
ENABLED_NOTICE = "✅ سخنگوی ربات روشن شد."
DISABLED_NOTICE = "✅ سخنگوی ربات خاموش شد."
# These are conversation-only triggers, not bot commands. When disabled,
# ordinary tools/moderation stay available; only the unsolicited chat replies
# are dropped before reaching the per-chat processing/dispatch queues.
try:
    from modules.simple_replies import SIMPLE_REPLIES, INSULTS
except Exception:  # pragma: no cover - defensive import fallback
    SIMPLE_REPLIES, INSULTS = {}, set()

_NORMALIZE_MAP = str.maketrans({
    "\u200c": " ", "\u200f": "", "\u200e": "", "\ufeff": "",
    "\u00a0": " ", "\u064a": "\u06cc", "\u0643": "\u06a9",
})


def normalize(text: str) -> str:
    return " ".join(str(text or "").translate(_NORMALIZE_MAP).split())


SPOKESPERSON_TEXTS = frozenset(
    normalize(item)
    for item in (
        (set(SIMPLE_REPLIES) - {"ربات"})
        | set(INSULTS)
        | {"خوبی ربات", "چخبر ربات", "چ خبر", "چه خبر"}
    )
)


def is_toggle_command(text: str) -> bool:
    return normalize(text) in COMMANDS


def is_spokesperson_text(text: str) -> bool:
    return normalize(text) in SPOKESPERSON_TEXTS


def blocks_public_reply(chat_id, text: str) -> bool:
    """True only for disabled, conversational replies; exact «ربات» is exempt."""
    normalized = normalize(text)
    if not chat_id or normalized == "ربات" or normalized not in SPOKESPERSON_TEXTS:
        return False
    return not is_enabled(chat_id)


FILE = runtime_config_file("spokesperson_mode.json")
_cache = None
_cache_mtime = None


def _file_mtime():
    try:
        return os.stat(FILE).st_mtime_ns
    except OSError:
        return None


def load():
    global _cache, _cache_mtime
    mtime = _file_mtime()
    if _cache is not None and mtime == _cache_mtime:
        return _cache
    if mtime is None:
        data = {}
    else:
        try:
            with open(FILE, "r", encoding="utf-8") as stream:
                loaded = json.load(stream)
            data = loaded if isinstance(loaded, dict) else {}
        except BaseException:
            # A missing/corrupt file safely preserves the requested default: on.
            data = {}
    _cache, _cache_mtime = data, mtime
    return _cache


def is_enabled(chat_id) -> bool:
    try:
        return bool(load().get(normalize_group_id(chat_id), True))
    except BaseException:
        return True


def set_enabled(chat_id, enabled: bool) -> bool:
    global _cache, _cache_mtime
    data = dict(load())
    value = bool(enabled)
    data[normalize_group_id(chat_id)] = value
    write_json(FILE, data, indent=2)
    _cache, _cache_mtime = data, _file_mtime()
    return value


def reset_cache() -> None:
    """Test helper; production state is reloaded by the file signature."""
    global _cache, _cache_mtime
    _cache = _cache_mtime = None


def _is_registered_operator(chat_id, user_id, username=None) -> bool:
    if chat_id is None or user_id is None:
        return False
    try:
        from modules.admin_storage import is_admin
        from modules.group_storage import get_group_owner
        from modules import support_access
        owner_id = get_group_owner(chat_id)
        return (
            support_access.is_support_group_owner(chat_id, user_id)
            or (owner_id is not None and str(owner_id) == str(user_id))
            or is_admin(chat_id, user_id, username)
        )
    except Exception:
        return False


async def handle_early_message(event, chat_id, text: str) -> bool:
    """Consume toggle commands and suppress known small-talk before queueing.

    Only the group's registered owner and registered bot admins may toggle it;
    global/native Soroush admins are not implicitly granted this setting.
    """
    if getattr(event, "is_private", False):
        return False
    normalized = normalize(text)
    if is_toggle_command(normalized):
        sender = getattr(event, "sender", None)
        user_id = getattr(event, "sender_id", None) or getattr(sender, "id", None)
        username = getattr(sender, "username", None)
        if not _is_registered_operator(chat_id, user_id, username):
            return True
        enabled = normalized == COMMAND_ENABLE
        set_enabled(chat_id, enabled)
        await event.reply(ENABLED_NOTICE if enabled else DISABLED_NOTICE)
        return True
    return blocks_public_reply(chat_id, normalized)
