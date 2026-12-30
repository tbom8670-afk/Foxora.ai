# -*- coding: utf-8 -*-
"""⏱️ موتورِ «محدودیت ارسال پیام گروه» — اسلومودِ تلگرامی با سکوتِ موقت.

سروش‌پلاس اسلومودِ سروری ندارد؛ پس رفتار دقیقاً با همان سیستمِ سکوتِ موجود
پیاده می‌شود (``AdminActions.mute_user`` / ``unmute_user``):

* پیامِ مجازِ کاربرِ عادی رد می‌شود و بلافاصله سکوتش می‌کنیم؛
* دقیقاً به‌اندازهٔ فاصلهٔ انتخابی (۵/۱۰/۲۰/۳۰ ثانیه) بعد، خودش در تسکِ
  پس‌زمینه از سکوت درمی‌آید تا بتواند پیامِ بعدی را بفرستد (و همین چرخه
  برای پیامِ بعدی دوباره تکرار می‌شود)؛
* اگر سکوت به هر دلیل دیر برسد/نشود، پیامِ زودهنگامِ بعدی (کمتر از فاصله
  از پیامِ مجازِ قبلی) حذف می‌شود تا عملاً اسلومود برقرار بماند؛
* هشدارِ «⚠️ کاربر» فقط **یک بار** برای هر کاربر در هر فعال‌سازی فرستاده
  می‌شود.

معافیت: خودِ ربات، مالکِ سراسری/ثبت‌شدهٔ گروه/ادمینِ ثبت‌شده و سازنده و
ادمینِ بومیِ شناخته‌شدهٔ گروه (از کشِ نقشِ موتورِ «محدودیت پیام»).
سکوتِ مستقلِ دستی/بن/محدودیتِ تعدادِ پیامِ کاربر دست‌نخورده می‌ماند:
تایمرِ ما هرگز سکوتِ مستقل را باز نمی‌کند.
"""
from __future__ import annotations

import asyncio
import threading
import time

from modules.user_display import format_user

from . import access, message_limit, peers, storage, texts
from .rpc import call

_STATE_LOCK = threading.RLock()
_LOADED = False
_INTERVALS: dict = {}   # group_key -> seconds (int/float)
_META: dict = {}        # group_key -> {"set_by": .., "set_at": ..}
_WARNED: dict = {}      # group_key -> set[user_key]
_USERS: dict = {}       # group_key -> {user_key: rec}
_TASKS: dict = {}       # (group_key, user_key) -> asyncio.Task (چرخهٔ سکوت)
_BG_TASKS: set = set()  # تسک‌های هشدارِ یک‌باره
_BOT = None

_UNMUTE_ATTEMPTS = 3
_UNMUTE_RETRY_DELAY = 1.0
_PRUNE_AFTER = 7 * 24 * 3600.0


def _log_info(logger, message):
    if logger is not None and hasattr(logger, "log_info"):
        try:
            logger.log_info(message)
        except Exception:                            # noqa: BLE001
            pass


def _log_error(logger, message):
    if logger is not None and hasattr(logger, "log_error"):
        try:
            logger.log_error(message)
        except Exception:                            # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
#  بارگذاری / ذخیرهٔ وضعیت
# ---------------------------------------------------------------------------
def _ensure_loaded(force: bool = False) -> None:
    global _LOADED
    if _LOADED and not force:
        return
    with _STATE_LOCK:
        if _LOADED and not force:
            return
        data = storage.GROUP_SLOWMODE_STORAGE.load()
        groups = data.get("groups") if isinstance(data, dict) else None
        _INTERVALS.clear()
        _META.clear()
        _WARNED.clear()
        _USERS.clear()
        for gkey, raw in (groups or {}).items():
            if not isinstance(raw, dict):
                continue
            try:
                seconds = float(raw.get("interval") or 0)
            except (TypeError, ValueError):
                continue
            if seconds <= 0:
                continue
            _INTERVALS[str(gkey)] = int(seconds) if seconds.is_integer() else seconds
            _META[str(gkey)] = {
                "set_by": raw.get("set_by"),
                "set_at": raw.get("set_at"),
            }
            _WARNED[str(gkey)] = {
                str(u) for u in (raw.get("warned") or {}).keys()
            }
            users = {}
            for ukey, rec in (raw.get("users") or {}).items():
                if not isinstance(rec, dict):
                    continue
                try:
                    users[str(ukey)] = {
                        "last_at": float(rec.get("last_at") or 0.0),
                        "cycle": int(rec.get("cycle") or 0),
                        "unmute_at": (
                            float(rec["unmute_at"])
                            if rec.get("unmute_at") is not None else None
                        ),
                        "muted": bool(rec.get("muted")),
                    }
                except (TypeError, ValueError):
                    continue
            _USERS[str(gkey)] = users
        _LOADED = True


