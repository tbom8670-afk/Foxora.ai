"""سازندهٔ جمله از ساختارِ معنایی (Sentence Realizer).

ورودی: ``plan.ReplyPlan`` (هدف + حرکت‌ها + شواهد).
خروجی: جملهٔ فارسیِ **ساخته‌شده** — نه یک جملهٔ آماده با کلمهٔ عوض‌شده.

جمله این‌جا با توابعِ زبانی ساخته می‌شود:

    np()        گروهِ اسمی + ضمیرِ متصل            «داستان» + «ش» → «داستانش»
    pp()        گروهِ حرف‌اضافه‌ای                  «از» + «داستانش» → «از داستانش»
    conjugate() صرفِ فعل با شناسه/زمان/وجه/نفی      «دیدن»+۲+گذشته+پرسشی → «دیدی؟»
    copula()    فعلِ اسنادی                          «بود»، «هستی؟»، «نیست»
    attach()    چسباندنِ ضمیرِ متصل                  «دل»+«ت» → «دلت»
    clause()    چیدنِ اجزا با اتصالِ منطقی            «پس»، «چون»، «که»

برای هر هدف چند **الگوی نحویِ متفاوت** وجود دارد (پرسشِ اسنادی، پرسشِ
حرف‌اضافه‌ای، پرسشِ مفعولی، جملهٔ مرکب با «که»، پرسشِ دو‌بخشی…). سازنده چند
نامزد می‌سازد و بعد با معیارهای ربط/تازگی/طبیعی‌بودن بهترین را برمی‌گرداند.
"""
from __future__ import annotations

from .. import config
from . import morph, plan as plan_module, quality, reading as reading_module

#: سقفِ تعدادِ نامزدها (کنترلِ هزینه)
MAX_CANDIDATES = 4

#: سقفِ طولِ جمله
MAX_CHARS = 220

#: کمترین امتیازِ قبولی برای یک نامزد
MIN_SCORE = 0.34


def _aspect_slots(plan) -> tuple:
    evidence = plan.evidence
    return (evidence.aspect, evidence.entity, evidence.topic_phrase,
            evidence.cue, evidence.concept)


def _anchors(plan) -> tuple:
    """لنگرهای اجباری (باید در جمله بیایند تا پاسخ بی‌ربط نشود)."""
    evidence = plan.evidence
    values = []
    if (plan.goal in (plan_module.ASK_PLAN, plan_module.ASK_ONGOING)
            and evidence.noun):
        values.append(evidence.noun)
    if plan.goal == plan_module.CHOICE_PICK and evidence.option:
        values.append(evidence.option)
    if plan.goal in (plan_module.ASK_ENTITY, plan_module.CLARIFY) and evidence.entity:
        values.append(evidence.entity)
    if evidence.aspect:
        values.append(evidence.aspect)
    if evidence.cue:
        values.append(evidence.cue)
    if not values and evidence.topic_phrase:
        values.append(evidence.topic_phrase)
    return tuple(item for item in values if item)


# ── الگوهای نحوی، به‌ازای هر هدف ────────────────────────────────────────────
def _ask_detail(plan, index: int) -> str:
    """پرسشِ جزئیات — زمانش را فازِ پیام تعیین می‌کند.

    ریشهٔ باگ: این پرسش همیشه گذشته بود («داستانش چطور بود؟») و برای پیامی که
    فازش معلوم نبود هم می‌آمد؛ یعنی دربارهٔ چیزی که شاید هنوز رخ نداده سؤال
    می‌شد. حالا فقط «انجام‌شده/گزارش» گذشته می‌گیرد و بقیه حالِ ساده.
    """
    evidence = plan.evidence
    aspect = evidence.aspect
    entity = evidence.entity
    past = evidence.phase in (reading_module.PHASE_DONE,
                              reading_module.PHASE_REPORT)
    if index == 0 and aspect:
        if not past:
            return morph.questionize(morph.clause(
                morph.np(aspect, person=3), "چطوره"))
        return morph.questionize(morph.clause(
            morph.np(aspect, person=3), "چطور", morph.copula(3, "s", "past")))
    if index == 1 and aspect:
        return morph.questionize(morph.clause(
            morph.pp("از", morph.np(aspect, person=3)),
            morph.conjugate("گفتن", 2, "s", "present")))
    if index == 2 and aspect:
        return morph.questionize(morph.clause(
            "کدوم", morph.attach("بخش", 3), "بیشتر", "به",
            morph.attach("دل", 2),
            morph.conjugate("نشستن", 3, "s", "past" if past else "present")))
    if index == 3 and entity:
        return morph.questionize(morph.clause(
            morph.pp("دربارهٔ", entity), "چی",
            morph.conjugate("دونستن", 2, "s", "present")))
    return ""


