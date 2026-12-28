"""تولید پاسخ پویا (Dynamic Response Generator).

پاسخ از «ترکیب قطعات» ساخته می‌شود، نه انتخاب یک خط ثابت:

    [آپنر]  +  [هستهٔ نیت]  +  [برشِ حافظه]  +  [سؤال ادامه‌دهنده]

* آپنر، هسته، و سؤال هر کدام از استخر جداگانه‌ای انتخاب می‌شوند → تنوع
  ترکیبی چند برابر بانک پاسخ است.
* اثرانگشت هر پاسخ در حافظهٔ کوتاه‌مدت نگه داشته می‌شود؛ پاسخ تکراری رد
  می‌شود و تا ۸ بار نمونه‌گیری تازه انجام می‌شود. اگر باز هم تکراری بود،
  واریاسیون ساختاری (آپنر/ترتیب) اعمال می‌شود.
* «گارد طبیعی‌بودن» جلوی جملهٔ نیمه‌کاره (اسلات خالی)، فاصلهٔ دوتایی، ایموجی
  زیاد و طول بیش از حد را می‌گیرد.
"""
from __future__ import annotations

import random
import re

from . import config
from .intents import INDEX as INTENTS_INDEX

_RNG = random.Random()

_SPACE_RE = re.compile(r"\s+")

OPENERS = {
    0: ("", "", "ببین", "راستش", "واقعاً"),
    1: ("", "", "خب", "راستش", "آره"),
    2: ("", "", "", "آره", "خب", "راستش", "هوم"),
    3: ("", "", "", "آره", "خب", "راستش", "هوم", "😄"),
}

TRAIL_EMOJI = ("", "", "", "🦊", "😄", "🙂", "🌹")

NO_NAME_RESPONSES = (
    "هنوز اسمت رو بهم نگفتی؛ بگو تا یادم بمونه 🦊",
    "اسمت رو نگفتی رفیق، بگو تا هیچ‌وقت فراموشت نکنم",
    "من اسمت رو نمی‌دونم؛ بگو تا ثبتش کنم 🦊",
)

CLARIFY_TEMPLATES = (
    "دقیق نفهمیدم {name}، منظورت {first} بود یا {second}؟",
    "یه کم گیج شدم؛ منظورت {first} بود یا {second}؟",
    "می‌خوای بگی {first} یا {second}؟ بگو تا درست جواب بدم 🦊",
)

CLARIFY_SINGLE = (
    "دقیق نفهمیدم رفیق، یه کم بیشتر توضیح می‌دی؟",
    "منظورت رو نگرفتم؛ می‌تونی یه جور دیگه بگی؟",
    "یه کم گیج شدم، بیشتر بگو 🦊",
)

FALLBACKS = (
    "این یکی رو نگرفتم رفیق 😅 یه جور دیگه بگو",
    "راستش متوجه نشدم؛ می‌تونی ساده‌تر بگی؟",
    "من یه روباهم دیگه، این جمله رو نفهمیدم 🦊 بیشتر توضیح می‌دی؟",
)

