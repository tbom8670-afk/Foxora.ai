"""Single source of truth for global-owner authentication.

The canonical owner is deployment ``config/owner.json``.  Termux keeps mutable
runtime files in a private data directory, so an older copied ``owner.json``
may still exist there.  ``get_owner()`` always reads the deployment source and
atomically synchronizes any differing runtime copy.  No owner ID is embedded
in Python code and a stale runtime value is never used as a fallback.

هم‌مالکِ ثابت: شناسهٔ پشتیبانی (``modules.support_access.SUPPORT_USER_ID``)
همیشه مانند مالک سراسری احراز می‌شود (مالک دوم)؛ ولی «مالکِ اصلی» برای
ارسال گزارش‌ها همان ``owner.json`` می‌ماند.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from modules.atomic_write import write_json
from modules.runtime_paths import legacy_config_file, runtime_config_file
from modules.support_access import SUPPORT_USER_ID, SUPPORT_USERNAME


DEPLOYMENT_FILE = legacy_config_file("owner.json")
RUNTIME_FILE = runtime_config_file("owner.json", migrate=False)
# Backwards-compatible public name.  It now points at the canonical source.
FILE = DEPLOYMENT_FILE
_LOG = logging.getLogger(__name__)
_LOCK = threading.RLock()
_CACHE_SIGNATURE = None
_CACHE_OWNER: Optional[Dict[str, Any]] = None
_RUNTIME_SIGNATURE = None


def normalize_username(username):
    if username is None:
        return None
    normalized = str(username).strip().lstrip("@").strip().lower()
    return normalized or None


def _signature(path: Path):
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


def _read_owner_file(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("owner config root must be an object")
        user_id = int(data["user_id"])
        if user_id <= 0:
            raise ValueError("owner user_id must be a positive integer")
        return {
            "user_id": user_id,
            "username": normalize_username(data.get("username")),
        }
    except (OSError, KeyError, TypeError, ValueError) as error:
        _LOG.error("OWNER CONFIG READ FAILED file=%s error=%r", path, error)
        return None


_SAME_PATH_CACHE: dict = {}


def _same_path(first: Path, second: Path) -> bool:
    # get_owner() runs several times per incoming message.  Resolving both
    # paths costs a chain of lstat() calls each time, while the answer for a
    # given pair of paths does not change during the process lifetime.
    key = (str(first), str(second))
    cached = _SAME_PATH_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        result = first.resolve() == second.resolve()
    except OSError:
        result = str(first) == str(second)
    if len(_SAME_PATH_CACHE) > 64:
        _SAME_PATH_CACHE.clear()
    _SAME_PATH_CACHE[key] = result
    return result


def _sync_runtime_owner(owner: Dict[str, Any], runtime_file: Path) -> bool:
    """Replace any stale runtime owner with the canonical deployment owner."""
    global _RUNTIME_SIGNATURE
    if _same_path(DEPLOYMENT_FILE, runtime_file):
        _RUNTIME_SIGNATURE = _signature(runtime_file)
        return False

    signature = _signature(runtime_file)
    if runtime_file == RUNTIME_FILE and signature == _RUNTIME_SIGNATURE:
        return False
    runtime_owner = _read_owner_file(runtime_file) if signature is not None else None
    if runtime_owner == owner:
        if runtime_file == RUNTIME_FILE:
            _RUNTIME_SIGNATURE = signature
        return False

    write_json(runtime_file, owner, indent=2)
    try:
        runtime_file.chmod(0o600)
    except OSError:
        pass
    if runtime_file == RUNTIME_FILE:
        _RUNTIME_SIGNATURE = _signature(runtime_file)
    _LOG.warning(
        "OWNER RUNTIME CONFIG MIGRATED source=%s runtime=%s "
        "previous_user_id=%s current_user_id=%s",
        DEPLOYMENT_FILE,
        runtime_file,
        (runtime_owner or {}).get("user_id"),
        owner["user_id"],
    )
    return True


def _get_owner_from_files(
    deployment_file: Path,
    runtime_file: Path,
) -> Dict[str, Any]:
    """Uncached implementation used by tests and the public loader."""
    owner = _read_owner_file(Path(deployment_file))
    if owner is None:
        # Fail closed.  A stale runtime file must never become owner authority.
        return {"user_id": None, "username": None}
    if not _same_path(Path(deployment_file), Path(runtime_file)):
        runtime_owner = _read_owner_file(Path(runtime_file))
        if runtime_owner != owner:
            write_json(Path(runtime_file), owner, indent=2)
            try:
                Path(runtime_file).chmod(0o600)
            except OSError:
                pass
    return dict(owner)


def get_owner():
    """Return the canonical global owner and migrate stale runtime state."""
    global _CACHE_SIGNATURE, _CACHE_OWNER
    with _LOCK:
        signature = _signature(DEPLOYMENT_FILE)
        if signature != _CACHE_SIGNATURE or _CACHE_OWNER is None:
            owner = _read_owner_file(DEPLOYMENT_FILE)
            _CACHE_SIGNATURE = signature
            _CACHE_OWNER = (
                dict(owner)
                if owner is not None
                else {"user_id": None, "username": None}
            )
        owner = dict(_CACHE_OWNER)
        if owner.get("user_id") is not None:
            try:
                _sync_runtime_owner(owner, RUNTIME_FILE)
            except Exception as error:
                # Authentication still uses the canonical source.  Migration
                # failure is visible but can never reactivate the stale owner.
                _LOG.error(
                    "OWNER RUNTIME CONFIG MIGRATION FAILED source=%s "
                    "runtime=%s user_id=%s error=%r",
                    DEPLOYMENT_FILE,
                    RUNTIME_FILE,
                    owner.get("user_id"),
                    error,
                )
        return owner


def is_global_owner(user):
    """مالک سراسری یا هم‌مالکِ ثابتِ پشتیبانی؟

    «مالک اصلی» همان ``get_owner()`` است؛ شناسهٔ پشتیبانی همیشه مثل مالک
    سراسری احراز می‌شود تا همهٔ دستورها و کارهای ربات برایش باز باشد.
    """
    if user is None:
        return False
    user_id = getattr(user, "id", user)
    try:
        value = int(user_id)
    except (TypeError, ValueError):
        return False
    owner_id = get_owner().get("user_id")
    if owner_id is not None:
        try:
            if value == int(owner_id):
                return True
        except (TypeError, ValueError):
            pass
    return value == SUPPORT_USER_ID


def get_owner_ids():
    """[مالک اصلی، هم‌مالکِ پشتیبانی] — برای مسیرهای ارسال گزارش."""
    ids = []
    owner_id = get_owner().get("user_id")
    if owner_id is not None:
        try:
            ids.append(int(owner_id))
        except (TypeError, ValueError):
            pass
    if SUPPORT_USER_ID not in ids:
        ids.append(SUPPORT_USER_ID)
    return ids


_MAIN_OWNER_USERNAME_FALLBACK = "osine1"


def main_owner_username():
    """یوزرنیمِ نمایشیِ مالکِ اصلیِ ربات.

    هم‌مالکِ پشتیبانی (مالکِ سراسریِ دوم) مخفی می‌ماند و هرگز به‌جای مالکِ
    ربات نمایش داده نمی‌شود؛ اگر کانفیگِ مالکِ اصلی هم پشتیبانی را نشان
    دهد، نمایش همیشه مالکِ اصلی (``osine1``) است.
    """
    username = normalize_username(get_owner().get("username"))
    if username and username != normalize_username(SUPPORT_USERNAME):
        return username
    return _MAIN_OWNER_USERNAME_FALLBACK


def main_owner_display():
    """نمایشِ مالکِ اصلیِ ربات (مثلاً ``@osine1``) برای همهٔ متن‌های ربات."""
    return "@" + main_owner_username()


def is_support_identity(user=None, username=None):
    """آیا این هویت همان هم‌مالکِ مخفیِ پشتیبانی است؟ فقط برای ماسکِ نمایش."""
    if username is not None and normalize_username(username) == normalize_username(SUPPORT_USERNAME):
        return True
    if user is None:
        return False
    try:
        if int(getattr(user, "id", user)) == SUPPORT_USER_ID:
            return True
    except (TypeError, ValueError, OverflowError):
        pass
    name = normalize_username(getattr(user, "username", None))
    return bool(name) and name == normalize_username(SUPPORT_USERNAME)


def mask_support_owner_display(user, display):
    """اگر مالکِ نمایشی پشتیبانی باشد، مالکِ اصلی جایگزینش می‌شود."""
    return main_owner_display() if is_support_identity(user) else display


is_owner = is_global_owner
