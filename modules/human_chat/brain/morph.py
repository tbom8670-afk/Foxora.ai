"""صرفِ فارسی برای تولیدِ جمله (Persian morphology).

این ماژول «داده + قاعده» است، نه قالبِ جمله. یعنی به‌جای نگه‌داشتنِ جملهٔ
آمادهٔ «داستانش چطور بود؟»، ابزارهایی دارد که با آن‌ها **هر** جمله‌ای ساخته
می‌شود:

* شناسهٔ فعل (person/number) و زمان (گذشته/حال) و وجه (اخباری/التزامی)
* نفی و پرسشی‌کردنِ فعل
* ضمیرِ متصل (ـم/ـت/ـش/ـمون/ـتون/ـشون) — «دل» + «ت» → «دلت»
* فعلِ اسنادی (copula): هستم/هستی/هست/… و بودم/بودی/بود/…
* حروف اضافه و نشانهٔ مفعولی، و چسباندنِ اجزا با فاصلهٔ درست

فعل‌های بی‌قاعدهٔ پرکاربرد جدولِ صریح دارند (چون صرفشان قاعده‌مند نیست)، بقیه
با قاعده ساخته می‌شوند. هیچ مدل و هیچ کتابخانه‌ای در کار نیست؛ فقط دیکشنری و
چند قاعدهٔ کوچک که در import یک‌بار ساخته می‌شوند و بعد فقط خوانده می‌شوند.
"""
from __future__ import annotations

from functools import lru_cache

# ── ضمیرها ─────────────────────────────────────────────────────────────────
PERSON_KEYS = (("1", "s"), ("2", "s"), ("3", "s"), ("1", "p"), ("2", "p"), ("3", "p"))

FREE_PRONOUN = {
    ("1", "s"): "من", ("2", "s"): "تو", ("3", "s"): "او",
    ("1", "p"): "ما", ("2", "p"): "شما", ("3", "p"): "اونا",
}

#: ضمیرِ متصل (enclitic) — به انتهای اسم/حرف اضافه می‌چسبد
ENCLITIC = {
    ("1", "s"): "م", ("2", "s"): "ت", ("3", "s"): "ش",
    ("1", "p"): "مون", ("2", "p"): "تون", ("3", "p"): "شون",
}

#: شناسهٔ فعلِ گذشته
_PAST_ENDINGS = {
    ("1", "s"): "م", ("2", "s"): "ی", ("3", "s"): "",
    ("1", "p"): "یم", ("2", "p"): "ید", ("3", "p"): "ند",
}

#: شناسهٔ فعلِ حال (پس از پیشوند «می»)
_PRESENT_ENDINGS = {
    ("1", "s"): "م", ("2", "s"): "ی", ("3", "s"): "د",
    ("1", "p"): "یم", ("2", "p"): "ید", ("3", "p"): "ن",
}

#: صرفِ التزامیِ فعل‌های پرکاربرد (پس از «می‌خوام/باید/بهتره»)
SUBJUNCTIVE = {
    "دونستن": {"1s": "بدونم", "2s": "بدونی", "3s": "بدونه",
               "1p": "بدونیم", "2p": "بدونید", "3p": "بدونن"},
    "گفتن": {"1s": "بگم", "2s": "بگی", "3s": "بگه", "1p": "بگیم",
             "2p": "بگید", "3p": "بگن"},
    "دیدن": {"1s": "ببینم", "2s": "ببینی", "3s": "ببینه", "1p": "ببینیم",
             "2p": "ببینید", "3p": "ببینن"},
    "فهمیدن": {"1s": "بفهمم", "2s": "بفهمی", "3s": "بفهمه", "1p": "بفهمیم",
               "2p": "بفهمید", "3p": "بفهمن"},
}

#: copula کوتاهِ محاوره‌ای (چسبیده به صفت): «مهم» + «ه» → «مهمه»
SHORT_COPULA = {"3s": "ه", "2s": "ی", "1s": "م", "3p": "ن", "2p": "ید", "1p": "یم"}

