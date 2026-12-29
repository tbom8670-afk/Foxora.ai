"""نامِ انتخابیِ گروه برای روباه («اسمت رو بذارم عباس»).

بچه‌ها در گروه اسمِ روباه را عوض می‌کنند و بعد همان اسم را صدا می‌زنند
(«عباس چطوری؟»). اگر این نام ذخیره نشود، روباه نمی‌فهمد مخاطبِ پیام خودش است.

قاعده‌ها
-------
* نام به‌ازای هر **گروه** ذخیره می‌شود (نه سراسری) و در ری‌استارت می‌ماند.
* نوشتن اتمیک و تکراری‌پذیر است (``storage.state_store.mutate``).
* سقفِ ۵۰۰ گروه، پاک‌سازیِ قدیمی‌ترین‌ها، و هیچ نوشتنی مسیرِ پیام را نمی‌شکند.
"""
from __future__ import annotations

import re
import time

from . import storage

MAX_GROUPS = 500
MAX_NAME_CHARS = 20

#: واژه‌هایی که «اسم» نیستند و نباید نامِ روباه شوند
STOPWORDS = frozenset({
    "رو", "را", "بذار", "بذارم", "بزار", "بزارم", "بذاریم", "کن", "کنم", "کنیم",
    "باشه", "باشی", "باشم", "شده", "شد", "شدیم", "اسم", "اسمت", "اسمتون",
    "تو", "من", "ما", "شما", "از", "الان", "دیگه", "یه", "این", "اون", "خیلی",
    "میخوام", "می‌خوام", "میخوای", "دوست", "دارم", "هستی", "هستم", "هست",
    "کنم؟", "به", "برای", "با", "چیه", "چی", "کی", "روباه", "فاکس",
})

_RENAME_TRIGGERS = (
    "اسمت رو", "اسمتو", "اسمت را", "نامت رو",
    "اسمت باشه", "اسمت بشه", "اسمت کنم", "اسمت بذارم", "اسمت بزارم",
    "میخوام اسمت", "می‌خوام اسمت",
)

_FROM_NOW = ("از الان", "از حالا", "از این به بعد")


def _gid(chat_id) -> str:
    try:
        from modules import group_id as group_id_module

        return str(group_id_module.normalize_group_id(chat_id))
    except Exception:
        return str(chat_id)


def _bucket(data: dict) -> dict:
    names = data.get("nicknames")
    if not isinstance(names, dict):
        names = {}
        data["nicknames"] = names
    return names


def _trim(names: dict) -> None:
    if len(names) <= MAX_GROUPS:
        return
    ordered = sorted(
        names.items(),
        key=lambda item: (item[1] or {}).get("set_at", 0) if isinstance(item[1], dict) else 0,
    )
    for key, _value in ordered[: len(names) - MAX_GROUPS]:
        names.pop(key, None)


def get(chat_id) -> str | None:
    """نامِ فعلیِ روباه در این گروه (یا ``None``)."""
    try:
        record = _bucket(storage.state_store.read()).get(_gid(chat_id))
    except Exception:
        return None
    if isinstance(record, dict):
        name = str(record.get("name") or "").strip()
        return name or None
    if isinstance(record, str):
        return record.strip() or None
    return None


def set(chat_id, name: str, actor_id=None) -> bool:  # noqa: A001 - API ساده
    """ثبتِ نامِ تازه برای روباه در این گروه (اتمیک، تکراری‌پذیر)."""
    clean = clean_name(name)
    if not clean:
        return False
    group = _gid(chat_id)
    stamp = int(time.time())

    def _mutate(data: dict) -> None:
        names = _bucket(data)
        names[group] = {
            "name": clean,
            "set_at": stamp,
            "by": int(actor_id) if actor_id else None,
        }
        _trim(names)

    try:
        storage.state_store.mutate(_mutate)
        return True
    except Exception:
        return False


