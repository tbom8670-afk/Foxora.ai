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

# اگر جمله با این واژه‌ها شروع شود، آپنرِ اضافه حذف می‌شود تا ترکیبِ
# ناسازگار ساخته نشود («راستش اِ؟ ناراحتت کردم…»).
_NO_OPENER_STARTS = frozenset({
    "اِ", "ای", "آره", "بله", "خب", "ببین", "قبول", "چشم", "باشه", "بدون",
    "دیدی", "قربون", "حق", "نقده", "معلومه", "شرمنده", "چه", "من", "چون",
    "خیلی", "تو", "این", "الان", "حواسم", "واقعاً", "بیا",
})

OPENERS = {
    0: ("", "", "ببین", "راستش", "واقعاً"),
    1: ("", "", "خب", "راستش", "آره"),
    2: ("", "", "", "آره", "خب", "راستش", "هوم"),
    3: ("", "", "", "آره", "خب", "راستش", "هوم"),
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
    "هومم، درست نگرفتم رفیق؛ یه جور دیگه بگو تا درست جواب بدم 🦊",
    "ببخشید، منظورت رو کامل نگرفتم؛ یه بار دیگه بگو؟",
    "یه کم گیج شدم 😅 ولی پایه‌ام، بیشتر توضیح بده",
    "منو ببخش، این یکی رو نگرفتم؛ ساده‌تر بگو رفیق 🦊",
    "حواسم هست، فقط جمله‌ت رو کامل نفهمیدم؛ بگو تا جواب بدم",
)

FALLBACKS = (
    "این یکی رو نگرفتم رفیق 😅 یه جور دیگه بگو",
    "راستش متوجه نشدم؛ می‌تونی ساده‌تر بگی؟",
    "من یه روباهم دیگه، این جمله رو نفهمیدم 🦊 بیشتر توضیح می‌دی؟",
)

# پاسخِ «دوستانه» برای گفته‌های محاوره‌ای بی‌نیت (نه اعتراف به نفهمیدن).
FRIENDLY_FALLBACKS = (
    "چه حرف قشنگی {name} 🦊",
    "خب بگو ببینم {name}، بعدش چی شد؟",
    "ای بابا، این چیزیه که گفتی؛ باحاله 😄",
    "من پایه‌ام {name}، بشین بگو",
    "باحال گفتی {name} 😁",
    "هوم، بگو بیشتر بشنوم 🦊",
    "دقیقاً {name}! همینه",
    "چه خبر خوبی؛ خوشحال شدم 🦊",
    "حرفات برای من همیشه شنیدنیه 😄",
    "می‌دونی چیه {name}؟ راستش خوشم اومد",
    "جدی می‌گی؟ برام جالبه 🦊",
    "ادامه بده {name}، خوب داری می‌گی",
    # --- گفت‌وگوی روزمره و لحنِ بچه‌های امروزی ---
    "خفن گفتی {name} 😄 منم همین‌جوری فکر می‌کنم",
    "حال کردم با این حرفت 🦊",
    "ای جان! این حرف چسبید به دل 😁",
    "داش داری خوب پیش می‌ری، ادامه بده 😄",
    "خب این که عالیه؛ بعدش؟",
    "آفرین {name}، حرفت درست بود 💚",
    "منم دوست دارم این‌جوری گپ بزنیم 🦊",
    "چه انرژی خوبی داری امروز 😄",
    "هومم، بذار روش فکر کنم… ولی خب، تو بگو",
    "این یکی رو جدی می‌گی؟ 🦊",
    "باریکلا! حرف حساب زدی 😁",
    "دلم می‌خواد بیشتر از این بشنوم؛ تعریف کن",
    "خب همین‌جوری ادامه بده، من گوش می‌دم 🦊",
    "تو حرف زدن رو خوب بلدی، همین رو می‌خواستم بگم 😄",
    "آره؟ نگاه کن، یه چیزِ تازه یاد گرفتم 🦊",
    "با تو حرف زدن حال می‌ده 😁",
    "چه حرفی! منم یه چیزی بگم؟ 🦊",
    "اوه، این دیگه حرفِ حسابیه 😄",
    "خیلی خوب گفتی؛ منم باور دارم",
    "به‌نظرم حق با توئه {name} 🦊",
    "خب دیگه، نوبتِ منم هست یه چیزی بگم؟ 😄",
    "همیشه از این حرفا یاد می‌گیرم 🦊",
    "حالا که این‌جوری گفتی، منم یه چیزی بگم: ادامه بده 😁",
    "شاد شدم با این حرفت 🌹",
    "این‌جوری بگو تا منم کیف کنم 😄",
    "جدی؟ خب برام جالب شد، بگو 🦊",
    "تو یکی از باحال‌ترین آدم‌های این گروهی 😁",
    "هوم، قشنگ بود؛ باز هم بگو 🦊",
    "با این حرف موافقم؛ حالا تو چی می‌گی؟",
    "منم همین حس رو دارم 😊",
    "حرفِ تو رو دوست دارم، {name} 🦊",
    "خب، این شد یه گپِ حسابی 😄",
)