def _ask_entity(plan, index: int) -> str:
    evidence = plan.evidence
    entity = evidence.entity
    topic = evidence.aspect or evidence.topic_phrase
    if not entity:
        return ""
    if index == 0:
        first = morph.statement(morph.clause(
            morph.pp("دربارهٔ", entity), "چیزی",
            morph.conjugate("دونستن", 1, "s", "present", negate=True)))
        second = morph.questionize(morph.clause(
            morph.pp("از", morph.np(topic or "این موضوع", person=3)), "چی",
            "به", morph.attach("دل", 2),
            morph.conjugate("نشستن", 3, "s", "past")))
        return morph.sequence(first, second)
    if index == 1:
        first = morph.questionize(morph.clause(
            morph.pp("دربارهٔ", entity), "چی",
            morph.conjugate("دونستن", 2, "s", "present")))
        second = morph.questionize(morph.clause(
            morph.pp("از", morph.np(topic or "همین", person=3)), "چی",
            "بیشتر", "به", morph.attach("دل", 2),
            morph.conjugate("نشستن", 3, "s", "past")))
        return morph.sequence(first, second)
    if index == 2:
        first = morph.statement(morph.clause(
            morph.object_marker(entity),
            morph.conjugate("شناختن", 1, "s", "present", negate=True)))
        second = morph.questionize(morph.clause(
            "خودت", "ازش", "چی", morph.conjugate("دونستن", 2, "s", "present")))
        return morph.sequence(first, second)
    return ""


def _react(plan, index: int) -> str:
    evidence = plan.evidence
    aspect = evidence.aspect or "این موضوع"
    positive = evidence.polarity > 0
    if positive:
        if index == 0:
            return morph.sequence(
                morph.statement(morph.clause(
                    morph.attach("خوشحال", 1), "که",
                    morph.np(aspect, person=3), "به", morph.attach("دل", 2),
                    morph.conjugate("نشستن", 3, "s", "past"))),
                morph.questionize(morph.clause(
                    "چی", "بیشتر", morph.pp("از", "همه"), "به",
                    morph.attach("دل", 2), morph.conjugate("نشستن", 3, "s", "past"))))
        if index == 1:
            return morph.sequence(
                morph.statement(morph.clause(
                    morph.np(aspect, person=3), "خوب", morph.copula(3, "s", "past"))),
                morph.questionize(morph.clause(
                    "چی", morph.pp("از", morph.np(aspect, person=3)),
                    "بیشتر", "برات", "مونده")))
        if index == 2:
            return morph.sequence(
                morph.statement(morph.clause(
                    morph.attach("حال", 1), "خوب", morph.conjugate("شدن", 3, "s", "past"))),
                morph.questionize(morph.clause(
                    "کدوم", morph.attach("قسمت", 3), "بیشتر",
                    morph.pp("به", morph.attach("دل", 2)),
                    morph.conjugate("نشستن", 3, "s", "past"))))
    if index == 0:
        return morph.sequence(
            morph.statement(morph.clause(
                morph.np(aspect, person=3), "نگرفتت")),
            morph.questionize(morph.clause(
                morph.pp("از", morph.np(aspect, person=3)), "چی",
                morph.attach("اذیت", 2), "کرد")))
    if index == 1:
        return morph.questionize(morph.clause(
            morph.pp("به", morph.np("نظر", person=2)), "کجای",
            morph.np(aspect, person=3), "ضعیف", morph.copula(3, "s", "past")))
    return ""


