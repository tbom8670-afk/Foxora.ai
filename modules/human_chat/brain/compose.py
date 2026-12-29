"""سازندهٔ پاسخِ محتوامحور (Content-driven Composer) — Part V.

فرقِ اصلی با نسخهٔ Part U: جمله دیگر از «چند قطعهٔ آمادهٔ تصادفی» ساخته
نمی‌شود؛ اول پیام **خوانده** می‌شود (``brain/reading.py``) و بعد یک **نقشهٔ
پاسخ** از دلِ همان خوانش درمی‌آید:

    خوانش (نوع، احساس، مفهوم، نام، جنبه)
        │
        ▼
    نقشه   frame = empathy / detail / entity_ask / stance_pos / stance_neg /
                    aspect_followup / clarify
        │      + جای‌خالی‌هایی که از خودِ پیام و حافظه پر می‌شوند
        │        ({entity} نامی که کاربر گفت، {aspect} جنبهٔ موضوع،
        │         {topic} عبارتِ موضوع، {name} اسمِ کاربر)
        ▼
    جمله   قالب × جای‌خالی  →  کنترلِ کیفیت (quality.verdict)
             │                    ├ کامل است؟
             │                    ├ تازه است (نه «همان جمله با دو واژهٔ عوض‌شده»)؟
             │                    └ به پیام ربط دارد (لنگر دارد)؟
             ▼
    اگر هیچ قالبی قبول نشد ⇒ مسیرِ پشتیبانِ Part U (``_legacy_compose``)

پس سه چیز تضمین می‌شود: جمله از محتوای پیام می‌آید، به همان پیام ربط دارد، و
هیچ‌وقت «جوابِ بی‌ربطِ خوش‌جمله» تحویلِ کاربر نمی‌شود.
"""
from __future__ import annotations

import random

from .. import config
from . import (concepts, plan as plan_module, quality, reading as reading_module,
               realize as realize_module, state)

_RNG = random.Random()


OPENERS = {
    "warm": ("", "", "خب، ", "راستش، ", "ببین، ", "آره، ", "هوم، "),
    "neutral": ("", "", "", "خب، ", "ببین، ", "راستش، ", "باشه، ", "آها، "),
    "serious": ("", "", "راستش، ", "صادقانه، "),
}

CORES = {
    "warm": (
        "من همین‌جام و حرف زدن با تو رو دوست دارم",
        "حس می‌کنم یه چیزی توی دلت هست که می‌خوای بگی",
        "خیلی خوبه که حرف می‌زنی، همین باعث می‌شه سبک‌تر شی",
        "من هر وقت بگی گوش می‌دم، عجله‌ای هم نیست",
        "دلم می‌خواد بیشتر بشنوم، هر چقدر که خودت راحتی",
        "حرف زدن با تو حالم رو بهتر می‌کنه",
        "تو بگو، من با حوصله گوش می‌دم",
        "هر چی تو دلت هست رو بگو، قضاوتی نیست",
        "گاهی همین که بگی، نصفش حل می‌شه",
        "من این‌جام که سبک‌تر شی، همین",
    ),
    "playful": (
        "من که پایه‌ام، تو فقط شروع کن",
        "بگو ببینم، چه خبره که این‌قدر پر انرژی شدی",
        "این گروه با حرفِ تو زنده‌ست، جدی می‌گم",
        "من همیشه یه گوشه نشستم که با تو گپ بزنم",
        "شروع کن، من که گوش می‌دم",
        "حرفِ تو از همه چیز برام جالب‌تره",
        "بگو، من گوش می‌دم، حتی اگه طولانی باشه",
        "تو حرف بزن، من هم بهانه می‌گیرم برای گپ زدن",
    ),
    "serious": (
        "من حرفت رو سبک نمی‌گیرم",
        "این‌چیزها رو باید با یک آدمِ مطمئن هم در میان بذاری",
        "من این‌جام که با هم فکرش کنیم، حتی اگه حل نشه",
        "حرفت برام مهمه؛ واقعاً",
        "من قضاوت نمی‌کنم، فقط می‌شنوم",
        "هر چی هست، بهم بگو؛ با هم یه راهی پیدا می‌کنیم",
        "بعضی چیزها همین که گفته بشن سبک‌تر می‌شن",
    ),
}