COPULA_PRESENT = {
    ("1", "s"): "هستم", ("2", "s"): "هستی", ("3", "s"): "هست",
    ("1", "p"): "هستیم", ("2", "p"): "هستید", ("3", "p"): "هستن",
}

COPULA_PAST = {
    ("1", "s"): "بودم", ("2", "s"): "بودی", ("3", "s"): "بود",
    ("1", "p"): "بودیم", ("2", "p"): "بودید", ("3", "p"): "بودن",
}

# ── فعل‌های بی‌قاعده (صرفِ صریح) ───────────────────────────────────────────
#: نگاشتِ صریح برای فعل‌هایی که قاعده‌مند صرف نمی‌شوند.
#: ساختار: فعل → {"past": {person: form}, "present": {person: form}}
IRREGULAR = {
    "بودن": {
        "past": {"1s": "بودم", "2s": "بودی", "3s": "بود", "1p": "بودیم",
                 "2p": "بودید", "3p": "بودن"},
        "present": {"1s": "هستم", "2s": "هستی", "3s": "هست", "1p": "هستیم",
                    "2p": "هستید", "3p": "هستن"},
    },
    "آمدن": {
        "past": {"1s": "اومدم", "2s": "اومدی", "3s": "اومد", "1p": "اومدیم",
                 "2p": "اومدید", "3p": "اومدن"},
        "present": {"1s": "میام", "2s": "میای", "3s": "میاد", "1p": "میایم",
                    "2p": "میاید", "3p": "میان"},
    },
    "شدن": {
        "past": {"1s": "شدم", "2s": "شدی", "3s": "شد", "1p": "شدیم",
                 "2p": "شدید", "3p": "شدن"},
        "present": {"1s": "میشم", "2s": "میشی", "3s": "میشه", "1p": "میشیم",
                    "2p": "میشید", "3p": "میشن"},
    },
    "دادن": {
        "past": {"1s": "دادم", "2s": "دادی", "3s": "داد", "1p": "دادیم",
                 "2p": "دادید", "3p": "دادن"},
        "present": {"1s": "میدم", "2s": "میدی", "3s": "میده", "1p": "میدیم",
                    "2p": "میدید", "3p": "میدن"},
    },
    "داشتن": {
        "past": {"1s": "داشتم", "2s": "داشتی", "3s": "داشت", "1p": "داشتیم",
                 "2p": "داشتید", "3p": "داشتن"},
        "present": {"1s": "دارم", "2s": "داری", "3s": "داره", "1p": "داریم",
                    "2p": "دارید", "3p": "دارن"},
    },
    "رفتن": {
        "past": {"1s": "رفتم", "2s": "رفتی", "3s": "رفت", "1p": "رفتیم",
                 "2p": "رفتید", "3p": "رفتن"},
        "present": {"1s": "میرم", "2s": "میری", "3s": "میره", "1p": "میریم",
                    "2p": "میرید", "3p": "میرن"},
    },
    "خواستن": {
        "past": {"1s": "خواستم", "2s": "خواستی", "3s": "خواست", "1p": "خواستیم",
                 "2p": "خواستید", "3p": "خواستن"},
        "present": {"1s": "میخوام", "2s": "میخوای", "3s": "میخواد", "1p": "میخوایم",
                    "2p": "میخواید", "3p": "میخوان"},
    },
    "دونستن": {
        "past": {"1s": "دونستم", "2s": "دونستی", "3s": "دونست", "1p": "دونستیم",
                 "2p": "دونستید", "3p": "دونستن"},
        "present": {"1s": "میدونم", "2s": "میدونی", "3s": "میدونه", "1p": "میدونیم",
                    "2p": "میدونید", "3p": "میدونن"},
    },
}

