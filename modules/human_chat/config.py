"""تنظیمات موتور گفت‌وگوی انسانی روباه.

همهٔ اعداد این‌جا «قابل تنظیم» هستند و از محیط هم خوانده می‌شوند؛ هیچ عددی
در کدِ الگوریتم سخت‌کد نشده است.
"""
from __future__ import annotations

import os

# ---------------------------------------------------------------------------
# فلگ کلی قابلیت. پیش‌فرض: کد نصب است ولی هر گروه باید با دستور مالک
# «هوش روباه روشن» آن را فعال کند. با FOX_HUMAN_CHAT=0 کل موتور (حتی
# دستورهای مالک) خاموش می‌شود.
# ---------------------------------------------------------------------------
FEATURE_ENV = "FOX_HUMAN_CHAT"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on", "بله"}


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return default


def feature_available() -> bool:
    """آیا کل قابلیت نصب/فعال است؟ (کلید خاموش‌کنندهٔ اضطراری)"""
    return _env_bool(FEATURE_ENV, True)


# ---------------------------------------------------------------------------
# ضرایب فرمول امتیازدهی  S(i) = 0.40K + 0.25P + 0.20C + 0.15N
# ---------------------------------------------------------------------------
W_KEYWORD = _env_float("FOX_CHAT_W_KEYWORD", 0.40)
W_PATTERN = _env_float("FOX_CHAT_W_PATTERN", 0.25)
W_CONTEXT = _env_float("FOX_CHAT_W_CONTEXT", 0.20)
W_SYNTAX = _env_float("FOX_CHAT_W_SYNTAX", 0.15)

# آستانهٔ تصمیم: بالاتر = جواب، میانه = سؤال روشن‌کننده، پایین‌تر = سکوت.
ANSWER_THRESHOLD = _env_float("FOX_CHAT_ANSWER_THRESHOLD", 0.55)
CLARIFY_THRESHOLD = _env_float("FOX_CHAT_CLARIFY_THRESHOLD", 0.32)
# نیتِ غالب: با تطبیقِ کاملِ یک الگو/کلیدواژه، حتی زیر آستانهٔ پاسخ هم جواب
# داده می‌شود تا کاربر «سؤال روشن‌کنندهٔ» بی‌مورد نبیند.
DOMINANT_THRESHOLD = _env_float("FOX_CHAT_DOMINANT_THRESHOLD", 0.42)

# ---------------------------------------------------------------------------
# حافظه و سقف‌ها (ضد Memory Leak)
# ---------------------------------------------------------------------------
MAX_SESSIONS = _env_int("FOX_CHAT_MAX_SESSIONS", 3000)
SESSION_TTL_SECONDS = _env_float("FOX_CHAT_SESSION_TTL", 1800.0)
MAX_TURNS = _env_int("FOX_CHAT_MAX_TURNS", 8)
MAX_RESPONSE_MEMORY = _env_int("FOX_CHAT_RESPONSE_MEMORY", 14)
MAX_TOPICS = 3
MAX_FACTS = _env_int("FOX_CHAT_MAX_FACTS", 24)
MAX_STORED_GROUPS = _env_int("FOX_CHAT_MAX_GROUPS", 500)
MAX_ALLOWED_PER_GROUP = _env_int("FOX_CHAT_MAX_ALLOWED", 300)
MAX_HISTORY_SUMMARIES = _env_int("FOX_CHAT_MAX_HISTORY", 120)

# ---------------------------------------------------------------------------
# محدودیت نرخ پاسخ (ضد شلوغی گروه)
# ---------------------------------------------------------------------------
# هیچ محدودیت نرخی به‌صورت پیش‌فرض فعال نیست: هر کاربر، هر وقت خواست حرف
# بزند جواب می‌گیرد و هر گروه صفِ خودش را دارد. اگر روزی خواستید سقف بگذارید،
# همین‌ها را در محیط مقدار بدهید (۰ = بی‌نهایت/خاموش).
USER_COOLDOWN_SECONDS = _env_float("FOX_CHAT_USER_COOLDOWN", 0.0)
GROUP_COOLDOWN_SECONDS = _env_float("FOX_CHAT_GROUP_COOLDOWN", 0.0)
GROUP_MAX_PER_MINUTE = _env_int("FOX_CHAT_GROUP_MAX_PER_MINUTE", 0)

# ---------------------------------------------------------------------------
# ورودی و بودجهٔ زمانی
# ---------------------------------------------------------------------------
MIN_TEXT_CHARS = 2
MAX_TEXT_CHARS = _env_int("FOX_CHAT_MAX_TEXT", 400)
DECISION_BUDGET_MS = _env_float("FOX_CHAT_BUDGET_MS", 25.0)

# احتمال پرسیدن سؤال ادامه‌دهنده در پایان پاسخ
FOLLOWUP_PROBABILITY = _env_float("FOX_CHAT_FOLLOWUP_PROBABILITY", 0.55)

