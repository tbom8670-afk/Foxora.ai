# -*- coding: utf-8 -*-
"""🆔 موتورِ «یوزرنیم اختصاصی» — کدِ ``FOX88####`` برای کاربرانِ بدونِ یوزرنیم.

هر رکورد برای یک گروه:

``{code, name, user_id, created_by, created_at}``

کد در همان گروه یکتا است و از ایندکسِ ``by_code`` پیدا می‌شود. ذخیره‌سازی
اتمیک و کشِ mtime از ``storage.SPECIAL_USERNAME_STORAGE`` می‌آید؛ این ماژول
هیچ RPC و هیچ پیامِ ارسالی ندارد (آن‌ها در ``special_username_commands``).
"""
from __future__ import annotations

import secrets

from modules.manage_features import storage

#: پیشوندِ ثابتِ کدها (عینِ نمونه‌های کارفرما: FOX883212 و FOX889412).
CODE_PREFIX = "FOX88"


def _group(data, chat_id, *, create=False):
    groups = data.setdefault("groups", {})
    key = storage.group_key(chat_id)
    group = groups.get(key)
    if group is None:
        if not create:
            return None
        group = {"by_user": {}, "by_code": {}}
        groups[key] = group
    group.setdefault("by_user", {})
    group.setdefault("by_code", {})
    return group


def generate_code(existing) -> str:
    """کدِ یکتای تازه در همان گروه؛ اگر فضای چهاررقمی پر شد، پنج‌رقمی."""
    taken = {str(code).upper() for code in (existing or ())}
    for _ in range(200):
        code = f"{CODE_PREFIX}{secrets.randbelow(9000) + 1000}"
        if code not in taken:
            return code
    for _ in range(200):
        code = f"{CODE_PREFIX}{secrets.randbelow(90000) + 10000}"
        if code not in taken:
            return code
    raise RuntimeError("special username code space exhausted")


def entries(chat_id):
    """فهرستِ رکوردهای گروه به ترتیبِ ساخت (همان ترتیبِ نمایش در لیست)."""
    data = storage.SPECIAL_USERNAME_STORAGE.load()
    group = _group(data, chat_id)
    if not group:
        return []
    rows = list(group["by_user"].values())
    rows.sort(key=lambda row: (float(row.get("created_at") or 0),
                               str(row.get("code") or "")))
    return [dict(row) for row in rows]


def get_by_user(chat_id, user_id):
    if user_id is None:
        return None
    data = storage.SPECIAL_USERNAME_STORAGE.load()
    group = _group(data, chat_id)
    if not group:
        return None
    row = group["by_user"].get(storage.user_key(user_id))
    return dict(row) if row else None


def get_by_code(chat_id, code):
    token = str(code or "").strip().lstrip("@").upper()
    if not token:
        return None
    data = storage.SPECIAL_USERNAME_STORAGE.load()
    group = _group(data, chat_id)
    if not group:
        return None
    user_id = group["by_code"].get(token)
    if user_id is None:
        return None
    row = group["by_user"].get(storage.user_key(user_id))
    return dict(row) if row else None


def create(chat_id, user_id, *, name="", created_by=None, access_hash=None):
    """ثبتِ کدِ تازه؛ خروجی ``(entry, created)``.

    اگر کاربر از قبل کد داشته باشد ``created=False`` و همان رکورد برمی‌گردد
    (با نامِ تازه به‌روز می‌شود). ``access_hash`` اگر داده شود ذخیره می‌شود
    تا منشنِ کلیکیِ لیست بعد از ری‌استارت هم بدونِ resolve ساخته شود.
    """
    user_key = storage.user_key(user_id)

    def mutate(data):
        group = _group(data, chat_id, create=True)
        existing = group["by_user"].get(user_key)
        if existing:
            if name:
                existing["name"] = str(name)
            if access_hash is not None:
                existing["access_hash"] = access_hash
            return dict(existing), False
        code = generate_code(group["by_code"].keys())
        entry = {
            "code": code,
            "access_hash": access_hash,
            "name": str(name or ""),
            "user_id": int(user_id) if str(user_id).lstrip("-").isdigit()
                       else user_id,
            "created_by": (int(created_by)
                           if str(created_by or "").lstrip("-").isdigit()
                           else created_by),
            "created_at": storage.now(),
        }
        group["by_user"][user_key] = entry
        group["by_code"][code] = entry["user_id"]
        return dict(entry), True

    return storage.SPECIAL_USERNAME_STORAGE.update(mutate)


def remove_by_user(chat_id, user_id):
    """حذف و برگرداندنِ رکورد؛ ``None`` اگر نبود (خروجِ دوباره بی‌اثر است)."""
    if user_id is None:
        return None
    user_key = storage.user_key(user_id)

    def mutate(data):
        group = _group(data, chat_id)
        if not group:
            return None
        row = group["by_user"].pop(user_key, None)
        if row is None:
            return None
        group["by_code"].pop(str(row.get("code") or "").upper(), None)
        return dict(row)

    return storage.SPECIAL_USERNAME_STORAGE.update(mutate)


def remove_by_code(chat_id, code):
    row = get_by_code(chat_id, code)
    if row is None:
        return None
    return remove_by_user(chat_id, row.get("user_id"))


def reset_all():
    storage.SPECIAL_USERNAME_STORAGE.reset()