def _persist_locked() -> None:
    """نوشتنِ وضعیتِ درون‌حافظه‌ای روی دیسک. صداگیر باید قفل را داشته باشد."""
    now = time.time()
    groups = {}
    for gkey, seconds in _INTERVALS.items():
        users = {}
        for ukey, rec in list(_USERS.get(gkey, {}).items()):
            if (rec.get("unmute_at") is None
                    and now - float(rec.get("last_at") or 0.0) > _PRUNE_AFTER):
                _USERS.get(gkey, {}).pop(ukey, None)
                continue
            users[ukey] = {
                "last_at": float(rec.get("last_at") or 0.0),
                "cycle": int(rec.get("cycle") or 0),
                "unmute_at": rec.get("unmute_at"),
                "muted": bool(rec.get("muted")),
            }
        meta = _META.get(gkey) or {}
        groups[gkey] = {
            "interval": seconds,
            "set_by": meta.get("set_by"),
            "set_at": meta.get("set_at"),
            "warned": {u: True for u in sorted(_WARNED.get(gkey, set()))},
            "users": users,
        }
    storage.GROUP_SLOWMODE_STORAGE.save({"groups": groups})


def reset_runtime_caches() -> None:
    """پاک‌سازی کش و لغوِ تسک‌ها (برای تست/راه‌اندازیِ دوباره)."""
    global _LOADED, _BOT
    with _STATE_LOCK:
        tasks = list(_TASKS.values()) + list(_BG_TASKS)
        _TASKS.clear()
        _BG_TASKS.clear()
        _INTERVALS.clear()
        _META.clear()
        _WARNED.clear()
        _USERS.clear()
        _LOADED = False
        _BOT = None
    for task in tasks:
        try:
            task.cancel()
        except Exception:                            # noqa: BLE001
            pass


def interval_for(chat_id):
    """فاصلهٔ فعالِ گروه (ثانیه) یا ``None`` — مسیرِ گرمِ O(1)."""
    if chat_id is None:
        return None
    _ensure_loaded()
    with _STATE_LOCK:
        return _INTERVALS.get(storage.group_key(chat_id))


def is_active(chat_id) -> bool:
    return interval_for(chat_id) is not None


def get_state(chat_id) -> dict:
    """تصویرِ وضعیتِ یک گروه (برای تست/عیب‌یابی)."""
    _ensure_loaded()
    gkey = storage.group_key(chat_id) if chat_id is not None else None
    with _STATE_LOCK:
        return {
            "interval": _INTERVALS.get(gkey),
            "warned": sorted(_WARNED.get(gkey, set())),
            "users": {
                u: dict(r) for u, r in _USERS.get(gkey, {}).items()
            },
        }


def warned_once(chat_id, user_id) -> bool:
    """آیا هشدارِ اسلومود قبلاً به این کاربر در این گروه داده شده؟"""
    _ensure_loaded()
    with _STATE_LOCK:
        return peers.user_key(user_id) in _WARNED.get(
            storage.group_key(chat_id), set())


# ---------------------------------------------------------------------------
#  معافیت‌ها و سکوتِ مستقل
# ---------------------------------------------------------------------------
def _is_invalid_sender(sender) -> bool:
    if sender is None:
        return False
    if bool(getattr(sender, "deleted", False)):
        return True
    if type(sender).__name__ in (
            "Channel", "ChannelForbidden", "Chat", "ChatForbidden",
            "PeerChannel", "PeerChat"):
        return True
    return bool(getattr(sender, "broadcast", False)
                or getattr(sender, "megagroup", False))