# برچسب فارسی نیت‌ها برای پرسش روشن‌کننده (نه نام فنی)
INTENT_LABELS = {
    "GREETING": "سلام کردن",
    "ASK_HOW_ARE_YOU": "احوال‌پرسی",
    "ASK_ACTIVITY": "پرسیدن کار من",
    "ASK_IDENTITY": "پرسیدن اینکه من کی‌ام",
    "ASK_CAPABILITY": "پرسیدن کارهایی که بلدم",
    "ASK_MY_NAME": "اسم خودت",
    "THANKS": "تشکر",
    "APOLOGY": "عذرخواهی",
    "GOODBYE": "خداحافظی",
    "GOOD_MORNING": "صبح‌بخیر",
    "GOOD_NIGHT": "شب‌بخیر",
    "LAUGH": "خنده",
    "AGREE": "موافقت",
    "DISAGREE": "مخالفت",
    "COMPLIMENT": "تعریف",
    "INSULT": "دشنام",
    "RL_REQUEST": "پیشنهاد دوستی",
    "BORED": "بی‌حوصلگی",
    "SAD": "ناراحتی",
    "ANGRY": "عصبانیت",
    "TIRED": "خستگی",
    "HUNGRY": "گرسنگی",
    "ALONE": "تنهایی",
    "JOKE_REQUEST": "جوک",
    "FACT_REQUEST": "دانستنی",
    "ASK_TIME": "ساعت",
    "GAME_ASK": "بازی",
    "MUSIC_ASK": "موسیقی",
    "SPORT_ASK": "ورزش",
    "WORK_ASK": "کار",
    "STUDY_ASK": "درس",
    "SLEEP_ASK": "خواب",
    "WEATHER_ASK": "هوا",
    "HELP_REQUEST": "کمک",
    "GROUP_TALK": "گروه",
    "FOLLOWUP_WHY": "دلیل",
    "FOLLOWUP_MORE": "توضیح بیشتر",
    "FOLLOWUP_MEANING": "معنی",
    "OPINION_ASK": "نظر",
}

_SLOT_RE = re.compile(r"\{(\w+)\}")

_EMOJI_ANY = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF"
    "\u2764\u2665\U00002B00-\U00002BFF]",
    flags=re.UNICODE,
)


def _has_emoji(text: str) -> bool:
    return bool(_EMOJI_ANY.search(str(text or "")))


def _repeats(core: str, extra: str) -> bool:
    """آیا جملهٔ اضافه (سؤال) بخشِ معنادارش قبلاً در هسته آمده است؟"""
    def words(value):
        return {
            word for word in re.split(r"[^\wآ-یءئؤةأإ]+", str(value or ""))
            if len(word) >= 3
        }

    core_words = words(core)
    extra_words = words(extra)
    if not extra_words:
        return True
    return len(core_words & extra_words) / len(extra_words) >= 0.7


def set_rng(rng) -> None:
    """تزریق مولد تصادفی (برای تست‌های قطعی)."""
    global _RNG
    _RNG = rng


def _polish(text: str) -> str:
    text = _SPACE_RE.sub(" ", str(text or "")).strip()
    text = re.sub(r"([،؛:])\s+([!؟])", r"\1\2", text)
    text = re.sub(r"\s+([،؛.!؟])", r"\1", text)
    if len(text) > 240:
        text = text[:240].rstrip()
    return text


def _slot_values(session, facts: dict) -> dict:
    values = {"topic": "", "time": ""}
    if facts:
        for key in ("name", "city", "job", "hobby", "age"):
            value = facts.get(key)
            if value:
                values[key] = str(value)
    if not values.get("name"):
        # نام ثبت‌شدهٔ کاربر در حافظهٔ گروه، اگر موتور نامی نگیرد
        try:
            from modules.group_memory import get_name

            saved = get_name(session.chat_id, session.user_id)
            if saved:
                values["name"] = str(saved)
        except Exception:
            pass
    try:
        from modules.time_utils import now_local

        now = now_local()
        values["time"] = f"{now.hour:02d}:{now.minute:02d}"
    except Exception:
        values["time"] = ""
    return values


def _fill(template: str, values: dict) -> str | None:
    """پر کردن اسلات‌ها؛ اگر اسلات لازم موجود نبود → ``None``."""
    missing = False

    def _replace(match):
        nonlocal missing
        key = match.group(1)
        value = values.get(key)
        if not value:
            missing = True
            return ""
        return str(value)

    filled = _SLOT_RE.sub(_replace, template)
    if missing:
        return None
    return _polish(filled)


def _dynamic_core(intent_name: str, session, values: dict) -> str | None:
    """پاسخ‌هایی که باید از ماژول‌های موجود پروژه یا حافظه ساخته شوند."""
    if intent_name == "JOKE_REQUEST" and _RNG.random() < 0.65:
        try:
            from modules.jokes import get_joke

            joke = get_joke(session.chat_id)
            if joke:
                return _polish(joke)
        except Exception:
            return None
    if intent_name == "FACT_REQUEST" and _RNG.random() < 0.6:
        try:
            from modules.did_you_know import get_fact

            fact = get_fact()
            if fact:
                return _polish(f"🧠 {fact}")
        except Exception:
            return None
    if intent_name == "ASK_MY_NAME" and not values.get("name"):
        return _RNG.choice(NO_NAME_RESPONSES)
    return None


