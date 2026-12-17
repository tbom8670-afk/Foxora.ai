# -*- coding: utf-8 -*-
"""🧰 زیرساختِ مشترکِ سه بازیِ «ویرایش‌پیامی»: ذهن خوان، رمزنگار، قلبینو.

سه بازیِ جدید یک الگویِ یکسان دارند:

* همهٔ مراحل با **ویرایشِ همان یک پیام** نمایش داده می‌شوند؛ پیامِ تازه فقط
  یک بار (هنگامِ شروع) فرستاده می‌شود.
* نشست **به تفکیکِ کاربر** است: کلیدِ state ``"<chat_id>:<user_id>"``، پس
  دو کاربر در یک گروه هرکدام بازیِ خودشان را دارند و state‌ها به هم نمی‌خورند.
* state روی دیسک (``config/<name>_state.json``) ذخیره می‌شود تا بعد از
  ری‌استارت/قطعیِ اتصال از بین نرود، و با یک مهلتِ مشخص منقضی می‌شود.
* هر جایزه یک ``reference`` یکتا دارد و نشست پیش از پرداخت از state حذف
  می‌شود؛ پس یک دورِ بازی فقط یک بار پول می‌دهد (ضدِ تقلب).

این فایل هیچ منطقِ بازی ندارد؛ فقط ابزار می‌دهد. منطق هر بازی در
``mind_reader.py``، ``codebreaker.py`` و ``heartino.py`` است.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
import unicodedata
from itertools import count

from modules.runtime_paths import runtime_config_file
from modules.atomic_write import write_json

from .session_core import PERSIAN_DIGITS, normalize_text

# ---------------------------------------------------------------------------
# متن و مقایسهٔ پاسخ
# ---------------------------------------------------------------------------
_ARABIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"
_DIGIT_MAP = {ord(ch): str(i) for i, ch in enumerate(PERSIAN_DIGITS)}
_DIGIT_MAP.update({ord(ch): str(i) for i, ch in enumerate(_ARABIC_DIGITS)})

#: نویسه‌هایی که در مقایسهٔ پاسخ نادیده گرفته می‌شوند (فاصله، کاما، نقطه…).
_SEPARATORS = (" ", "\u200c", "\u200f", "\u200e", "\ufeff", "\t", "\n", "\r",
               "،", ",", ".", "؛", ";", ":", "!", "?", "؟", "*", "-", "_",
               "+", "/", "\\", "|", "«", "»", "(", ")", "[", "]", "{", "}",
               '"', "'", "`", "ـ")

_DIGITS_RE = re.compile(r"\d+")


def to_ascii_digits(value):
    """اعدادِ فارسی/عربی را به انگلیسی تبدیل می‌کند."""
    return str(value or "").translate(_DIGIT_MAP)


def strip_separators(value):
    """همهٔ جداکننده‌ها را حذف می‌کند (برای مقایسهٔ سخت‌گیرانهٔ عبارت)."""
    text = to_ascii_digits(value).lower()
    for sep in _SEPARATORS:
        text = text.replace(sep, "")
    return text


def answer_key(value):
    """کلیدِ مقایسهٔ پاسخ: بدونِ فاصله/کاما، ارقامِ یکسان، ی/کِ یکسان.

    «گرگ و میش»، «گرگ،میش» و «گرگ ومیش» همه یک کلید می‌دهند؛ «۱۲۳» و «123»
    هم همین‌طور.
    """
    text = normalize_text(value)
    return strip_separators(text)


def words_match(given, expected):
    """آیا پاسخِ کاربر با پاسخِ درست یکی است؟ (با چشم‌پوشی از فاصله/کاما)"""
    key = answer_key(given)
    if not key:
        return False
    targets = [answer_key(item) for item in _as_list(expected)]
    return key in {item for item in targets if item}


def split_numbers(value):
    """همهٔ عددهای موجود در متن را به ترتیب برمی‌گرداند (لیستِ رشته)."""
    return _DIGITS_RE.findall(to_ascii_digits(value))


def digits_only(value):
    return "".join(split_numbers(value))


def _as_list(value):
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


# ---------------------------------------------------------------------------
# نمایش
# ---------------------------------------------------------------------------
def fa(value):
    """عدد/رشته را با ارقامِ فارسی برمی‌گرداند."""
    return str(value).translate(
        {ord(str(i)): ch for i, ch in enumerate(PERSIAN_DIGITS)})


def visual_width(value):
    """عرضِ تقریبیِ متن برای چیدمانِ سادهٔ سطرها."""
    total = 0
    for ch in str(value or ""):
        if unicodedata.combining(ch):
            continue
        total += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return total


def bold_entities(text, parts):
    """entityهای Bold برای همهٔ زیررشته‌های ``parts`` داخلِ ``text``."""
    try:
        from splusthon.tl.types import MessageEntityBold
    except ImportError:                              # pragma: no cover
        class MessageEntityBold:
            def __init__(self, offset=0, length=0):
                self.offset = offset
                self.length = length
    entities = []
    for part in parts:
        if not part:
            continue
        start = 0
        while True:
            pos = text.find(part, start)
            if pos == -1:
                break
            entities.append(MessageEntityBold(
                offset=len(text[:pos].encode("utf-16-le")) // 2,
                length=len(part.encode("utf-16-le")) // 2,
            ))
            start = pos + len(part)
    return entities


def bold_every_line(text):
    """همهٔ سطرهای غیرخالی را برمی‌گرداند تا کلِ متن Bold شود."""
    return tuple(line for line in text.split("\n") if line.strip())


#: قالبِ کارتِ بازی: ``(متن، {"quotes": (...), "bolds": (...)})``.
#:
#: قالبِ همهٔ سه بازی از اسکرین‌شات‌های کارفرما آمده است: متنِ روایت Bold،
#: «محتوا» (قلب‌ها / حروفِ به‌هم‌ریخته / عددِ در حال نمایش) داخلِ یک
#: ``blockquote`` و سطرهایِ زمان با ساعت.
def card(text, quotes=(), bolds=None):
    if bolds is None:
        bolds = bold_every_line(text)
    return text, {"quotes": tuple(quotes), "bolds": tuple(bolds)}


def entities_for(text, spec):
    """entityهای یک کارت را می‌سازد (Bold برای همه، Blockquote+Bold برای quotes).

    ``spec`` می‌تواند همان dictِ ``card()`` باشد یا (برای سازگاری با کدِ
    قدیمی) یک لیستِ ساده از بخش‌های Bold.
    """
    try:
        from splusthon.tl.types import MessageEntityBlockquote, MessageEntityBold
    except ImportError:                              # pragma: no cover
        class MessageEntityBold:
            def __init__(self, offset=0, length=0):
                self.offset = offset
                self.length = length

        class MessageEntityBlockquote(MessageEntityBold):
            pass

    if isinstance(spec, dict):
        quotes = tuple(spec.get("quotes") or ())
        bolds = spec.get("bolds")
        bolds = bold_every_line(text) if bolds is None else tuple(bolds)
    else:
        quotes, bolds = (), tuple(spec or ())

    entities = []
    for part in quotes:
        if not part:
            continue
        start = 0
        while True:
            pos = text.find(part, start)
            if pos == -1:
                break
            offset = len(text[:pos].encode("utf-16-le")) // 2
            length = len(part.encode("utf-16-le")) // 2
            entities.append(MessageEntityBlockquote(offset=offset, length=length))
            entities.append(MessageEntityBold(offset=offset, length=length))
            start = pos + len(part)
    bold_only = set(quotes)
    for part in bolds:
        if not part or part in bold_only:
            continue
        start = 0
        while True:
            pos = text.find(part, start)
            if pos == -1:
                break
            entities.append(MessageEntityBold(
                offset=len(text[:pos].encode("utf-16-le")) // 2,
                length=len(part.encode("utf-16-le")) // 2,
            ))
            start = pos + len(part)
    entities.sort(key=lambda row: (row.offset, row.length))
    return entities


# ---------------------------------------------------------------------------
# انبارِ نشست‌ها
# ---------------------------------------------------------------------------
class EditedSessionStore:
    """state بازی‌های ویرایش‌پیامی، به تفکیکِ ``(chat_id, user_id)``.

    قفلِ هر کلید تضمین می‌کند دو پیامِ هم‌زمان از یک کاربر نتوانند یک نشست
    را دو بار پردازش کنند (و جایزه دو بار پرداخت شود).
    """

    def __init__(self, name, timeout_seconds):
        self.name = name
        self.timeout_seconds = timeout_seconds
        self.file = runtime_config_file(f"{name}_state.json")
        self._active = {}
        self._locks = {}
        self._tasks = {}
        self._sequence = count(1)
        # ⏱ خواندنِ دیسک برای «آیا نشستی هست؟» حداکثر یک بار در ثانیه.
        # این تابع در مسیرِ گرمِ هر پیامِ گروه صدا زده می‌شود؛ بدونِ این
        # throttle هر پیام یک خواندنِ کاملِ فایل بود.
        self._disk_probe = 0.0
        self._probe_interval = 1.0

    # ---------------- کلید ----------------
    def key(self, chat_id, user_id):
        return f"{chat_id}:{user_id}"

    def next_run_id(self):
        """شناسهٔ یکتا برای این دور؛ مبنای ``reference`` جایزه."""
        try:
            from economy import rewards as economy_rewards
            return str(economy_rewards.round_id())
        except Exception:
            return f"{int(time.time() * 1000)}-{next(self._sequence)}"

    # ---------------- دیسک ----------------
    def _load(self):
        try:
            if not self.file.exists():
                return {}
            data = json.loads(self.file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save(self, data):
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.file, data, indent=2)
        except Exception:
            pass

    def _allow_disk(self):
        """آیا اجازهٔ خواندنِ دیسک داریم (حداکثر یک بار در ثانیه)."""
        now = time.time()
        if now - self._disk_probe < self._probe_interval:
            return False
        self._disk_probe = now
        return True

    def _persist(self, key, state):
        data = self._load()
        if state is None:
            data.pop(key, None)
        else:
            data[key] = state
        self._save(data)

    # ---------------- خواندن/نوشتن ----------------
    def get(self, chat_id, user_id):
        """نشستِ فعالِ این کاربر یا ``None`` (منقضی‌ها پاک می‌شوند)."""
        key = self.key(chat_id, user_id)
        state = self._active.get(key)
        if state is None:
            if not self._allow_disk():
                return None
            state = self._load().get(key)
            if not isinstance(state, dict):
                return None
            self._active[key] = state
        if self._expired(state):
            self.drop(chat_id, user_id, state=state)
            return None
        return state

    def peek(self, chat_id, user_id):
        """نشست را **بدونِ** بررسیِ مهلت برمی‌گرداند (برای خودِ تایمرِ مهلت).

        ``get()`` نشستِ منقضی را پاک می‌کند؛ پس تایمری که سرِ همان لحظه
        می‌خواهد کارتِ «زمان تمام شد» را نشان دهد باید از این مسیر بخواند،
        وگرنه نشست پیش از نمایشِ کارت حذف می‌شود.
        """
        key = self.key(chat_id, user_id)
        state = self._active.get(key)
        if state is None:
            try:
                state = self._load().get(key)
            except Exception:                         # pragma: no cover
                state = None
            if isinstance(state, dict):
                self._active[key] = state
        return state if isinstance(state, dict) else None

    def put(self, state):
        key = self.key(state["chat_id"], state["user_id"])
        self._active[key] = state
        self._persist(key, state)
        return state

    def drop(self, chat_id, user_id, *, state=None):
        """نشست را پاک می‌کند. ``state`` اگر داده شود فقط همان نسخه پاک می‌شود."""
        key = self.key(chat_id, user_id)
        current = self._active.get(key)
        if state is not None and current is not None \
                and current.get("run_id") != state.get("run_id"):
            return None
        self._active.pop(key, None)
        self.cancel(key)
        self._persist(key, None)
        return current

    def take(self, chat_id, user_id):
        """نشست را **یک‌بار** برمی‌گرداند و هم‌زمان پاک می‌کند.

        همین «برداشتنِ اتمیک» است که تضمین می‌کند یک دور بیش از یک بار
        جایزه ندهد: پاسخِ دوم دیگر نشستی پیدا نمی‌کند.
        """
        key = self.key(chat_id, user_id)
        state = self._active.pop(key, None) or self._load().get(key)
        self.cancel(key)
        self._persist(key, None)
        return state if isinstance(state, dict) else None

    def touch(self, state, timeout_seconds=None):
        """مهلتِ نشست را از «حالا» بازنشانی می‌کند."""
        span = self.timeout_seconds if timeout_seconds is None \
            else timeout_seconds
        state["expires_at"] = time.time() + float(span)
        return state

    # ---------------- مهلت ----------------
    def _expired(self, state):
        expires = state.get("expires_at")
        if expires is None:
            expires = float(state.get("created_at", 0)) + self.timeout_seconds
            state["expires_at"] = expires
        return time.time() >= float(expires)

    # ---------------- قفل ----------------
    def lock(self, chat_id, user_id):
        key = self.key(chat_id, user_id)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    # ---------------- تایمر نمایش ----------------
    def schedule(self, key, coro_factory):
        self.cancel(key)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:                          # pragma: no cover
            return None
        # ⚠️ اگر همین الان داخلِ taskِ همین کلید هستیم (مثلاً تایمرِ مهلت که
        # پس از پایانِ نمایش از دلِ همان task زمان‌بندی می‌شود) نباید خودمان
        # را لغو کنیم؛ وگرنه کارِ جاری نیمه‌کاره می‌میرد.
        if self._tasks.get(key) is asyncio.current_task():
            self._tasks.pop(key, None)
        task = loop.create_task(coro_factory())
        self._tasks[key] = task

        def _cleanup(done):
            if self._tasks.get(key) is done:
                self._tasks.pop(key, None)

        task.add_done_callback(_cleanup)
        return task

    def cancel(self, key):
        task = self._tasks.pop(key, None)
        if task is None:
            return None
        try:
            if task is asyncio.current_task():
                # لغوِ خودمان بی‌معنی است و کارِ در جریان را نیمه‌کاره می‌کند.
                return task
        except RuntimeError:                          # pragma: no cover
            pass
        if not task.done():
            task.cancel()
        return task

    def task_for(self, key):
        return self._tasks.get(key)

    # ---------------- تست/ری‌استارت ----------------
    def reset_all(self, chat_id=None):
        """همهٔ نشست‌های یک چت (یا همهٔ چت‌ها) را پاک می‌کند."""
        if chat_id is None:
            for key in list(self._tasks):
                self.cancel(key)
            self._active.clear()
            self._locks.clear()
            self._save({})
            return
        prefix = f"{chat_id}:"
        doomed = [key for key in self._active if key.startswith(prefix)]
        stored = self._load()
        for key in list(stored):
            if key.startswith(prefix):
                stored.pop(key, None)
                doomed.append(key)
        for key in doomed:
            self._active.pop(key, None)
            self.cancel(key)
        self._save(stored)

    def has_any(self, chat_id):
        """آیا هر کاربری در این چت نشستِ فعال دارد.

        مسیرِ عادی فقط حافظه را می‌بیند (نشست‌ها همیشه همین‌جا ساخته
        می‌شوند)؛ دیسک فقط بعد از ری‌استارت لازم است و حداکثر یک بار در
        ثانیه خوانده می‌شود.
        """
        prefix = f"{chat_id}:"
        for key in list(self._active):
            if not key.startswith(prefix):
                continue
            state = self._active.get(key)
            if isinstance(state, dict) and not self._expired(state):
                return True
        if not self._allow_disk():
            return False
        found = False
        for key, state in self._load().items():
            if not key.startswith(prefix) or not isinstance(state, dict):
                continue
            if self._expired(state):
                continue
            self._active[key] = state
            found = True
        return found


# ---------------------------------------------------------------------------
# «تکرارِ پشتِ‌سرهم نشود»
# ---------------------------------------------------------------------------
class RecentPicks:
    """حافظهٔ کوچکِ انتخاب‌های اخیرِ هر کاربر برای یک نوع انتخاب.

    بازی‌ها از این کلاس استفاده می‌کنند تا یک مورد پشتِ‌سرهم تکرار نشود.
    وقتی همهٔ گزینه‌های بانک دیده شد، حافظهٔ همین کاربر خالی می‌شود (دورِ
    تازه) و انتخاب ادامه پیدا می‌کند؛ پس هیچ‌وقت بن‌بست نمی‌خوریم.
    """

    def __init__(self, name, limit=8):
        self.file = runtime_config_file(f"{name}_recent.json")
        self.limit = max(1, int(limit))
        self._data = None

    def _load(self):
        if self._data is None:
            try:
                raw = self.file.read_text(encoding="utf-8") \
                    if self.file.exists() else "{}"
                data = json.loads(raw)
                self._data = data if isinstance(data, dict) else {}
            except (OSError, ValueError, TypeError):
                self._data = {}
        return self._data

    def _flush(self):
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.file, self._load(), indent=2)
        except Exception:
            pass

    def used(self, key):
        return list(self._load().get(key, []))

    def forget(self, key):
        self._load()[key] = []
        self._flush()

    def choose(self, key, pool):
        """از ``pool`` موردی که در دورهای اخیر استفاده نشده است."""
        used = set(self.used(key))
        candidates = [item for item in pool if str(item) not in used]
        if not candidates:
            self.forget(key)
            candidates = list(pool)
        return random.SystemRandom().choice(candidates)

    def remember(self, key, item):
        block = [entry for entry in self.used(key) if entry != str(item)]
        block.append(str(item))
        self._load()[key] = block[-self.limit:]
        self._flush()
