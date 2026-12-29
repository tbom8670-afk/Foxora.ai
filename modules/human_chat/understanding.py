"""درک زبان و طبقه‌بندی Intent با فرمول امتیازدهی.

    S(i) = 0.40·K + 0.25·P + 0.20·C + 0.15·N

* ``K`` تطبیق کلیدواژه (پوشش واژه‌های اساسی نیت، وزن‌دار)
* ``P`` تطبیق الگوی جمله (n-gram، الگوهای بلندتر وزن بیشتری دارند)
* ``C`` ارتباط با موضوع مکالمه (از ``context.Session``)
* ``N`` نشانه‌های نحوی (پرسشی/امری بودن، خطاب «روباه»، طول، ایموجی)

ضرایب در ``config`` قابل تنظیم‌اند. اگر بهترین امتیاز از آستانهٔ پاسخ پایین‌تر
باشد، موتور پاسخ بی‌ربط تولید نمی‌کند: یا سؤال روشن‌کننده می‌پرسد یا سکوت
می‌کند (``decision``).
"""
from __future__ import annotations

from functools import lru_cache

from dataclasses import dataclass, field

from . import config, intents as intents_module, normalizer
from .intents import INDEX as INTENTS_INDEX
from .intents import (
    SERIOUS_TOKENS,
    NEGATION_TOKENS,
    VOCATIVE_TOKENS,
)
from .tokenizer import Tokenized

# واژه‌هایی که پیام را «ادامهٔ مکالمهٔ قبلی» می‌کنند
# فقط پیام‌هایی که «ادامهٔ گفتگو» را می‌طلبند. واژه‌های پرسشی مثل «چی/چطور»
# عمداً این‌جا نیستند: «چطوری» به «چطور» تبدیل می‌شود و نباید نیتِ پیام قبلی
# را به ارث ببرد (وگرنه سلامِ کاربر جوابِ «نظرت چیه» می‌گرفت).
FOLLOWUP_WORDS = frozenset({
    "چرا", "بعدش", "خب", "بیشتر", "بگو", "ادامه", "یعنی",
    "بیشتر_بگو", "ادامه_بده", "یعنی_چی", "جدید", "کاملتر",
})

# واژه‌های پرسشی
QUESTION_WORDS = frozenset({
    "چی", "چرا", "کجا", "کی", "چطور", "چند", "آیا", "ایا", "چیه", "چیست",
    "چقدر", "کدوم", "کدام", "چه_کار", "چه_خبر", "چه_حال", "چگونه",
})

_MIN_MARGIN = 0.05


@dataclass(frozen=True)
class Candidate:
    name: str
    score: float
    keyword: float
    pattern: float
    context: float
    syntax: float

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "score": round(self.score, 4),
            "K": round(self.keyword, 3),
            "P": round(self.pattern, 3),
            "C": round(self.context, 3),
            "N": round(self.syntax, 3),
        }


@dataclass(frozen=True)
class Understanding:
    decision: str                      # answer | clarify | ignore
    best: str | None = None
    score: float = 0.0
    candidates: tuple = ()
    negated: bool = False
    serious: bool = False
    followup: bool = False
    vocative: bool = False
    question: bool = False
    family: str | None = None

    def as_dict(self) -> dict:
        return {
            "decision": self.decision,
            "best": self.best,
            "score": round(self.score, 4),
            "negated": self.negated,
            "serious": self.serious,
            "followup": self.followup,
            "candidates": [item.as_dict() for item in self.candidates[:3]],
        }


# پسوندهای چسبیدهٔ رایجِ فارسی: «قهر＋م»، «حرف＋ی»، «دوست＋ت»، «کتاب＋ها»
_CLITICS = frozenset({
    "م", "ی", "ه", "ت", "ش", "ام", "ای", "است", "یم", "ید", "ند", "ها", "های",
    "هام", "هایم", "هایی", "مان", "تان", "شان", "مون", "تون", "شون", "و", "رو",
    "کار", "کردم", "کردی", "کرد", "می", "مو",
})


def _clitic_hit(keyword: str, token: str) -> bool:
    """«قهرم» با کلیدواژهٔ «قهر» هم پیدا شود (بدون افزودنِ ده‌ها واریانت)."""
    if len(keyword) < 3 or not token.startswith(keyword):
        return False
    return token[len(keyword):] in _CLITICS


