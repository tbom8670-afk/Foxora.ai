"""هستهٔ موتور گفت‌وگوی انسانی روباه.

``consider`` تنها دروازهٔ ورود به پردازش مکالمه است و همهٔ مراحل زیر را به
ترتیب انجام می‌دهد (همان چرخهٔ ۱۳ مرحله‌ای مصوب):

    ۱ ورودی → ۲ نرمال‌سازی → ۳ توکن/استم/n-gram → ۴ حافظهٔ نشست →
    ۵ کاندیدهای Intent → ۶ امتیازدهی → ۷ انتخاب مفهوم →
    ۸ استخراج اسلات/حافظه → ۹ تولید پاسخ پویا → ۱۰ اعمال شخصیت →
    ۱۱ بررسی تکراری‌نبودن → ۱۲ ثبت وضعیت → ۱۳ تحویل متن به لایهٔ ارسال

کل مسیر **بدون I/O و بدون await** است؛ ارسال و نوشتن دیسک بیرون از این تابع
انجام می‌شود تا مسیر دریافت پیام ربات کند نشود.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import (
    access,
    capabilities,
    config,
    generation,
    improvement,
    followthrough,
    knowledge,
    memory,
    normalizer,
    personality,
    slots,
    tokenizer,
)
from . import brain, nicknames
from . import understanding as understanding_module
from .intents import COMMAND_GUARD, INDEX as INTENT_INDEX

# پنجرهٔ «در حال ارسال» برای هر نشست (جلوگیری از پاسخ هم‌زمان/تکراری)
PENDING_WINDOW_SECONDS = config.PENDING_WINDOW_SECONDS

_SECONDS_PER_DEADLINE = 1000.0


@dataclass(frozen=True)
class Decision:
    """خروجی تصمیم موتور برای یک پیام."""

    kind: str              # answer | clarify
    text: str
    intent: str | None = None
    score: float = 0.0
    fingerprint: str = ""
    facts: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "intent": self.intent,
            "score": round(self.score, 4),
            "fingerprint": self.fingerprint,
            "facts": dict(self.facts),
        }


FRIENDLY_MARKERS = frozenset({
    "روباه", "داداش", "رفیق", "عزیز", "جان", "گلم", "دوستم", "بچه", "داش",
})

# نیت‌هایی که «گفتهٔ دوستانه» نیستند و هرگز پاسخِ دوستانهٔ عمومی نمی‌گیرند.
#: نیت‌هایی که با یک کلمه هم جواب می‌گیرند (نه سکوت)
_SHORT_SOCIAL_OK = frozenset({
    "ASK_HOW_ARE_YOU", "THANKS", "GOODBYE", "GOOD_NIGHT", "GOOD_MORNING",
    "LAUGH", "AGREE", "TIRED", "SAD", "BORED", "HUNGRY", "ALONE",
    "ASK_ANYTHING", "SLANG_COOL", "COMPLIMENT", "HYPE_REACTION",
})

_NO_FRIENDLY = frozenset({
    "INSULT", "RL_REQUEST", "DISAGREE", "ANGRY",
})


#: پاسخ‌های «نامِ انتخابیِ گروه» (Part S)
RENAME_LINES = (
    "باشه، از الان من {nick}ام 🦊 هر وقت «{nick}» بگی، جواب می‌دم",
    "قبول شد؛ دیگه {nick} صدام کن 😁",
    "عه، اسمِ قشنگی انتخاب کردی 🦊 من از الان {nick}ام",
    "ثبت شد: {nick} 🦊 با این اسم صدایم کنی، سریع جواب می‌دم",
)
RENAME_AGAIN_LINES = (
    "آره، از الان {nick}ام 🦊",
    "دقیقاً، من {nick}ام — بگو ببینم چی می‌خوای 😄",
    "همون‌طور که گفتی، {nick} 🦊",
)
NICK_CALL_LINES = (
    "جانم؟ 🦊 بگو ببینم",
    "بله؟ 🦊 همین‌جام",
    "بگو، گوش می‌دم 🙂",
)
BOT_NAME_LINES = (
    "اسمم رو گذاشتید {nick} 🦊 همون صدایم کنید کافیه",
    "من {nick}ام 😄 اسمِ خودم روباه بود، ولی این یکی قشنگ‌تره",
    "بچه‌ها منو {nick} صدا می‌زنن 🦊 تو هم همون‌جوری صدام کن",
)
NICK_HOW_LINES = (
    "مرسی، من خوبم 🦊 تو چطوری؟",
    "خوبم و سرِ حال، ممنون که پرسیدی 😊 تو چه خبر؟",
    "من همیشه خوبم؛ تو حالت چطوره؟ 🦊",
)

_BOT_NAME_ASK = ("اسمت چیه", "اسم تو چیه", "تو اسمت چیه", "اسم شما چیه")


def _asks_bot_name(text: str) -> bool:
    flat = str(text or "").replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")
    return any(probe in flat for probe in _BOT_NAME_ASK)


_EXPLAIN_MARKERS = ("چیکار", "چه کار", "چیه", "چیست", "چطور کار", "چجوری کار",
                    "کار میکنه", "کار می‌کنه", "یعنی چی", "توضیح بده", "بگو چیه")
_UNKNOWN_ASK_MARKERS = ("توضیح بده", "یعنی چی", "یعنی چی؟", "میخوام بدونم",
                        "می‌خوام بدونم", "بگو چیه", "بلد نیستی")

#: واژه‌هایی که نشان می‌دهند پرسش، پرسشِ «دانشی» است (نه گپِ روزمره).
_KNOWLEDGE_WORDS = (
    "علم", "فیزیک", "شیمی", "نجوم", "زیست", "ریاضی", "تاریخ", "جغرافیا",
    "دنیا", "جهان", "ستاره", "سیاره", "اتم", "سلول", "قانون", "نظریه",
    "معنی", "یعنی", "دلیل", "علت", "کدام", "چندمین",
)

#: نیت‌هایی که هرگز پاسخِ گرمِ عمومی/شفاف‌سازی نمی‌گیرند و همیشه با خودشان جواب می‌دهند.
#: واژه‌های تک‌کلمه‌ای که خودشان نیت دارند؛ پاسخِ گرمِ اضافه نمی‌گیرند.
_TRIVIAL_WORDS = frozenset({"باشه", "خب", "آره", "بله", "نه", "اوکی", "خیر",
                            "هوم", "ا", "ای", "اوه"})

#: نیت‌هایی که صدازدن با نام نباید جوابشان را بدزدد (توهین، مرز، بحث)
_NICK_BLOCKING = frozenset({
    "INSULT", "INSULT_MILD", "SEXUAL_OVER", "SHUT_UP", "MOCK_BACK",
    "DEFEND_RUDENESS", "TEASE_ACCUSE", "DISAGREE",
})

_KNOWN_TOKENS = frozenset(
    {keyword for intent in INTENT_INDEX.values() for keyword in intent.keywords}
    | {word for intent in INTENT_INDEX.values() for word in intent.phrases}
    | {"چطور", "سلام", "خوب", "حال", "چه_حال", "ممنون", "تشکر", "باشه", "بله", "خیر"}
)

_STRICT_INTENTS = frozenset({
    "INSULT", "INSULT_MILD", "MOCK_BACK", "SULK_AT_BOT", "SHUT_UP",
    "ASK_CREATOR", "ASK_BOT_NAME", "ASK_BOT_AGE", "RL_REQUEST", "NOTHING",
    "CONTINUE_ASK", "SLANG_COOL", "PRAISE_USER", "TELL_NEWS", "ENCOURAGE_ME",
    "DAY_DONE", "UNSURE", "FLIRT_KISS", "WANT_WIFE", "PROPOSE",
    "ASK_WHERE_ARE_YOU", "EXAM_DONE", "EXAM_TOMORROW", "EXAM_RESULT", "STUDYING",
    "STUDY_ASK", "SEXUAL_OVER", "CALL_NAME", "HERE_NOW", "FRIEND_TALK",
    "MANAGER_ASK", "ASK_HOW_ARE_YOU",
})


def _question_from_text(text: str) -> str | None:
    """اگر پاسخ با پرسش تمام شده ولی پرسشی ثبت نشده، همان جملهٔ پرسشی برگردانده شود."""
    body = str(text or "").strip()
    if not body.endswith(("؟", "?")):
        return None
    parts = [part.strip() for part in body.replace("?", "؟").split("؟") if part.strip()]
    if not parts:
        return None
    last = parts[-1]
    # جملهٔ آخر را جدا کن: بعد از نقطه/کاما و هر ایموجی
    for marker in (".", "،", "🦊", "😄", "😁", "😂", "🙂", "🌹", "👀", "💚"):
        last = last.split(marker)[-1]
    last = last.strip(" ،.,")
    return (last + "؟") if last else None


def _session_asked_for_name(session) -> bool:
    """آخرین پرسشِ ربات، پرسشِ نام بود؟"""
    question = str(getattr(session, "last_question", "") or "")
    return "اسم" in question


def _set_pending(session, stamp: float) -> None:
    """ثبتِ پنجرهٔ «در حال پاسخ» — پیش‌فرض خاموش است (هیچ پیامی بلعیده نمی‌شود)."""
    if PENDING_WINDOW_SECONDS > 0:
        try:
            session.pending_until = stamp + PENDING_WINDOW_SECONDS
        except Exception:
            pass


def _int_or_none(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


#: نیت‌های درس/امتحان — پاسخِ دانشیِ خشک روی این‌ها نمی‌آید
_STUDY_INTENTS = frozenset({
    "EXAM_DONE", "EXAM_TOMORROW", "EXAM_RESULT", "STUDYING", "STUDY_ASK",
})


_EMOTION_CONCEPTS = frozenset({"sad", "anger", "tired", "stress", "health"})

#: نیت‌های عمومی («موافقم»، «تعریف»، «خنده») که در میانهٔ یک گفت‌وگوی باز نباید
#: جای ادامهٔ همان موضوع را بگیرند.
_THREAD_FILLERS = frozenset({"AGREE", "AGREE_SHORT"})

#: نیت‌هایی که پاسخشان عمومی است؛ اگر گفت‌وگوی باز موضوعی داشته باشد، پاسخِ
#: موضوعی («چرا این حس رو دربارهٔ داستانش داری؟») بر آن‌ها مقدم است (Part W).
_GENERIC_THREAD_INTENTS = frozenset({"AGREE", "AGREE_SHORT", "DISAGREE", "FOLLOWUP_WHY"})

#: پرسش‌های عمومیِ روباه؛ وقتی پرسش موضوعی نباشد، هم‌دلی بر واکنشِ خنثی مقدم است
_GENERIC_QUESTION_MARKERS = ("چطوری", "چطور بود", "چه خبر", "چیکار", "چی کار",
                             "خوبی", "حالت", "حال و احوال", "روزت")


def _brain_prefers_empathy(tok, norm) -> bool:
    """آیا پیامِ احساسیِ کاربر باید پاسخِ هم‌دلانه بگیرد (نه واکنشِ خنثی)؟

    فقط در حالتِ باریک: مغز روشن، مفهومِ احساسی در همین پیام، و پیام کوتاه.
    """
    try:
        if not brain.enabled("semantics"):
            return False
        if len(norm.match.split()) > 8:
            return False
        hint = brain.semantics.suggest(tok.token_set, match_text=norm.match)
        return bool(hint) and hint.get("concept") in _EMOTION_CONCEPTS
    except Exception:
        return False


def _is_question_like(result, match_text: str) -> bool:
    """آیا این پیام یک پرسشِ محتوایی است که «جواب ندارم» برایش درست است؟

    جمله‌های کوتاهِ گفت‌وگویی («بعد چی؟»، «چی شد؟»، «خب؟») پرسشِ دانشی
    نیستند؛ روباه باید ادامه بدهد، نه خطِ «خارج از ذهنِ روباه» بگوید.
    """
    text = str(match_text or "")
    if any(marker in text for marker in _UNKNOWN_ASK_MARKERS):
        return True
    if not result.question:
        return False
    if any(word in text for word in _KNOWLEDGE_WORDS):
        return True
    return len(text.split()) >= 4


def _dynamic_answer(intent_name, result, match_text, session, facts):
    """پاسخ‌هایی که از دادهٔ خودِ پروژه/بانکِ محلی ساخته می‌شوند."""
    try:
        # توهین/تمسخر هرگز نباید پاسخِ ملایم یا دانشِ عمومی بگیرد
        if intent_name in {"INSULT", "INSULT_MILD", "MOCK_BACK"}:
            return None
        # پیامی که فقط ایموجی است (😂❤️👍) → واکنشِ متناسب با همان ایموجی
        emoji = generation.emoji_reply(session, match_text)
        if emoji is not None:
            return emoji
        # «بعد چی؟» / «چی شد؟» → ادامهٔ گفت‌وگو، هرگز «نفهمیدم»
        if intent_name == "CONTINUE_ASK":
            text_cont, fp_cont, q_cont = generation.continuation(
                session, facts.get("name"))
            if text_cont:
                return text_cont, fp_cont, q_cont
        # «دستور قفل چیکار میکنه؟» → توضیح از هندلرِ واقعیِ همان دستور
        if any(marker in match_text for marker in _EXPLAIN_MARKERS):
            name = capabilities.find_command_in(match_text)
            if name:
                text = capabilities.explain_command(name)
                if text:
                    return f"{text} 🦊", f"command_explain:{name}", None
        # «اسم من محمد هست، تو اسمت چیه؟» → اسم یاد گرفته شود و روباه خودش را بگوید
        if facts.get("name") and _asks_bot_name(match_text):
            return generation.build("NAME_INTRO", result, session,
                                    personality.Tone(humor=3, warmth=2,
                                                     verbosity=1, serious=False),
                                    facts)
        # کاربر از یک شهر حرف می‌زند (خودش یا جای دیگر) → پاسخِ شهری
        city = slots.find_city(match_text)
        if city and (intent_name != "CITY_SET" or result.question):
            text, fingerprint, _q = generation.city_line(session, city)
            if text:
                return text, fingerprint, None
        if intent_name in {"ASK_CAPABILITY", "COMMAND_ASK"}:
            text = capabilities.summary() if intent_name == "ASK_CAPABILITY" \
                else capabilities.sections()
            if text:
                return f"{text} 🦊", f"capabilities:{intent_name}", None
        if intent_name in {"SCIENCE_ASK", "FACT_REQUEST"} and intent_name not in _STUDY_INTENTS:
            text = knowledge.answer(match_text) or generation.friendly_fallback(
                session, result, name=facts.get("name"))[0]
            if text:
                return text, "knowledge", None
        # پرسشِ علمی/دانستنی که نیتِ مشخصی نگرفت — ولی حرفِ درس و امتحان
        # هرگز نباید به خطِ دانشی («ریاضی زبان الگوست...») تبدیل شود.
        if (intent_name not in _STUDY_INTENTS
                and (_is_question_like(result, match_text)
                     or result.decision in {"ignore", "clarify"})):
            text = knowledge.answer(match_text)
            if text:
                return text, "knowledge", None
    except Exception:
        return None
    return None


def _dominant(result) -> bool:
    """آیا یک نیت آن‌قدر پررنگ است که پرسیدنِ «منظورت چی بود؟» بی‌مورد باشد؟"""
    top = result.candidates[0] if result.candidates else None
    if top is None:
        return False
    runner = result.candidates[1] if len(result.candidates) > 1 else None
    second = runner.score if runner is not None else 0.0
    if top.score < config.DOMINANT_THRESHOLD:
        return False
    if max(top.keyword, top.pattern) < 0.9:
        return False
    if (top.score - second) >= 0.05:
        return True
    # دو نیتِ نزدیک اما از یک خانواده (مثلاً «حرف صمیمی» و «پرسیدن دوستی»)
    # هر دو پاسخِ گرمِ یکسانی می‌دهند؛ پرسیدنِ «منظورت کدام بود؟» فقط
    # ربات‌گونه است، پس با نیتِ اول جواب داده می‌شود.
    if runner is not None:
        from .intents import FAMILIES

        return FAMILIES.get(top.name) == FAMILIES.get(runner.name)
    return False


#: کلمه‌هایی که در پیامِ صدازدن همراهِ نام می‌آیند
_VOCATIVE_FILLERS = frozenset({
    "چطور", "خوب", "خوبی", "خوبین", "حال", "چه_حال", "هستی", "هی", "سلام",
    "داداش", "جان", "خوش", "اومدی", "زنگ", "بزن", "صدام", "صدا", "زد", "زدی",
})
_VOCATIVE_ALLOWED_EXTRA = frozenset({"روباه", "فاکس"})

#: واژه‌هایی که هرگز نام نیستند (فحش، فیلر، واکنش) — «حال عن» نباید صدازدن شود
_NOISE_TOKENS = frozenset({
    "عن", "کیر", "کص", "کون", "جق", "کس", "خایه", "لاشی", "کثافت", "گوه",
    "لاس", "هولی", "اخی", "اوهوم", "اها", "هوم", "هان", "چرت", "مزخرف",
    "دیوث", "زر", "بابا", "خب", "یعنی", "اخه", "آخه", "دیگه", "دیگ", "واسه",
})


def _vocative_name(tokens) -> str | None:
    """نامی که کاربر با آن روباه را صدا زده است («عباس چطوری؟» → عباس).

    ریشهٔ باگ: پیش‌تر **هر** واژهٔ تک‌ناشناخته «نامِ روباه» حساب می‌شد، پس
    «کارآفرینم»/«کارمندم»/«عاشقمی» پاسخِ «جانم؟ 🦊 بگو ببینم» می‌گرفتند؛ یعنی
    جملهٔ کاربر هیچ پاسخی نمی‌گرفت. حالا برای صدا‌زدن باید شاهدِ صدا‌زدن باشد:
    واژه‌ای که در همان گروه به‌عنوانِ نامِ روباه ثبت شده (``mentioned`` در
    فراخوان) یا دست‌کم یک نشانهٔ خطاب («چطوری»، «جان»، «هی»، «هستی»…) در پیام.
    """
    tokens = tuple(str(t) for t in (tokens or ()))
    if not tokens or len(tokens) > 3:
        return None
    rest = [t for t in tokens if t not in _VOCATIVE_FILLERS]
    if len(rest) != 1:
        return None
    if not (set(tokens) & _VOCATIVE_FILLERS):
        # پیامِ تک‌واژه‌ایِ ناشناخته («کارآفرینم») شاهدِ صدا‌زدن نیست.
        return None
    candidate = rest[0]
    if candidate in _VOCATIVE_ALLOWED_EXTRA or candidate in _NOISE_TOKENS:
        return None
    if candidate in _KNOWN_TOKENS:
        return None
    return nicknames.clean_name(candidate)


def _nick_line(pool, name: str) -> str:
    """یک خط از استخرِ نام، با جایگذاریِ نام (بدونِ تکرارِ پشتِ‌سرِهم)."""
    if not name:
        return ""
    for template in pool:
        line = template.replace("{nick}", name).strip()
        if line:
            return line
    return ""


def _fresh(session, text: str, intent_name: str | None) -> str | None:
    """جملهٔ تازه؛ اگر تکراری بود یک نسخهٔ متنوع، و اگر نیتِ حساس بود سکوت."""
    if not text:
        return None
    if not session.is_repeating_text(text):
        return text
    if intent_name in _STRICT_INTENTS:
        return None
    return generation.vary(session, text)


def _friendly_eligible(result, norm, tok, session=None) -> bool:
    """آیا این پیام شایستهٔ یک پاسخِ دوستانهٔ کوتاه است؟"""
    if not tok or not tok.tokens:
        return False
    tokens = tok.tokens
    if len(tokens) == 1:
        # پاسخِ یک‌کلمه‌ایِ معنادار («نمیدونم»، «خسته‌ام») هم واکنش می‌گیرد
        word = str(tokens[0])
        # «خوب»، «خسته»، «مرسی» سه‌حرفی/چهارحرفی‌اند و در چت خیلی رایج
        if len(word) < 3 or word in _TRIVIAL_WORDS:
            return False
    elif len(norm.match) < config.FRIENDLY_FALLBACK_MIN_CHARS:
        return False
    if result.serious or result.negated:
        return False
    top = result.candidates[0] if result.candidates else None
    if top is not None and top.name in _NO_FRIENDLY:
        return False
    # پاسخِ کوتاهِ آشنای چت («خوبم»، «خوبممم!»، «مرسی») هم واکنش می‌گیرد؛
    # وگرنه در گروه، کاربر یک کلمه می‌نویسد و روباه ساکت می‌ماند.
    if top is not None and top.name in _SHORT_SOCIAL_OK:
        return True
    # پرسش، خطاب به روباه، یا جملهٔ محاوره‌ای با نشانهٔ دوستانه
    if result.question or result.vocative:
        return True
    if tok.token_set & FRIENDLY_MARKERS:
        return True
    # در یک گفتگوی فعال (کاربر روی پیام روباه ریپلای زده) گفتهٔ معمولی هم
    # پاسخِ کوتاه و گرم می‌گیرد تا حس «خشک بودن» پیش نیاید.
    if session is not None and session.turns:
        return True
    return False


def _is_command_like(tokens, match: str) -> bool:
    """آیا متن یک «دستور ربات» است که نباید گفتگو گرفته شود؟"""
    if not tokens:
        return True
    if match in COMMAND_GUARD:
        return True
    if len(tokens) <= 2 and tokens[0] in COMMAND_GUARD:
        return True
    return False


class FoxHumanChat:
    """موتور مکالمه؛ یک نمونهٔ سراسری (بدون state سراسری خارج از حافظهٔ نشست)."""

    def __init__(self) -> None:
        self._rules_loaded = False
        self._warmed = False
        #: آخرین دلیلِ «جواب ندادم» برای هر (گروه، کاربر) — فقط برای شفافیت
        self._skips: dict = {}
        self.stats = {
            "processed": 0,
            "answered": 0,
            "clarified": 0,
            "ignored": 0,
            "blocked": 0,
            "budget_exceeded": 0,
        }

    # -- آماده‌سازی --------------------------------------------------------
    def _ensure_rules(self) -> None:
        if self._rules_loaded:
            return
        self._rules_loaded = True
        try:
            improvement.load_active_rules()
        except Exception:
            pass

    def warmup(self) -> bool:
        """گرم‌کردن تنبل‌ها (بانک نام‌ها، ترجمهٔ لحن، قواعد) بیرون از مسیر پیام.

        اولین پیام واقعی هر گروه ~۱۰–۲۰ms صرف import تنبل می‌کند؛ با فراخوانی
        این تابع در پس‌زمینه (همان لحظه که مالک موتور را روشن می‌کند) هزینهٔ
        اولین پیام کاربران هم نزدیک صفر می‌شود.
        """
        if self._warmed:
            return False
        self._warmed = True
        try:
            self._ensure_rules()
            # سنگین‌ترین بارگذاری تنبل پروژه: بانک ~۲۴٬۵۰۰ نام فارسی
            from modules.persian_names import is_known_name

            is_known_name("علی")
            from economy import name_filter

            name_filter.classify("علی")
            from modules.group_memory import get_name

            get_name(0, 0)
            from modules.time_utils import now_local

            now_local()
            from modules.jokes import get_joke

            get_joke(0)
            from modules import did_you_know

            did_you_know.get_fact()
            # فهرستِ واقعیِ دستورها (برای «چه دستوراتی داری؟») یک بار ساخته شود
            capabilities.warmup()
            # گرم‌کردن مسیر پردازش یک پیام نمونه
            norm = normalizer.normalize("سلام روباه چطوری")
            tok = tokenizer.tokenize(norm.match)
            probe = memory.session(0, 0, now=time.monotonic())
            understanding_module.classify(tok, norm, probe)
            return True
        except Exception:
            return False

    # -- دروازه‌های مجاز بودن ---------------------------------------------
    def allowed(self, chat_id, user_id) -> bool:
        """آیا این کاربر در این گروه مجاز به گفتگو با موتور است؟"""
        if not config.feature_available():
            return False
        if not access.engine_enabled(chat_id):
            return False
        return access.is_allowed(chat_id, user_id)

    # -- دلیلِ سکوت ---------------------------------------------------------
    def _note_skip(self, chat_id, user_id, reason: str, stamp: float) -> None:
        """آخرین دلیلِ «جواب ندادم» برای همین کاربر؛ فقط برای شفافیت/لاگ."""
        try:
            self._skips[(str(chat_id), str(user_id))] = (reason, stamp)
            if len(self._skips) > 2000:
                oldest = min(self._skips, key=lambda k: self._skips[k][1])
                self._skips.pop(oldest, None)
        except Exception:
            pass

    def last_skip(self, chat_id, user_id, *, within: float = 20.0,
                  now: float | None = None):
        """دلیلِ آخرین سکوت (اگر تازه باشد) یا ``None``."""
        entry = self._skips.get((str(chat_id), str(user_id)))
        if not entry:
            return None
        reason, stamp = entry
        moment = time.monotonic() if now is None else now
        if moment - stamp > within:
            return None
        return reason

    # -- پردازش -----------------------------------------------------------
    def consider(self, chat_id, user_id, text, *, now: float | None = None,
                 reply_to=None):
        """تصمیم برای یک پیام + ثبتِ پاسخ در وضعیتِ مکالمه (Part X).

        ثبتِ پاسخ این‌جا (و نه در تک‌تکِ مسیرها) انجام می‌شود تا **همهٔ**
        مسیرهای پاسخ — نیت، Pattern، مغز، followthrough، قالب‌ها — در حافظهٔ
        مکالمه دیده شوند و روباه حرفِ خودش را فراموش نکند.
        """
        stamp = time.monotonic() if now is None else now
        decision = self._consider(chat_id, user_id, text, now=stamp,
                                  reply_to=reply_to)
        if decision is not None and getattr(decision, "text", ""):
            try:
                if brain.enabled("dialogue"):
                    talk = brain.dialogue.peek(chat_id, user_id)
                    if talk is not None:
                        cleaned, reason = brain.dialogue.sanitize(
                            talk, decision.text)
                        if reason == "dropped_question" and cleaned:
                            decision = Decision(
                                kind=decision.kind, text=cleaned,
                                intent=decision.intent, score=decision.score,
                                fingerprint=decision.fingerprint,
                                facts=dict(decision.facts or {}))
                        elif reason == "repeated_question":
                            decision = Decision(
                                kind=decision.kind,
                                text=brain.dialogue.fallback_line(),
                                intent=decision.intent, score=decision.score,
                                fingerprint=decision.fingerprint,
                                facts=dict(decision.facts or {}))
                    brain.dialogue.remember_reply(
                        chat_id, user_id, text=decision.text,
                        fingerprint=getattr(decision, "fingerprint", "") or "",
                        now=stamp)
            except Exception:
                pass
        return decision

    def _consider(self, chat_id, user_id, text, *, now: float | None = None,
                  reply_to=None):
        """تصمیم برای یک پیام (مسیرِ اصلی). ``None`` = هیچ پاسخی نده."""
        stamp = time.monotonic() if now is None else now
        self._ensure_rules()

        raw = str(text or "").strip()
        # پیامِ تک‌ایموجی («👍»، «🔥») از سدِ حداقلِ طول رد نمی‌شود ولی جواب دارد.
        if len(raw) < config.MIN_TEXT_CHARS and generation.emoji_kind(raw) is None:
            return None
        if len(raw) > config.MAX_TEXT_CHARS:
            raw = raw[: config.MAX_TEXT_CHARS]

        norm = normalizer.normalize(raw)
        if not normalizer.is_meaningful(norm.match):
            # پیامِ فقط‌ایموجی («😂😂»، «❤️») هم جواب دارد؛ فقط پیامِ خالی/بی‌معنا نه.
            if generation.emoji_kind(norm.match) is None:
                self.stats["blocked"] += 1
                return None

        tok = tokenizer.tokenize(norm.match)
        if _is_command_like(tok.tokens, norm.match):
            self.stats["blocked"] += 1
            return None

        session = memory.session(chat_id, user_id, now=stamp)

        # ۰) نامِ انتخابیِ گروه: «اسمت رو بذارم عباس» / «از الان عباس هستی» و
        #    بعد از آن، صدازدن با همان نام («عباس چطوری؟»).
        nick = nicknames.get(chat_id)
        rename_request = nicknames.detect_rename(norm.match, tok.tokens)
        if rename_request:
            self.stats["processed"] += 1
            if nicknames.set(chat_id, rename_request, user_id):
                text_out = _nick_line(RENAME_LINES, rename_request)
                if text_out:
                    session.record_answer("rename", _question_from_text(text_out), stamp, text_out)
                    _set_pending(session, stamp)
                    memory.mark_group_reply(chat_id, stamp)
                    self.stats["answered"] += 1
                    return Decision(kind="answer", text=text_out,
                                    intent="BOT_RENAME", score=1.0,
                                    fingerprint="rename", facts={})
        elif nicknames.confirms_rename(norm.match, nick):
            self.stats["processed"] += 1
            text_out = _nick_line(RENAME_AGAIN_LINES, nick)
            if text_out:
                session.record_answer("rename-again", _question_from_text(text_out), stamp, text_out)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                return Decision(kind="answer", text=text_out,
                                intent="BOT_RENAME", score=1.0,
                                fingerprint="rename-again", facts={})

        # روباه می‌داند کاربر روی کدام پیامِ خودش ریپلای زده است
        target = _int_or_none(reply_to)
        if target is not None:
            session.reply_target = target
        self.stats["processed"] += 1

        # کنترل هم‌زمانی هر نشست (پیش‌فرض خاموش؛ فقط اگر PENDING_WINDOW > 0)
        if PENDING_WINDOW_SECONDS > 0 and stamp < session.pending_until:
            self.stats["blocked"] += 1
            self._note_skip(chat_id, user_id, "busy", stamp)
            return None
        # فاصلهٔ پاسخ‌های همین کاربر (پیش‌فرض ۰ = بی‌محدودیت)
        if (config.USER_COOLDOWN_SECONDS > 0
                and (stamp - session.last_bot_at) < config.USER_COOLDOWN_SECONDS):
            self.stats["blocked"] += 1
            self._note_skip(chat_id, user_id, "user_cooldown", stamp)
            return None
        # سقف پاسخ هر گروه در دقیقه
        if not memory.group_allows_reply(chat_id, stamp):
            self.stats["blocked"] += 1
            self._note_skip(chat_id, user_id, "group_rate", stamp)
            return None

        # ۸) استخراج اطلاعات کاربر از همین پیام (پیش از تولید پاسخ)
        new_facts = slots.extract(norm.match)
        if not new_facts and _session_asked_for_name(session):
            # «اسمت چیه؟» → کاربر فقط نوشت «حسین»: همان نام یاد گرفته شود.
            bare_name = slots.looks_like_name(norm.match)
            if bare_name:
                new_facts = {"name": bare_name}
        for slot_name, value in new_facts.items():
            memory.set_fact(chat_id, user_id, slot_name, value)
        facts = memory.facts(chat_id, user_id)

        # ۵–۷) درک زبان و انتخاب مفهوم
        result = understanding_module.classify(tok, norm, session)
        intent_name = result.best
        score = result.score
        decision_kind = result.decision

        # اگر همین پیام اطلاعات تازه داده بود، پاسخِ «یاد گرفتم» اولویت دارد
        if new_facts:
            first_slot = next(iter(new_facts))
            forced = slots.FACT_INTENTS.get(first_slot)
            if forced:
                intent_name = forced
                score = 0.99
                decision_kind = "answer"

        # پیامِ دارای فیلر/فحشِ بی‌ربط و بدونِ نیتِ روشن: پاسخِ احوال‌پرسیِ
        # اشتباه داده نشود؛ برود به واکنشِ وابسته به شکلِ پیام.
        if ((tok.token_set & _NOISE_TOKENS) and score < config.ANSWER_THRESHOLD
                and intent_name not in _STRICT_INTENTS):
            intent_name = None
            decision_kind = "ignore"
            score = 0.0

        # ── لایهٔ افزونه‌ایِ مغز (Part U/V): خوانشِ پیام + ثبتِ موضوع ───────
        # یک‌بار پیام «خوانده» می‌شود (نوع، احساس، مفهوم، نام، جنبه) و همان
        # خوانش هم به حافظهٔ موضوع می‌رود و هم به پاسخ‌ساز. هیچ تصمیمی اینجا
        # گرفته نمی‌شود؛ هزینه: چند جست‌وجوی دیکشنری روی فهرست‌های کوچک.
        reading_view = None
        try:
            if brain.enabled("topic") or brain.enabled("compose") or brain.enabled("semantics"):
                reading_view = brain.reading.read(
                    norm.match, tok.tokens,
                    previous_concept=brain.topic.current(chat_id, user_id, now=stamp),
                    pending_question=(followthrough.open_question(session, stamp)
                                      or brain.topic.thread_question(
                                          chat_id, user_id, now=stamp)),
                )
                if brain.enabled("topic"):
                    brain.topic.observe(chat_id, user_id, tok.token_set, intent_name,
                                        match_text=norm.match, reading=reading_view,
                                        now=stamp)
        except Exception:
            reading_view = None

        session.record_turn(intent_name, result.family, score, stamp)
        session.clear_clarify()

        # ۰.۱) Part X: وضعیتِ مکالمه، کنشِ گفتاری و تعهدهای بازِ روباه.
        #      اگر روباه قولی داده باشد («بگو» در جوابِ «نوبتِ منم هست…») یا
        #      کاربر به گزینه‌های قبلی اشاره کند («دومی»)، همان‌جا پاسخ ساخته
        #      می‌شود؛ وگرنه هیچ‌چیز عوض نمی‌شود و مسیرهای قبلی کار می‌کنند.
        dialogue_decision = self._dialogue_step(
            chat_id, user_id, session, facts, stamp, tok, norm, reading_view,
            intent_name, score, result, new_facts)
        if dialogue_decision is not None:
            return dialogue_decision

        # ۰) «عباس چطوری؟» / «عباس» — صدازدن با نامِ روباه در این گروه یا با
        #    نامی که کاربر برای روباه صدا می‌زند. اگر پیام نیتِ دیگری نداشته
        #    باشد، جوابِ صدا‌زدن داده می‌شود (نه جملهٔ تصادفی).
        if decision_kind in {"ignore", "clarify", "answer"}:
            called = (
                nicknames.mentioned(norm.match, nick)
                or nicknames.mentioned(norm.match, _vocative_name(tok.tokens))
            )
            # Part V: اگر همین واژه جوابِ پرسشِ خودِ روباه است (مثلاً «چه فیلمی
            # دیدی؟» → «اینترستلار»)، صدا‌زدن حساب نمی‌شود؛ وگرنه هر جوابِ
            # یک‌کلمه‌ای «جانم؟» می‌گرفت.
            if called and brain.enabled("compose") and reading_view is not None:
                # فقط وقتی موضوعِ باز «نام‌دار» است (فیلم/بازی/موسیقی/سفر)؛
                # صدازدنِ معمولی («عباس») دست‌نخورده می‌ماند.
                if (reading_view.answers_question and reading_view.entities
                        and brain.topic.current(chat_id, user_id, now=stamp)
                        in brain.reading.NAME_FRIENDLY):
                    called = False
            if (called and intent_name not in _NICK_BLOCKING
                    and (intent_name is None or score < config.DOMINANT_THRESHOLD)):
                asks_how = bool(tok.token_set & {"چطور", "خوب", "خوبی", "چه_حال", "حال"})
                pool = NICK_HOW_LINES if asks_how else NICK_CALL_LINES
                text_out = _nick_line(pool, nick or _vocative_name(tok.tokens) or "")
                if text_out:
                    session.record_answer("nick-call", _question_from_text(text_out), stamp, text_out)
                    _set_pending(session, stamp)
                    memory.mark_group_reply(chat_id, stamp)
                    self.stats["answered"] += 1
                    return Decision(kind="answer", text=text_out,
                                    intent="CALL_NAME", score=1.0,
                                    fingerprint="nick-call", facts=new_facts)

        # اگر بچه‌های گروه اسمی برای روباه گذاشته باشند، همین نام را می‌گوید.
        if nick and intent_name in {"ASK_BOT_NAME", "ASK_IDENTITY"}:
            text_out = _nick_line(BOT_NAME_LINES, nick)
            if text_out:
                session.record_answer("nick-name", _question_from_text(text_out), stamp, text_out)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                return Decision(kind="answer", text=text_out, intent=intent_name,
                                score=max(score, config.ANSWER_THRESHOLD),
                                fingerprint="nick-name", facts=new_facts)

        # ۰) پاسخ‌های داینامیکِ محلی (بدون API): دانشِ عمومی و قابلیت‌های خودِ ربات
        dynamic = _dynamic_answer(intent_name, result, norm.match, session, facts)
        if dynamic is not None:
            dyn_text, dyn_fp, dyn_question = dynamic
            if dyn_text and not session.is_repeating_text(dyn_text):
                session.record_answer(dyn_fp, dyn_question or _question_from_text(dyn_text), stamp, dyn_text)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                improvement.record(
                    chat_id, user_id, norm.match, "answered",
                    intent=intent_name, score=score, candidates=result.candidates,
                )
                return Decision(
                    kind="answer", text=dyn_text, intent=intent_name,
                    score=max(score, config.ANSWER_THRESHOLD),
                    fingerprint=dyn_fp, facts=new_facts,
                )

        # ۰.۵) کاربر دارد به پرسشِ خودِ روباه جواب می‌دهد: پاسخ باید به همان
        # چیزی که گفت واکنش بدهد (نه سکوت، نه جملهٔ بی‌ربط، نه «خارج از ذهن»).
        pending_question = followthrough.open_question(session, stamp)
        if (pending_question
                and (decision_kind in {"ignore", "clarify"}
                     or intent_name in {"NOTHING", "CONTINUE_ASK"})
                and (intent_name not in _STRICT_INTENTS
                     or intent_name in {"NOTHING", "CONTINUE_ASK"})
                # اگر نیتِ شناسایی‌شده‌ای دارد (مثلاً «بوس بده» = شیطنت)، همان
                # جواب می‌دهد؛ مسیرِ «پاسخ به سؤال» فقط برای حرفِ بی‌نیت است.
                and (intent_name in {"NOTHING", "CONTINUE_ASK"}
                     or not result.candidates
                     or result.candidates[0].score
                     < config.FOLLOWTHROUGH_MAX_SCORE)
                and not _is_question_like(result, norm.match)
                and not _brain_prefers_empathy(tok, norm)
                # Part V: اگر جواب یک «نام» است و دربارهٔ موضوعی است که خودمان
                # پرسیدیم (فیلم/بازی/موسیقی/سفر)، پاسخِ محتوامحور مناسب‌تر از
                # واکنشِ عمومی است.
                and not (brain.enabled("compose") and reading_view is not None
                         and reading_view.entities
                         and brain.topic.current(chat_id, user_id, now=stamp)
                         in brain.reading.NAME_FRIENDLY)
                and len(norm.match.split()) <= 12):
            ft_text, ft_fp, _ft_question = followthrough.respond(
                session, pending_question, norm.match,
                name=facts.get("name"), now=stamp)
            if ft_text and not session.is_repeating_text(ft_text):
                session.record_answer(ft_fp, _ft_question, stamp, ft_text)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                improvement.record(
                    chat_id, user_id, norm.match, "answered",
                    intent=intent_name, score=score, candidates=result.candidates,
                )
                return Decision(
                    kind="answer", text=ft_text, intent=intent_name or "FOLLOWTHROUGH",
                    score=score, fingerprint=ft_fp, facts=new_facts,
                )

        if decision_kind == "ignore":
            # ۰) نمونهٔ یادگیری: پیام‌هایی که موتور مطمئن نفهمید (فقط واژه‌های
            #    ناشناخته، محدود و بدونِ اعمالِ خودکار).
            if brain.enabled("learn"):
                try:
                    unknown = [token for token in tok.tokens
                               if token not in _KNOWN_TOKENS]
                    if unknown:
                        brain.learn.note(unknown, now=stamp)
                except Exception:
                    pass
            # گفتهٔ دوستانه‌ای که نیتِ مشخصی ندارد: به‌جای سکوت، یک پاسخِ
            # کوتاهِ تازه (هرگز تکراری) داده می‌شود — «بعضی سوالات رو جواب
            # نمی‌ده» را همین مسیر می‌بندد.
            if (_is_question_like(result, norm.match) and config.FRIENDLY_FALLBACK
                    and intent_name not in _STRICT_INTENTS):
                text_out, fingerprint, question = generation.out_of_scope(session)
                if text_out and not session.is_repeating_text(text_out):
                    session.record_answer(fingerprint, question or _question_from_text(text_out), stamp, text_out)
                    _set_pending(session, stamp)
                    memory.mark_group_reply(chat_id, stamp)
                    self.stats["answered"] += 1
                    improvement.record(
                        chat_id, user_id, norm.match, "out_of_scope",
                        intent=intent_name, score=score,
                        candidates=result.candidates,
                    )
                    return Decision(
                        kind="answer", text=text_out, intent=None, score=score,
                        fingerprint=fingerprint, facts=new_facts,
                    )
            # ۲) لایهٔ مغز: پاسخِ مفهوم‌محور یا جملهٔ ساخته‌شده (اگر داشت)
            brain_decision = self._brain_answer(
                chat_id, user_id, tok, session, facts, stamp, result, new_facts,
                norm.match, reading_view)
            if brain_decision is not None:
                return brain_decision

            shaped = generation.shape_reaction(session, norm, tok.tokens)
            if shaped and shaped[0] and not session.is_repeating_text(shaped[0]):
                text_out, fingerprint, _q = shaped
                session.record_answer(fingerprint, None, stamp, text_out)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                improvement.record(
                    chat_id, user_id, norm.match, "shape",
                    intent=intent_name, score=score, candidates=result.candidates,
                )
                return Decision(kind="answer", text=text_out, intent=None,
                                score=score, fingerprint=fingerprint, facts=new_facts)
            if (_friendly_eligible(result, norm, tok, session)
                    and config.FRIENDLY_FALLBACK):
                text_out, fingerprint, question = generation.friendly_fallback(
                    session, result, name=facts.get("name"))
                if text_out and not session.is_repeating_text(text_out):
                    session.record_answer(fingerprint, question or _question_from_text(text_out), stamp, text_out)
                    _set_pending(session, stamp)
                    memory.mark_group_reply(chat_id, stamp)
                    self.stats["answered"] += 1
                    improvement.record(
                        chat_id, user_id, norm.match, "friendly",
                        intent=intent_name, score=score,
                        candidates=result.candidates,
                    )
                    return Decision(
                        kind="answer",
                        text=text_out,
                        intent=None,
                        score=score,
                        fingerprint=fingerprint,
                        facts=new_facts,
                    )
            self.stats["ignored"] += 1
            improvement.record(
                chat_id, user_id, norm.match, "ignored",
                intent=intent_name, score=score, candidates=result.candidates,
            )
            return None

        # ۰.۵۵) Part W: پیامِ کوتاهِ «چرا؟/واسه چی؟» به پیامِ قبلی اشاره دارد؛
        #       پاسخ باید از همان گفت‌وگو ساخته شود، نه یک «آره/موافقم»ِ جدا.
        #       فقط وقتی نقشه‌ساز روشن است و موضوعی در حافظه هست.
        if (brain.enabled("planner") and reading_view is not None
                and brain.plan.why_followup(reading_view)
                # پرسشِ بازِ خودمان اولویت دارد («روباه چیکار می‌کنی؟» → «چرا؟»
                # باید همان نیت را ادامه دهد، نه یک سؤالِ تازه).
                and not followthrough.open_question(session, stamp)
                and (score < config.DOMINANT_THRESHOLD
                     or intent_name in _GENERIC_THREAD_INTENTS)
                and (brain.state.get(chat_id, user_id, stamp).concept
                     or brain.state.get(chat_id, user_id, stamp).thread.get("concept"))):
            try:
                brain_decision = self._brain_answer(
                    chat_id, user_id, tok, session, facts, stamp, result,
                    new_facts, norm.match, reading_view)
            except Exception as error:  # noqa: BLE001 - مسیرِ پیام نباید بشکند
                _note_brain_error(error)
                brain_decision = None
            if brain_decision is not None:
                return brain_decision

        # ۰.۵۷) Part W: نظرِ منفی دربارهٔ موضوعِ بازِ همین گفت‌وگو ⇒ واکنشِ
        #       متناسب با همان موضوع («داستانش نگرفتت؛ چی اذیتت کرد؟») به‌جای
        #       یک «نظرت محترمه»ی جدا از بحث.
        if (brain.enabled("planner") and reading_view is not None
                and reading_view.kind == brain.reading.STANCE
                and reading_view.polarity < 0
                # نیتِ قویِ خودش («از مدرسه بدم میاد» = SCHOOL_HATE) گرفته نشود
                and (score < config.DOMINANT_THRESHOLD
                     or intent_name in _GENERIC_THREAD_INTENTS)
                and (brain.state.get(chat_id, user_id, stamp).concept
                     or brain.state.get(chat_id, user_id, stamp).thread.get("concept"))):
            try:
                brain_decision = self._brain_answer(
                    chat_id, user_id, tok, session, facts, stamp, result,
                    new_facts, norm.match, reading_view)
            except Exception as error:  # noqa: BLE001 - مسیرِ پیام نباید بشکند
                _note_brain_error(error)
                brain_decision = None
            if brain_decision is not None:
                return brain_decision

        # ۰.۶) Part V: ادامهٔ روشنِ یک موضوعِ باز، حتی وقتی نیتِ گرفته‌شده عمومی
        #      است («آره خیلی جالب بود» = AGREE). در این حالت پاسخِ محتوامحور
        #      دربارهٔ همان موضوع می‌آید، نه یک «موافقم»ِ جدا از بحث.
        if (brain.enabled("compose") and reading_view is not None
                # فقط «موافقتِ» کوتاه در جوابِ پرسشِ خودمان؛ تعریف/خنده/اسلنگ
                # همان مسیرِ خودشان را می‌روند.
                and intent_name in _THREAD_FILLERS
                and reading_view.answers_question
                and reading_view.is_short
                and reading_view.relates >= 0.5
                and reading_view.dominant_concept not in _EMOTION_CONCEPTS):
            try:
                brain_decision = self._brain_answer(
                    chat_id, user_id, tok, session, facts, stamp, result,
                    new_facts, norm.match, reading_view)
            except Exception as error:  # noqa: BLE001 - مسیرِ پیام نباید بشکند
                _note_brain_error(error)
                brain_decision = None
            if brain_decision is not None:
                return brain_decision

        intent = INTENT_INDEX.get(intent_name)
        if intent is None:
            self.stats["ignored"] += 1
            return None

        tone = personality.evaluate(intent, result, session)
        session.tone = "serious" if tone.serious else "normal"
        session.humor = tone.humor

        if (decision_kind == "clarify"
                # خطِ «خارج از ذهن» (قاعدهٔ ثابتِ محصول) اولویت دارد و لایهٔ
                # مفهومی هرگز جای آن را نمی‌گیرد.
                and not _is_question_like(result, norm.match)
                and (intent_name is None or score < config.DOMINANT_THRESHOLD)):
            brain_decision = self._brain_answer(
                chat_id, user_id, tok, session, facts, stamp, result, new_facts,
                norm.match, reading_view)
            if brain_decision is not None:
                return brain_decision

        if decision_kind == "clarify" and _dominant(result):
            text_out, fingerprint, question = generation.build(
                result.best, result, session, tone, facts)
            if (text_out and not session.is_repeating_text(text_out)):
                session.record_answer(fingerprint, question or _question_from_text(text_out), stamp, text_out)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                improvement.record(
                    chat_id, user_id, norm.match, "answered",
                    intent=intent_name, score=score, candidates=result.candidates,
                )
                return Decision(
                    kind="answer", text=text_out, intent=intent_name,
                    score=score, fingerprint=fingerprint, facts=new_facts,
                )

        if decision_kind == "clarify" and intent_name in _STRICT_INTENTS:
            text_out, fingerprint, question = generation.build(
                intent_name, result, session, tone, facts)
            if text_out and not session.is_repeating_text(text_out):
                session.record_answer(fingerprint, question or _question_from_text(text_out), stamp, text_out)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                improvement.record(
                    chat_id, user_id, norm.match, "answered",
                    intent=intent_name, score=score, candidates=result.candidates,
                )
                return Decision(
                    kind="answer", text=text_out, intent=intent_name, score=score,
                    fingerprint=fingerprint, facts=new_facts,
                )

        if (decision_kind == "clarify" and config.FRIENDLY_FALLBACK
                and _is_question_like(result, norm.match)
                and intent_name not in _STRICT_INTENTS
                # اگر یک نیتِ محتمل هست، همان جواب می‌دهد؛ خطِ «خارج از ذهن»
                # فقط وقتی است که هیچ نیتی حتی به آستانهٔ غالب نرسیده باشد.
                and (not result.candidates
                     or result.candidates[0].score < config.DOMINANT_THRESHOLD)):
            text_out, fingerprint, _q = generation.out_of_scope(session)
            if text_out and not session.is_repeating_text(text_out):
                session.record_answer(fingerprint, _question_from_text(text_out), stamp, text_out)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                improvement.record(
                    chat_id, user_id, norm.match, "out_of_scope",
                    intent=intent_name, score=score, candidates=result.candidates,
                )
                return Decision(
                    kind="answer", text=text_out, intent=intent_name, score=score,
                    fingerprint=fingerprint, facts=new_facts,
                )

        if decision_kind == "clarify" and not result.question and config.FRIENDLY_FALLBACK:
            # جملهٔ دوستانه/عاطفی که مدل مطمئن نیست، نباید جوابِ سردِ
            # «نفهمیدم» بگیرد؛ یک واکنشِ گرمِ کوتاه داده می‌شود.
            warm_text, warm_fp, warm_q = generation.friendly_fallback(
                session, result, name=facts.get("name"))
            if warm_text and not session.is_repeating_text(warm_text):
                session.record_answer(warm_fp, warm_q or _question_from_text(warm_text), stamp, warm_text)
                _set_pending(session, stamp)
                memory.mark_group_reply(chat_id, stamp)
                self.stats["answered"] += 1
                improvement.record(
                    chat_id, user_id, norm.match, "friendly",
                    intent=intent_name, score=score, candidates=result.candidates,
                )
                return Decision(
                    kind="answer", text=warm_text, intent=intent_name,
                    score=score, fingerprint=warm_fp, facts=new_facts,
                )

        if decision_kind == "clarify":
            text_out, fingerprint, question = generation.clarify(result, session, facts)
            if session.is_repeating_text(text_out):
                self.stats["ignored"] += 1
                return None
            session.record_answer(fingerprint, question or _question_from_text(text_out), stamp, text_out)
            _set_pending(session, stamp)
            session.last_bot_at = stamp
            memory.mark_group_reply(chat_id, stamp)
            self.stats["clarified"] += 1
            improvement.record(
                chat_id, user_id, norm.match, "clarified",
                intent=intent_name, score=score, candidates=result.candidates,
            )
            return Decision(
                kind="clarify",
                text=text_out,
                intent=intent_name,
                score=score,
                fingerprint=fingerprint,
                facts=new_facts,
            )

        # ۹–۱۱) تولید پاسخ پویا + شخصیت + ضدتکرار
        text_out, fingerprint, question = generation.build(
            intent_name, result, session, tone, facts
        )
        if not text_out:
            self.stats["ignored"] += 1
            return None

        text_out = _fresh(session, text_out, intent_name)
        if not text_out:
            self.stats["ignored"] += 1
            return None
        session.record_answer(fingerprint, question or _question_from_text(text_out), stamp, text_out)
        _set_pending(session, stamp)
        memory.mark_group_reply(chat_id, stamp)
        self.stats["answered"] += 1
        improvement.record(
            chat_id, user_id, norm.match, "answered",
            intent=intent_name, score=score, candidates=result.candidates,
        )
        if session.answered % 10 == 0:
            try:
                memory.append_history(chat_id, user_id, intent_name, result.family or "")
            except Exception as error:  # noqa: BLE001 - خطای جانبی
                _soft_fail(error)

        return Decision(
            kind="answer",
            text=text_out,
            intent=intent_name,
            score=score,
            fingerprint=fingerprint,
            facts=new_facts,
        )

    # -- لایهٔ افزونه‌ایِ مغز (Part U) ---------------------------------------
    def _record_brain_answer(self, chat_id, user_id, session, stamp, tok,
                             text: str, fingerprint: str, *, label: str,
                             hint: dict | None, new_facts, result,
                             question: str | None = None):
        """ثبتِ پاسخِ مغز در حافظه‌ها و ساختنِ Decision (یک‌جا، بی‌تکرار)."""
        session.record_answer(fingerprint, question, stamp, text)
        _set_pending(session, stamp)
        memory.mark_group_reply(chat_id, stamp)
        if str(text or "").strip().endswith(("؟", "?")):
            try:
                brain.topic.remember_question(chat_id, user_id, "composed",
                                              text=text, now=stamp)
            except Exception as error:  # noqa: BLE001 - خطای جانبی
                _soft_fail(error)
        self.stats["answered"] += 1
        improvement.record(
            chat_id, user_id, tok.tokens, label,
            intent=(hint or {}).get("intent"),
            score=(hint or {}).get("score", 0.0),
            candidates=result.candidates if result is not None else None,
        )
        return Decision(kind="answer", text=text,
                        intent=(hint or {}).get("intent"),
                        score=(hint or {}).get("score", 0.0),
                        fingerprint=fingerprint, facts=new_facts or {})

    def _dialogue_step(self, chat_id, user_id, session, facts, stamp, tok, norm,
                       reading_view, intent_name, score, result, new_facts):
        """Part X: پاسخ بر اساسِ وضعیتِ مکالمه و تعهدهای روباه.

        سه حالت (و فقط همین سه) پاسخ را از این‌جا می‌سازند تا هیچ رفتاری
        دست‌نخورده نماند:

        ۱. **قولِ باز** — روباه وعده داده («یه چیزی بگم؟»، «داستان تعریف
           کنم؟») و کاربر می‌گوید «بگو»/«آره» ⇒ همان قول انجام می‌شود.
        ۲. **انتخاب از گزینه** — «دومی» با گزینه‌های ثبت‌شدهٔ پیامِ قبلیِ
           روباه به همان گزینه ارجاع داده می‌شود.
        ۳. **پیامِ مبهمِ بی‌زمینه** — «بگو» بدونِ هیچ قول/موضوعی ⇒ پرسشِ
           صادقانه («دربارهٔ چی بگم؟»)، نه محتوای خیالی.

        هر پاسخ پیش از برگشت از فیلترِ ``dialogue.check`` می‌گذرد (تکرارِ همان
        سؤال، همان جمله، یا درخواستِ دوبارهٔ حرف‌زدن از کاربر رد می‌شود).
        """
        if not brain.enabled("dialogue"):
            return None
        try:
            talk = brain.dialogue.observe(
                chat_id, user_id, text=norm.match, reading=reading_view,
                intent=intent_name, now=stamp)
        except Exception as error:
            return None
        act = talk.last_user_act
        concept = getattr(reading_view, "dominant_concept", None) or \
            (talk.topic or {}).get("concept")

        # ۱) قولِ باز ⇒ انجامِ همان قول
        commitment = brain.dialogue.due(talk, act, norm.match)
        if commitment is not None:
            text_out, fingerprint = brain.offers.fulfill(
                commitment.kind, chat_id=chat_id)
            if text_out and brain.dialogue.check(talk, text_out, fingerprint)[0]:
                brain.dialogue.close(talk, commitment)
                return self._record_brain_answer(
                    chat_id, user_id, session, stamp, tok, text_out,
                    fingerprint, label="dialogue", hint=None, new_facts=new_facts,
                    result=result)

        # ۲) انتخاب از گزینه‌های پیامِ قبلیِ روباه («دومی»)
        if act in (brain.dialogue.CHOICE, brain.dialogue.AGREE) and talk.options:
            index, option = brain.dialogue.choose(talk, norm.match)
            if index >= 0:
                reply = brain.plan.plan_for_choice(
                    option, concept=concept, tone=session.tone,
                    phase=talk.last_phase, options=talk.options)
                text_out = brain.realize.best(
                    reply, avoid=list(session.texts)[-4:])[0]
                if text_out and brain.dialogue.check(talk, text_out)[0]:
                    return self._record_brain_answer(
                        chat_id, user_id, session, stamp, tok, text_out,
                        "dialogue:choice", label="dialogue", hint=None,
                        new_facts=new_facts, result=result)

        # ۳) درخواستِ داستان: اول پیشنهاد (قول ثبت می‌شود)، بعد انجام
        if (act in (brain.dialogue.COMMAND, brain.dialogue.STATEMENT)
                and brain.offers.wants_story(norm.match)
                and (intent_name is None or score < config.DOMINANT_THRESHOLD)):
            offer = "می‌خوای برات یه داستانِ کوتاه تعریف کنم؟"
            if brain.dialogue.check(talk, offer)[0]:
                return self._record_brain_answer(
                    chat_id, user_id, session, stamp, tok, offer,
                    "dialogue:offer", label="dialogue", hint=None,
                    new_facts=new_facts, result=result, question=offer)

        # ۴) «بگو» بدونِ هیچ قول/موضوعی: پرسشِ صادقانه (نه محتوای خیالی)
        if (act in (brain.dialogue.COMMAND, brain.dialogue.PROMISE_REQUEST)
                # فقط وقتی پیام چیزی جز «بگو» نیست و نیتِ روشنی هم ندارد
                # («شعر بگو» ⇒ POEM_REQUEST، «داستان بگو» ⇒ قولِ داستان)
                and len(reading_view.words if reading_view else ()) <= 3
                and (intent_name is None or score < config.DOMINANT_THRESHOLD)
                and not talk.open_commitments() and not talk.options
                and not talk.awaiting):
            reply = brain.plan.plan_for_topic_request(
                concept=concept, tone=session.tone)
            text_out = brain.realize.best(
                reply, avoid=list(session.texts)[-4:])[0]
            if text_out and brain.dialogue.check(talk, text_out)[0]:
                return self._record_brain_answer(
                    chat_id, user_id, session, stamp, tok, text_out,
                    "dialogue:ask-topic", label="dialogue", hint=None,
                    new_facts=new_facts, result=result, question=text_out)
        return None

    def _brain_answer(self, chat_id, user_id, tok, session, facts, stamp,
                      result, new_facts, match_text: str = "",
                      reading_view=None):
        """پاسخِ افزودنیِ مغز یا ``None``.

        ترتیبِ تصمیم (Part V روی Part U سوار شده، بدونِ حذفِ هیچ مرحله‌ای):

        ۱. **محتوامحور**: نامی که کاربر گفت / واکنشِ کوتاهش / خبری که داد →
           پاسخ از دلِ همان محتوا ساخته می‌شود.
        ۲. **مفهوم‌محور (Part U)**: پیشنهادِ نیتِ همان مفهوم و پاسخِ خودِ نیت
           (برای پیام‌های احساسی این مرحله اولویت دارد و دست‌نخورده است).
        ۳. **ترکیبِ عمومی (Part U)**: اگر مفهوم داشت ولی قالبِ محتوامحور
           جواب نداد.
        ۴. **پرسشِ روشن‌کنندهٔ مرتبط (Part V)**: فقط اگر پیام به موضوعِ باز
           مربوط باشد و همین پرسش دو بار پشتِ‌سرِهم پرسیده نشده باشد.

        هر مرحله در برابرِ خطا ایمن است؛ اگر هیچ‌کدام جواب نداد ``None``
        برمی‌گردد و موتور همان مسیرهای قبلی (shape/friendly/…) را می‌رود.
        """
        try:
            if not (brain.enabled("semantics") or brain.enabled("compose")):
                return None
            emotional = False
            concept = None
            if reading_view is not None:
                concept = reading_view.dominant_concept
                emotional = concept in brain.reading.EMOTIONAL_CONCEPTS
            hint = None
            if brain.enabled("semantics"):
                current = brain.state.get(chat_id, user_id, stamp).concept
                hint = brain.semantics.suggest(
                    tok.token_set, match_text=match_text,
                    current_concept=current)
            if concept is None:
                concept = (hint or {}).get("concept")
            thread_state = brain.state.get(chat_id, user_id, stamp)

            # ── ۱) محتوامحور ────────────────────────────────────────────────
            can_compose = brain.enabled("compose")
            entity = None
            if can_compose:
                entity = (getattr(reading_view, "entities", ()) or (None,))[0]
                if (entity is None and reading_view is not None
                        and brain.topic.current(chat_id, user_id, now=stamp)
                        in brain.reading.NAME_FRIENDLY
                        and reading_view.dominant_concept is None
                        and not reading_view.polarity
                        and (reading_view.answers_question
                             or reading_view.relates >= 0.5)):
                    # نامِ قبلی فقط وقتی به کار می‌آید که پیام همین حالا ادامهٔ
                    # همان گفت‌وگو باشد؛ وگرنه پاسخ به نامِ کهنه بی‌ربط می‌شود.
                    entity = brain.topic.entity(chat_id, user_id, now=stamp)
                stance = bool(reading_view is not None
                              and reading_view.kind == brain.reading.STANCE
                              and reading_view.polarity
                              and (entity or concept or thread_state.concept))
                substance = bool(reading_view is not None and reading_view.kind in (
                    brain.reading.STATEMENT, brain.reading.EXPLAIN,
                    brain.reading.REQUEST))
                # پیامِ کوتاهِ «چرا؟» هم محتوامحور است: پاسخ از گفت‌وگوی باز
                # ساخته می‌شود، نه از یک «آره»ی جدا (Part W).
                why_later = bool(reading_view is not None
                                 and brain.plan.why_followup(reading_view))
                prefer_content = bool(
                    entity or stance or why_later
                    or (concept and substance and not emotional))
                if prefer_content:
                    text_out, fingerprint = brain.compose.compose(
                        chat_id, user_id, tone=session.tone, concept=concept,
                        reading=reading_view, entity=entity, facts=facts,
                        is_repeating=session.is_repeating_text, now=stamp)
                    if text_out and not session.is_repeating_text(text_out):
                        return self._record_brain_answer(
                            chat_id, user_id, session, stamp, tok, text_out,
                            fingerprint, label="composed", hint=hint,
                            new_facts=new_facts, result=result)

            # ── ۲) مفهوم‌محور (Part U، دست‌نخورده) ──────────────────────────
            if hint and brain.semantics.acceptable(hint, min_score=0.40):
                text_out, fingerprint, question = brain.semantics.render(
                    hint["intent"], session, name=facts.get("name"))
                if text_out and not session.is_repeating_text(text_out):
                    return self._record_brain_answer(
                        chat_id, user_id, session, stamp, tok, text_out,
                        fingerprint, label="semantic", hint=hint,
                        new_facts=new_facts, result=result, question=question)

            # ── ۳) ترکیبِ عمومی (Part U) ────────────────────────────────────
            if can_compose:
                if concept is None:
                    if brain.topic.is_continuation(chat_id, user_id, tok.token_set,
                                                   match_text=match_text):
                        concept = thread_state.concept
                if concept:
                    text_out, fingerprint = brain.compose.compose(
                        chat_id, user_id, tone=session.tone, concept=concept,
                        reading=reading_view, facts=facts,
                        is_repeating=session.is_repeating_text, now=stamp)
                    if text_out and not session.is_repeating_text(text_out):
                        return self._record_brain_answer(
                            chat_id, user_id, session, stamp, tok, text_out,
                            fingerprint, label="composed", hint=hint,
                            new_facts=new_facts, result=result)

                # ── ۴) پرسشِ روشن‌کنندهٔ مرتبط ───────────────────────────────
                # ۴.۱) دربارهٔ همان واژه‌ای که کاربر گفت («زربلاخ؟ ...»)
                if (reading_view is not None and reading_view.cue
                        and not brain.topic.recently_asked(chat_id, user_id, "cue")):
                    text_out, fingerprint = brain.compose.compose(
                        chat_id, user_id, tone=session.tone, concept=concept,
                        reading=reading_view, clarify="cue", facts=facts,
                        is_repeating=session.is_repeating_text, now=stamp)
                    if text_out and not session.is_repeating_text(text_out):
                        brain.topic.remember_question(chat_id, user_id, "cue",
                                                     text=text_out, now=stamp)
                        return self._record_brain_answer(
                            chat_id, user_id, session, stamp, tok, text_out,
                            fingerprint, label="clarified", hint=hint,
                            new_facts=new_facts, result=result)
                # ۴.۲) دربارهٔ موضوعِ باز همان گفت‌وگو
                if (thread_state.concept and not entity and reading_view is not None
                        and reading_view.relates >= 0.5
                        and not brain.topic.recently_asked(chat_id, user_id, "clarify")):
                    text_out, fingerprint = brain.compose.compose(
                        chat_id, user_id, tone=session.tone, concept=concept,
                        reading=reading_view, clarify="content", facts=facts,
                        is_repeating=session.is_repeating_text, now=stamp)
                    if text_out and not session.is_repeating_text(text_out):
                        brain.topic.remember_question(chat_id, user_id, "clarify",
                                                     now=stamp)
                        return self._record_brain_answer(
                            chat_id, user_id, session, stamp, tok, text_out,
                            fingerprint, label="clarified", hint=hint,
                            new_facts=new_facts, result=result)
        except Exception as error:  # noqa: BLE001 - نباید مسیرِ پیام را بشکند
            # خطا پنهان نمی‌شود: در حالتِ DEBUG کامل لاگ می‌شود و همیشه یک
            # ردِ کوتاه (نوع + محل) در آمارِ موتور می‌ماند.
            _note_brain_error(error)
            return None
        return None

    # -- کمکی --------------------------------------------------------------
    def forget(self, chat_id, user_id) -> bool:
        return memory.drop_session(chat_id, user_id)

    def describe(self) -> dict:
        return {
            "stats": dict(self.stats),
            "memory": memory.stats(),
            "feature": config.feature_available(),
            "brain": brain.stats(),
        }


#: آخرین خطاهای لایهٔ مغز (نوع + محل؛ هیچ دادهٔ کاربری نگه داشته نمی‌شود)
_BRAIN_ERRORS: list = []


def _soft_fail(error) -> None:
    """خطای جانبی (حافظه/موضوع/گفتگو) مسیرِ پاسخ را نمی‌شکند، ولی پنهان هم نمی‌ماند.

    مثلِ ``_note_brain_error`` تنها با ``FOX_CHAT_DEBUG=1`` لاگ می‌شود تا
    ریشه‌یابی در تولید هزینه نداشته باشد.
    """
    import os

    if os.environ.get("FOX_CHAT_DEBUG"):
        import logging

        logging.getLogger("fox.human_chat").warning(
            "human_chat soft error %s: %s", type(error).__name__, error,
            exc_info=error)


def _note_brain_error(error: BaseException) -> None:
    """خطای لایهٔ مغز را ثبت کن: نه پنهان، نه مسیرشکن."""
    import os as _os
    import traceback as _traceback

    frames = _traceback.extract_tb(error.__traceback__)
    frame = frames[-1] if frames else None
    record = {
        "type": type(error).__name__,
        "where": ("%s:%s" % (frame.filename.rsplit("/", 1)[-1], frame.lineno))
        if frame else "",
    }
    _BRAIN_ERRORS.append(record)
    del _BRAIN_ERRORS[:-20]
    if _os.environ.get("FOX_CHAT_DEBUG"):
        import logging

        logging.getLogger("fox.human_chat").warning(
            "FOX BRAIN ERROR %s at %s", record["type"], record["where"],
            exc_info=error,
        )


def brain_errors() -> tuple:
    """فهرستِ آخرین خطاهای لایهٔ مغز (برای تست و /status)."""
    return tuple(_BRAIN_ERRORS)


_ENGINE = FoxHumanChat()


def get_engine() -> FoxHumanChat:
    """نمونهٔ سراسری موتور (یک‌بار ساخته می‌شود)."""
    return _ENGINE


def reset_for_tests() -> None:
    global _ENGINE
    _ENGINE = FoxHumanChat()
    memory.reset_for_tests()
