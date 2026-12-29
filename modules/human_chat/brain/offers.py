"""محتوای «قول‌های» روباه (Part X).

روباه در گفت‌وگو قول‌هایی می‌دهد: «یه چیزی می‌خوام بهت بگم»، «می‌خوای برات
داستان تعریف کنم؟»، «یه جوک بگم؟». وقتی کاربر می‌گوید «بگو» یا «آره»، روباه
باید **همان** چیزی را که وعده داده انجام دهد — نه اینکه دوباره از کاربر
بخواهد حرف بزند.

این ماژول فقط **محتوا** را فراهم می‌کند (هیچ تصمیمی نمی‌گیرد و هیچ وضعیتی
نگه نمی‌دارد):

* ``"say"``   — یک «دانستنیِ» واقعی از بانکِ محلیِ پروژه (``knowledge``)، و اگر
  نبود، یک جکِ محلی. **هیچ واقعیتِ ساختگی ساخته نمی‌شود.**
* ``"story"`` — یک داستانِ کوتاهِ روباهی که از قطعه‌های محلی **سرهم می‌شود**
  (۵۷۶ ترکیب)، پس هر بار یک داستانِ تازه است، نه یک جملهٔ آماده.
* ``"joke"``  — جک از بانکِ پروژه (``modules.jokes``) با تاریخچهٔ ضدتکرار.
* ``"news"``  — روباه خبرِ تازه ندارد؛ صادقانه می‌گوید و می‌چرخاند به موضوعِ باز.

همه‌چیز محلی است: نه شبکه، نه API، نه مدل زبانی.
"""
from __future__ import annotations

import random
from collections import deque

_RNG = random.Random()

#: آخرین متن‌هایی که برای هر «نوع قول» استفاده شده (ضدتکرارِ کوتاه‌مدت، سقف‌دار)
_recent: dict = {}
_RECENT_MAXLEN = 12

#: انواعِ قولی که روباه می‌تواند بدهد
KINDS = ("say", "story", "joke", "news")

# ── داستانِ کوتاه: قطعه‌های محلی (ترکیبِ آزاد، نه جملهٔ آماده) ───────────────
_SETTINGS = (
    "توی یه جنگلِ سبز",
    "لبِ یه رودخونهٔ آروم",
    "توی یه روستای کوچیک",
    "توی یه باغِ قدیمی",
    "پشتِ یه تپهٔ خاکی",
)
_HEROES = (
    "یه روباهِ کوچیک",
    "یه روباهِ بازیگوش",
    "یه روباهِ پیرِ دانا",
    "یه روباهِ کنجکاو",
)
_PROBLEMS = (
    "راهش رو گم کرد",
    "دنبالِ یه دوستِ تازه بود",
    "دلش می‌خواست یه چیزِ تازه یاد بگیره",
    "از تاریکی می‌ترسید",
    "خسته و بی‌حوصله بود",
)
_HELPERS = (
    "یه لاک‌پشتِ پیر بهش گفت که صبر، بهترین راهه",
    "یه پرندهٔ کوچیک راهِ خونه رو نشونش داد",
    "یه کلاغِ باهوش همراهش شد",
    "خودش فهمید که باید کمک بخواد",
    "یه خرگوشِ سریع براش یه نقشه کشید",
)
_ENDINGS = (
    "آخرش فهمید که پرسیدن هیچ‌وقت عیب نیست",
    "یاد گرفت که آروم بودن هم یه هنره",
    "برگشت و همه‌چیز رو برای دوستاش تعریف کرد",
    "فهمید که ترسیدن جلوی رفتن رو نمی‌گیره",
    "خندید و گفت: دفعهٔ بعد زودتر کمک می‌گیرم",
)


def _remember(kind: str, text: str) -> None:
    seen = _recent.get(kind)
    if seen is None:
        seen = _recent[kind] = deque(maxlen=_RECENT_MAXLEN)
    seen.append(text)


