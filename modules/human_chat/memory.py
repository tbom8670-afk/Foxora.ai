"""حافظهٔ مکالمه: سه لایه + جداسازی کامل کاربران.

۱) **Short-Term Memory** — پیام‌های اخیر، موضوع جاری، وضعیت مکالمه، پاسخ‌های
   اخیر روباه (همه در RAM، با سقف تعداد نشست و TTL بی‌کاری).
۲) **User Memory** — اطلاعاتی که کاربر دربارهٔ خودش گفته (نام، شهر، کار، سن،
   علاقه). در ``human_chat_memory.json`` پایدار می‌شود.
۳) **Conversation History** — خلاصهٔ دوره‌ای مکالمه‌ها (هر چند نوبت یک خط).

کلید همه‌چیز ``(chat_id, user_id)`` است؛ هیچ داده‌ای بین دو کاربر یا دو گروه
مشترک نمی‌شود. نشست‌ها در ``memory_guard`` ثبت می‌شوند تا سقف RAM پروژه
رعایت شود.
"""
from __future__ import annotations

import time
from collections import OrderedDict, deque

from . import config, storage
from .context import Session

try:  # کلید پایدار گروه (شکل کوتاه و -100... یکی می‌شوند)
    from modules.group_id import normalize_group_id as _normalize_group_id
except Exception:  # pragma: no cover
    def _normalize_group_id(value):
        try:
            return str(int(value))
        except (TypeError, ValueError):
            return str(value)


_sessions: "OrderedDict[tuple, Session]" = OrderedDict()
_group_last: dict = {}
_group_times: dict = {}
_facts_cache: dict = {}
_guard_registered = False


def _gid(chat_id) -> str:
    return _normalize_group_id(chat_id)


def _key(chat_id, user_id) -> tuple:
    return (_gid(chat_id), str(user_id))


# ---------------------------------------------------------------------------
# نشست‌ها
# ---------------------------------------------------------------------------
def session(chat_id, user_id, *, now: float | None = None) -> Session:
    stamp = time.monotonic() if now is None else now
    key = _key(chat_id, user_id)
    found = _sessions.get(key)
    if found is not None:
        _sessions.move_to_end(key)
        return found
    created = Session(key[0], key[1], now=stamp)
    _sessions[key] = created
    _maybe_prune(stamp)
    _register_guard()
    return created


def drop_session(chat_id, user_id) -> bool:
    return _sessions.pop(_key(chat_id, user_id), None) is not None


def reset_for_tests() -> None:
    _sessions.clear()
    _group_last.clear()
    _group_times.clear()
    _facts_cache.clear()