# سقف حجم فایل تحلیل مکالمات ناموفق (چرخش خودکار)
IMPROVEMENT_MAX_BYTES = _env_int("FOX_CHAT_IMPROVEMENT_MAX_BYTES", 512 * 1024)
IMPROVEMENT_MEMORY = _env_int("FOX_CHAT_IMPROVEMENT_MEMORY", 300)

# ---------------------------------------------------------------------------
# «فقط با ریپلای»: موتور تنها وقتی جواب می‌دهد که کاربر روی پیامِ روباه
# ریپلای زده باشد. پیام‌های آزادِ گروه هرگز پاسخ نمی‌گیرند.
#   FOX_CHAT_REPLY_ONLY=0        → رفتار قبلی (پاسخ به هر پیام مجاز)
#   FOX_CHAT_REPLY_ONLY_STRICT=1 → اگر فرستندهٔ پیامِ نقل‌شده معلوم نبود
#                                  (نه در رجیستری، نه از from_id، نه out)،
#                                  پاسخ نمی‌دهد. پیش‌فرض ۰ است تا روباه ساکت
#                                  نشود؛ ولی اگر معلوم شود پیام مالِ کاربرِ
#                                  دیگری است همیشه رد می‌شود.
#   FOX_CHAT_RESOLVE_QUOTED=1    → برای حالتِ نامعلوم، یک‌بار پیامِ نقل‌شده
#                                  با timeoutِ کوتاه خوانده می‌شود (کش می‌شود).
# ---------------------------------------------------------------------------
REPLY_ONLY = _env_bool("FOX_CHAT_REPLY_ONLY", True)
#: برای پیامِ نقل‌شدهٔ ناشناس، یک lookupِ کوتاه (نه در مسیرِ داغ، فقط همان‌بار)
RESOLVE_QUOTED = _env_bool("FOX_CHAT_RESOLVE_QUOTED", True)
RESOLVE_QUOTED_TIMEOUT = 1.2
REPLY_ONLY_STRICT = _env_bool("FOX_CHAT_REPLY_ONLY_STRICT", False)

# پاسخِ دوستانهٔ کوتاه برای گفته‌های محاوره‌ای که نیت مشخصی ندارند
# (رفعِ «بعضی سوالات رو جواب نمی‌ده»)، با احترامِ کامل به ضدتکرار.
FRIENDLY_FALLBACK = _env_bool("FOX_CHAT_FRIENDLY_FALLBACK", True)
FRIENDLY_FALLBACK_MIN_CHARS = _env_int("FOX_CHAT_FALLBACK_MIN_CHARS", 4)

#: پنجرهٔ «یک پاسخ در پرواز»؛ ۰ = خاموش (پیامِ بعدی هرگز بلعیده نمی‌شود).
PENDING_WINDOW_SECONDS = _env_float("FOX_CHAT_PENDING_WINDOW", 0.0)

# سقفِ پاسخ‌های اخیر که برای ضدتکرارِ «متنِ دقیق» نگه داشته می‌شود
MAX_TEXT_MEMORY = _env_int("FOX_CHAT_TEXT_MEMORY", 10)

# صف پس‌زمینه: نوشتن روی دیسک هرگز در مسیر پیام انجام نمی‌شود.
QUEUE_CAPACITY = _env_int("FOX_CHAT_QUEUE_CAPACITY", 512)

#: وقتی کاربرِ عادی/ادمین (نه مالک ثبت‌شده) دستورِ هوش روباه را بزند، همان‌جا
#: بگوید «این دستور مخصوص مالک ثبت شده است» (به‌جای سکوت).
NOTIFY_NON_OWNER = _env_bool("FOX_CHAT_NOTIFY_NON_OWNER", True)

#: شفافیت: اگر روباه به پیامی که ریپلای روی خودش بود جواب نداد، به **مالک**
#: بگوید چرا (یکی از دلایلِ «کار نمی‌کند»). برای بقیه فقط لاگ می‌شود.
EXPLAIN_SKIPS = _env_bool("FOX_CHAT_EXPLAIN_SKIPS", True)
#: حداقل فاصلهٔ دو کارتِ «چرا جواب ندادم» برای یک کاربر (ضد شلوغی)
EXPLAIN_SKIPS_COOLDOWN = _env_float("FOX_CHAT_EXPLAIN_COOLDOWN", 15.0)

#: گزارشِ خطا و راه‌حل به پیوی مالکِ سراسری (اگر هوش روباه در گروهی روشن بود و
#: نتوانست جواب بدهد). با FOX_CHAT_REPORT_TO_OWNER=0 خاموش می‌شود.
REPORT_TO_OWNER = _env_bool("FOX_CHAT_REPORT_TO_OWNER", True)