def _fresh(kind: str, text: str) -> bool:
    seen = _recent.get(kind)
    return not seen or text not in seen


def _compose_story() -> str:
    """سه جملهٔ داستان از قطعه‌های محلی (بی‌تکرارِ «آخرش»)."""
    ending = _RNG.choice(_ENDINGS)
    if ending.startswith("آخرش "):
        ending = ending[len("آخرش "):]
    text = "%s، %s %s. %s. آخرش %s." % (
        _RNG.choice(_SETTINGS), _RNG.choice(_HEROES), _RNG.choice(_PROBLEMS),
        _RNG.choice(_HELPERS), ending)
    return text.replace("..", ".")


def story() -> str:
    """یک داستانِ کوتاهِ تازه از ترکیبِ قطعه‌ها (۳ جمله)."""
    for _attempt in range(12):
        text = _compose_story()
        text = text.replace("..", ".").replace(" ؛", "؛")
        if _fresh("story", text):
            _remember("story", text)
            return text
    # همه ترکیب‌ها استفاده شده‌اند: یکی تازه‌سازی می‌شود
    text = _compose_story()
    _remember("story", text)
    return text


def fact() -> str | None:
    """یک دانستنیِ واقعی از بانکِ محلیِ پروژه (بدونِ ساختگی‌سازی)."""
    try:
        from .. import knowledge

        for _attempt in range(4):
            value = knowledge.random_fact()
            if value and _fresh("say", value):
                _remember("say", value)
                return value
        return knowledge.random_fact()
    except Exception:
        return None


def joke(chat_id=None) -> str | None:
    """جک از بانکِ پروژه (همان بانکی که بقیهٔ موتور استفاده می‌کند)."""
    try:
        from modules.jokes import get_joke

        value = get_joke(chat_id)
        if value and _fresh("joke", value):
            _remember("joke", value)
        return value
    except Exception:
        return None


def fulfill(kind: str, *, chat_id=None) -> tuple[str, str]:
    """محتوا برای انجامِ یک قول: ``(متن, اثرِ انگشت)`` — خالی یعنی نشد."""
    kind = str(kind or "").strip()
    if kind == "story":
        return story(), "offer:story"
    if kind == "joke":
        value = joke(chat_id)
        if value:
            return value, "offer:joke"
        return "", ""
    if kind == "say":
        value = fact()
        if value:
            return "یه چیزی که یادم مونده: %s" % value.lstrip("🧠🌙☀️ "), "offer:say"
        value = joke(chat_id)
        if value:
            return value, "offer:joke"
        return "", ""
    if kind == "news":
        # روباه خبرِ تازه ندارد؛ صادقانه می‌گوید (بدونِ ساختنِ خبرِ خیالی)
        return ("راستش خبرِ تازه‌ای ندارم که از خودم دربیارم؛ ولی خوشحالم که "
                "همین‌جایی. تو چه خبر؟"), "offer:news"
    return "", ""


#: نشانه‌های «داستان می‌خوام» در پیامِ کاربر
_STORY_MARKERS = ("داستان", "قصه")
#: نشانه‌های «جوک می‌خوام»
_JOKE_MARKERS = ("جوک", "لطیفه", "بخندون")


def wants_story(text: str) -> bool:
    flat = str(text or "").replace("\u200c", " ")
    return any(marker in flat for marker in _STORY_MARKERS)


def wants_joke(text: str) -> bool:
    flat = str(text or "").replace("\u200c", " ")
    return any(marker in flat for marker in _JOKE_MARKERS)


def reset_for_tests() -> None:
    _recent.clear()


def stats() -> dict:
    return {"kinds": list(KINDS),
            "recent": {kind: len(seen) for kind, seen in _recent.items()},
            "story_combinations": (len(_SETTINGS) * len(_HEROES) * len(_PROBLEMS)
                                   * len(_HELPERS) * len(_ENDINGS))}