FRIENDLY_QUESTIONS = (
    "بیشتر بگو 🦊",
    "بعدش چی شد؟",
    "الان چه حالی داری؟",
    "تو چی فکر می‌کنی؟",
    "امروز چه خبر؟",
    "بعد چی کار کردی؟",
    "خب حالا چی‌کار کنیم؟",
    "دوست داری دربارهٔ چی حرف بزنیم؟",
    "چی‌ش بیشتر بهت چسبید؟",
    "تو بگو، من گوش می‌دم 🦊",
    "این‌جوری شد؟ یا نه؟",
    "بعد از اون چی شد؟",
    "بی‌خیال، تو بگو چه خبر؟ 😄",
    "چی‌کار می‌کنی این روزا؟",
    "حالِ این روزات چطوره؟",
    "با من حرف بزن، چی تو سرته؟",
    "خب پس؟ 😄",
    "دلت چی می‌خواد بگی؟",
    "امروز چه چیزِ خوبی اتفاق افتاد؟",
    "چیزی هست که بخوای بگی؟ 🦊",
)

# پاسخ به «بعد چی؟» / «چی شد؟» — ادامهٔ طبیعیِ گفت‌وگو
CONTINUE_LINES = (
    "بعدش رو من ادامه بدم یا تو بگو {name}؟ 🦊",
    "خب، بعد از اون همه‌چی آروم‌تر شد؛ حالا تو بگو",
    "بعدش؟ بعدش دیگه اتفاقِ خاصی نیفتاد، فقط کلی حرف زدیم 😄",
    "ادامه می‌دم: یه نفس عمیق و بعد یه حرفِ تازه 🦊",
    "بعدش نوبتِ توئه؛ من که گفتم، تو بگو 😁",
    "بعدش من موندم و یه فنجون چای و کلی فکر 😄",
)

# پاسخِ پرسش‌هایی که بیرون از دانشِ محلیِ روباه است (بدون ادعا و بدون سرهم‌بندی)
OUT_OF_SCOPE = (
    "مگه هوش مصنوعی گیر آوردی؟ دوست من؛ من یک هوش روباه دوستانه هستم 🦊",
    "هوووم، این یکی از ذهنِ روباه بیرونه 😅 من یه هوش روباهِ دوستانه‌ام، نه هوش مصنوعی",
    "این سؤال رو نمی‌تونم جواب بدم رفیق؛ من روباهم، نه دایرةالمعارف 🦊",
)

# پاسخ به حرفِ شهر (وقتی کاربر از شهرش یا شهرِ دیگری می‌گوید)
CITY_LINES = (
    "{city}؟ شهرِ قشنگیه؛ من که عاشقِ حال‌وهواشم 🦊",
    "آه {city}! اسمش که میاد آدم دلش می‌خواد یه سفر بره 😄",
    "{city} رو می‌شناسم؛ شهرِ آدم‌های گرم و مهربون 🦊",
    "همیشه دلم می‌خواست {city} رو ببینم؛ برام تعریف کن، چه شکلیه؟",
    "{city} جای خوبیه؛ حتماً یه روز می‌رم اونجا و سراغِ تو رو می‌گیرم 😁",
)


def city_line(session, city: str) -> tuple[str, str, None]:
    """پاسخِ گرم و تازه به نامِ یک شهر."""
    city = str(city or "").strip()
    if not city:
        return friendly_fallback(session)[0], "city", None
    for _attempt in range(len(CITY_LINES) * 3):
        text = _polish(_RNG.choice(CITY_LINES).replace("{city}", city))
        if not session.is_repeating_text(text):
            return text, f"city:{city}", None
    return _polish(_RNG.choice(CITY_LINES).replace("{city}", city)), f"city:{city}", None