#: فعل‌های باقاعده: ریشهٔ گذشته و ریشهٔ حال
REGULAR = {
    "دیدن": ("دید", "بین"),
    "شنیدن": ("شنید", "شنو"),
    "گفتن": ("گفت", "گ"),
    "پرسیدن": ("پرسید", "پرس"),
    "فهمیدن": ("فهمید", "فهم"),
    "خوردن": ("خورد", "خور"),
    "پختن": ("پخت", "پز"),
    "نشستن": ("نشست", "نشین"),
    "خندیدن": ("خندید", "خند"),
    "کارکردن": ("کارکرد", "کارکن"),
    "بازی‌کردن": ("بازی‌کرد", "بازی‌کن"),
    "گوش‌دادن": ("گوش‌داد", "گوش‌د"),
    "نگاه‌کردن": ("نگاه‌کرد", "نگاه‌کن"),
    "درس‌خوندن": ("درس‌خوند", "درس‌خون"),
}

#: صفت‌های فعلی/وجهی که با «که» جملهٔ پیرو می‌سازند
CONNECTORS = {
    "cause": "چون",
    "contrast": "ولی",
    "result": "پس",
    "addition": "و",
    "reason_link": "که",
    "condition": "اگه",
}

_ZWNJ = "\u200c"


def key(person: int, number: str = "s") -> tuple:
    """کلیدِ شناسه: (شخص، شمار)."""
    return (str(person), "p" if str(number).lower().startswith("p") or number == 2 else "s")


def _key_str(person: int, number: str) -> str:
    return f"{person}{'p' if str(number).lower().startswith('p') or number == 2 else 's'}"


def conjugate(verb: str, person: int = 3, number: str = "s", tense: str = "past", *,
              question: bool = False, negate: bool = False,
              subjunctive: bool = False) -> str:
    """صرفِ فعل: ``conjugate("دیدن", 2, "s", "past", question=True)`` → «دیدی؟»"""
    person_key = _key_str(person, number)
    if subjunctive and verb in SUBJUNCTIVE:
        form = SUBJUNCTIVE[verb].get(person_key, "")
        if form:
            if negate:
                form = "ن" + form[1:]
            return form + ("؟" if question else "")
    forms = IRREGULAR.get(verb)
    if forms:
        table = forms.get(tense) or forms["past"]
        form = table.get(person_key) or table["3s"]
        if negate:
            form = _negate_form(form, tense)
    else:
        past_stem, present_stem = REGULAR.get(verb, (verb, verb))
        if tense == "past":
            form = past_stem + _PAST_ENDINGS.get((str(person), "p" if person_key.endswith("p") else "s"), "")
            if negate:
                form = "ن" + form
        else:
            ending = _PRESENT_ENDINGS.get((str(person), "p" if person_key.endswith("p") else "s"), "د")
            if subjunctive:
                form = ("ب" + present_stem + ending) if not negate else ("ن" + present_stem + ending)
            else:
                form = ("نمی" if negate else "می") + present_stem + ending
    if question:
        form += "؟"
    return form


def _negate_form(form: str, tense: str) -> str:
    """نفیِ فعلِ بی‌قاعده: «میرم» → «نمیرم»، «خوردم» → «نخوردم»."""
    if form.startswith("می"):
        return "نمی" + form[2:]
    if form.startswith("هست"):
        return form.replace("هست", "نیست", 1)
    if form.startswith("ن"):
        return form
    return "ن" + form


def copula(person: int = 3, number: str = "s", tense: str = "present", *,
           question: bool = False, negate: bool = False) -> str:
    """فعلِ اسنادی: «هست»، «بود»، «نیست»، «هستی؟»"""
    table = COPULA_PRESENT if tense == "present" else COPULA_PAST
    form = table.get((str(person), "p" if _key_str(person, number).endswith("p") else "s"), "")
    if negate:
        form = form.replace("هست", "نیست", 1) if tense == "present" else "ن" + form
    if question:
        form += "؟"
    return form


def copula_short(person: int = 3, number: str = "s") -> str:
    """copula چسبیده: «مهم» + «ه» → «مهمه» (محاورهٔ طبیعی)."""
    return SHORT_COPULA.get(_key_str(person, number), SHORT_COPULA["3s"])


def adjective(value: str, person: int = 3, number: str = "s", *,
              question: bool = False, short: bool = True) -> str:
    """صفت + copula: ``adjective("مهم")`` → «مهمه»، ``adjective("سخت")`` → «سخته»."""
    body = str(value or "").strip()
    if not body:
        return ""
    form = body + (copula_short(person, number) if short else " " + copula(person, number))
    return form + ("؟" if question else "")


