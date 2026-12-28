"""کنترل دسترسی موتور: روشن/خاموش گروه + مجوز کاربران (Fox Access Control).

قواعد امنیتی
------------
* فقط **مالک ثبت‌شدهٔ همان گروه** (و مالک سراسری ربات) اجازهٔ تغییر وضعیت یا
  مجوز دارد. یوزرنیم هرگز مبنای احراز هویت نیست؛ فقط شناسهٔ عددی.
* مجوز کاربر با **شناسهٔ عددی** ذخیره می‌شود؛ یوزرنیم فقط برای نمایش و
  جست‌وجو نگه داشته می‌شود، پس تغییر یوزرنیم مجوز را از بین نمی‌برد.
* عملیات صدور/لغو اتمیک است (``JsonStore.mutate``) و تکرار آن رکورد تکراری
  نمی‌سازد.
* وضعیت هر گروه پایدار است و بعد از ری‌استارت باقی می‌ماند.
"""
from __future__ import annotations

import time
from typing import Optional

from . import storage

STATE_VERSION = 1


# ---------------------------------------------------------------------------
# کمکی‌ها
# ---------------------------------------------------------------------------
def _gid(chat_id) -> str:
    try:
        from modules.group_id import normalize_group_id

        return normalize_group_id(chat_id)
    except Exception:  # pragma: no cover
        return str(chat_id)


def _data() -> dict:
    data = storage.state_store.read()
    return data if isinstance(data, dict) else {}


def _groups(data: dict, *, create: bool = True) -> dict:
    """دیکشنری گروه‌ها؛ با ``create`` نبود را می‌سازد و به ``data`` می‌چسباند."""
    groups = data.get("groups")
    if not isinstance(groups, dict):
        groups = {} if create else {}
        if create:
            data["groups"] = groups
    return groups


def _access(data: dict) -> dict:
    access = data.get("access")
    if not isinstance(access, dict):
        access = {}
        data["access"] = access
    return access


def _trim_groups(data: dict) -> None:
    """هرسِ گروه‌های قدیمی — **گروه‌های فعال و دارای مجوز هرگز حذف نمی‌شوند**.

    باگِ قبلی: در رباتی که در بیش از ``MAX_STORED_GROUPS`` گروه است، هرس
    قدیمی‌ترین‌ها را بی‌توجه به وضعیت حذف می‌کرد؛ نتیجه «هر بار روشنش می‌کنیم
    باز کار نمی‌کند» بود چون گروهِ روشن بعد از مدتی از فایل می‌افتاد.
    """
    from . import config

    groups = _groups(data)
    if len(groups) <= config.MAX_STORED_GROUPS:
        return
    access = _access(data)

    def _protected(group: str, entry) -> bool:
        if isinstance(entry, dict) and entry.get("enabled"):
            return True
        bucket = access.get(group)
        return bool(isinstance(bucket, dict) and any(
            isinstance(record, dict) and record.get("active", True)
            for record in bucket.values()
        ))

    trimmable = [
        (group, entry) for group, entry in groups.items()
        if not _protected(group, entry)
    ]
    trimmable.sort(
        key=lambda item: float(item[1].get("updated", 0) or 0)
        if isinstance(item[1], dict) else 0.0
    )
    excess = len(groups) - config.MAX_STORED_GROUPS
    for group, _ in trimmable[:excess]:
        groups.pop(group, None)
        access.pop(group, None)


# ---------------------------------------------------------------------------
# احراز هویت مالک
# ---------------------------------------------------------------------------
def is_global_owner(user_id) -> bool:
    try:
        from modules.owner_check import is_global_owner as _is_global_owner

        return bool(_is_global_owner(user_id))
    except Exception:  # pragma: no cover
        return False


def registered_group_owner(chat_id) -> Optional[int]:
    try:
        from modules.group_storage import get_group_owner

        value = get_group_owner(chat_id)
    except Exception:  # pragma: no cover
        return None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def is_owner_actor(chat_id, user_id) -> bool:
    """آیا این کاربر مالکِ مجازِ همین گروه است؟"""
    try:
        numeric = int(user_id)
    except (TypeError, ValueError):
        return False
    if is_global_owner(numeric):
        return True
    group_owner = registered_group_owner(chat_id)
    return group_owner is not None and group_owner == numeric


def owner_label(chat_id) -> str:
    """برچسب نمایشی مالک ثبت‌شده برای قالب «⏣ مالک ثبت شده»."""
    group_owner = registered_group_owner(chat_id)
    if group_owner is None:
        return "ثبت نشده"
    username = None
    try:
        from economy import directory

        username = directory.username_of(chat_id, group_owner)
    except Exception:
        username = None
    if not username:
        try:
            from economy import directory

            username = directory.username_of(chat_id, group_owner)
        except Exception:
            username = None
    if username:
        return f"@{str(username).lstrip('@')}"
    try:
        from modules.owner_check import get_owner

        owner = get_owner()
        if owner and int(owner.get("user_id") or 0) == group_owner:
            if owner.get("username"):
                return f"@{str(owner['username']).lstrip('@')}"
    except Exception:
        pass
    return str(group_owner)


# ---------------------------------------------------------------------------
# روشن/خاموش
# ---------------------------------------------------------------------------
def engine_enabled(chat_id) -> bool:
    group = _gid(chat_id)
    entry = _groups(_data()).get(group)
    return bool(isinstance(entry, dict) and entry.get("enabled"))