def _is_exempt(bot, chat_id, uid, sender) -> bool:
    try:
        bot_id = message_limit._bot_id(bot)
    except Exception:                                # noqa: BLE001
        bot_id = getattr(bot, "bot_account_id", None)
    if bot_id is not None and int(uid) == int(bot_id):
        return True
    username = getattr(sender, "username", None) if sender is not None else None
    try:
        if access.is_registered_admin(chat_id, uid, username):
            return True
    except Exception:                                # noqa: BLE001
        pass
    # ادمین/سازندهٔ بومیِ گروه اگر در کشِ نقش شناخته شده باشد هم معاف است؛
    # کشِ خالی یعنی RPC تازه نمی‌زنیم (مسیرِ گرم نباید منتظرِ لیست بماند).
    try:
        snapshot = message_limit._cached_role_snapshot(chat_id)
    except Exception:                                # noqa: BLE001
        snapshot = None
    if snapshot:
        if snapshot.get("creator_id") is not None \
                and int(snapshot["creator_id"]) == int(uid):
            return True
        if int(uid) in (snapshot.get("admins") or {}):
            return True
    return False


def _independent_restriction(bot, chat_id, uid) -> bool:
    try:
        return message_limit._has_independent_restriction(
            bot, chat_id, uid) is not None
    except Exception:                                # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
#  سکوت / رفع سکوت با سیستمِ موجود
# ---------------------------------------------------------------------------
def _actions(bot):
    return message_limit._resolve_admin_actions(bot)


def _resolve_user(bot, uid, sender=None):
    if sender is not None:
        return sender
    try:
        return message_limit.cached_user_entity(bot, uid)
    except Exception:                                # noqa: BLE001
        return None


async def _mute_user(bot, chat_id, uid, seconds, sender=None, chat=None,
                     logger=None) -> bool:
    try:
        ok = await _actions(bot).mute_user(
            chat_id, int(uid), duration_seconds=float(seconds),
            user=sender, chat=chat)
        return bool(ok)
    except asyncio.CancelledError:
        raise
    except Exception as exc:                         # noqa: BLE001
        _log_error(logger, f"[GROUP_SLOWMODE] خطا در سکوتِ اسلومود "
                           f"chat={chat_id} user={uid}: {exc!r}")
        return False


async def _unmute_user(bot, chat_id, uid, sender=None, chat=None,
                       logger=None) -> bool:
    for attempt in range(_UNMUTE_ATTEMPTS):
        try:
            ok = await _actions(bot).unmute_user(
                chat_id, int(uid), user=sender, chat=chat)
            if ok:
                return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:                     # noqa: BLE001
            _log_error(logger, f"[GROUP_SLOWMODE] خطا در رفع سکوتِ اسلومود "
                               f"chat={chat_id} user={uid}: {exc!r}")
        if attempt < _UNMUTE_ATTEMPTS - 1:
            await asyncio.sleep(_UNMUTE_RETRY_DELAY)
    return False


async def _delete_message(bot, event, chat_id, logger=None) -> bool:
    delete = getattr(event, "delete", None)
    if callable(delete):
        try:
            await delete()
            return True
        except Exception as exc:                     # noqa: BLE001
            _log_error(logger, f"[GROUP_SLOWMODE] حذفِ پیامِ زودهنگام ناموفق "
                               f"chat={chat_id}: {exc!r}")
            return False
    client = getattr(bot, "client", None)
    msg = getattr(event, "message", None)
    msg_id = getattr(msg, "id", None)
    if client is not None and msg_id is not None \
            and hasattr(client, "delete_messages"):
        try:
            await client.delete_messages(peers.group_peer(bot, chat_id),
                                         [msg_id])
            return True
        except Exception as exc:                     # noqa: BLE001
            _log_error(logger, f"[GROUP_SLOWMODE] حذفِ پیامِ زودهنگام ناموفق "
                               f"chat={chat_id} msg={msg_id}: {exc!r}")
    return False