@lru_cache(maxsize=2048)
def _canon_keyword(keyword: str) -> str:
    """شکلِ تطبیقِ کلیدواژه، با همان نرمال‌سازِ پیام.

    ریشهٔ باگ: کلیدواژه‌هایی مثلِ «آغوش»/«آشنایی»/«آها» با رسم‌الخطِ معیار
    نوشته شده‌اند ولی توکن‌های پیام نرمال‌شده‌اند («اغوش»)؛ نتیجه اینکه آن
    کلیدواژه‌ها هرگز به خودِ پیامِ خودشان هم نمی‌خوردند.
    """
    raw = str(keyword)
    # زیرخطِ کلیدواژه‌ها جداکنندهٔ کلمه است («فست_فود»): نباید به فاصله بدل شود،
    # وگرنه تطبیقِ چندکلمه‌ای (که با «_» کار می‌کند) هیچ‌وقت نمی‌خورد.
    if "_" in raw:
        parts = [normalizer.normalize(part).match or part for part in raw.split("_") if part]
        return "_".join(parts) or raw
    return normalizer.normalize(raw).match or raw


def _keyword_hit(keyword: str, tok: Tokenized) -> bool:
    cann = _canon_keyword(keyword)
    if cann != keyword:
        keyword = cann
    if keyword in tok.token_set or keyword in tok.stem_set:
        return True
    loose = getattr(tok, "loose_set", None)
    if loose is not None:
        # مجموعهٔ آماده در tokenizer ساخته می‌شود؛ این‌جا فقط یک lookup.
        return keyword in loose
    if " " not in keyword and "_" not in keyword:
        for token in tok.tokens:
            if _clitic_hit(keyword, token):
                return True
    if "_" in keyword:
        parts = tuple(part for part in keyword.split("_") if part)
        if parts and all(part in tok.stem_set or part in tok.token_set for part in parts):
            return True
    if len(keyword) >= 4:
        for stem in tok.stems:
            if len(stem) >= 3 and (stem.startswith(keyword) or keyword.startswith(stem)):
                return True
    return False


def _keyword_score(intent, tok: Tokenized) -> float:
    """پوشش کلیدواژه‌ها: بیشترین تطبیق + سهم تطبیق‌های دیگر.

    یک کلیدواژهٔ کاملاً منطبق باید به‌تنهایی امتیاز بالایی بدهد (وگرنه Intent
    با فهرست بلندِ کلیدواژه همیشه بازنده است)، ولی چند تطبیق هم‌زمان بهتر از
    یکی است.
    """
    if not intent.keywords:
        return 0.0
    hits = [1.0 for keyword in intent.keywords if _keyword_hit(keyword, tok)]
    if not hits:
        return 0.0
    denominator = min(2.0, float(len(intent.keywords))) or 1.0
    coverage = min(1.0, len(hits) / denominator)
    return min(1.0, 0.75 * max(hits) + 0.25 * coverage)


@lru_cache(maxsize=8192)
def _normalized_probe(phrase: str) -> str:
    """شکلِ نرمال‌شدهٔ یک عبارت (کش‌شده) — «میخونم» ↔ «می خوانم»."""
    try:
        probe = str(phrase).replace("_", " ").strip()
        if not probe:
            return ""
        return normalizer.normalize(probe).match or probe
    except Exception:
        return ""


_STUDY_WORD_TOKENS = frozenset({
    "درس", "درسام", "درسا", "درسها", "درسخواندن", "کلاس", "مدرسه", "دانشگاه",
    "کنکور", "امتحان", "امتحانام", "ترم", "دانشجو", "استاد",
})
_FOOD_TOKENS = frozenset({
    "پیتزا", "کباب", "غذا", "خوراک", "شکلات", "بستنی", "میوه", "چایی", "چای",
    "قهوه", "نوشابه", "کیک", "ساندویچ", "برنج", "مرغ", "فست‌فود", "سوپ",
})

_EXAM_FUTURE_TOKENS = frozenset({"دارم", "داریم", "فردا", "نزدیکه", "پس‌فردا", "هفته"})
_EXAM_PAST_TOKENS = frozenset({"دادم", "داشتم", "بود", "شد", "تموم", "خوندم", "خواندم"})