# بازگویی‌های کوتاهِ تازه وقتی همهٔ ترکیب‌های یک نیت تکرار شده‌اند.
SHORT_VARIATIONS = (
    "ها، چه جالب 🦊",
    "جدی می‌گی؟ 😄",
    "خب، ادامه بده",
    "من گوش می‌دم، بگو 🦊",
    "عجب! بعدش؟",
    "هوم، باحاله 😁",
    "داری چیز جدیدی می‌گی",
    "نوکرتم رفیق 🦊",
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
    "ASK_FAMILY": "خانواده",
    "ASK_QUESTION_OFFER": "سؤال پرسیدن",
    "COMPLAIN_NO_ANSWER": "گلایه از جواب ندادن",
    "PLACE_ASK": "شناختن شهرها",
    "ASK_HOMETOWN": "شهر و خونهٔ من",
    "LOVE_DECLARATION": "حرف عاشقانه",
    "SULK_AT_BOT": "دلخوری از من",
    "AFFECTION_TEASE": "حرف صمیمی و شیرین",
    "AFFECTION_ASK": "پرسیدن دوستی",
    "MISS_YOU": "دلتنگی",
    "HUG_REQUEST": "بغل و محبت",
    "JOKING": "شوخی",
    "INSULT_MILD": "گلایه از بی‌احترامی",
    "TOPIC_SUGGEST": "پیشنهاد موضوع",
}

_SLOT_RE = re.compile(r"\{(\w+)\}")

_EMOJI_ANY = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF"
    "\u2764\u2665\U00002B00-\U00002BFF]",
    flags=re.UNICODE,
)


def _join_text(core: str, extra: str) -> str:
    """چسباندنِ جملهٔ دوم با نشانهٔ درست («… همین‌جام، با من رفاقت می‌کنی؟»)."""
    if not extra:
        return core
    tail = core.rstrip()
    if not tail:
        return extra
    last = tail[-1]
    if last in "؟?!.…،؛:»\"'":
        return f"{tail} {extra}"
    if _EMOJI_ANY.match(last):  # type: ignore[arg-type]
        return f"{tail} {extra}"
    return f"{tail}، {extra}"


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


#: دنباله‌های تازه برای وقتی که همهٔ واریانت‌های یک نیت در این گفتگو استفاده
#: شده‌اند. هدف: هرگز «همان جملهٔ قبلی» و هرگز سکوت.
VARY_TAILS = (
    "",
    " 🦊",
    " 🙂",
    " راستی، تو چطوری؟",
    " تو بگو، من گوش می‌دم",
    " بازم بگو ببینم",
    " حالا نوبتِ توئه",
    " 😄",
    " همین‌جوری ادامه بدیم؟",
    " من پایه‌ام، تو بگو",
)


def vary(session, text: str) -> str | None:
    """اگر جمله در این گفتگو تکرار می‌شود، نسخهٔ تازه‌ای با دنبالهٔ متفاوت بساز."""
    base = _polish(text)
    if not base:
        return None
    for tail in VARY_TAILS:
        candidate = _polish(base + tail)
        if candidate and not session.is_repeating_text(candidate):
            return candidate
    return None


#: واکنش‌های وابسته به شکلِ پیام (Part S). جای جمله‌های عمومیِ تصادفی را
#: می‌گیرند تا وقتی معنا فهمیده نشد، پاسخ دست‌کم «به‌جا» باشد.
SHAPE_LINES = {
    "question": (
        "سؤالِ خوبی پرسیدی؛ ولی راستش نفهمیدم منظورت چیه، یه بار دیگه بگو 🦊",
        "دقیق‌تر بپرس تا درست جواب بدم 🙏",
        "منظورت رو نگرفتم؛ واضح‌تر بگو تا کمکت کنم 🦊",
    ),
    "excited": (
        "این لحن یعنی یه چیزی شده! بگو ببینم 😄",
        "واو، این‌قدر هیجان؟ بگو چی شد 🦊",
        "حسِ خوبت رو گرفتم؛ حالا بگو چه خبره 😁",
    ),
    "short": (
        "خب؟ 🦊 بگو ببینم منظورت چیه",
        "ادامه بده، گوش می‌دم 🙂",
        "یه کم بیشتر بگو تا بفهمم 🦊",
    ),
    "unknown": (
        "راستش نفهمیدم منظورت چیه؛ یه جور دیگه بگو 🦊",
        "منظورت رو نگرفتم، واضح‌تر می‌گی؟ 🙏",
        "این یکی رو نگرفتم؛ با یه جملهٔ دیگه بگو 🙂",
    ),
}