def group_state(chat_id) -> dict:
    entry = _groups(_data()).get(_gid(chat_id))
    return dict(entry) if isinstance(entry, dict) else {}


def set_engine_enabled(chat_id, enabled: bool, actor_id=None,
                       owner_username: str | None = None) -> bool:
    """ثبت پایدار وضعیت؛ خروجی ``True`` یعنی وضعیت واقعاً عوض شد."""
    group = _gid(chat_id)
    desired = bool(enabled)
    stamp = int(time.time())

    def _mutate(data: dict) -> bool:
        data.setdefault("version", STATE_VERSION)
        groups = _groups(data)
        entry = groups.get(group) if isinstance(groups.get(group), dict) else {}
        entry = dict(entry)
        changed = bool(entry.get("enabled")) != desired
        entry["enabled"] = desired
        entry["updated"] = stamp
        if desired:
            entry["enabled_at"] = stamp
            entry["enabled_by"] = int(actor_id) if actor_id else None
            if owner_username:
                entry["owner_username"] = str(owner_username)
        else:
            entry["disabled_at"] = stamp
            entry["disabled_by"] = int(actor_id) if actor_id else None
        groups[group] = entry
        if not isinstance(data.get("access"), dict):
            data["access"] = {}
        _trim_groups(data)
        return changed

    return bool(storage.state_store.mutate(_mutate))


# ---------------------------------------------------------------------------
# مجوز کاربران
# ---------------------------------------------------------------------------
def _users(chat_id) -> dict:
    bucket = _access(_data()).get(_gid(chat_id))
    return bucket if isinstance(bucket, dict) else {}


def is_allowed(chat_id, user_id) -> bool:
    try:
        numeric = int(user_id)
    except (TypeError, ValueError):
        return False
    if is_global_owner(numeric):
        return True
    if registered_group_owner(chat_id) == numeric:
        return True
    record = _users(chat_id).get(str(numeric))
    return bool(isinstance(record, dict) and record.get("active", True))


def allowed_users(chat_id) -> dict:
    return {
        key: dict(value)
        for key, value in _users(chat_id).items()
        if isinstance(value, dict) and value.get("active", True)
    }


def grant(chat_id, user_id, username: str | None = None, actor_id=None) -> str:
    """صدور مجوز. خروجی: ``granted`` | ``already`` | ``error``."""
    try:
        numeric = int(user_id)
    except (TypeError, ValueError):
        return "error"
    if numeric <= 0:
        return "error"
    group = _gid(chat_id)
    stamp = int(time.time())
    display = (str(username).lstrip("@").strip().lower() or None) if username else None

    def _mutate(data: dict) -> str:
        data.setdefault("version", STATE_VERSION)
        access = data.setdefault("access", {})
        bucket = access.setdefault(group, {})
        from . import config

        if len(bucket) >= config.MAX_ALLOWED_PER_GROUP and str(numeric) not in bucket:
            oldest = min(
                bucket,
                key=lambda key: float((bucket[key] or {}).get("granted_at", 0) or 0),
            )
            bucket.pop(oldest, None)
        record = bucket.get(str(numeric))
        if isinstance(record, dict) and record.get("active", True):
            # تکراری: فقط یوزرنیم تازه ذخیره می‌شود، رکورد تکرار نمی‌شود
            if display and record.get("username") != display:
                record["username"] = display
                bucket[str(numeric)] = record
            return "already"
        bucket[str(numeric)] = {
            "username": display,
            "granted_by": int(actor_id) if actor_id else None,
            "granted_at": stamp,
            "active": True,
        }
        return "granted"

    return str(storage.state_store.mutate(_mutate))


def revoke(chat_id, user_id) -> str:
    """لغو مجوز. خروجی: ``revoked`` | ``missing`` | ``error``."""
    try:
        numeric = int(user_id)
    except (TypeError, ValueError):
        return "error"
    group = _gid(chat_id)

    def _mutate(data: dict) -> str:
        access = data.get("access")
        bucket = access.get(group) if isinstance(access, dict) else None
        if not isinstance(bucket, dict) or str(numeric) not in bucket:
            return "missing"
        record = bucket.get(str(numeric)) or {}
        if not isinstance(record, dict) or not record.get("active", True):
            bucket.pop(str(numeric), None)
            return "missing"
        # رکورد حذف نمی‌شود؛ غیرفعال می‌شود تا تاریخچهٔ مجوز باقی بماند.
        record["active"] = False
        record["revoked_at"] = int(time.time())
        bucket[str(numeric)] = record
        return "revoked"

    return str(storage.state_store.mutate(_mutate))


def remember_username(chat_id, user_id, username: str | None) -> None:
    """به‌روزرسانی یوزرنیمِ نمایشی یک مجوز (شناسهٔ عددی دست‌نخورده می‌ماند)."""
    if not username:
        return
    group = _gid(chat_id)
    numeric = str(user_id)
    display = str(username).lstrip("@").strip().lower()
    if not display:
        return

    def _mutate(data: dict) -> None:
        access = data.get("access")
        bucket = access.get(group) if isinstance(access, dict) else None
        if isinstance(bucket, dict) and isinstance(bucket.get(numeric), dict):
            bucket[numeric]["username"] = display

    try:
        storage.state_store.mutate(_mutate)
    except Exception:  # pragma: no cover
        pass


def reset_for_tests() -> None:
    storage.state_store.reset_for_tests()