TOPIC_CORES = (
    "دربارهٔ {topic} هر چی خواستی بگو، من گوش می‌دم",
    "در موردِ {topic} چیزی هست که اذیتت کرده؟",
    "{topic} این روزها چطوره؟",
)

TAILS = ("", "", "", " 🦊", " 🙂", " 😄", " 💚")
QUESTIONS = (
    "",
    "",
    " تو چی؟",
    " ادامه می‌دی؟",
    " نظرت چیه؟",
    " خودت چطوری؟",
    " بیشتر بگو؟",
    " از کجا شروع شد؟",
)


def _tone_for(tone: str) -> str:
    if tone in ("serious", "sad"):
        return "serious"
    if tone in ("playful", "humor"):
        return "playful"
    return "warm"


def _fresh(session_state, text: str, is_repeating) -> bool:
    if not text:
        return False
    if text in session_state.texts:
        return False
    if is_repeating is not None and is_repeating(text):
        return False
    return True



# ── قالب‌های پرسشِ جزئیات، به‌ازای هر مفهوم ────────────────────────────────
#: «خب، دربارهٔ همین چیزی که گفتی بگو» — سؤال از جنبهٔ همان موضوع.
DETAIL = {
    "media": ("چه فیلمی دیدی؟", "اسمش چی بود؟", "داستانش چطور بود؟"),
    "music": ("چی گوش دادی؟", "اسم آهنگش چی بود؟"),
    "game": ("چی بازی کردی؟", "کدوم مرحله‌ای؟"),
    "work": ("سرِ کار امروز چه خبر بود؟", "کارت تا کی طول کشید؟"),
    "study": ("چی می‌خونی؟", "امتحانِ بعدی کِیه؟"),
    "food": ("چی خوردی؟", "خودت پختی؟"),
    "sleep": ("دیشب چند ساعت خوابیدی؟", "چی خوابت رو گرفته؟"),
    "sport": ("چی بازی کردی؟", "نتیجه چی شد؟"),
    "travel": ("کجا رفتی؟", "اون‌جا چطور بود؟"),
    "weather": ("هوا اون‌جا چطور بود؟",),
    "money": ("خرجش چی شد؟",),
    "health": ("الان بهتری؟",),
    "family": ("خونه چه خبر؟",),
    "internet": ("نت درست شد؟",),
    "love": ("داستانش چیه؟",),
    "joy": ("چه خبرِ خوبی بود؟",),
    "stress": ("چی بیشتر از همه نگرانت می‌کنه؟",),
    "anger": ("چی حرصت داد؟",),
    "sad": ("چی بیشتر از همه دلت رو گرفته؟",),
    "tired": ("چی بیشتر از همه خسته‌ات کرده؟",),
}

#: نامی که کاربر گفت + جنبهٔ همان موضوع
ENTITY_ASK = (
    "{entity}؟ اسمش رو شنیدم؛ از {aspect}ش چی به دلت نشست؟",
    "پس {entity}؛ من از نزدیک نمی‌شناسمش — برام بگو چی توش بود؟",
    "{entity}؟ چه خوب؛ کدوم قسمتش بیشتر به دلت نشست؟",
    "{entity}، آره؟ از {aspect}ش بگو، کنجکاو شدم 🦊",
)

#: واکنشِ مثبت به همان چیزی که گفت
STANCE_POS = (
    "خوشحالم که {aspect}ش به دلت نشست 🦊 کدوم قسمتش بیشتر؟",
    "پس {aspect}ش خوب بود؛ چی بیشتر از همه چسبید؟",
    "خب پس {aspect}ش گرفته بودت؛ چی برات تازه بود؟",
)