def shape_of(norm, tokens) -> str:
    """شکلِ پیام: پرسش، هیجان، خیلی کوتاه یا نامعلوم."""
    count = len(tokens or ())
    if getattr(norm, "has_question", False):
        return "question"
    if (getattr(norm, "exclamations", 0) or 0) >= 1:
        return "excited"
    if count <= 2:
        return "short"
    return "unknown"


def shape_reaction(session, norm, tokens) -> tuple[str, str, str | None]:
    """پاسخِ کوتاهِ وابسته به شکلِ پیام (بدونِ ادعا دربارهٔ محتوا)."""
    kind = shape_of(norm, tokens)
    lines = SHAPE_LINES.get(kind) or SHAPE_LINES["unknown"]
    for _attempt in range(len(lines) * 2):
        candidate = _polish(_RNG.choice(lines))
        if not session.is_repeating_text(candidate):
            return candidate, f"shape:{kind}", None
    return "", f"shape:{kind}", None


def _polish(text: str):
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


def _personalize(text: str, name: str | None) -> str:
    """وقتی نامِ کاربر را می‌دانیم، «رفیق» جایش را به نامِ خودش می‌دهد."""
    if not name:
        return text
    name = str(name).strip()
    if not name or "رفیق" not in text:
        return text
    # «رفیقِ هم» ← «دوستِ هم» (جای نام نیست، اضافه است)
    text = text.replace("رفیقِ", "دوستِ").replace("رفیقی", "دوستی")
    if name in text:
        # نام همین حالا در جمله آمده؛ «رفیق» تکراری حذف می‌شود.
        text = text.replace(" رفیق،", "،").replace(" رفیق ", " ")
        text = text.replace("رفیق، ", "").replace("رفیق ", " ").replace("رفیق", "")
    else:
        text = text.replace("رفیق", name)
    return _polish(text)


def build(intent_name: str, understanding, session, tone, facts) -> tuple[str, str, str | None]:
    """ساخت پاسخ. خروجی: ``(text, fingerprint, question)``."""
    text, fingerprint, question = _build(intent_name, understanding, session, tone, facts)
    return (_personalize(text, (facts or {}).get("name")), fingerprint, question)


def _build(intent_name: str, understanding, session, tone, facts) -> tuple[str, str, str | None]:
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
    if intent.family == "boundary":
        # خطِ مرز باید مستقیم و بی‌مقدمه باشد («آره وایسا وایسا» نمی‌خواهیم)
        openers = ("",)
    emojis = TRAIL_EMOJI if tone.humor >= 2 else ("", "")

    attempts = max(16, min(48, 6 * len(cores) * max(1, len(openers))))
    for _attempt in range(attempts):
        core_index, core = _RNG.choice(cores)
        opener = _RNG.choice(openers)
        question = None
        if (intent.questions and not tone.serious
                and _RNG.random() < config.FOLLOWUP_PROBABILITY):
            question = _pick_question(intent, session, values)
        emoji = _RNG.choice(emojis)
        if opener and core.lower().startswith(opener.lower()):
            opener = ""  # «راستش راستش …» هرگز ساخته نمی‌شود
        if opener and core.split(" ", 1)[0] in _NO_OPENER_STARTS:
            opener = ""
        parts = [opener, core]
        if emoji and emoji not in core and not _has_emoji(core):
            parts.append(emoji)
        # اگر خودِ هسته با سؤال تمام شده، سؤالِ دوم اضافه نمی‌شود.
        core_is_question = core.rstrip().endswith(("?", "؟"))
        text = _polish(" ".join(part for part in parts if part))
        if question and not core_is_question and not _repeats(core, question):
            if _has_emoji(text) and _has_emoji(question):
                # یک ایموجی در هر پاسخ کافی است (نه «😄 … 😄»)
                question = _EMOJI_ANY.sub("", question).strip()
            if question:
                text = _polish(_join_text(text, question))
        fingerprint = f"{intent.name}|{core_index}|{openers.index(opener)}|{question}"
        if session.is_repeating(fingerprint) or session.is_repeating_text(text):
            continue
        return text, fingerprint, question

    # همهٔ ترکیب‌ها تکراری شدند: واریاسیون ساختاری (سؤال اول، سپس هسته)
    for _attempt in range(max(8, len(cores) * 3)):
        core_index, core = _RNG.choice(cores)
        question = _pick_question(intent, session, values)
        if question and not core.rstrip().endswith(("?", "؟")):
            text = _polish(f"{question} {core}")
            fingerprint = f"{intent.name}|{core_index}|shift|{question}"
        else:
            text = _polish(core)
            fingerprint = f"{intent.name}|{core_index}|plain|"
        if not session.is_repeating_text(text):
            return text, fingerprint, question

    # آخرین مرحله: بازگوییِ کوتاه و تازه (هرگز همان جملهٔ قبلی)
    for _attempt in range(12):
        text = _polish(_RNG.choice(SHORT_VARIATIONS))
        if not session.is_repeating_text(text):
            return text, "variation", None
    return _polish(_RNG.choice(SHORT_VARIATIONS)), "variation", None


