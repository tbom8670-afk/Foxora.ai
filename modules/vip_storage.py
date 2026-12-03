"""ذخیرهٔ کاربران vip به تفکیک گروه (ID-based، الگوی admin_storage)."""
import json

from modules.runtime_paths import runtime_config_file
from modules.atomic_write import write_json
from modules.group_id import CHANNEL_ID_OFFSET, normalize_group_id

FILE = runtime_config_file("vip_users.json")

_cache = None
_cache_mtime = None


def _load():
    global _cache, _cache_mtime
    try:
        mtime = FILE.stat().st_mtime_ns
    except OSError:
        mtime = None
    if _cache is not None and mtime == _cache_mtime:
        return _cache
    if mtime is None:
        _cache = {}
    else:
        try:
            _cache = json.loads(FILE.read_text(encoding="utf-8"))
        except Exception:
            _cache = {}
    _cache_mtime = mtime
    return _cache


def _save(data):
    global _cache, _cache_mtime
    write_json(FILE, data, indent=2)
    _cache = data
    _cache_mtime = FILE.stat().st_mtime_ns


def _group_keys(group_id):
    """همهٔ شکل‌های ممکنِ کلیدِ همین گروه (بدونِ ساختن رکورد تازه).

    یک گروه در طول عمرش با دو شکل دیده می‌شود: ``-1001234567890`` و
    ``-1234567890`` (و در بعضی مسیرها بدونِ منفی). قبلاً رکورد با یک شکل
    نوشته می‌شد و لیست با شکلِ دیگر خوانده می‌شد و نتیجه، «لیست خالی» یا
    «vip ثبت شد ولی اعمال نشد» بود — بی‌صدا و فقط در همان گروه.
    """
    keys = [str(normalize_group_id(group_id)), str(group_id)]
    try:
        value = int(group_id)
        magnitude = abs(value)
        keys.append(str(magnitude))
        keys.append(str(-magnitude))
        if magnitude >= CHANNEL_ID_OFFSET:
            short = magnitude - CHANNEL_ID_OFFSET
            keys.extend([str(short), str(-short)])
        else:
            keys.extend([
                str(magnitude + CHANNEL_ID_OFFSET),
                str(-(magnitude + CHANNEL_ID_OFFSET)),
            ])
    except (TypeError, ValueError):
        pass
    return tuple(dict.fromkeys(keys))


def _canonical_key(data, group_id):
    """کلیدِ موجودِ همین گروه در فایل، وگرنه کلیدِ متعارف."""
    for key in _group_keys(group_id):
        if key in data:
            return key
    return str(normalize_group_id(group_id))


def add_vip(group_id, user_id, name=None, username=None):
    """ثبت vip؛ False اگر قبلاً vip باشد.

    ``name``/``username`` عکسِ فوریِ همان لحظه است تا نمایشِ لیست به
    ``get_entity`` وابسته نباشد (بدونِ آن، خطِ کاربر «خالی» می‌شد).
    """
    data = _load()
    g = _canonical_key(data, group_id)
    ids = data.get(g)
    if not isinstance(ids, list):
        ids = []
    uid = str(user_id)
    existing = uid in ids
    if not existing:
        ids.append(uid)
        data[g] = ids
    _remember_meta(data, g, uid, name, username)
    _save(data)
    return not existing


def remove_vip(group_id, user_id):
    """لغو vip؛ False اگر vip نباشد."""
    data = _load()
    g = _canonical_key(data, group_id)
    ids = data.get(g)
    if not isinstance(ids, list):
        return False
    uid = str(user_id)
    if uid not in ids:
        return False
    ids.remove(uid)
    data[g] = ids
    _save(data)
    return True


def is_vip(group_id, user_id):
    try:
        data = _load()
        ids = data.get(_canonical_key(data, group_id))
        return isinstance(ids, list) and str(user_id) in ids
    except Exception:
        return False


def list_vips(group_id):
    data = _load()
    ids = data.get(_canonical_key(data, group_id))
    if not isinstance(ids, list):
        return []
    return [i for i in ids if isinstance(i, str) and i]