async def _send_warning(bot, chat_id, label, seconds, logger=None, *,
                        sender=None, user_id=None) -> None:
    text, entities = texts.group_slowmode_warning(user=label,
                                                  seconds=int(seconds))
    entities = list(entities)
    # کاربرِ بدونِ یوزرنیم: نامِ نمایشی‌اش منشنِ کلیکی می‌شود (کلیک ⇒ پروفایل).
    if user_id is not None and not str(label).startswith("@"):
        ent = await peers.mention_name_entity(
            bot, text, label, user_id, sender,
            start=max(0, text.find("کاربر")))
        if ent is not None:
            entities.append(ent)
    client = getattr(bot, "client", None)
    if client is None or not hasattr(client, "send_message"):
        return
    peer = peers.group_peer(bot, chat_id)
    try:
        await call(
            lambda: client.send_message(peer, text,
                                        formatting_entities=entities),
            logger=logger, timeout=15.0, max_retry=1,
            what=f"GROUP_SLOWMODE WARN chat={chat_id}")
    except asyncio.CancelledError:
        raise
    except Exception as exc:                         # noqa: BLE001
        _log_error(logger, f"[GROUP_SLOWMODE] ارسالِ هشدار ناموفق "
                           f"chat={chat_id}: {exc!r}")


def _spawn_warning(bot, chat_id, label, seconds, logger=None, *,
                   sender=None, user_id=None):
    try:
        task = asyncio.create_task(
            _send_warning(bot, chat_id, label, seconds, logger,
                          sender=sender, user_id=user_id))
    except RuntimeError:
        return
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


# ---------------------------------------------------------------------------
#  چرخهٔ سکوت: سکوت ← هشدارِ یک‌باره ← خواب تا موعد ← رفع سکوت
# ---------------------------------------------------------------------------
async def _finish_cycle(bot, chat_id, uid, cycle, *, sender=None, chat=None,
                        logger=None) -> bool:
    """رفعِ سکوتِ چرخهٔ جاری؛ فقط اگر هنوز مالِ همین چرخه/فعال‌سازی باشد."""
    _ensure_loaded()
    gkey = storage.group_key(chat_id)
    ukey = peers.user_key(uid)
    with _STATE_LOCK:
        rec = _USERS.get(gkey, {}).get(ukey)
        if rec is None or int(rec.get("cycle") or 0) != int(cycle) \
                or rec.get("unmute_at") is None:
            return False
        if gkey not in _INTERVALS:
            return False
    # سکوتِ مستقل (دستی/بن/محدودیت پیام) مالِ سیستمِ خودش است؛ بازش نکن.
    if _independent_restriction(bot, chat_id, int(uid)):
        with _STATE_LOCK:
            rec = _USERS.get(gkey, {}).get(ukey)
            if rec is not None and int(rec.get("cycle") or 0) == int(cycle):
                rec["unmute_at"] = None
                rec["muted"] = False
                _persist_locked()
        _log_info(logger, f"[GROUP_SLOWMODE] رفع سکوت رد شد (سکوتِ مستقل) "
                          f"chat={chat_id} user={uid}")
        return False
    ok = await _unmute_user(bot, chat_id, int(uid), sender=sender, chat=chat,
                            logger=logger)
    with _STATE_LOCK:
        rec = _USERS.get(gkey, {}).get(ukey)
        if rec is not None and int(rec.get("cycle") or 0) == int(cycle):
            rec["unmute_at"] = None
            rec["muted"] = False
            _persist_locked()
    if ok:
        _log_info(logger, f"[GROUP_SLOWMODE] آزاد شد chat={chat_id} "
                          f"user={uid} cycle={cycle}")
    else:
        # آخرین تلاش هم نشد؛ مدتِ سروریِ سکوت (duration) پس از فاصله
        # خودش کاربر را آزاد می‌کند و چرخهٔ بعدی پیامِ تازه می‌سازد.
        _log_error(logger, f"[GROUP_SLOWMODE] رفع سکوت ناموفق بود "
                           f"chat={chat_id} user={uid}")
    return bool(ok)