_EXAM_TOKENS = frozenset({
    "امتحان", "امتحانام", "امتحانا", "امتحانها", "کنکور", "نمره", "ترم",
})


#: عبارت‌های آمادهٔ جست‌وجو برای هر نیت — یک‌بار ساخته می‌شود.
#: ``raw`` عبارت‌های اصلی است و ``extra`` فقط عبارت‌هایی که در نرمال‌سازی
#: تغییر می‌کنند («می‌خونم» → «می خوانم»)؛ این‌طور مسیرِ معمول گران نمی‌شود.
_PROBE_CACHE: dict = {}


def _probes_for(intent) -> tuple:
    cached = _PROBE_CACHE.get(intent.name)
    if cached is not None:
        return cached
    raw_probes = []
    extra_probes = []
    seen = set()
    for phrase in intent.phrases:
        raw = str(phrase).replace("_", " ").strip()
        if raw and raw not in seen:
            seen.add(raw)
            raw_probes.append(raw)
        normalized = _normalized_probe(phrase)
        if normalized and normalized != raw and normalized not in seen:
            seen.add(normalized)
            extra_probes.append(normalized)
    result = (tuple(raw_probes), tuple(extra_probes))
    _PROBE_CACHE[intent.name] = result
    return result


def _pattern_score(intent, tok: Tokenized, match_text: str = "") -> float:
    """بهترین تطبیق الگوی جمله؛ الگوی بلندتر امتیاز بیشتری می‌گیرد.

    دو مسیر دارد و هر دو **یک‌بار** برای هر نیت اجرا می‌شوند:

    1. تطبیقِ n-gram روی توکن‌های استم‌شده؛
    2. جست‌وجوی خودِ عبارت در متنِ نرمال‌شده — چون ریشه‌یابی «می‌کنی» را به
       «کن» تبدیل می‌کند و الگوی چندواژه‌ایِ اصلی دیگر با n-gram جور نمی‌شود
       («چجوری کار می‌کنی»). عبارت‌های محاوره‌ای که در نرمال‌سازی تغییر
       می‌کنند («می‌خونم» → «می خوانم») هم به‌صورتِ کش‌شده بررسی می‌شوند.
    """
    best = 0.0
    for phrase in intent.phrases:
        flat = str(phrase).replace(" ", "_")
        if (
            phrase in tok.gram_index
            or phrase in tok.stem_gram_index
            or flat in tok.flat_gram_index
            or flat in tok.flat_stem_gram_index
        ):
            size = flat.count("_") + 1
            best = max(best, min(1.0, 0.55 + 0.15 * size))
    flat_text = str(match_text or "")
    if flat_text and best < 1.0:
        raw_probes, extra_probes = _probes_for(intent)
        for probe in raw_probes:
            if probe in flat_text:
                size = probe.count(" ") + 1
                best = max(best, min(1.0, 0.55 + 0.15 * size))
                break
        else:
            for probe in extra_probes:
                if probe in flat_text:
                    size = probe.count(" ") + 1
                    best = max(best, min(1.0, 0.55 + 0.15 * size))
                    break
    return best


def _syntax_score(intent, tok: Tokenized, norm, vocative: bool,
                  question_word: bool) -> float:
    words = len(tok.tokens)
    score = 0.0
    if intent.expects_question:
        if norm.has_question:
            score += 0.45
        if question_word:
            score += 0.25
        if 1 <= words <= 8:
            score += 0.15
        if vocative:
            score += 0.15
    else:
        if not norm.has_question:
            score += 0.4
        if 2 <= words <= 14:
            score += 0.3
        if norm.emoji_count:
            score += 0.15
        if norm.exclamations:
            score += 0.15
    return min(1.0, score)


def _is_followup(tok: Tokenized) -> bool:
    tokens = tok.tokens
    if not tokens or len(tokens) > 3:
        return False
    return all(token in FOLLOWUP_WORDS for token in tokens)