def attach(word: str, person: int | None = None, number: str = "s") -> str:
    """چسباندنِ ضمیرِ متصل: ``attach("دل", 2)`` → «دلت»."""
    if not person:
        return word
    suffix = ENCLITIC.get((str(person), "p" if _key_str(person, number).endswith("p") else "s"), "")
    if not suffix:
        return word
    word = str(word or "")
    if not word:
        return suffix
    # واژه‌های مختوم به «ه»/«ا» با نیم‌فاصله می‌چسبند («قصه‌ش»، «بچه‌ش»)
    if word.endswith(("ه", "ا", "و")):
        return word + _ZWNJ + suffix
    return word + suffix


def np(noun: str, *, person: int | None = None, number: str = "s",
       plural: bool = False, definite: bool = False) -> str:
    """گروهِ اسمی: ``np("داستان", person=3)`` → «داستانش»."""
    body = str(noun or "").strip()
    if not body:
        return ""
    if plural and not body.endswith(("ها", "های", "ان")):
        body += "‌ها" if body.endswith("ه") else "ها"
    body = attach(body, person, number)
    return ("اون " + body) if definite else body


def pp(preposition: str, phrase: str) -> str:
    """گروهِ حرف‌اضافه‌ای: «از» + «داستانش» → «از داستانش»."""
    if not phrase:
        return str(preposition or "").strip()
    return f"{preposition} {phrase}"


def object_marker(phrase: str) -> str:
    """نشانهٔ مفعولیِ محاوره‌ای: «اینترستلار» → «اینترستلار رو»."""
    body = str(phrase or "").strip()
    if not body or body.endswith(("رو", "را")):
        return body
    return body + " رو"


def clause(*parts: str, connector: str | None = None, question: bool = False) -> str:
    """چیدنِ اجزا با ترتیبِ داده‌شده و اتصالِ منطقی (ترتیب را فراخوان تعیین می‌کند)."""
    pieces = [str(part).strip() for part in parts if str(part or "").strip()]
    if connector:
        pieces.insert(0, connector)
    text = " ".join(pieces)
    text = _tidy(text)
    if question and not text.endswith(("؟", "?")):
        text += "؟"
    return text


def sequence(*clauses: str) -> str:
    """چیدنِ چند بند پشتِ سرِ هم با نشانهٔ درست.

    * بندِ پرسشی + بندِ بعدی ⇒ با فاصله («چی شد؟ بگو»)
    * دو بندِ خبری ⇒ با «؛» («نشنیدم؛ تو بگو»)
    """
    parts = [str(item).strip(" ،؛") for item in clauses if str(item or "").strip(" ،؛")]
    if not parts:
        return ""
    out = parts[0]
    for part in parts[1:]:
        separator = " " if out.endswith(("؟", "?")) else "؛ "
        out = f"{out}{separator}{part}"
    return _tidy(out)


def _tidy(text: str) -> str:
    text = " ".join(str(text or "").split())
    text = text.replace(" ؟", "؟").replace(" ،", "،").replace("  ", " ")
    text = text.replace("؟؟", "؟").replace("،؟", "؟")
    return text.strip(" ،")


def questionize(text: str) -> str:
    """جمله را پرسشی می‌کند (بدونِ دوبار «؟»)."""
    body = _tidy(str(text or ""))
    return body if body.endswith(("؟", "?")) else body + "؟"


def statement(text: str) -> str:
    """پایانِ جمله را مرتب می‌کند (بدونِ «؟»ِ اضافه)."""
    return _tidy(str(text or "").rstrip("؟?!."))


@lru_cache(maxsize=128)
def verb_forms(verb: str) -> dict:
    """همهٔ صورت‌های پرکاربردِ یک فعل (برای بررسی/تست)."""
    out = {}
    for person in (1, 2, 3):
        for number in ("s", "p"):
            for tense in ("past", "present"):
                out[(person, number, tense)] = conjugate(verb, person, number, tense)
    return out