def _empathize(plan, index: int) -> str:
    evidence = plan.evidence
    topic = evidence.topic_phrase or "این حال"
    if index == 0:
        return morph.sequence(
            morph.statement(morph.clause(
                morph.conjugate("فهمیدن", 1, "s", "present"), "که",
                topic, morph.adjective("سخت"))),
            morph.questionize(morph.clause(
                morph.pp("از", topic), "بیشتر",
                morph.conjugate("گفتن", 2, "s", "present"))))
    if index == 1:
        return morph.questionize(morph.clause(
            "الان", morph.attach("حال", 2), "چطور", morph.copula(2, "s", "present")))
    if index == 2:
        return morph.sequence(
            morph.statement(morph.clause(
                morph.attach("حواس", 1), "به", morph.attach("حال", 2), "هست")),
            morph.questionize(morph.clause(
                topic, "رو", "بیشتر", morph.conjugate("گفتن", 2, "s", "present"))))
    return ""


def _explain_why(plan, index: int) -> str:
    evidence = plan.evidence
    topic = evidence.aspect or evidence.topic_phrase or "این موضوع"
    if index == 0:
        return morph.questionize(morph.clause(
            morph.conjugate("خواستن", 1, "s", "present"),
            morph.conjugate("دونستن", 1, "s", "past", subjunctive=True),
            morph.pp("دربارهٔ", morph.np(topic, person=3)), "بیشتر",
            morph.conjugate("گفتن", 2, "s", "present")))
    if index == 1:
        return morph.questionize(morph.clause(
            morph.pp("برای", "من"), morph.adjective("مهم"), "که",
            morph.pp("دربارهٔ", morph.np(topic, person=3)), "بیشتر",
            morph.conjugate("گفتن", 2, "s", "past", subjunctive=True)))
    if index == 2:
        return morph.questionize(morph.clause(
            "چرا", "این", "حس", "رو", morph.pp("دربارهٔ", morph.np(topic, person=3)),
            morph.conjugate("داشتن", 2, "s", "present")))
    return ""


def _continue(plan, index: int) -> str:
    evidence = plan.evidence
    aspect = evidence.aspect or "این موضوع"
    if index == 0:
        return morph.questionize(morph.clause(
            "و", morph.np(aspect, person=3), "چطور", morph.copula(3, "s", "past")))
    if index == 1:
        return morph.questionize(morph.clause(
            morph.pp("دربارهٔ", morph.np(aspect, person=3)), "بیشتر",
            morph.conjugate("گفتن", 2, "s", "present")))
    return ""


def _ask_plan(plan, index: int) -> str:
    """پرسش دربارهٔ *قصد* («می‌خوام فیلم ببینم») — نه دربارهٔ تجربهٔ گذشته."""
    noun = plan.evidence.noun or "این کار"
    if index == 0:
        return morph.questionize(morph.clause(
            "چه", noun + "ی", morph.conjugate("خواستن", 2, "s", "present")))
    if index == 1:
        return morph.questionize(morph.clause(
            morph.pp("برای", noun), "برنامه" + "‌ای",
            morph.conjugate("داشتن", 2, "s", "present")))
    if index == 2:
        return morph.questionize(morph.clause(
            morph.attach("برنامه", 2), morph.pp("برای", noun), "چی", "هست"))
    return ""


def _ask_ongoing(plan, index: int) -> str:
    """پرسش دربارهٔ کاری که همین حالا در جریان است."""
    noun = plan.evidence.noun or "این کار"
    if index == 0:
        return morph.questionize(morph.clause(
            morph.attach(noun, 2), "چطور", "پیش", "میره"))
    if index == 1:
        return morph.questionize(morph.clause(
            "الان", "چی", morph.conjugate("دیدن", 2, "s", "present")))
    if index == 2:
        return morph.questionize(morph.clause(
            morph.pp("از", morph.attach(noun, 2)), "چی", "بیشتر",
            morph.conjugate("گفتن", 2, "s", "present")))
    return ""