#: واکنشِ منفی
STANCE_NEG = (
    "پس {aspect}ش نگرفتت؛ چی اذیتت کرد؟",
    "حیف شد؛ کجای {aspect}ش ضعیف بود؟",
    "خب هر سلیقه‌ای یه چیزیه؛ کدوم قسمتش رو دوست نداشتی؟",
)

#: هم‌دلی (وقتی مسیرِ مفهومیِ Part U جوابی نداشت)
EMPATHY = (
    "دربارهٔ {topic} بگو؛ از کِی این‌طوری؟",
    "چیزی هست که بشه کاری کرد؟ از {topic} بگو",
    "من این‌جام؛ {topic} رو بیشتر برام بگو",
)

#: ادامهٔ همان موضوعِ باز
ASPECT_FOLLOWUP = (
    "دربارهٔ {aspect}ش بیشتر بگو 🦊",
    "و {aspect}ش چطور بود؟",
    "{aspect}ش چی؟ چطور بود؟",
)

#: پرسشِ روشن‌کنندهٔ مرتبط (نه «منظورت رو نگرفتم»ِ تکراری)
CLARIFY = (
    "منظورت دربارهٔ {topic} بود یا چیزِ دیگه؟",
    "دربارهٔ {topic} بود؟ یه کم بیشتر بگو تا درست جواب بدم",
    "این حرفت به {topic} ربط داره؟ بگو تا بفهمم",
)

#: پرسشِ روشن‌کننده دربارهٔ همان واژه‌ای که کاربر گفت (نه «نگرفتم»ِ تکراری)
CLARIFY_CUE = (
    "{cue}؟ یه کم بیشتر برام بگو تا درست بفهمم",
    "دربارهٔ {cue} بگو؛ سر در نیاوردم",
    "{cue} چیه؟ برام توضیح می‌دی؟",
    "منظورت از {cue} چی بود؟",
)

#: پرسشِ روشن‌کننده وقتی هیچ مفهومی پیدا نشد (کوتاه و بی‌تکرار)
CLARIFY_OPEN = (
    "کدوم قسمتش برات مهم‌تره؟ بگو تا درست بفهمم",
    "از کجا شروع شد؟ یه کم بیشتر بگو",
    "بیشتر توضیح می‌دی؟ می‌خوام دقیق بفهمم",
)

#: نگاشتِ قالب → استخرِ جمله‌ها
FRAMES = {
    "entity_ask": ENTITY_ASK,
    "clarify_cue": CLARIFY_CUE,
    "stance_pos": STANCE_POS,
    "stance_neg": STANCE_NEG,
    "empathy": EMPATHY,
    "aspect_followup": ASPECT_FOLLOWUP,
    "clarify": CLARIFY,
    "clarify_open": CLARIFY_OPEN,
}

#: حداقلِ طولِ جمله برای هر قالب (پرسشِ کوتاهِ «چی خوردی؟» هم طبیعی است)
MIN_CHARS = {"detail": 8, "clarify_open": 10, "entity_ask": 10, "clarify_cue": 10}

#: قالب‌هایی که «لنگر» لازم دارند (باید چیزی از خودِ پیام در جمله باشد)
_NEEDS_ANCHOR = frozenset({"entity_ask", "stance_pos", "stance_neg", "empathy",
                           "aspect_followup", "clarify", "clarify_cue"})


def _detail_aspect(concept: str | None) -> str:
    """جنبهٔ «جزئیات» برای یک مفهوم (فیلم → داستان، بازی → گیم‌پلی…)."""
    for group in reading_module.ASPECTS.get(concept or "", ()):
        if group:
            return group[1] if len(group) > 1 else group[0]
    return ""


