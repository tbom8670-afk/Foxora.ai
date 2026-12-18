"""انتقال مالک ثبت‌شدهٔ گروه، مستقل از مالک سراسری.

سهمیهٔ هر شناسه در هر گروه مستقل و ماندگار است: هر کاربر در هر گروه
فقط یک بار می‌تواند مالکیت را انتقال دهد. مالک ثبت‌شدهٔ فعلی می‌تواند داوطلبانه آن را
به مالک قبلی یا هر کاربر دیگری منتقل کند؛ هیچ فرمانِ بازپس‌گیری وجود ندارد.
روندهای در انتظار کوتاه‌مدت‌اند و با ری‌استارت پاک می‌شوند.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import date

from modules.atomic_write import write_json
from modules.group_storage import get_group_owner, set_group_owner
from modules import support_access
from modules.runtime_paths import runtime_config_file

try:
    from splusthon.tl.types import MessageEntityBold, MessageEntityBlockquote
except ImportError:  # تست‌های سبک که کتابخانهٔ سروش‌پلاس نصب نیست
    class MessageEntityBold:  # type: ignore[no-redef]
        def __init__(self, offset=0, length=0):
            self.offset, self.length = offset, length

    class MessageEntityBlockquote:  # type: ignore[no-redef]
        def __init__(self, offset=0, length=0):
            self.offset, self.length = offset, length


TRANSFER_COMMAND = "انتقال مالکیت"
CONFIRM = "تایید"
CANCEL = "انصراف"
SESSION_TTL = 300
DATA_FILE = runtime_config_file("registered_owner_transfers.json")
_LOCK = threading.RLock()
_PENDING: dict[tuple[str, str], dict] = {}


def _u16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _load():
    try:
        raw_text = DATA_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"users": {}, "groups": {}}
    except OSError as error:
        raise RuntimeError("ownership-transfer quota store is unreadable") from error
    try:
        raw = json.loads(raw_text)
    except (ValueError, TypeError) as error:
        # Fail closed: corruption must never silently reset lifetime limits.
        raise RuntimeError("ownership-transfer quota store is corrupt") from error
    if not isinstance(raw, dict):
        raise RuntimeError("ownership-transfer quota store has invalid shape")
    raw.setdefault("users", {})
    raw.setdefault("groups", {})
    return raw


def _save(data):
    write_json(DATA_FILE, data, indent=2)


def _user_row(data, chat_id, user_id):
    """سهمیهٔ کاربر در همین گروه؛ بازیابی نسخهٔ قدیمی از تاریخچهٔ گروه.

    users قدیمی عمداً دست‌نخورده می‌ماند، ولی دیگر منبع سهمیه نیست.
    سهمیهٔ سراسری را نمی‌توان به همهٔ گروه‌ها نسبت داد.
    """
    group_key = str(chat_id)
    user_key = str(int(user_id))
    groups = data.setdefault("group_users", {})
    users = groups.setdefault(group_key, {})
    if user_key not in users:
        history = data["groups"].get(group_key, [])
        transfers = sum(
            1 for entry in history
            if entry.get("type") == "transfer"
            and str(entry.get("from")) == user_key
        )
        users[user_key] = {"transfers": transfers}
    return users[user_key]


def _key(chat_id, user_id):
    return str(chat_id), str(user_id)


def _jalali_today():
    gy, gm, gd = date.today().year, date.today().month, date.today().day
    g_days = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    gy2 = gy + 1 if gm > 2 else gy
    days = (355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100
            + (gy2 + 399) // 400 + gd + g_days[gm - 1])
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return f"{jy}/{jm}/{jd}"


def guide_payload():
    title = "⚠️ انتقال مالکیت ربات"
    body = (
        "شما در هر گروه فقط یک بار میتوانید مالکیت رو انتقال بدهید و\n"
        "مالک ثبت شده جدید هم در همین گروه فقط یک بار میتواند انتقال بدهد\n"
        "اگر بخواهد میتواند مالکیت را دوباره به شما برگرداند\n"
        "بعد از انتقال تمام دستورات مالکیتی از دسترس شما\n"
        "خارج میشود آیا برای ادامه تایید میکنید ؟"
    )
    choices = "• تایید\n• انصراف"
    text = f"{title}\n\n{body}\n\n{choices}"
    body_start = _u16(title + "\n\n")
    return text, [
        MessageEntityBold(offset=0, length=_u16(title)),
        MessageEntityBlockquote(offset=0, length=_u16(title)),
        MessageEntityBold(offset=body_start, length=_u16(body)),
    ]


def username_prompt_payload():
    first = "یوزنیم فرد مورد نظر برای انتقال مالکیت رو ارسال کنید"
    second = "به این صورت <<< @osine1"
    text = first + "\n" + second
    example_prefix = "به این صورت <<< "
    return text, [
        MessageEntityBold(offset=0, length=_u16(first)),
        MessageEntityBold(offset=_u16(first + "\n"), length=_u16(example_prefix)),
        # یوزرنیم نمونه طبق تصویر plain/آبی می‌ماند.
    ]


def _finished_payload(target_username):
    title = "✅ انتقال مالکیت انجام شد"
    body = (
        f"مالک جدید ربات : {target_username}\n"
        f"تاریخ انتقال : {_jalali_today()}\n"
        "از این پس مسئولیت ربات بر عهده شماست هر اتفاقی\n"
        "یا رعایت نکردن قوانین و یا خسارت زدن به ربات با\n"
        "شماست و باید پاسخگو باشید\n\n"
        "🔺 کانال ما : @ai_fox\n"
        "🔺 کانال راهنما 1 : @plunfox\n"
        "🔺 کانال راهنما 2 : @plunfox2"
    )
    text = title + "\n\n" + body
    body_offset = _u16(title + "\n\n")
    entities = [
        MessageEntityBold(offset=0, length=_u16(title)),
        MessageEntityBlockquote(offset=0, length=_u16(title)),
    ]
    # کل بدنه بولد است به‌جز نام کانال‌ها (و شمارهٔ آن‌ها) که در تصویر plain هستند.
    plain_labels = ("کانال ما :", "کانال راهنما 1 :", "کانال راهنما 2 :")
    spans = []
    cursor = 0
    while cursor < len(body):
        next_match = None
        for label in plain_labels:
            idx = body.find(label, cursor)
            if idx >= 0 and (next_match is None or idx < next_match[0]):
                next_match = (idx, label)
        if next_match is None:
            break
        idx, label = next_match
        if idx > cursor:
            spans.append((cursor, idx))
        cursor = idx + len(label)
    if cursor < len(body):
        spans.append((cursor, len(body)))
    for start, end in spans:
        if end > start:
            entities.append(MessageEntityBold(
                offset=body_offset + _u16(body[:start]),
                length=_u16(body[start:end]),
            ))
    return text, entities


def _send(event, text, entities):
    return event.reply(text, formatting_entities=entities)


def _reply(event, text, *, bold=False):
    entities = [MessageEntityBold(offset=0, length=_u16(text))] if bold else None
    if entities:
        return event.reply(text, formatting_entities=entities)
    return event.reply(text)


def _session(chat_id, user_id):
    key = _key(chat_id, user_id)
    row = _PENDING.get(key)
    if row and row["expires"] <= time.monotonic():
        _PENDING.pop(key, None)
        return None
    return row


def is_awaiting(chat_id, user_id):
    return _session(chat_id, user_id) is not None


def _begin(chat_id, user_id, stage):
    _PENDING[_key(chat_id, user_id)] = {
        "stage": stage,
        "expires": time.monotonic() + SESSION_TTL,
    }


def _remaining_transfer(chat_id, user_id):
    with _LOCK:
        row = _user_row(_load(), chat_id, user_id)
        return row.get("transfers", 0) < 1


def _commit_transfer(chat_id, old_owner, target_id):
    """سهمیه را ماندگار ثبت کند و فقط owner_id گروه را تغییر دهد."""
    with _LOCK:
        data = _load()
        if support_access.is_support(old_owner):
            return False, "support_cannot_change_owner"
        old_row = _user_row(data, chat_id, old_owner)
        _user_row(data, chat_id, target_id)
        if str(get_group_owner(chat_id)) != str(old_owner):
            return False, "owner_changed"
        if old_row["transfers"] >= 1:
            return False, "limit"
        old_row["transfers"] += 1
        data["groups"].setdefault(str(chat_id), []).append({
            "from": str(old_owner), "to": str(target_id),
            "type": "transfer", "date": _jalali_today(),
        })
        _save(data)
        set_group_owner(chat_id, target_id)
        return True, "ok"


def _normalize_target(raw):
    value = str(raw or "").strip()
    if value.startswith("@"):
        value = value[1:]
    if value.isdecimal():
        return int(value)
    if not re.fullmatch(r"[A-Za-z0-9_]{3,64}", value):
        return None
    return value


async def _resolve_target(bot, raw):
    value = _normalize_target(raw)
    if value is None:
        return None
    try:
        target = await bot.client.get_entity(value)
        target_id = getattr(target, "id", None)
        if target_id is None or int(target_id) <= 0:
            return None
        return target
    except Exception:
        return None


async def handle(bot, event, chat_id, user_id, text):
    """پیام انتقال/تأیید/انصراف/شناسه را مصرف می‌کند؛ خارج از روند False."""
    if getattr(event, "is_private", False) or not chat_id or not user_id:
        return False
    clean = " ".join(str(text or "").replace("\u200c", " ").split())
    current_owner = get_group_owner(chat_id)
    session = _session(chat_id, user_id)

    if support_access.is_support_group_owner(chat_id, user_id):
        if clean == TRANSFER_COMMAND or session is not None:
            _PENDING.pop(_key(chat_id, user_id), None)
            await _reply(event, "شناسهٔ مالک ثبت‌شده فقط از مسیر مالک سراسری تغییر می‌کند.")
            return True

    if clean == TRANSFER_COMMAND:
        _PENDING.pop(_key(chat_id, user_id), None)
        if current_owner is None or str(current_owner) != str(user_id):
            await _reply(event, "فقط مالک ثبت‌شدهٔ همین گروه می‌تواند انتقال مالکیت را انجام دهد.")
            return True
        if not _remaining_transfer(chat_id, user_id):
            await _reply(event, "سهمیهٔ انتقال مالکیت شما در این گروه قبلاً استفاده شده است.")
            return True
        payload, entities = guide_payload()
        await _send(event, payload, entities)
        _begin(chat_id, user_id, "transfer_confirm")
        return True

    if session is None:
        return False
    if clean == CANCEL:
        _PENDING.pop(_key(chat_id, user_id), None)
        await _reply(event, "عملیات مالکیت لغو شد.")
        return True
    if session["stage"] == "transfer_confirm":
        if clean != CONFIRM:
            return False
        if current_owner is None or str(current_owner) != str(user_id):
            _PENDING.pop(_key(chat_id, user_id), None)
            await _reply(event, "شما دیگر مالک ثبت‌شدهٔ این گروه نیستید؛ عملیات لغو شد.")
            return True
        prompt, entities = username_prompt_payload()
        _begin(chat_id, user_id, "target")
        await _send(event, prompt, entities)
        return True
    if session["stage"] == "target":
        _PENDING.pop(_key(chat_id, user_id), None)
        if current_owner is None or str(current_owner) != str(user_id):
            await _reply(event, "شما دیگر مالک ثبت‌شدهٔ این گروه نیستید؛ انتقال لغو شد.")
            return True
        target = await _resolve_target(bot, clean)
        if target is None:
            await _reply(event, "یوزرنیم یا شناسهٔ عددی پیدا نشد؛ عملیات لغو شد.")
            return True
        target_id = int(target.id)
        if target_id == int(user_id):
            await _reply(event, "نمی‌توانید مالکیت را به خودتان منتقل کنید.")
            return True
        ok, _reason = _commit_transfer(chat_id, user_id, target_id)
        if not ok:
            if _reason == "owner_changed":
                await _reply(event, "مالک ثبت‌شدهٔ گروه در این فاصله تغییر کرده؛ انتقال انجام نشد.")
            else:
                await _reply(event, "سهمیهٔ انتقال مالکیت شما در این گروه قبلاً استفاده شده است.")
            return True
        target_username = getattr(target, "username", None)
        target_label = ("@" + str(target_username).lstrip("@")
                        if target_username else str(target_id))
        payload, entities = _finished_payload(target_label)
        await _send(event, payload, entities)
        return True
    return False