#: اگر بهترین نیتِ پیام از این آستانه بالاتر باشد، «پاسخ به پرسشِ روباه» جایز
#: نیست و همان نیت جواب می‌دهد (وگرنه جملهٔ بی‌ربط جای موضوعِ واقعی می‌نشیند).
FOLLOWTHROUGH_MAX_SCORE = _env_float("FOX_CHAT_FOLLOWTHROUGH_MAX_SCORE", 0.30)

# ---------------------------------------------------------------------------
# لایهٔ افزونه‌ایِ مغز (Part U) — همه پیش‌فرض روشن، همه مستقل قابلِ خاموش‌کردن
# ---------------------------------------------------------------------------
#: کلیدِ اصلی؛ با ۰ خاموش شدنِ کاملِ لایه (رفتار = نسخهٔ قبل)
BRAIN_ENABLED = _env_bool("FOX_CHAT_BRAIN", True)
#: سازندهٔ جملهٔ پویا (ترکیبِ باز و بدنه و دنباله)
COMPOSE_ENABLED = _env_bool("FOX_CHAT_COMPOSE", True)
#: احتمالِ ترجیحِ جملهٔ ساخته‌شده در مسیرهای بی‌نیت (۰..۱)
COMPOSE_PROBABILITY = _env_float("FOX_CHAT_COMPOSE_PROBABILITY", 0.5)
#: سقفِ نویسهٔ جملهٔ ساخته‌شده
COMPOSE_MAX_CHARS = int(_env_float("FOX_CHAT_COMPOSE_MAX_CHARS", 220.0))
#: درکِ مفهومی (هم‌معناهای دورتر از کلیدواژه)
SEMANTIC_ENABLED = _env_bool("FOX_CHAT_SEMANTICS", True)
#: اندازهٔ تقویتِ امتیازِ نیتِ هم‌مفهوم
SEMANTIC_BOOST = _env_float("FOX_CHAT_SEMANTIC_BOOST", 0.18)
#: حافظهٔ موضوع (ادامه‌داری/تغییرِ موضوع و انسجامِ پاسخ)
TOPIC_ENABLED = _env_bool("FOX_CHAT_TOPIC", True)
TOPIC_TTL_SECONDS = _env_float("FOX_CHAT_TOPIC_TTL", 1800.0)
#: یادگیریِ تدریجی — فقط «پیشنهاد» می‌سازد؛ اعمال دستی و کنترل‌شده است
LEARN_ENABLED = _env_bool("FOX_CHAT_LEARN", True)
LEARN_MAX_SAMPLES = int(_env_float("FOX_CHAT_LEARN_MAX_SAMPLES", 400.0))
LEARN_MIN_COUNT = int(_env_float("FOX_CHAT_LEARN_MIN_COUNT", 3.0))

# ---------------------------------------------------------------------------
# لایهٔ «طراحِ پاسخ + جمله‌ساز» (Part W) — مستقل و قابلِ خاموش‌کردن
# ---------------------------------------------------------------------------
#: پیش از قالب‌های Part V نقشهٔ پاسخ ساخته و جمله از صفر ساخته می‌شود.
#: با ۰ شدنِ این کلید، رفتار دقیقاً به Part V برمی‌گردد.
PLANNER_ENABLED = _env_bool("FOX_CHAT_PLANNER", True)
#: سقفِ نقشه‌های نامزد برای هر پیام (کنترلِ هزینه)
PLANNER_MAX_PLANS = int(_env_float("FOX_CHAT_PLANNER_MAX_PLANS", 3.0))
#: سقفِ جمله‌های نامزد برای هر نقشه
PLANNER_MAX_CANDIDATES = int(_env_float("FOX_CHAT_PLANNER_MAX_CANDIDATES", 4.0))
#: کمترین امتیازِ قبولیِ یک نامزد (زیرِ آن ⇒ نقشهٔ بعدی/مسیرِ پشتیبان)
PLANNER_MIN_SCORE = _env_float("FOX_CHAT_PLANNER_MIN_SCORE", 0.45)

# ---------------------------------------------------------------------------
# لایهٔ وضعیتِ مکالمه (Part X) — مستقل و قابلِ خاموش‌کردن
# ---------------------------------------------------------------------------
#: کنشِ گفتاری، تعهدهای روباه، ارجاع به پیامِ قبلی و پرهیز از حلقه.
#: با ۰ شدنِ این کلید، رفتار دقیقاً به Part W برمی‌گردد.
DIALOGUE_ENABLED = _env_bool("FOX_CHAT_DIALOGUE", True)
#: نگه‌داشتنِ موارد ضروری روی دیسک (برای ری‌استارتِ ربات)
DIALOGUE_PERSIST = _env_bool("FOX_CHAT_DIALOGUE_PERSIST", True)
#: عمرِ وضعیتِ مکالمه (ثانیه) — با موضوعِ مکالمه هم‌تراز است
DIALOGUE_TTL = _env_float("FOX_CHAT_DIALOGUE_TTL", TOPIC_TTL_SECONDS)