async def _sleep_until_changed(chat_id, uid, cycle, unmute_at) -> None:
    """خوابِ برش‌برش تا موعدِ *فعلیِ* چرخه؛ اگر موعد عقب/جلو افتاد یا
    چرخه با تنظیم/لغوِ تازه عوض شد، زود بیدار شو (وضعیت هر برش خوانده
    می‌شود، نه اسنپ‌شاتِ اول)."""
    gkey = storage.group_key(chat_id)
    ukey = peers.user_key(uid)
    target = float(unmute_at)
    while True:
        with _STATE_LOCK:
            rec = _USERS.get(gkey, {}).get(ukey)
            if rec is None or int(rec.get("cycle") or 0) != int(cycle) \
                    or rec.get("unmute_at") is None:
                return
            target = float(rec["unmute_at"])
        remaining = target - time.time()
        if remaining <= 0:
            return
        await asyncio.sleep(min(remaining, 0.25))


async def _cycle_main(bot, chat_id, uid, cycle, seconds, sender, chat,
                      should_warn, label, logger=None) -> None:
    gkey = storage.group_key(chat_id)
    ukey = peers.user_key(uid)
    try:
        ok = await _mute_user(bot, chat_id, uid, seconds, sender=sender,
                              chat=chat, logger=logger)
        unmute_at = None
        with _STATE_LOCK:
            rec = _USERS.get(gkey, {}).get(ukey)
            if rec is not None and int(rec.get("cycle") or 0) == int(cycle):
                unmute_at = rec.get("unmute_at")
                if ok:
                    rec["muted"] = True
                    _persist_locked()
        if unmute_at is None:
            # چرخه در همین فاصله با تنظیم/لغوِ تازه عوض شده؛ کاری نکن
            # (رفعِ سکوتِ چرخهٔ قبلی با همان تنظیم/لغو انجام شده است).
            return
        if should_warn:
            await _send_warning(bot, chat_id, label, seconds, logger,
                                sender=sender, user_id=uid)
        await _sleep_until_changed(chat_id, uid, cycle, unmute_at)
        await _finish_cycle(bot, chat_id, uid, cycle, sender=sender,
                            chat=chat, logger=logger)
    finally:
        with _STATE_LOCK:
            current = _TASKS.get((gkey, ukey))
            if current is asyncio.current_task():
                _TASKS.pop((gkey, ukey), None)


async def _resume_main(bot, chat_id, uid, cycle, unmute_at, logger=None):
    """ادامهٔ چرخهٔ ذخیره‌شده پس از ری‌استارت: فقط رفعِ سکوت در موعد."""
    gkey = storage.group_key(chat_id)
    ukey = peers.user_key(uid)
    try:
        await _sleep_until_changed(chat_id, uid, cycle, unmute_at)
        sender = _resolve_user(bot, int(uid))
        await _finish_cycle(bot, chat_id, uid, cycle, sender=sender,
                            logger=logger)
    finally:
        with _STATE_LOCK:
            current = _TASKS.get((gkey, ukey))
            if current is asyncio.current_task():
                _TASKS.pop((gkey, ukey), None)


def _spawn_cycle(bot, chat_id, uid, cycle, seconds, sender, chat,
                 should_warn, label, logger=None):
    key = (storage.group_key(chat_id), peers.user_key(uid))
    old = _TASKS.get(key)
    if old is not None and not old.done():
        old.cancel()
    try:
        task = asyncio.create_task(
            _cycle_main(bot, chat_id, uid, cycle, seconds, sender, chat,
                        should_warn, label, logger))
    except RuntimeError:
        return None
    _TASKS[key] = task
    return task


async def wait_idle(timeout: float = 10.0) -> None:
    """صبر تا همهٔ تسک‌های چرخه/هشدارِ جاری تمام شوند (تست)."""
    with _STATE_LOCK:
        tasks = [t for t in list(_TASKS.values()) + list(_BG_TASKS)
                 if not t.done()]
    if not tasks:
        return
    await asyncio.wait_for(
        asyncio.gather(*tasks, return_exceptions=True), timeout=timeout)


