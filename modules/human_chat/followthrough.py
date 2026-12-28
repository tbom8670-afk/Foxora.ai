"""پاسخ به پاسخی که کاربر به پرسشِ خودِ روباه می‌دهد.

مشکلِ واقعی: روباه می‌پرسد «تو اهل کجایی؟» و کاربر می‌نویسد «هیچ سرکارم»؛
قبلاً یا سکوت می‌شد یا جوابِ بی‌ربط. این ماژول:

1. پرسشِ بازِ روباه را از حافظهٔ نشست می‌خواند (``session.last_question``).
2. پاسخِ کاربر را دسته‌بندی می‌کند: **طفره** (هیچ/نمی‌دانم/نگم…) یا **پاسخِ
   محتوایی** (هر چیزِ دیگری).
3. یک پاسخِ کوتاه و متناسب می‌سازد که *به همان چیزی که کاربر گفت* واکنش می‌دهد؛
   اگر کاربر از کار/خانه/درس گفته باشد همان را می‌گیرد، وگرنه حرفِ خودش را
   داخلِ «…» نقل می‌کند تا پاسخ بی‌ربط به نظر نرسد.
4. پرسش را می‌بندد تا روباه یک سؤال را دوباره و دوباره نپرسد.
"""
from __future__ import annotations

import random
import re

_RNG = random.Random()

#: تا این مدت، پرسشِ روباه «باز» است و پاسخِ کاربر به آن نسبت داده می‌شود.
WINDOW_SECONDS = 300.0

_SPACE_RE = re.compile(r"\s+")
_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF]")

#: نشانه‌های طفره‌رفتن یا جوابِ بی‌محتوا.
DODGE_MARKERS = (
    "هیچ", "نمیدونم", "نمی دونم", "نمی‌دونم", "یادم نیست", "نگم", "نمیگم",
    "خصوصی", "بیخیال", "بی خیال", "مهم نیست", "ولش", "بگذریم", "بی ربط",
    "جواب ندارم", "چیزی نیست", "بعدا میگم", "بعداً می‌گم", "خودت حدس بزن",
)

#: واژه‌هایی که اگر در پاسخِ کاربر باشند، همان موضوع گرفته می‌شود.
TOPIC_LINES = {
    "کار": (
        "پس سرِ کاری {name}؛ خسته نباشی 🦊",
        "سرِ کار؟ آفرین، یه وقت استراحت هم برای خودت بذار 😊",
        "کارِ امروز چطور بود؟ خسته نباشی {name} 💚",
    ),
    "خونه": (
        "پس خونه‌ای؛ خوبه، آروم‌تره 🦊",
        "خونه؟ چه خوب، جای خودت راحتی 😄",
        "پس خونه‌ای {name}؛ یه چای بریز، گپ بزنیم ☕️",
    ),
    "مدرسه": (
        "مدرسه؟ خسته نباشی {name}؛ درس چی داشتید؟ 📚",
        "پس مدرسه بودی؛ امروز چه درسی داشتی؟ 🦊",
    ),
    "دانشگاه": (
        "دانشگاه؟ خسته نباشی {name}؛ چه رشته‌ای می‌خونی؟ 🎓",
        "پس دانشگاه بودی؛ کلاسات تا کی بود؟ 😊",
    ),
    "خرید": (
        "خرید رفتی؟ چه خوب؛ چی خریدی 🦊",
        "پس بازار بودی؛ خوش گذشت؟ 😄",
    ),
    "سفر": (
        "سفر؟ چه عالی؛ کجا رفتی؟ 🦊",
        "پس سفر بودی؛ خوش بگذره و سالم برگرد 😊",
    ),
    "غذا": (
        "غذا؟ نوشِ جانت 🦊 چی خوردی؟",
        "چه خوب؛ غذای خوب حالِ آدم رو عوض می‌کنه 😄",
    ),
    "فوتبال": (
        "فوتبال؟ کی برد؟ ⚽️",
        "بازی رو دیدی؟ چه خبر بود 😄",
    ),
    "باشگاه": (
        "باشگاه؟ آفرین، خسته نباشی 🦊",
        "ورزش کردی؟ چه خوب، منم باید یه کم تکون بخورم 😄",
    ),
    "همینجام": (
        "خب همین‌جا خوبه 🦊 پس چی کار می‌کنی؟",
        "چه خوب که همین‌جایی؛ منم همین‌جام 😄",
        "همین‌جا؟ عالیه، پس یه گپ حسابی بزنیم 🦊",
    ),
    "دوست": (
        "آره، ما رفیقیم 🦊 چه خوب که هستی",
        "دوستیِ خوب همینه؛ خوشحالم که می‌گی 😄",
        "پس رفیقِ همیم؛ اینو دوست دارم 🦊",
    ),
    "مدیریت": (
        "مدیریت که همش دوندگیه 😄 ولی گروه آرومه",
        "مدیریت؟ بین پیام‌ها و بچه‌ها در حال دویدنم 🦊",
    ),
    "بیمارستان": (
        "بیمارستان؟ امیدوارم همه‌چیز خوب باشه 🦊",
        "پس بیمارستان بودی؛ حالت خوبه {name}؟ 💚",
    ),
}

