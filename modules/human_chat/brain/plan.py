"""برنامه‌ریزِ پاسخ (Response Planner).

ورودی: خوانشِ پیام (``reading``) + مفهوم + حافظهٔ گفت‌وگو + اطلاعاتِ تأییدشده.
خروجی: یک **ساختارِ معنایی** (``ReplyPlan``) که می‌گوید پاسخ از چه «حرکت‌هایی»
ساخته شود؛ مثلاً:

    goal = "ask_detail"          # هدف: پرسیدنِ جزئیات
    moves = (acknowledge(topic), ask_opinion(aspect))
    evidence = {concept: media, aspect: داستان, source: {aspect: "knowledge"}}

وظیفهٔ این لایه فقط **تصمیم** است؛ ساختنِ جمله کارِ ``realize`` است. برای همین
هم می‌توان چند «نقشهٔ نامزد» ساخت و بعد بهترین را انتخاب کرد.

اصلِ ضدِ ساختگی‌بودن: هر جای‌خالیِ نقشه یک ``source`` دارد:

* ``message``  — از خودِ پیامِ کاربر آمده (نام، واژه، جهتِ احساس)
* ``memory``   — از حافظهٔ همین گفت‌وگو آمده (موضوعِ باز، نامِ قبلی)
* ``knowledge``— از پایگاهِ دانشِ تأییدشدهٔ پروژه (جنبه‌های هر مفهوم)
* ``none``     — هیچ پشتوانه‌ای ندارد ⇒ **واقعیتِ ساختگی ممنوع**؛ نقشه به
  «احتیاط» یا «پرسشِ روشن‌کننده» تبدیل می‌شود.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import concepts, reading as reading_module

# ── هدف‌ها ─────────────────────────────────────────────────────────────────
ASK_DETAIL = "ask_detail"
ASK_ENTITY = "ask_entity"
REACT = "react"
EMPATHIZE = "empathize"
EXPLAIN_WHY = "explain_why"
CONTINUE = "continue"
CLARIFY = "clarify"
CAUTIOUS = "cautious"
#: پرسش دربارهٔ *قصد/برنامه* — «می‌خوام فیلم ببینم» (Part X)
ASK_PLAN = "ask_plan"
#: پرسش دربارهٔ کاری که همین حالا در جریان است — «دارم فیلم می‌بینم» (Part X)
ASK_ONGOING = "ask_ongoing"
#: واکنش به انتخابِ کاربر از میانِ گزینه‌های قبلی — «دومی» (Part X)
CHOICE_PICK = "choice_pick"
#: کاربر از روباه خواسته حرف بزند ولی هیچ قول/موضوعی باز نیست (Part X)
ASK_TOPIC = "ask_topic"

#: حداقلِ اطمینان برای این‌که «حرفِ محتوایی» بزنیم
MIN_CONFIDENCE = 0.45

#: واژه‌های پرسشِ «چرا» که به پیامِ قبلی وصل می‌شوند
_WHY_WORDS = frozenset({"چرا", "آخه", "اخه", "واسه", "چطوره"})


@dataclass(frozen=True)
class Evidence:
    """شواهدِ نقشه — هر مقدار با منبعش."""

    concept: str | None = None
    entity: str | None = None
    aspect: str | None = None
    topic_phrase: str | None = None
    cue: str | None = None
    polarity: int = 0
    kind: str = reading_module.STATEMENT
    certainty: float = 0.0
    source: dict = field(default_factory=dict)
    #: فازِ زمانیِ پیام (Part X): قصد / در حال انجام / انجام‌شده / گزارش
    phase: str = reading_module.PHASE_UNKNOWN
    #: اسمِ سادهٔ موضوع («فیلم»، «آهنگ») برای پرسشِ قصد/در جریان
    noun: str | None = None
    #: گزینه‌ای که کاربر انتخاب کرده («دومی» ⇒ متنِ همان گزینه) — Part X
    option: str | None = None

    def has_topic(self) -> bool:
        return bool(self.concept or self.entity or self.aspect or self.topic_phrase)


@dataclass(frozen=True)
class Move:
    """یک حرکتِ معناییِ پاسخ."""

    act: str            # acknowledge | react | ask_opinion | ask_detail | ask_why
                        # explain | empathize | clarify | hedge
    target: str = "none"  # aspect | entity | topic | cue | none
    question: bool = False


@dataclass(frozen=True)
class ReplyPlan:
    """ساختارِ معناییِ پاسخ (بدونِ هیچ متنی)."""

    goal: str
    moves: tuple
    evidence: Evidence
    tone: str = "normal"
    confidence: float = 0.0
    #: امضای ساختاری برای ضدتکرار (هدف + نوعِ حرکت‌ها)
    signature: str = ""

    def __post_init__(self):
        if not self.signature:
            acts = "-".join(move.act for move in self.moves)
            object.__setattr__(self, "signature", f"{self.goal}:{acts}")


def _aspect(concept: str | None) -> str | None:
    for group in reading_module.ASPECTS.get(concept or "", ()):
        if group:
            return group[1] if len(group) > 1 else group[0]
    return None


_TRAILING = "؟?!.،,:؛…"


def _bare(word: str) -> str:
    """واژهٔ بی‌نشانه: «چرا؟» → «چرا» (نرمال‌ساز نشانهٔ پایان را به واژه می‌چسباند)."""
    return str(word or "").strip().strip(_TRAILING)


def _is_why_followup(reading) -> bool:
    """آیا پیام فقط «چرا؟» است و به پیامِ قبلی اشاره دارد؟"""
    if reading is None:
        return False
    words = [_bare(word) for word in reading.words]
    words = [word for word in words if word and word not in {"؟", "?", "چی"}]
    if not words or len(words) > 2:
        return False
    return any(word in _WHY_WORDS for word in words)


def why_followup(reading) -> bool:
    """آیا پیام فقط یک «چرا؟» است که به پیامِ قبلی اشاره می‌کند؟ (API عمومی)"""
    return _is_why_followup(reading)


def _certainty(reading, concept, entity, thread) -> float:
    """اطمینانِ تحلیل: از شاهدها و منبعِ اطلاعات ساخته می‌شود."""
    score = 0.0
    if reading is not None:
        if reading.evidence >= 2:
            score += 0.45
        elif reading.evidence == 1:
            score += 0.2
        if reading.kind in (reading_module.STANCE, reading_module.EMOTION,
                            reading_module.EXPLAIN):
            score += 0.15
        if reading.concepts:
            score += 0.1
        if reading.entities:
            score += 0.2
        if reading.cue:
            score += 0.05
    if concept:
        score += 0.15
    if entity:
        score += 0.2
    if thread and thread.get("concept"):
        score += 0.1
    return round(min(score, 1.0), 3)


def _evidence(reading, concept, entity, thread) -> Evidence:
    aspect = _aspect(concept or (thread or {}).get("concept"))
    topic_phrase = concepts.topic_phrase(concept or (thread or {}).get("concept")) or ""
    source = {}
    if reading is not None:
        if reading.entities:
            source["entity"] = "message"
        if reading.polarity:
            source["polarity"] = "message"
        if reading.cue:
            source["cue"] = "message"
    if concept:
        source.setdefault("concept", "message" if reading and concept in reading.concepts
                          else "memory")
    if aspect:
        source["aspect"] = "knowledge"
    if topic_phrase:
        source["topic_phrase"] = "knowledge"
    phase = getattr(reading, "phase", reading_module.PHASE_UNKNOWN)
    noun = concepts.topic_noun(concept) or None
    return Evidence(
        concept=concept,
        entity=entity,
        phase=phase,
        noun=noun,
        aspect=aspect,
        topic_phrase=topic_phrase or None,
        cue=getattr(reading, "cue", None),
        polarity=getattr(reading, "polarity", 0) or 0,
        kind=getattr(reading, "kind", reading_module.STATEMENT),
        certainty=_certainty(reading, concept, entity, thread),
        source=source,
    )


def plans(reading, *, concept: str | None = None, entity: str | None = None,
          thread: dict | None = None, facts: dict | None = None,
          clarify: str = "", tone: str = "normal", limit: int = 3) -> list:
    """فهرستِ نقشه‌های نامزد (حداکثر ``limit`` عدد، مرتب‌شده بر اساسِ اطمینان)."""
    thread = thread or {}
    facts = facts or {}
    evidence = _evidence(reading, concept, entity, thread)
    out = []

    # ۱) پرسشِ روشن‌کننده (صریح)
    if clarify:
        if clarify == "cue" and evidence.cue:
            out.append(ReplyPlan(CLARIFY, (Move("clarify", "cue", True),), evidence,
                                 tone, evidence.certainty))
        elif evidence.topic_phrase:
            out.append(ReplyPlan(CLARIFY, (Move("clarify", "topic", True),), evidence,
                                 tone, evidence.certainty))
        return out[:limit]

    # ۲) «چرا؟» در ادامهٔ مکالمه ⇒ منظور از پیامِ قبلی فهمیده می‌شود
    if _is_why_followup(reading) and (evidence.aspect or evidence.topic_phrase):
        out.append(ReplyPlan(
            EXPLAIN_WHY,
            (Move("explain", "aspect", True),),
            evidence, "normal", min(1.0, evidence.certainty + 0.2)))

    # ۳) واکنش به نظرِ مثبت/منفی
    if evidence.polarity and evidence.kind == reading_module.STANCE:
        goal = REACT if evidence.aspect else CONTINUE
        acts = [Move("react", "aspect"), Move("ask_opinion", "aspect", True)]
        if evidence.polarity > 0:
            acts[0] = Move("acknowledge", "aspect")
        out.append(ReplyPlan(goal, tuple(acts), evidence, tone,
                             min(1.0, evidence.certainty + 0.15)))

    # ۴) نامی که کاربر گفت ⇒ پرسش دربارهٔ همان
    if evidence.entity and conductable(evidence):
        out.append(ReplyPlan(
            ASK_ENTITY,
            (Move("acknowledge", "entity"), Move("ask_opinion", "aspect", True)),
            evidence, tone, evidence.certainty))

    # ۵) احساس
    if evidence.kind == reading_module.EMOTION and evidence.topic_phrase:
        out.append(ReplyPlan(
            EMPATHIZE,
            (Move("empathize", "topic"), Move("ask_detail", "topic", False)),
            evidence, "serious" if tone == "serious" else tone,
            min(1.0, evidence.certainty + 0.1)))

    # ۵.۵) فازِ زمانی (Part X): «می‌خوام فیلم ببینم» ⇒ پرسشِ قصد، نه
    #      «داستانش چطور بود؟» (فیلمی که هنوز دیده نشده).
    if (evidence.concept and evidence.noun
            and evidence.phase == reading_module.PHASE_INTENT):
        out.append(ReplyPlan(
            ASK_PLAN,
            (Move("ask_plan", "concept", True),),
            evidence, tone, max(evidence.certainty, 0.6)))
    elif (evidence.concept and evidence.noun
            and evidence.phase == reading_module.PHASE_ONGOING):
        out.append(ReplyPlan(
            ASK_ONGOING,
            (Move("ask_progress", "concept", True),),
            evidence, tone, max(evidence.certainty, 0.6)))

    # ۶) خبر/توصیف دربارهٔ یک موضوع ⇒ پرسیدنِ جزئیات (فقط اگر جنبه/موضوعی
    #    برای پرسیدن باشد؛ وگرنه سؤالِ «جزئیات» لنگرِ محتوایی ندارد)
    # شرطِ «همین پیام» بودنِ مفهوم (نه فقط حافظه) تا پاسخ به پیامی که فقط یک
    # نام دارد، سؤالِ کلیِ «چی می‌دونی؟» نشود.
    if (evidence.concept and evidence.concept in getattr(reading, "concepts", ())
            and (evidence.aspect or evidence.topic_phrase)
            and evidence.phase not in (reading_module.PHASE_INTENT,
                                       reading_module.PHASE_ONGOING)
            and evidence.kind in (
                reading_module.STATEMENT, reading_module.EXPLAIN,
                reading_module.REQUEST, reading_module.JOKE)):
        out.append(ReplyPlan(
            ASK_DETAIL,
            (Move("ask_detail", "aspect", True),),
            evidence, tone, evidence.certainty))

    # ۷) ادامهٔ موضوعِ باز (بدونِ مفهومِ تازه در همین پیام)
    if (not out and (thread.get("concept") or evidence.aspect)
            and getattr(reading, "relates", 0) >= 0.5):
        out.append(ReplyPlan(
            CONTINUE,
            (Move("ask_opinion", "aspect", True),),
            evidence, tone, max(evidence.certainty, 0.5)))

    # ۸) هیچ شاهدِ کافی‌ای نیست ⇒ احتیاط (نه ساختنِ واقعیتِ خیالی)
    if not out:
        if evidence.cue:
            out.append(ReplyPlan(CLARIFY, (Move("clarify", "cue", True),), evidence,
                                 tone, evidence.certainty))
        else:
            out.append(ReplyPlan(CAUTIOUS, (Move("hedge", "none", True),), evidence,
                                 tone, evidence.certainty))

    out.sort(key=lambda item: (-item.confidence, item.goal))
    return out[:limit]


def conductable(evidence: Evidence) -> bool:
    """آیا دربارهٔ این «نام» می‌توان حرفِ محتوایی زد؟ (بدونِ ساختنِ واقعیت)"""
    if not evidence.entity:
        return False
    # پرسیدنِ «دربارهٔ همین نام» با تکیه بر جنبهٔ دانشیِ موضوع، ساختنِ واقعیت
    # نیست؛ پس اطمینانِ کمتر هم کافی است. «ادعا»ی محتوایی اطمینانِ بیشتری
    # می‌خواهد که در ``realize`` با لنگر کنترل می‌شود.
    return evidence.certainty >= MIN_CONFIDENCE or bool(
        evidence.aspect or evidence.topic_phrase)


def plan_for_choice(option: str, *, concept: str | None = None,
                    tone: str = "normal", phase: str = reading_module.PHASE_UNKNOWN,
                    options=()) -> ReplyPlan:
    """نقشهٔ واکنش به انتخابِ کاربر از میانِ گزینه‌های قبلی («دومی»)."""
    evidence = Evidence(concept=concept, option=str(option or ""), phase=phase,
                        source={"option": "memory", "concept":
                                "memory" if concept else "none"})
    return ReplyPlan(
        CHOICE_PICK,
        (Move("acknowledge", "option"), Move("ask_opinion", "option", True)),
        evidence, tone, 0.8)


def plan_for_topic_request(*, concept: str | None = None,
                           tone: str = "normal") -> ReplyPlan:
    """کاربر گفته «بگو» ولی هیچ قول/موضوعی باز نیست ⇒ پرسشِ صادقانه."""
    evidence = Evidence(concept=concept, source={"topic": "none"})
    return ReplyPlan(ASK_TOPIC, (Move("ask_topic", "none", True),), evidence,
                     tone, 0.5)


def best(reading, **kwargs) -> ReplyPlan | None:
    """بهترین نقشه (یا ``None`` اگر هیچ‌چیزِ قابلِ اتکایی نبود)."""
    candidates = plans(reading, **kwargs)
    return candidates[0] if candidates else None


def stats() -> dict:
    return {"min_confidence": MIN_CONFIDENCE,
            "why_words": sorted(_WHY_WORDS)}