def _choice_pick(plan, index: int) -> str:
    """واکنش به انتخابِ کاربر («دومی») با ارجاع به همان گزینه."""
    option = plan.evidence.option or ""
    if not option:
        return ""
    if index == 0:
        return morph.questionize(morph.clause(
            "پس", option, "رو", "انتخاب", "کردی؛", "چی",
            morph.pp("به", morph.attach("دل", 2)), "نشست"))
    if index == 1:
        return morph.questionize(morph.clause(
            "چرا", option, "رو", "انتخاب", "کردی"))
    if index == 2:
        return morph.questionize(morph.clause(
            morph.pp("دربارهٔ", option), "چی", "بیشتر",
            morph.conjugate("گفتن", 2, "s", "present")))
    return ""


def _ask_topic(plan, index: int) -> str:
    """کاربر «بگو» گفته ولی چیزی برای گفتن نیست ⇒ پرسشِ صادقانه، نه محتوای خیالی."""
    if index == 0:
        return morph.questionize(morph.clause(
            morph.pp("دربارهٔ", "چی"), morph.conjugate("گفتن", 1, "s", "past",
                                                      subjunctive=True)))
    if index == 1:
        return morph.sequence(
            morph.questionize(morph.clause(
                "چی", "رو", morph.conjugate("گفتن", 1, "s", "present",
                                            subjunctive=True))),
            "یه موضوع بده تا شروع کنم")
    if index == 2:
        return morph.questionize(morph.clause(
            morph.pp("از", "چی"), "حرف", "بزنیم"))
    return ""


def _clarify(plan, index: int) -> str:
    evidence = plan.evidence
    cue = evidence.cue
    if cue:
        if index == 0:
            return morph.sequence(
                morph.statement(morph.clause(
                    morph.object_marker(cue),
                    morph.conjugate("فهمیدن", 1, "s", "past", negate=True))),
                morph.questionize(morph.clause(
                    "بیشتر", morph.conjugate("گفتن", 2, "s", "present"))))
        if index == 1:
            return morph.sequence(
                morph.statement(morph.clause(
                    "دربارهٔ", cue, "چیزی",
                    morph.conjugate("دونستن", 1, "s", "present", negate=True))),
                morph.questionize(morph.clause(
                    "خودت", "چی", morph.conjugate("گفتن", 2, "s", "present"))))
        if index == 2:
            return morph.questionize(morph.clause(
                "یعنی", "منظورت", cue, morph.copula(3, "s", "past")))
    topic = evidence.topic_phrase
    if topic:
        return morph.questionize(morph.clause(
            morph.attach("منظور", 2), topic, morph.copula(3, "s", "past")))
    return ""


def _cautious(plan, index: int) -> str:
    if index == 0:
        return morph.sequence(
            morph.statement(morph.clause(
                morph.conjugate("خواستن", 1, "s", "present"),
                morph.conjugate("دونستن", 1, "s", "past", subjunctive=True),
                "دقیق")),
            morph.questionize(morph.clause(
                "بیشتر", morph.conjugate("گفتن", 2, "s", "present"))))
    if index == 1:
        return morph.questionize(morph.clause(
            "دقیق‌تر", morph.conjugate("گفتن", 2, "s", "present")))
    return ""


_BUILDERS = {
    plan_module.ASK_DETAIL: _ask_detail,
    plan_module.ASK_ENTITY: _ask_entity,
    plan_module.REACT: _react,
    plan_module.EMPATHIZE: _empathize,
    plan_module.EXPLAIN_WHY: _explain_why,
    plan_module.CONTINUE: _continue,
    plan_module.CLARIFY: _clarify,
    plan_module.CAUTIOUS: _cautious,
    plan_module.ASK_PLAN: _ask_plan,
    plan_module.ASK_ONGOING: _ask_ongoing,
    plan_module.CHOICE_PICK: _choice_pick,
    plan_module.ASK_TOPIC: _ask_topic,
}