#: پاسخ‌های خیلی کوتاه («بیرونم»، «سرِ کارم») — بدونِ نقل‌قول، محاوره‌ای.
SHORT_ANSWER_LINES = (
    "آهان، خوبه 🦊 پس بگو چه خبرِ دیگه؟",
    "پس همین؟ باشه 😄 من پایه‌ام",
    "اوهوم، فهمیدم؛ ادامه بده 🙂",
    "خب پس این‌جوری شد؛ حالا خودت چطوری؟ 🦊",
    "باشه، قبولت دارم 😊 حرفِ دیگه‌ای هست؟",
    "شنیدم؛ راستش برام جالب بود 🦊",
)

#: دنباله‌های کوتاه؛ برای اینکه واکنشِ تکراری در یک گفت‌وگوی طولانی ساخته نشود.
TAILS = ("", "", "", " 🦊", " 😊", " 🙂")

DODGE_LINES = (
    "نگفتی ها 😄 باشه، هر وقت خواستی خودت بگو",
    "هیچی؟ قبولت دارم؛ حرفِ دیگه‌ای هست؟ 🦊",
    "باشه، سؤال رو بی‌خیال شو؛ تو بگو چی تو سرته 😄",
    "اوکی، نگیم بهتره؛ من همین‌جام 🦊",
    "پس نگیم؛ ولی بدون هر وقت خواستی من گوش می‌دم 💚",
)

#: پاسخ به جمله‌ای که داستان/توضیح است — بدونِ بازگوییِ خامِ حرفِ کاربر
#: (نقل‌قولِ ««…» رو گرفتم» رباتیک و آزاردهنده بود).
ANSWER_LINES = (
    "خب، گرفتم چی می‌گی 🦊 حالا چطور می‌گذره؟",
    "ممنون که گفتی؛ چیزی هست که دوست داری بیشتر بگی؟",
    "باشه، متوجه شدم 😊 بگو ببینم چه خبرِ تازه؟",
    "خب خوبه؛ الان چه حالی داری؟",
    "خب، این‌جوری بهتره 🦊 بعدش چی کار کردی؟",
)


def _flat(text: str) -> str:
    value = str(text or "").replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")
    return _SPACE_RE.sub(" ", value).strip()


def is_dodge(reply: str) -> bool:
    flat = _flat(reply)
    return any(marker in flat for marker in DODGE_MARKERS)


def open_question(session, now: float) -> str | None:
    """پرسشِ بازِ روباه (اگر هنوز معتبر است) یا ``None``."""
    question = getattr(session, "last_question", None)
    asked_at = getattr(session, "question_at", 0.0) or 0.0
    if not question or not asked_at:
        return None
    if now - asked_at > WINDOW_SECONDS:
        return None
    return str(question)


def _short_said(reply: str, limit: int = 6) -> str:
    words = [word for word in _flat(reply).split() if word not in {"،", "؟", "!"}]
    said = " ".join(words[:limit]).strip(" ،؟!")
    return said[:60]


def respond(session, question: str, reply: str, *, name: str | None = None,
            now: float | None = None) -> tuple[str, str, None]:
    """پاسخِ متناسب با آنچه کاربر به پرسشِ روباه گفت."""
    said = _short_said(reply)
    pool: tuple[str, ...] = ANSWER_LINES
    kind = "answer"
    flat = _flat(reply)
    if len(flat.split()) <= 2 and not is_dodge(reply):
        # «بیرونم» / «سرِ کارم» — پاسخِ کوتاه، بدونِ نقل‌قولِ سنگین
        topic_match = next((t for t in TOPIC_LINES if t in flat), None)
        if topic_match:
            pool, kind = TOPIC_LINES[topic_match], f"topic:{topic_match}"
        else:
            pool, kind = SHORT_ANSWER_LINES, "short"
    for topic, lines in TOPIC_LINES.items():
        if topic in flat:
            pool, kind = lines, f"topic:{topic}"
            break
    else:
        if is_dodge(reply):
            pool, kind = DODGE_LINES, "dodge"
    def _render(template: str, tail: str = "") -> str:
        line = template.replace("{said}", said or "همین")
        line = line.replace("{name}", str(name) if name else "")
        line = _SPACE_RE.sub(" ", line).strip()
        # اگر جمله خودش ایموجی دارد، دنبالهٔ ایموجیِ دوم اضافه نمی‌شود
        if tail and _EMOJI_RE.search(line):
            tail = ""
        return line + tail

    text = ""
    for _attempt in range(max(8, len(pool) * 4)):
        tail = _RNG.choice(TAILS)
        candidate = _render(_RNG.choice(pool), tail)
        if not session.is_repeating_text(candidate):
            text = candidate
            break
    if not text:
        text = _render(_RNG.choice(pool))
    # پرسش بسته می‌شود تا روباه یک سؤال را دوباره نپرسد
    try:
        session.clear_question()
    except Exception:
        pass
    return text, f"followthrough:{kind}", None