def _aspect_for(concept: str | None, session_thread: dict, fallback: str = "") -> str:
    """جنبهٔ موضوع برای گذاشتن در جمله.

    * برای پرسش/واکنش دربارهٔ یک «چیز» (فیلم، بازی…) جنبهٔ جزئیات می‌آید تا
      جملهٔ «از فیلمش چی به دلت نشست؟» به «از داستانش چی به دلت نشست؟» برسد.
    * اگر جنبه‌ای نبود، همان موضوعِ ثبت‌شده در حافظه و بعد عبارتِ موضوع.
    """
    detail = _detail_aspect(concept)
    if detail:
        return detail
    aspect = str((session_thread or {}).get("aspect") or "")
    if aspect:
        return aspect
    return fallback or concepts.topic_phrase(concept) or "این موضوع"


def _detail_pool_allowed(phase) -> bool:
    """آیا استخرِ پرسش‌های «جزئیات» برای این فاز درست است؟

    ریشهٔ باگ: همهٔ پرسش‌های ``DETAIL`` گذشته‌اند («کارت تا کی طول کشید؟»)،
    ولی برای پیامی که فازش معلوم نیست (نه انجام‌شده، نه گزارش، نه قصد) هم
    استفاده می‌شدند و ادعای گذشته می‌ساختند. حالا فقط فازهای انجام‌شده/گزارش
    (و مشاهدهٔ در جریان که همان تجربهٔ گذشته است) مجاز هستند؛ بقیه به پرسشِ
    حاضرِ نقشه‌ساز (``ASK_DETAIL`` در Part W) می‌رسند.
    """
    return phase in (reading_module.PHASE_DONE, reading_module.PHASE_REPORT)


def _plan(reading, concept, entity, facts, session_thread, clarify=""):
    """از خوانشِ پیام به نقشهٔ پاسخ برس (یا ``None`` = مسیرِ پشتیبان)."""
    name = str((facts or {}).get("name") or "")
    topic_text = concepts.topic_phrase(concept or session_thread.get("concept")) or ""
    if clarify == "cue" and getattr(reading, "cue", None):
        return {"frame": "clarify_cue", "cue": reading.cue, "name": name}
    if clarify == "content" and topic_text:
        return {"frame": "clarify", "topic": topic_text, "name": name}
    if clarify:
        return {"frame": "clarify_open", "topic": topic_text, "name": name}
    if reading is None:
        return None
    effective = concept or session_thread.get("concept")
    # واکنش («آره خیلی جالب بود») اولویت دارد؛ وگرنه دوباره همان نام پرسیده می‌شد
    if reading.kind == reading_module.STANCE and reading.polarity:
        aspect = _aspect_for(effective, session_thread)
        frame = "stance_pos" if reading.polarity > 0 else "stance_neg"
        return {"frame": frame, "aspect": aspect, "topic": topic_text, "name": name}
    if entity and session_thread.get("asked_entity") != entity:
        # اگر همین نام را چند لحظه پیش پرسیدیم، دوباره پرسیدنش تکرار است.
        aspect = _aspect_for(effective, session_thread)
        return {"frame": "entity_ask", "entity": entity, "aspect": aspect,
                "topic": topic_text, "name": name}
    if reading.kind == reading_module.EMOTION and concept:
        return {"frame": "empathy", "topic": topic_text, "name": name}
    # ریشهٔ باگ: پرسش‌های «جزئیات» این استخر همه گذشته‌اند («کارت تا کی طول
    # کشید؟»)، پس برای پیامی که فازش معلوم نیست یا هنوز انجام نشده، ادعای
    # گذشته می‌ساختند. حالا فقط برای کارِ انجام‌شده/گزارش‌شده استفاده می‌شوند؛
    # بقیهٔ فازها به پرسشِ حاضرِ نقشه‌ساز می‌رسند.
    if (concept and reading.kind in (reading_module.STATEMENT,
                                     reading_module.EXPLAIN,
                                     reading_module.REQUEST, reading_module.JOKE)
            and _detail_pool_allowed(getattr(reading, "phase", None))):
        pool = DETAIL.get(concept)
        if pool:
            return {"frame": "detail", "concept": concept, "pool": pool,
                    "topic": topic_text, "name": name}
    # پیامِ «قصد/در جریان» دربارهٔ موضوعِ باز، سؤالِ گذشته نمی‌خواهد
    # («بریم سینما» بعد از حرفِ فیلم ⇒ «چه فیلمی می‌خوای؟»، نه «چطور بود؟»).
    if (session_thread.get("concept") and reading.relates >= 0.5
            and getattr(reading, "phase", None) not in (reading_module.PHASE_INTENT,
                                                       reading_module.PHASE_ONGOING)):
        aspect = _aspect_for(session_thread.get("concept"), session_thread)
        return {"frame": "aspect_followup", "aspect": aspect, "name": name}
    return None