def prune(kind: str = "soft") -> int:
    """هرس نشست‌های بی‌کار/قدیمی (سازگار با ``memory_guard``)."""
    now = time.monotonic()
    limit = config.MAX_SESSIONS
    if kind == "hard":
        limit = max(50, limit // 3)
    removed = 0
    # ۱) TTL بی‌کاری
    for key, item in list(_sessions.items()):
        if item.idle_seconds(now) > config.SESSION_TTL_SECONDS:
            _sessions.pop(key, None)
            removed += 1
    # ۲) سقف تعداد (قدیمی‌ترین استفاده‌شده اول)
    while len(_sessions) > limit:
        _sessions.popitem(last=False)
        removed += 1
    # ۳) سقف شمارنده‌های گروه
    if len(_group_last) > config.MAX_STORED_GROUPS:
        for group in list(_group_last)[: len(_group_last) - config.MAX_STORED_GROUPS]:
            _group_last.pop(group, None)
            _group_times.pop(group, None)
    if len(_facts_cache) > config.MAX_SESSIONS:
        for key in list(_facts_cache)[: len(_facts_cache) - config.MAX_SESSIONS]:
            _facts_cache.pop(key, None)
    return removed


def _maybe_prune(now: float) -> None:
    if len(_sessions) <= config.MAX_SESSIONS:
        # فقط هر چند صد نشست یک‌بار TTL بررسی می‌شود (هزینهٔ نزدیک صفر)
        if len(_sessions) % 128:
            return
    prune("soft")


def _register_guard() -> None:
    global _guard_registered
    if _guard_registered:
        return
    _guard_registered = True
    try:
        from modules import memory_guard

        memory_guard.register(
            "human_chat_sessions", prune, size=lambda: len(_sessions)
        )
    except Exception:  # pragma: no cover
        pass


def stats() -> dict:
    return {
        "sessions": len(_sessions),
        "groups_with_replies": len(_group_last),
        "cached_fact_users": len(_facts_cache),
        "max_sessions": config.MAX_SESSIONS,
    }


# ---------------------------------------------------------------------------
# محدودیت نرخ پاسخ
# ---------------------------------------------------------------------------
def group_allows_reply(chat_id, now: float | None = None) -> bool:
    stamp = time.monotonic() if now is None else now
    group = _gid(chat_id)
    if config.GROUP_COOLDOWN_SECONDS > 0:
        last = _group_last.get(group, 0.0)
        if stamp - last < config.GROUP_COOLDOWN_SECONDS:
            return False
    if config.GROUP_MAX_PER_MINUTE <= 0:
        return True  # بی‌محدودیت
    window = _group_times.get(group)
    if window is None:
        window = deque()
        _group_times[group] = window
    while window and stamp - window[0] > 60.0:
        window.popleft()
    return len(window) < config.GROUP_MAX_PER_MINUTE


def mark_group_reply(chat_id, now: float | None = None) -> None:
    stamp = time.monotonic() if now is None else now
    group = _gid(chat_id)
    _group_last[group] = stamp
    window = _group_times.get(group)
    if window is None:
        window = deque()
        _group_times[group] = window
    window.append(stamp)
    while window and stamp - window[0] > 60.0:
        window.popleft()


# ---------------------------------------------------------------------------
# حافظهٔ کاربر (پایدار)
# ---------------------------------------------------------------------------
def _facts_bucket(chat_id, user_id) -> dict:
    key = _key(chat_id, user_id)
    cached = _facts_cache.get(key)
    if cached is not None:
        return cached
    data = storage.memory_store.read()
    stored = (
        data.get("facts", {}).get(key[0], {}).get(key[1], {})
        if isinstance(data, dict)
        else {}
    )
    facts = dict(stored) if isinstance(stored, dict) else {}
    _facts_cache[key] = facts
    return facts


def facts(chat_id, user_id) -> dict:
    return dict(_facts_bucket(chat_id, user_id))


def fact(chat_id, user_id, slot: str, default=None):
    return _facts_bucket(chat_id, user_id).get(slot, default)


def set_fact(chat_id, user_id, slot: str, value) -> bool:
    """ثبت یک واقعیت دربارهٔ کاربر؛ نوشتن دیسک در پس‌زمینه (غیرمسدودکننده)."""
    slot = str(slot or "").strip()
    value = str(value or "").strip()
    if not slot or not value:
        return False
    try:
        from . import slots as _slots

        if _slots._questionable(value):
            return False
    except Exception:
        pass
    bucket = _facts_bucket(chat_id, user_id)
    if bucket.get(slot) == value:
        return False
    bucket[slot] = value[:80]
    if len(bucket) > config.MAX_FACTS:
        # قدیمی‌ترین‌ها حذف می‌شوند (به‌جز نام که همیشه می‌ماند)
        for key in [k for k in bucket if k not in {"name", "name_ts"}]:
            if len(bucket) <= config.MAX_FACTS:
                break
            bucket.pop(key, None)
    _schedule_persist_facts(chat_id, user_id, bucket)
    return True


def _schedule_persist_facts(chat_id, user_id, bucket) -> None:
    key = _key(chat_id, user_id)
    payload = dict(bucket)
    payload["updated"] = int(time.time())

    def _write() -> None:
        def _mutate(data: dict) -> None:
            facts_root = data.setdefault("facts", {})
            group_facts = facts_root.setdefault(key[0], {})
            group_facts[key[1]] = payload
            _trim_groups(facts_root)

        storage.memory_store.mutate(_mutate)

    from .queue import submit

    submit(_write, name="facts")


def _trim_groups(root: dict) -> None:
    """سقف تعداد گروه‌های ذخیره‌شده در فایل حافظه."""
    if len(root) <= config.MAX_STORED_GROUPS:
        return
    ordered = sorted(
        root.items(),
        key=lambda item: max(
            (entry.get("updated", 0) for entry in item[1].values()
             if isinstance(entry, dict)),
            default=0,
        ),
    )
    for group, _ in ordered[: len(root) - config.MAX_STORED_GROUPS]:
        root.pop(group, None)


# ---------------------------------------------------------------------------
# خلاصهٔ مکالمات (Conversation History)
# ---------------------------------------------------------------------------
def append_history(chat_id, user_id, intent: str, family: str) -> None:
    key = _key(chat_id, user_id)
    entry = {"intent": intent, "family": family, "ts": int(time.time())}

    def _write() -> None:
        def _mutate(data: dict) -> None:
            history_root = data.setdefault("history", {})
            user_history = (
                history_root.setdefault(key[0], {}).setdefault(key[1], [])
            )
            user_history.append(entry)
            if len(user_history) > config.MAX_HISTORY_SUMMARIES:
                del user_history[: len(user_history) - config.MAX_HISTORY_SUMMARIES]

        storage.memory_store.mutate(_mutate)

    from .queue import submit

    submit(_write, name="history")


def history(chat_id, user_id) -> list:
    key = _key(chat_id, user_id)
    data = storage.memory_store.read()
    try:
        return list(data.get("history", {}).get(key[0], {}).get(key[1], []))
    except AttributeError:
        return []