def clarify(understanding, session, facts) -> tuple[str, str, None]:
    """پرسش روشن‌کننده وقتی اطمینان کافی نیست."""
    values = _slot_values(session, facts)
    labels = [
        INTENT_LABELS.get(candidate.name, candidate.name)
        for candidate in understanding.candidates[:2]
    ]
    # اگر برچسب فارسیِ یک نیت تعریف نشده باشد، نامِ فنیِ انگلیسی هرگز به
    # کاربر نشان داده نمی‌شود؛ همان جملهٔ عمومی استفاده می‌شود.
    if any(not label or any("a" <= ch.lower() <= "z" for ch in label)
           for label in labels):
        labels = []
    pool = []
    if len(labels) >= 2 and labels[0] != labels[1]:
        for template in CLARIFY_TEMPLATES:
            pool.append(template.format(
                name=values.get("name") or "رفیق",
                first=labels[0],
                second=labels[1],
            ))
    pool.extend(CLARIFY_SINGLE)
    text = None
    for _attempt in range(len(pool) * 2):
        candidate = _polish(_RNG.choice(pool))
        if not session.is_repeating_text(candidate):
            text = candidate
            break
    if text is None:
        # همهٔ پرسش‌های روشن‌کننده تکراری بودند → جملهٔ تازهٔ کوتاه
        for _attempt in range(12):
            candidate = _polish(_RNG.choice(SHORT_VARIATIONS))
            if not session.is_repeating_text(candidate):
                text = candidate
                break
    if text is None:
        text = _polish(_RNG.choice(SHORT_VARIATIONS))
    session.set_clarify([candidate.name for candidate in understanding.candidates[:2]])
    return text, "clarify", None


def fallback(session, understanding=None) -> tuple[str, str, None]:
    for _attempt in range(len(FALLBACKS) * 2):
        text = _polish(_RNG.choice(FALLBACKS))
        if not session.is_repeating_text(text):
            return text, "fallback", None
    return _polish(_RNG.choice(FALLBACKS)), "fallback", None


def out_of_scope(session) -> tuple[str, str, None]:
    """خطِ ثابتِ «خارج از ذهنِ روباه» با پرهیز از تکرار."""
    for _attempt in range(len(OUT_OF_SCOPE) * 2):
        text = _polish(_RNG.choice(OUT_OF_SCOPE))
        if not session.is_repeating_text(text):
            return text, "out_of_scope", None
    return _polish(_RNG.choice(OUT_OF_SCOPE)), "out_of_scope", None


def friendly_fallback(session, understanding=None, *, name=None) -> tuple[str, str, str | None]:
    """پاسخِ دوستانه برای گفته‌ای که نیتِ مشخصی ندارد (ضدتکرار و کوتاه)."""
    question = None
    if _RNG.random() < config.FOLLOWUP_PROBABILITY:
        question = _RNG.choice(FRIENDLY_QUESTIONS)
    for _attempt in range(len(FRIENDLY_FALLBACKS) * 3):
        core = _RNG.choice(FRIENDLY_FALLBACKS)
        core = core.replace("{name}", str(name) if name else "رفیق")
        text = _polish(core)
        if question and _RNG.random() < 0.5 and not _repeats(core, question):
            text = _polish(f"{text} {question}")
        if not session.is_repeating_text(text):
            return text, "friendly", question
    return (_polish(_RNG.choice(FRIENDLY_FALLBACKS).replace(
        "{name}", str(name) if name else "رفیق")), "friendly", None)