def _replies(reading, concept, entity, facts, clarify, tone, session_state) -> tuple:
    """نقشه‌های نامزد برای همین پیام (یک‌بار حساب می‌شود، دو بار نه)."""
    if not getattr(config, "PLANNER_ENABLED", False):
        return (), None
    thread = session_state.thread or {}
    # مفهومِ همین پیام، و اگر نبود مفهومِ مکالمه از حافظه (نه از پیامِ کهنه)
    concept = concept or session_state.concept or str(thread.get("concept") or "") or None
    limit = int(getattr(config, "PLANNER_MAX_PLANS", 3))
    replies = plan_module.plans(reading, concept=concept, entity=entity,
                                thread=thread, facts=facts, clarify=clarify,
                                tone=tone, limit=limit)
    return replies, concept


def _planned(reading, concept, entity, facts, clarify, tone, session_state,
             is_repeating, include_detail: bool = False, replies=None) -> tuple:
    """مرحلهٔ Part W: نقشهٔ معنایی بساز و جمله را از صفر بچین.

    خروجی ``(text, fingerprint, reply_plan)``؛ متنِ خالی یعنی این مرحله چیزی
    نداد و باید مسیرِ Part V / پشتیبان اجرا شود. هیچ چیزِ موجودی حذف نمی‌شود:
    این مرحله فقط **اول** امتحان می‌شود.
    """
    if not getattr(config, "PLANNER_ENABLED", False):
        return "", "", None
    if replies is None:
        replies, concept = _replies(reading, concept, entity, facts, clarify,
                                    tone, session_state)
    thread = session_state.thread or {}
    recent = list(session_state.texts)[-4:]
    # چرخشِ الگوی نحوی بر اساسِ شمارِ جمله‌های ساخته‌شده (ضدتکرارِ نرم)
    variant = len(session_state.texts) % 3
    taken = tuple(session_state.plans)[-2:]
    min_score = float(getattr(config, "PLANNER_MIN_SCORE", 0.45))
    asked_entity = str(thread.get("asked_entity") or "")
    for reply in replies:
        # پرسشِ «جزئیاتِ» هر مفهوم در Part V پرسشِ بررسی‌شده و اختصاصیِ همان
        # مفهوم را دارد («چه فیلمی دیدی؟»، «خودت پختی؟»). همان مسیر نگه داشته
        # می‌شود تا کیفیتِ اثبات‌شده پایین نیاید؛ جمله‌سازیِ تازه برای بقیهٔ
        # هدف‌ها (چرا/نام/واکنش/هم‌دلی/روشن‌سازی) کار می‌کند.
        if (not include_detail and reply.goal == plan_module.ASK_DETAIL
                and (concept or session_state.concept) in DETAIL
                and _detail_pool_allowed(getattr(reading, "phase", None))):
            # وقتی استخرِ Part V واقعاً جواب می‌دهد، پرسشِ تازه لازم نیست؛
            # وگرنه باید پرسشِ حاضرِ نقشه‌ساز جای خالیِ فازِ نامعلوم را پر کند.
            continue
        # نقشهٔ بی‌اطمینان فقط وقتی مجاز است که «احتیاط/روشن‌سازی» باشد
        if reply.confidence < plan_module.MIN_CONFIDENCE and reply.goal not in (
                plan_module.CAUTIOUS, plan_module.CLARIFY):
            continue
        # تکرار در سطحِ «متن» سنجیده می‌شود (``realize`` با ``avoid`` و
        # ``quality``)؛ هم‌ساختار بودنِ دو نقشه لزوماً تکرار نیست، پس فقط
        # وقتی همان ساختار *پشتِ‌سرِهم* آمده الگوی نحوی را می‌چرخانیم.
        variant_here = variant + (1 if reply.signature in taken else 0)
        # همان نامی که همین الان پرسیدیم دوباره پرسیده نشود
        if (reply.goal == plan_module.ASK_ENTITY
                and reply.evidence.entity
                and reply.evidence.entity == asked_entity):
            continue
        text, _score = realize_module.best(reply, avoid=recent,
                                           variant=variant_here,
                                           min_score=min_score)
        if not text:
            continue
        if is_repeating is not None and is_repeating(text):
            continue
        if text in session_state.texts:
            continue
        return text, "compose:%s" % _goal_frame(reply), reply
    return "", "", None