def clear(chat_id) -> bool:
    group = _gid(chat_id)

    def _mutate(data: dict) -> None:
        _bucket(data).pop(group, None)

    try:
        storage.state_store.mutate(_mutate)
        return True
    except Exception:
        return False


_NAME_RE = re.compile(r"^[آ-یA-Za-z][آ-یA-Za-z\s]{1,19}$")


def clean_name(word: str) -> str | None:
    """نامِ قابل‌قبول: فقط حرف، ۲ تا ۲۰ نویسه، بدونِ کلمهٔ دستوری."""
    text = " ".join(str(word or "").split()).strip(" .،!؟?؛:«»\"'")
    if not text or text in STOPWORDS:
        return None
    if len(text) > MAX_NAME_CHARS:
        return None
    if not _NAME_RE.match(text):
        return None
    lowered = text.replace("‌", " ").strip()
    if lowered in STOPWORDS or lowered.split()[0] in STOPWORDS:
        return None
    return text


#: واژه‌هایی که در جملهٔ خبریِ «اسمت X» اسم نیستند
_SKIP_IN_DECLARATIVE = frozenset({
    "اسمت", "اسم", "اسمم", "اسمِ", "تو", "توی", "شما", "هست", "هستی", "است",
    "باشه", "بشه", "رو", "را", "بذار", "بذارم", "بزار", "بزارم", "کنم", "کن",
    "دقیقا", "حالا", "پس", "خب", "از", "الان", "دیگه", "میخوام", "می‌خوام",
    "و", "هم", "که", "بعد", "بعدش",
})


def detect_rename(match_text: str, tokens) -> str | None:
    """اگر پیام درخواست/اعلامِ تغییرِ نامِ روباه بود، نامِ پیشنهادی را برمی‌گرداند.

    دو شکلِ رایج در گروه‌ها پوشش داده می‌شود:

    * دستوری: «اسمت رو بذارم عباس» / «میخوام اسمت عباس باشه»
    * خبری:   «اسمت غلام» / «غلام. اسمت هست» / «از الان اسمت غلامه»
    """
    flat = str(match_text or "")
    if not flat:
        return None
    if "?" in flat or "؟" in flat:
        return None  # سؤال است، نه تغییرِ نام
    lowered = flat.replace("‌", "").lower()
    tokens_list = [str(token) for token in (tokens or ())]

    # دستوری
    if any(trigger.replace("‌", "") in lowered for trigger in _RENAME_TRIGGERS):
        for token in reversed(tokens_list):
            candidate = clean_name(token)
            if candidate:
                return candidate
        return None

    # خبری: باید «اسمت/اسم تو» در جمله باشد و هیچ واژهٔ پرسشی نباشد
    if not any(marker in lowered for marker in ("اسمت", "اسم تو", "اسمِ تو")):
        return None
    if any(word in lowered for word in ("چیه", "چیست", "کیه", "چی هس", "چی هست")):
        return None
    if len(tokens_list) > 5:
        return None
    for token in reversed(tokens_list):
        if token in _SKIP_IN_DECLARATIVE or token in STOPWORDS:
            continue
        candidate = clean_name(token)
        if candidate:
            return candidate
    return None


def confirms_rename(match_text: str, name: str | None) -> bool:
    """«پس تو از الان عباس هستی» → تأییدِ همان نامی که ثبت شده."""
    if not name:
        return False
    flat = str(match_text or "").replace("‌", "")
    if name.replace("‌", "") not in flat:
        return False
    return any(marker in flat for marker in _FROM_NOW)


def mentioned(match_text: str, name: str | None) -> bool:
    """آیا نامِ روباه در این پیام صدا زده شده است؟"""
    if not name:
        return False
    flat = " " + str(match_text or "").replace("‌", " ") + " "
    target = " " + str(name).replace("‌", " ") + " "
    return target in flat


def reset_for_tests() -> None:
    storage.state_store.reset_for_tests()
