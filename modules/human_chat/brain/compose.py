"""سازندهٔ جملهٔ پویا (Dynamic Answer Composer).

روش: **ترکیبِ امنِ قطعه‌ها** به‌جای انتخابِ یک متنِ آماده.

    جمله = [بازکننده] + [بدنه] + [دنباله]

* **بازکننده‌ها** نشانگرهای گفتاری‌اند («خب،»، «راستش،»، «ببین،»، «آره،»…)
* **بدنه‌ها** جملهٔ کاملِ کوتاه‌اند و بر اساسِ مفهوم/نیت انتخاب می‌شوند
* **دنباله‌ها** یا برچسبِ کوتاه‌اند («🦊»، «🙂») یا پرسشِ ادامه‌دهنده

چون هر سه بخش از پیش «جملهٔ درست» هستند، ترکیبشان هم جملهٔ درست می‌ماند و
هرگز جملهٔ نیمه‌کاره یا بی‌معنا ساخته نمی‌شود. انتخاب‌ها با این قیدها انجام
می‌شود:

* بازکنندهٔ تکراری پشتِ سرِ هم ممنوع (`state.BrainState.openers`)
* متنِ ساخته‌شده نباید در ۱۲ جملهٔ اخیرِ مغز یا حافظهٔ ضدتکرارِ موتور باشد
* سقفِ طول، و ممنوعیتِ بازگوییِ حرفِ کاربر (کاربر هیچ متنی به سازنده نمی‌دهد)
* اگر موضوعِ مکالمه معلوم باشد، بعضی بدنه‌ها می‌توانند به آن ارجاع بدهند
  («در موردِ کارت…») — فقط برای مفهوم‌هایی که عبارتِ اسمیِ درست دارند.

هزینه: انتخاب تصادفی از چند tuple + چند مقایسهٔ رشته‌ای.
"""
from __future__ import annotations

import random

from .. import config
from . import concepts, state, topic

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


def compose(chat_id, user_id, *, tone: str = "normal",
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