#: نگاشتِ هدفِ نقشه → نامِ قالبِ سازگار با Part V.
#: چرا؟ چون بیرون از این فایل (تست‌ها، گزارش‌ها، لاگ‌ها) همین «اثرِ انگشت»
#: شناخته شده است؛ تغییرش رفتارِ ظاهری را می‌شکند بی‌آنکه لازم باشد.
GOAL_FRAMES = {
    "ask_detail": "detail",
    "ask_entity": "entity_ask",
    "react": "stance_pos",
    "empathize": "empathy",
    "continue": "aspect_followup",
    "clarify": "clarify_cue",
    "cautious": "clarify_open",
}


def _goal_frame(reply) -> str:
    """نامِ قالب برای «اثرِ انگشت»؛ واکنشِ منفی قالبِ خودش را دارد."""
    if reply.goal == "react" and getattr(reply.evidence, "polarity", 0) < 0:
        return "stance_neg"
    if reply.goal == "explain_why":
        return "aspect_followup"
    if reply.goal == "clarify":
        cue = getattr(reply.evidence, "cue", None)
        return "clarify_cue" if cue else "clarify"
    return GOAL_FRAMES.get(reply.goal, reply.goal)


def _record_plan(session_state, text: str, reply) -> None:
    """ثبتِ جمله و امضای نقشه در حافظهٔ کوتاه‌مدت (ضدتکرار + ارجاعِ بعدی)."""
    session_state.texts.append(text)
    session_state.frames.append("plan:%s" % reply.goal)
    session_state.plans.append(reply.signature)
    session_state.thread["last_goal"] = reply.goal
    session_state.thread["last_engine"] = "plan"
    session_state.thread["last_question"] = text if "؟" in text else ""
    if reply.goal == plan_module.ASK_ENTITY and reply.evidence.entity:
        session_state.thread["asked_entity"] = reply.evidence.entity
    if reply.goal == plan_module.CLARIFY and reply.evidence.cue:
        session_state.thread["asked_entity"] = reply.evidence.cue


def _anchors(plan: dict) -> tuple:
    return tuple(plan.get(key) for key in ("entity", "cue", "aspect", "topic")
                 if plan.get(key))