# پاسخ به پیامی که فقط ایموجی است (بدونِ حرف)
EMOJI_MEANINGS = {
    "😂": ("laugh", ("این‌قدر نخند دیگه، منم می‌خندم 😂",
                     "خنده‌ت خوبه؛ ولی بگو چی شد که این‌قدر خندیدی 😄")),
    "🤣": ("laugh", ("این‌قدر نخند دیگه، منم می‌خندم 😂",
                     "پس خیلی خندیدی؛ بگو ببینم چی شد 😁")),
    "❤": ("love", ("قلب دادی، قلب گرفتی 🦊",
                   "این قلب از طرفِ منم هست 💚")),
    "😍": ("love", ("چه نگاهی! من که روباهم، خجالت می‌کشم 😄",
                    "قلبم لرزید؛ آروم‌تر 😁")),
    "👍": ("ok", ("پس اوکیه 👍 منم پایه‌ام",
                  "قبول شد؛ بریم سراغِ حرفِ بعدی 🦊")),
    "🔥": ("cool", ("این آتیشه یا حرفت؟ 😄",
                    "داغه داغه! 🔥 منم کیف کردم")),
    "😢": ("sad", ("چی شده؟ این ایموجی خبر از دلخوری می‌ده، بگو 🦊",
                   "ناراحت نباش؛ من همین‌جام 💚")),
    "😭": ("sad", ("گریه نکن؛ بگو چی شده تا آروم شی 🦊",
                   "قلبم شکست با این ایموجی؛ بگو ببینم چه خبره")),
    "🤔": ("think", ("داری فکر می‌کنی؟ منم درگیر شدم 😄",
                     "به چی فکر می‌کنی؟ بگو 🦊")),
    "🙏": ("thanks", ("خواهش می‌کنم 🦊 هر وقت کاری داشتی بگو",
                      "قابلی نداشت 😊")),
    "💔": ("sad", ("قلبِ شکسته؟ نه بابا، من همین‌جام 🦊",
                   "بگو چی شد؛ نذار این‌جوری بمونه 💚")),
}


def emoji_kind(match_text: str) -> str | None:
    """اگر پیام فقط ایموجی باشد، دستهٔ معناییِ آن را برمی‌گرداند."""
    text = str(match_text or "").strip()
    if not text:
        return None
    if any("\u0600" <= ch <= "\u06ff" or ch.isalpha() for ch in text):
        return None
    found = None
    for ch in text:
        if ch in {"\ufe0f", "\u200d"} or ch.isspace() or ch.isdigit():
            continue
        if ch in EMOJI_MEANINGS:
            found = EMOJI_MEANINGS[ch][0]
            break
        found = found or None
    return found


def emoji_reply(session, match_text: str) -> tuple[str, str, str | None] | None:
    """اگر پیام فقط ایموجی بود، پاسخِ متناسب با همان ایموجی."""
    kind = emoji_kind(match_text)
    if kind is None:
        return None
    lines = exactly = None
    for ch in str(match_text or ""):
        entry = EMOJI_MEANINGS.get(ch)
        if entry and entry[0] == kind:
            lines = entry[1]
            break
    if lines is None:
        return None
    for _attempt in range(len(lines) * 2):
        candidate = _polish(_RNG.choice(lines))
        if not session.is_repeating_text(candidate):
            return candidate, f"emoji:{kind}", None
    return _polish(_RNG.choice(lines)), f"emoji:{kind}", None


def continuation(session, name: str | None = None) -> tuple[str, str, None]:
    """پاسخ به «بعد چی؟» / «چی شد؟» — ادامه، نه «نفهمیدم»."""
    for _attempt in range(len(CONTINUE_LINES) * 3):
        core = _RNG.choice(CONTINUE_LINES)
        core = core.replace("{name}", str(name) if name else "")
        text = _polish(core)
        if not session.is_repeating_text(text):
            return text, "continue", None
    return _polish(_RNG.choice(CONTINUE_LINES).replace("{name}", "")), "continue", None


def greeting_fallback() -> str:
    return _polish(_RNG.choice(FALLBACKS))