def classify(tok: Tokenized, norm, session) -> Understanding:
    """طبقه‌بندی پیام به یک Intent با امتیاز و تصمیم."""
    if not tok.tokens:
        return Understanding(decision="ignore")

    vocative = bool(tok.token_set & VOCATIVE_TOKENS)
    question_word = bool(tok.token_set & QUESTION_WORDS) or norm.ended_with_question_word
    negated = bool(tok.token_set & NEGATION_TOKENS)
    serious = bool(tok.token_set & SERIOUS_TOKENS)
    # درس/امتحان: یک‌بار محاسبه، نه برای هر نیت
    study_talk = bool(tok.token_set & _STUDY_WORD_TOKENS)
    exam_talk = bool(tok.token_set & _EXAM_TOKENS)
    exam_future = exam_talk and bool(tok.token_set & _EXAM_FUTURE_TOKENS)
    exam_past = exam_talk and bool(tok.token_set & _EXAM_PAST_TOKENS)

    scored = []
    penalized_followup = set()
    for intent in intents_module.INTENTS:
        keyword_score = _keyword_score(intent, tok)
        pattern_score = _pattern_score(intent, tok, norm.match)
        if keyword_score <= 0.0 and pattern_score <= 0.0:
            continue
        context_score = session.context_affinity(intent.name, intent.family)
        syntax_score = _syntax_score(intent, tok, norm, vocative, question_word)
        total = (
            config.W_KEYWORD * keyword_score
            + config.W_PATTERN * pattern_score
            + config.W_CONTEXT * context_score
            + config.W_SYNTAX * syntax_score
        )
        # «چرا؟» و «بیشتر بگو» فقط برای پیام‌های کوتاه‌اند؛ در جملهٔ کامل
        # (مثل «چرا جواب نمیدی») نباید با نیت اصلی رقابت کنند و آن را به
        # «سؤال روشن‌کننده» تبدیل کنند.
        if intent.family == "followup" and len(tok.tokens) > 2:
            total *= 0.55
            penalized_followup.add(intent.name)
        # نیت‌های جدی (توهین/تهدیدِ ادب) با کوچک‌ترین نشانه هم جدی گرفته می‌شوند
        if intent.serious and (pattern_score > 0 or keyword_score > 0):
            total += 0.05
        # «حال» به‌تنهایی با یک واژهٔ بی‌ربط («حال عن») احوال‌پرسی نیست؛
        # نشانهٔ درست (چطور/خوب/شما/تو…) لازم است.
        if intent.name == "ASK_HOW_ARE_YOU" and not (
                tok.token_set & {"چطور", "خوب", "خوبی", "خوبین", "چه_حال",
                                 "شما", "تو", "حالِ", "احوال", "چطوری"}):
            total *= 0.50
        # «میدونی چیه؟» سؤالِ مکان نیست؛ PLACE_ASK فقط با «کجا/بلد/میشناسی»
        # معنا دارد و کلمهٔ عمومیِ «میدونی» نباید آن را فعال کند.
        if intent.name == "PLACE_ASK" and not (
                tok.token_set & {"کجا", "کجاست", "کجایی", "بلد", "میشناسی", "می‌شناسی"}):
            total *= 0.40
        # تطبیقِ کاملِ یک عبارت، برندهٔ برابرهاست: «چجوری کار میکنی» نباید به
        # نیتِ عمومیِ کار یا سؤال روشن‌کننده برود.
        if pattern_score >= 0.999:
            total += 0.10
        # پیام **عیناً** همان عبارت است («حال کردم»، «دعام کن») → نشانهٔ قوی
        flat_message = str(norm.match or "")
        # مقایسه باید دوطرفه نرمال باشد: عبارت با رسم‌الخطِ معیار نوشته شده
        # («آشنایی») ولی پیام نرمال‌شده است («اشنایی»)، پس تساویِ خام هرگز
        # برقرار نمی‌شد و پیامِ عیناً برابر، پاداشِ تطبیقِ کامل نمی‌گرفت.
        if flat_message and any(
                _normalized_probe(phrase) == flat_message
                for phrase in intent.phrases):
            total += 0.30
        # «امتحان ریاضی داشتم» حرفِ درس و امتحان است، نه سؤالِ علمی/ریاضی
        if study_talk and intent.family == "study":
            total += 0.10
        if exam_talk:
            if intent.family == "study":
                total += 0.10
                # گذشته یا آینده؟ «امتحان دادم» ≠ «فردا امتحان دارم»
                if intent.name == "EXAM_TOMORROW":
                    total += 0.12 if exam_future else 0.0
                    total -= 0.12 if exam_past else 0.0
                elif intent.name == "EXAM_DONE":
                    total += 0.12 if exam_past else 0.0
                    total -= 0.12 if exam_future and not exam_past else 0.0
            elif intent.name == "SCIENCE_ASK":
                total *= 0.60
        # «هوس پیتزا کردم» میلِ غذاست، نه حرفِ جنسی
        if intent.name == "SEXUAL_OVER" and (tok.token_set & _FOOD_TOKENS):
            total *= 0.45
        # نفی: «خوب نیستم» نباید «خوبم» فهمیده شود
        if negated and intent.name in {"ASK_HOW_ARE_YOU", "COMPLIMENT"}:
            total *= 0.55
        scored.append(
            Candidate(
                name=intent.name,
                score=total,
                keyword=keyword_score,
                pattern=pattern_score,
                context=context_score,
                syntax=syntax_score,
            )
        )

    if not scored:
        return Understanding(
            decision="ignore",
            negated=negated,
            serious=serious,
            vocative=vocative,
            question=norm.has_question,
        )

    # اگر تنها نیتِ شناخته‌شده خودِ «چرا/بیشتر بگو» باشد، جریمهٔ بالا برنمی‌گردد
    if penalized_followup and all(item.name in penalized_followup for item in scored):
        scored = [
            Candidate(item.name, item.score / 0.55, item.keyword, item.pattern,
                      item.context, item.syntax)
            for item in scored
        ]
    scored.sort(key=lambda item: item.score, reverse=True)
    best = scored[0]
    runner_up = scored[1].score if len(scored) > 1 else 0.0
    margin = best.score - runner_up

    # نفی صریح حال: «خوب نیستم» → نیت غم/دلگیری تقویت می‌شود
    if negated and "SAD" in INTENTS_INDEX and best.name == "ASK_HOW_ARE_YOU":
        sad = INTENTS_INDEX["SAD"]
        sad_context = session.context_affinity(sad.name, sad.family)
        sad_total = (
            config.W_KEYWORD * 0.72
            + config.W_PATTERN * 0.65
            + config.W_CONTEXT * sad_context
            + config.W_SYNTAX * 0.70
        )
        if sad_total > best.score:
            best = Candidate(sad.name, sad_total, 0.72, 0.65, sad_context, 0.70)
            margin = 0.2

    # پیام‌های پیوندی («چرا؟»، «بیشتر بگو») نیت پیام قبلی را به ارث می‌برند
    followup = False
    if session.last_intent and _is_followup(tok) and session.last_intent in INTENTS_INDEX:
        inherited = INTENTS_INDEX[session.last_intent]
        best = Candidate(
            name=inherited.name,
            score=max(best.score, config.ANSWER_THRESHOLD + 0.05),
            keyword=best.keyword,
            pattern=best.pattern,
            context=1.0,
            syntax=best.syntax,
        )
        margin = 0.5
        followup = True
    elif best.name.startswith("FOLLOWUP_") and session.last_intent:
        followup = True

    # اگر یک نیت با نشانهٔ قوی (الگوی کامل یا کلیدواژهٔ کامل) و حاشیهٔ کافی
    # جلوتر است، «سؤال روشن‌کننده» بی‌مورد پرسیده نمی‌شود.
    dominant = (best.score >= config.ANSWER_THRESHOLD) or (
        best.score >= config.DOMINANT_THRESHOLD
        and max(best.pattern, best.keyword) >= 0.9
        and margin >= _MIN_MARGIN
    )
    if dominant and (margin >= _MIN_MARGIN or followup):
        decision = "answer"
    elif best.score >= config.CLARIFY_THRESHOLD:
        decision = "clarify"
    else:
        decision = "ignore"

    return Understanding(
        decision=decision,
        best=best.name,
        score=best.score,
        candidates=tuple(scored[:3]),
        negated=negated,
        serious=serious,
        followup=followup,
        vocative=vocative,
        question=norm.has_question,
        family=intents_module.FAMILIES.get(best.name),
    )