def _pick_question(intent, session, values: dict) -> str | None:
    """انتخاب سؤال ادامه‌دهنده با پرکردن اسلات‌ها و پرهیز از تکرار."""
    candidates = []
    for question in intent.questions:
        filled = _fill(question, values)
        if filled:
            candidates.append(filled)
    pool = [item for item in candidates if not session.recent_question(item)]
    if not pool:
        pool = candidates
    if not pool:
        return None
    return _RNG.choice(pool)


def build(intent_name: str, understanding, session, tone, facts) -> tuple[str, str, str | None]:
    """ساخت پاسخ. خروجی: ``(text, fingerprint, question)``."""
    intent = INTENTS_INDEX.get(intent_name)
    if intent is None:
        return fallback(session, understanding)

    values = _slot_values(session, facts)
    cores: list[tuple[int, str]] = []
    for index, template in enumerate(intent.responses):
        filled = _fill(template, values)
        if filled:
            cores.append((index, filled))

    dynamic = _dynamic_core(intent_name, session, values)
    if dynamic:
        cores.insert(0, (-1, dynamic))

    if not cores:
        # همهٔ الگوها به اسلات ناموجود نیاز داشتند
        return fallback(session, understanding)

    openers = OPENERS.get(tone.humor, OPENERS[3])
    emojis = TRAIL_EMOJI if tone.humor >= 2 else ("", "")

    for _attempt in range(8):
        core_index, core = _RNG.choice(cores)
        opener = _RNG.choice(openers)
        question = None
        if intent.questions and _RNG.random() < config.FOLLOWUP_PROBABILITY:
            question = _pick_question(intent, session, values)
        emoji = _RNG.choice(emojis)
        parts = [opener, core]
        if emoji and emoji not in core and not _has_emoji(core):
            parts.append(emoji)
        if question and not _repeats(core, question):
            parts.append(question)
        text = _polish(" ".join(part for part in parts if part))
        fingerprint = f"{intent.name}|{core_index}|{openers.index(opener)}|{question}"
        if not session.is_repeating(fingerprint):
            return text, fingerprint, question

    # همهٔ ترکیب‌های تازه تمام شد: واریاسیون ساختاری (سؤال اول، سپس هسته)
    core_index, core = _RNG.choice(cores)
    question = _pick_question(intent, session, values)
    if question:
        text = _polish(f"{question} {core}")
        fingerprint = f"{intent.name}|{core_index}|shift|{question}"
    else:
        text = _polish(core)
        fingerprint = f"{intent.name}|{core_index}|plain|"
    return text, fingerprint, question


def clarify(understanding, session, facts) -> tuple[str, str, None]:
    """پرسش روشن‌کننده وقتی اطمینان کافی نیست."""
    values = _slot_values(session, facts)
    labels = [
        INTENT_LABELS.get(candidate.name, candidate.name)
        for candidate in understanding.candidates[:2]
    ]
    if len(labels) >= 2 and labels[0] != labels[1]:
        template = _RNG.choice(CLARIFY_TEMPLATES)
        text = template.format(
            name=values.get("name") or "رفیق",
            first=labels[0],
            second=labels[1],
        )
    else:
        text = _RNG.choice(CLARIFY_SINGLE)
    text = _polish(text)
    session.set_clarify([candidate.name for candidate in understanding.candidates[:2]])
    return text, "clarify", None


def fallback(session, understanding=None) -> tuple[str, str, None]:
    text = _RNG.choice(FALLBACKS)
    return _polish(text), "fallback", None


def greeting_fallback() -> str:
    return _polish(_RNG.choice(FALLBACKS))