#: تعدادِ الگوهای نحویِ هر هدف (برای چرخش)
STRUCTURES = {
    plan_module.ASK_DETAIL: 4,
    plan_module.ASK_ENTITY: 3,
    plan_module.REACT: 3,
    plan_module.EMPATHIZE: 3,
    plan_module.EXPLAIN_WHY: 3,
    plan_module.CONTINUE: 2,
    plan_module.CLARIFY: 3,
    plan_module.CAUTIOUS: 2,
    plan_module.ASK_PLAN: 3,
    plan_module.ASK_ONGOING: 3,
    plan_module.CHOICE_PICK: 3,
    plan_module.ASK_TOPIC: 3,
}


def realize(plan, *, variant: int = 0, avoid=(), max_chars: int = MAX_CHARS) -> str:
    """یک جملهٔ ساخته‌شده از الگوی شمارهٔ ``variant`` (خالی = نشد)."""
    builder = _BUILDERS.get(plan.goal)
    if builder is None:
        return ""
    total = STRUCTURES.get(plan.goal, 1)
    text = ""
    for offset in range(total):
        candidate = builder(plan, (variant + offset) % total)
        if not candidate:
            continue
        ok, _reason = quality.verdict(
            candidate, anchors=_anchors(plan), recent=avoid,
            max_chars=max_chars, require_anchor=True,
            min_chars=8)
        if ok:
            text = candidate
            break
    return text


def _score(plan, text: str, *, avoid) -> float:
    """امتیازِ نامزد: ربط + تازگی + طبیعی‌بودن + اطمینان."""
    if not text:
        return 0.0
    score = 0.35 + 0.25 * float(plan.confidence)
    anchors = _anchors(plan)
    if anchors:
        flat = text.replace("\u200c", " ")
        hits = sum(1 for anchor in anchors
                   if anchor.replace("\u200c", " ") in flat)
        score += 0.25 * (hits / len(anchors))
    worst = 0.0
    for previous in avoid or ():
        worst = max(worst, quality.similarity(text, previous))
    score -= 0.5 * worst
    if 12 <= len(text) <= 90:
        score += 0.1
    if len(text) > 140:
        score -= 0.1
    words = text.split()
    if len(set(words)) < len(words) * 0.6:
        score -= 0.15
    if text.count("؟") + text.count("!") > 2:
        score -= 0.1
    return round(score, 3)


def candidates(plan, *, avoid=(), limit: int = MAX_CANDIDATES,
               variant: int = 0) -> list:
    """چند نامزدِ ساخته‌شده، مرتب‌شده بر اساسِ کیفیت (``[(text, score)]``)."""
    builder = _BUILDERS.get(plan.goal)
    if builder is None:
        return []
    total = STRUCTURES.get(plan.goal, 1)
    seen = set()
    scored = []
    for offset in range(total):
        index = (variant + offset) % total
        text = builder(plan, index)
        if not text or text in seen:
            continue
        seen.add(text)
        ok, _reason = quality.verdict(
            text, anchors=_anchors(plan), recent=avoid, max_chars=MAX_CHARS,
            require_anchor=True, min_chars=8)
        if not ok:
            continue
        scored.append((text, _score(plan, text, avoid=avoid), index))
        if len(scored) >= limit:
            break
    scored.sort(key=lambda item: (-item[1], item[2]))
    return [(text, score) for text, score, _index in scored]


def best(plan, *, avoid=(), variant: int = 0, min_score: float | None = None) -> tuple:
    """بهترین نامزد: ``(text, score)`` یا ``("", 0.0)``."""
    limit = int(getattr(config, "PLANNER_MAX_CANDIDATES", MAX_CANDIDATES))
    ranked = candidates(plan, avoid=avoid, variant=variant, limit=limit)
    if not ranked:
        return "", 0.0
    text, score = ranked[0]
    threshold = MIN_SCORE if min_score is None else float(min_score)
    if score < threshold:
        return "", score
    return text, score


def stats() -> dict:
    return {"max_candidates": MAX_CANDIDATES, "structures": dict(STRUCTURES)}