def _realize(plan: dict, session_state, is_repeating, now=None):
    """نقشه را به جمله تبدیل کن (با کنترلِ کیفیت)."""
    frame = plan.get("frame")
    if frame == "detail":
        pool = plan.get("pool") or ()
    else:
        pool = FRAMES.get(frame) or ()
    if not pool:
        return "", ""
    recent = list(session_state.texts)[-4:]
    max_chars = int(getattr(config, "COMPOSE_MAX_CHARS", 220))
    anchors = _anchors(plan)
    require_anchor = frame in _NEEDS_ANCHOR
    order = list(range(len(pool)))
    _RNG.shuffle(order)
    for index in order:
        template = str(pool[index])
        if "{name}" in template and not plan.get("name"):
            continue
        text = template
        for key, value in plan.items():
            if isinstance(value, str):
                text = text.replace("{%s}" % key, value)
        ok, _reason = quality.verdict(
            text, anchors=anchors, recent=recent, is_repeating=is_repeating,
            max_chars=max_chars, require_anchor=require_anchor,
            min_chars=MIN_CHARS.get(frame, 12))
        if not ok:
            continue
        session_state.texts.append(text)
        session_state.frames.append(frame)
        if frame == "entity_ask" and plan.get("entity"):
            session_state.thread["asked_entity"] = plan["entity"]
        if frame == "clarify_cue" and plan.get("cue"):
            # همین واژه را پرسیدیم؛ تکرارِ همان پرسش ممنوع.
            session_state.thread["asked_entity"] = plan["cue"]
        return text, "compose:%s" % frame
    return "", ""


def compose(chat_id, user_id, *, tone: str = "normal",
            concept: str | None = None, reading=None, entity: str | None = None,
            facts: dict | None = None, clarify: str = "",
            is_repeating=None, now: float | None = None) -> tuple[str, str]:
    """پاسخ بساز: اول محتوامحور، بعد (اگر نشد) مسیرِ پشتیبانِ Part U.

    * ``reading``: خوانشِ پیام از ``brain.reading.read`` (نوع، احساس، مفهوم…)
    * ``entity``: نامی که کاربر در همین پیام یا پیامِ قبل گفته
    * ``facts``: اطلاعاتِ ذخیره‌شدهٔ کاربر (نام و…) تا دوباره پرسیده نشود
    """
    if not getattr(config, "COMPOSE_ENABLED", False):
        return "", ""
    try:
        session_state = state.get(chat_id, user_id, now)
        session_thread = session_state.thread or {}
        # ۱) مرحلهٔ Part W: ساختارِ معنایی ⇒ جملهٔ تازه (اگر پرچمش روشن باشد)
        replies, _planned_concept = _replies(
            reading, concept, entity, facts, clarify, tone, session_state)
        text, fingerprint, reply = _planned(
            reading, concept, entity, facts, clarify, tone, session_state,
            is_repeating, replies=replies)
        if text:
            _record_plan(session_state, text, reply)
            return text, fingerprint
        # ۲) قالب‌های Part V (دست‌نخورده)
        plan = _plan(reading, concept, entity, facts, session_thread, clarify)
        if plan:
            frame = plan["frame"]
            # سه‌بار پشتِ‌سرِهم یک قالب = تکرارِ حس‌شده؛ برو سراغِ مسیرِ پشتیبان
            repeated = list(session_state.frames)[-2:] == [frame, frame]
            if not repeated:
                text, fingerprint = _realize(plan, session_state, is_repeating, now)
                if text:
                    return text, fingerprint
        # ۳) همهٔ جمله‌های آمادهٔ این مفهوم تکراری شدند ⇒ نقشه‌ساز جملهٔ تازه
        #    از ساختارِ معنایی می‌سازد (هنوز مسیرِ پشتیبانِ Part U عقب‌تر است).
        text, fingerprint, reply = _planned(
            reading, concept, entity, facts, clarify, tone, session_state,
            is_repeating, include_detail=True, replies=replies)
        if text:
            _record_plan(session_state, text, reply)
            return text, fingerprint
    except Exception:
        pass
    return _legacy_compose(chat_id, user_id, tone=tone, concept=concept,
                           is_repeating=is_repeating, now=now)