async def _cancel_group_tasks(chat_id, logger=None) -> list:
    """لغو و انتظارِ تسک‌های چرخهٔ یک گروه؛ فهرستِ کاربرانِ چرخه‌دار را بده."""
    gkey = storage.group_key(chat_id)
    with _STATE_LOCK:
        affected = [
            int(u) for u, r in _USERS.get(gkey, {}).items()
            if r.get("unmute_at") is not None
        ]
        keys = [k for k in _TASKS if k[0] == gkey]
        tasks = [_TASKS.pop(k) for k in keys]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return affected


async def _unmute_affected(bot, chat_id, uids, logger=None) -> None:
    for uid in uids:
        if _independent_restriction(bot, chat_id, int(uid)):
            continue
        sender = _resolve_user(bot, int(uid))
        await _unmute_user(bot, chat_id, int(uid), sender=sender,
                           logger=logger)


# ---------------------------------------------------------------------------
#  تنظیم / لغوِ محدودیتِ گروه
# ---------------------------------------------------------------------------
async def set_interval(bot, chat_id, seconds, *, actor_id=None,
                       logger=None) -> float:
    """فعال‌سازی/تغییرِ فاصلهٔ اسلومود؛ چرخه‌ها و هشدارهای قبلی ریست می‌شوند."""
    global _BOT
    try:
        value = float(seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_interval") from exc
    if value <= 0:
        raise ValueError("invalid_interval")
    if value.is_integer():
        value = int(value)
    _BOT = bot
    _ensure_loaded()
    affected = await _cancel_group_tasks(chat_id, logger)
    await _unmute_affected(bot, chat_id, affected, logger)
    gkey = storage.group_key(chat_id)
    with _STATE_LOCK:
        _INTERVALS[gkey] = value
        _META[gkey] = {"set_by": peers.user_key(actor_id)
                       if actor_id is not None else None,
                       "set_at": time.time()}
        _WARNED[gkey] = set()
        _USERS[gkey] = {}
        _persist_locked()
    _log_info(logger, f"[GROUP_SLOWMODE] تنظیم شد chat={chat_id} "
                      f"seconds={value} by={actor_id}")
    return value


async def cancel_interval(bot, chat_id, *, actor_id=None,
                          logger=None) -> bool:
    """لغوِ اسلومودِ گروه؛ کاربرانِ در چرخه آزاد می‌شوند. ``False`` یعنی نبود."""
    global _BOT
    _BOT = bot
    _ensure_loaded()
    gkey = storage.group_key(chat_id)
    with _STATE_LOCK:
        was_active = gkey in _INTERVALS
    if not was_active:
        return False
    affected = await _cancel_group_tasks(chat_id, logger)
    with _STATE_LOCK:
        _INTERVALS.pop(gkey, None)
        _META.pop(gkey, None)
        _WARNED.pop(gkey, None)
        _USERS.pop(gkey, None)
        _persist_locked()
    await _unmute_affected(bot, chat_id, affected, logger)
    _log_info(logger, f"[GROUP_SLOWMODE] لغو شد chat={chat_id} by={actor_id}")
    return True


# ---------------------------------------------------------------------------
#  مشاهدهٔ پیام (مسیرِ گرم)
# ---------------------------------------------------------------------------
def _is_service_event(event) -> bool:
    msg = getattr(event, "message", None)
    if msg is None:
        return True
    if getattr(msg, "action", None) is not None:
        return True
    if "Service" in type(msg).__name__:
        return True
    return not hasattr(msg, "message")


async def observe_message(bot, event, chat_id, user_id, *, sender=None,
                          chat=None, is_edit: bool = False,
                          logger=None) -> bool:
    """بررسیِ پیامِ تازه در گروهِ دارای اسلومود.

    خروجی ``True`` یعنی پیام زودهنگام بود و حذف شد (مصرف‌شده)؛ پیامِ مجاز
    ``False`` می‌دهد و چرخهٔ سکوتش در پس‌زمینه شروع می‌شود.
    """
    if chat_id is None or user_id is None or is_edit:
        return False
    if getattr(event, "is_private", False) or _is_service_event(event):
        return False
    seconds = interval_for(chat_id)
    if seconds is None:
        return False
    global _BOT
    _BOT = bot
    uid = peers.user_identifier(user_id)
    if uid is None or int(uid) <= 0:
        return False
    uid = int(uid)
    if sender is not None and _is_invalid_sender(sender):
        return False
    if _is_exempt(bot, chat_id, uid, sender):
        return False
    if _independent_restriction(bot, chat_id, uid):
        return False

    gkey = storage.group_key(chat_id)
    ukey = peers.user_key(uid)
    now = time.time()
    label = format_user(sender, fallback="کاربر") if sender is not None \
        else "کاربر"

    with _STATE_LOCK:
        rec = _USERS.setdefault(gkey, {}).setdefault(ukey, {
            "last_at": 0.0, "cycle": 0, "unmute_at": None, "muted": False,
        })
        last_at = float(rec.get("last_at") or 0.0)
        too_fast = bool(last_at > 0 and (now - last_at) < float(seconds))
        if too_fast:
            should_warn = ukey not in _WARNED.setdefault(gkey, set())
            if should_warn:
                _WARNED[gkey].add(ukey)
                _persist_locked()
            cycle = int(rec.get("cycle") or 0)
        else:
            cycle = int(rec.get("cycle") or 0) + 1
            rec["last_at"] = now
            rec["cycle"] = cycle
            rec["unmute_at"] = now + float(seconds)
            rec["muted"] = False
            should_warn = ukey not in _WARNED.setdefault(gkey, set())
            if should_warn:
                _WARNED[gkey].add(ukey)
            _persist_locked()

    if too_fast:
        await _delete_message(bot, event, chat_id, logger)
        if should_warn:
            _spawn_warning(bot, chat_id, label, seconds, logger,
                           sender=sender, user_id=uid)
        _log_info(logger, f"[GROUP_SLOWMODE] پیامِ زودهنگام حذف شد "
                          f"chat={chat_id} user={uid}")
        return True

    if sender is not None:
        try:
            message_limit.remember_user_entity(bot, sender)
        except Exception:                            # noqa: BLE001
            pass
    _spawn_cycle(bot, chat_id, uid, cycle, seconds, sender, chat,
                 should_warn, label, logger)
    return False


# ---------------------------------------------------------------------------
#  بازیابی پس از ری‌استارت
# ---------------------------------------------------------------------------
def recover(bot, logger=None) -> dict:
    """ازسرگیریِ رفعِ سکوتِ چرخه‌های ذخیره‌شده بر اساسِ ``unmute_at``."""
    global _BOT
    _BOT = bot
    _ensure_loaded(force=True)
    resumed = 0
    groups = 0
    pending: list = []
    with _STATE_LOCK:
        groups = len(_INTERVALS)
        for gkey in list(_INTERVALS):
            for ukey, rec in list(_USERS.get(gkey, {}).items()):
                if rec.get("unmute_at") is not None:
                    pending.append((gkey, ukey, dict(rec)))
    try:
        asyncio.get_running_loop()
        has_loop = True
    except RuntimeError:
        has_loop = False
    if has_loop:
        for gkey, ukey, rec in pending:
            try:
                chat_id = int(gkey)
            except (TypeError, ValueError):
                chat_id = gkey
            uid = int(ukey)
            key = (gkey, ukey)
            old = _TASKS.get(key)
            if old is not None and not old.done():
                old.cancel()
            task = asyncio.create_task(_resume_main(
                bot, chat_id, uid, int(rec.get("cycle") or 0),
                float(rec["unmute_at"]), logger))
            _TASKS[key] = task
            resumed += 1
    if groups or pending:
        _log_info(logger, f"[GROUP_SLOWMODE] بازیابی: groups={groups} "
                          f"pending_cycles={len(pending)} resumed={resumed}")
    return {"groups": groups, "pending_cycles": len(pending),
            "resumed": resumed}


def reset_all() -> None:
    """پاک‌سازیِ کاملِ دیسک + حافظه (تست). تسک‌ها را لغو می‌کند."""
    reset_runtime_caches()
    storage.GROUP_SLOWMODE_STORAGE.reset()