# ──────────────────────────────────────────────────────────────────────────
# 👤 نامِ نمایشی کنارِ شناسه — رفعِ «لیست vip با کادرِ خالی»
#
# ریشهٔ باگ: رکورد فقط ``str(user_id)`` را ذخیره می‌کرد و نمایشِ لیست برای هر
# نفر یک ``get_entity`` می‌زد. برای کاربری که در کشِ session نبود،
# ``get_entity`` شیئی با ``first_name=None`` برمی‌گرداند (نه استثنا)، پس خط
# به ``「」`` خالی تبدیل می‌شد — بی‌صدا و فقط در بعضی گروه‌ها/لحظه‌ها.
#
# راه‌حل: همان لحظهٔ ثبت vip یک **عکسِ فوری** از نام/یوزرنیم ذخیره می‌شود
# (همان الگوی ``admin_storage.remember_name`` که «لیست ادمین» را سالم نگه
# داشته). قالبِ فایلِ قدیمی (لیست رشته‌ها) دست‌نخورده می‌ماند؛ فقط رکورد
# روی‌نوشته می‌شود به دیکشنری تا سازگاری کامل حفظ شود.
# ──────────────────────────────────────────────────────────────────────────
META_KEY = "_meta"
MAX_META_PER_GROUP = 2000
MAX_GROUPS = 1000


def normalize_name(value):
    """نام نمایشی را یک‌خطی و تمیز می‌کند."""
    return " ".join(str(value or "").replace("\n", " ").replace("\r", " ").split())


def normalize_username(value):
    """یوزرنیم را بدون @ و فاصله برمی‌گرداند."""
    return str(value or "").strip().lstrip("@").strip()


def _remember_meta(data, group_key, user_id, name=None, username=None):
    """نام/یوزرنیمِ کاربر را در حافظهٔ فایل نگه می‌دارد (بدون RPC)."""
    name, username = normalize_name(name), normalize_username(username)
    if not name and not username:
        return False
    meta = data.get(META_KEY)
    if not isinstance(meta, dict):
        meta = {}
        data[META_KEY] = meta
    group_meta = meta.get(group_key)
    if not isinstance(group_meta, dict):
        group_meta = {}
        meta[group_key] = group_meta
    uid = str(user_id)
    previous = group_meta.get(uid) or {}
    record = {
        "name": name or previous.get("name") or "",
        "username": username or previous.get("username") or "",
    }
    if record == previous:
        return False
    group_meta[uid] = record
    # سقف‌گذاری: هر گروه و کل فایل نباید بی‌نهایت رشد کند.
    while len(group_meta) > MAX_META_PER_GROUP:
        group_meta.pop(next(iter(group_meta)), None)
    while len(meta) > MAX_GROUPS:
        meta.pop(next(iter(meta)), None)
    return True


def remember_user(group_id, user_id, name=None, username=None):
    """نامِ نمایشی/یوزرنیم را برای کاربرِ vip ذخیره می‌کند (idempotent)."""
    try:
        data = _load()
        g = _canonical_key(data, group_id)
        if not _remember_meta(data, g, user_id, name, username):
            return False
        _save(data)
        return True
    except Exception:
        return False


def describe_vip(group_id, user_id):
    """``(name, username)`` ذخیره‌شده برای یک vip (یا ``("", "")``)."""
    try:
        data = _load()
        meta = data.get(META_KEY)
        if not isinstance(meta, dict):
            return "", ""
        record = (meta.get(_canonical_key(data, group_id)) or {}).get(str(user_id))
        if not isinstance(record, dict):
            return "", ""
        return record.get("name") or "", record.get("username") or ""
    except Exception:
        return "", ""


def display_entries(group_id):
    """لیستِ ``(user_id, name, username)`` برای نمایشِ «لیست vip».

    خروجی هرگز ``None``/شکلِ ناخواسته ندارد؛ برای هر عضو همیشه یک رکورد
    برمی‌گردد تا نمایش‌دهنده مجبور نباشد به ``get_entity`` وابسته شود.
    """
    try:
        data = _load()
        g = _canonical_key(data, group_id)
        ids = data.get(g)
        if not isinstance(ids, list):
            return []
        meta = (data.get(META_KEY) or {}).get(g) or {}
        entries = []
        for value in ids:
            if not isinstance(value, str) or not value:
                continue
            record = meta.get(value) or {}
            entries.append((
                value,
                record.get("name") or "",
                record.get("username") or "",
            ))
        return entries
    except Exception:
        return []