def _legacy_compose(chat_id, user_id, *, tone: str = "normal",
            concept: str | None = None, is_repeating=None,
            now: float | None = None) -> tuple[str, str]:
    """یک جملهٔ تازه بساز. خروجی: ``(text, fingerprint)`` — متنِ خالی = نشد."""
    if not getattr(config, "COMPOSE_ENABLED", False):
        return "", ""
    session_state = state.get(chat_id, user_id, now)
    kind = _tone_for(tone)
    pool = CORES.get(kind) or CORES["warm"]
    openers = OPENERS.get(kind) or OPENERS["warm"]
    chosen_concept = concept or session_state.concept

    for _attempt in range(8):
        opener = _RNG.choice(openers)
        if opener and session_state.openers and session_state.openers[-1] == opener:
            continue
        body = _RNG.choice(pool)
        # در بعضی تلاش‌ها به موضوعِ جاری ارجاع بده (فقط اگر عبارتِ درست دارد)
        if chosen_concept and _RNG.random() < 0.35:
            phrase = concepts.topic_phrase(chosen_concept)
            if phrase:
                body = _RNG.choice(TOPIC_CORES).format(topic=phrase)
        question = _RNG.choice(QUESTIONS)
        tail = _RNG.choice(TAILS)
        text = _clean(f"{opener}{_join(body, tail, question)}")
        if len(text) > int(getattr(config, "COMPOSE_MAX_CHARS", 220)):
            continue
        if not _fresh(session_state, text, is_repeating):
            continue
        if opener:
            session_state.openers.append(opener)
        session_state.texts.append(text)
        return text, f"compose:{kind}"
    return "", ""


def _join(body: str, tail: str, question: str) -> str:
    """چسباندنِ بدنه + دنباله + پرسش، بدونِ جملهٔ نیمه‌کاره یا «؟» دوتایی."""
    body = str(body or "").strip()
    tail = str(tail or "").strip()
    question = str(question or "").strip()
    if body.endswith(("؟", "!", "…")) or len(body) > 80:
        # جملهٔ بلند یا پرسشی، پرسشِ اضافه نمی‌گیرد (پیامِ کوتاه و طبیعی بماند)
        question = ""
    out = body
    if tail:
        out = f"{out} {tail}"
    if question:
        out = f"{out}، {question}" if not tail else f"{out} {question}"
    return out


def _clean(text: str) -> str:
    """فاصله‌های اضافی و نشانه‌های تکراری پاک می‌شوند (بدونِ تغییرِ معنا)."""
    out = " ".join(str(text or "").split())
    for bad, good in ((" ,", "،"), (" .", "."), (" ؟", "؟"), ("  ", " ")):
        out = out.replace(bad, good)
    return out.strip()


def stats() -> dict:
    return {"probability": float(getattr(config, "COMPOSE_PROBABILITY", 0.5)),
            "cores": {key: len(value) for key, value in CORES.items()}}


def _join(body: str, tail: str, question: str) -> str:
    """چسباندنِ بدنه + دنباله + پرسش، بدونِ جملهٔ نیمه‌کاره یا «؟» دوتایی."""
    body = str(body or "").strip()
    tail = str(tail or "").strip()
    question = str(question or "").strip()
    if body.endswith(("؟", "!", "…")) or len(body) > 80:
        # جملهٔ بلند یا پرسشی، پرسشِ اضافه نمی‌گیرد (پیامِ کوتاه و طبیعی بماند)
        question = ""
    out = body
    if tail:
        out = f"{out} {tail}"
    if question:
        out = f"{out}، {question}" if not tail else f"{out} {question}"
    return out


def _clean(text: str) -> str:
    """فاصله‌های اضافی و نشانه‌های تکراری پاک می‌شوند (بدونِ تغییرِ معنا)."""
    out = " ".join(str(text or "").split())
    for bad, good in ((" ,", "،"), (" .", "."), (" ؟", "؟"), ("  ", " ")):
        out = out.replace(bad, good)
    return out.strip()


def stats() -> dict:
    return {"probability": float(getattr(config, "COMPOSE_PROBABILITY", 0.5)),
            "cores": {key: len(value) for key, value in CORES.items()}}
