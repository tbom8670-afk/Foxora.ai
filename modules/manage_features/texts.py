# -*- coding: utf-8 -*-
"""🎨 قالب‌های سه قابلیت — عیناً مطابق اسکرین‌شات‌های کارفرما.

قواعد (همان قواعدِ «پاکسازی کامل»): کل متن Bold است و هر بخشی که در عکس
نقل‌قول دارد، دقیقاً همان بازهٔ UTF-16 را به‌عنوان ``MessageEntityBlockquote``
می‌گیرد. هیچ ``parse_mode``/مارک‌داونی در کار نیست. ارقام مثل عکس، لاتین‌اند.

هر قالب یک «اتصال» است: تابع‌های ``build_*`` متن + entity می‌سازند و همهٔ
متغیرها از لایهٔ منطق می‌آیند. اگر کارفرما قالب نهایی را فرستاد، فقط همین
فایل عوض می‌شود و هیچ منطقی دست نمی‌خورد.

قالب‌های پیاده‌شده از روی تصاویر:

1. ``timed_chooser``      — 💭 پیام های زماندار + «« یکی از گزینه هارو انتخاب کنید
2. ``timed_progress``     — 🧹 شروع پاکسازی پیام های زماندار / تعداد / ناموفق /
                            مدت زمان / گروه ... قفل شد
3. ``timed_started``      — ⚙️ : پاکسازی زماندار پیام ها تنظیم شد + «30 دقیقه» …
4. ``report_ask``         — ⚠️ کاربر : @user + «لطفاً دلیل گزارش خودتون …»
5. ``report_to_owner``    — ⛔️ مالک محترم: @user + گزارش دهنده/متخلف + تایید/لغو 💎
6. ``exclusive_*``        — ← کاربر : 『 @user 』 + متن فعال/لغو تنظیم اختصاصی
"""
from __future__ import annotations

try:  # pragma: no cover
    from splusthon.tl.types import MessageEntityBold, MessageEntityBlockquote
except ImportError:                                  # pragma: no cover
    class MessageEntityBold:
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length

    class MessageEntityBlockquote:
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length


def u16(text) -> int:
    return len(str(text).encode("utf-16-le")) // 2


class _Builder:
    """متن + entity با آفستِ اندازه‌گیری‌شده (هیچ محاسبهٔ دستی)."""

    def __init__(self):
        self.lines = []
        self.quotes = []          # (start_u16, length_u16)

    def line(self, text="", quote=False):
        start = u16("\n".join(self.lines)) + 1 if self.lines else 0
        self.lines.append(text)
        if quote and text:
            self.quotes.append((start, u16(text)))
        return self

    def build(self):
        text = "\n".join(self.lines)
        entities = [MessageEntityBold(offset=0, length=u16(text))]
        for offset, length in self.quotes:
            entities.append(MessageEntityBlockquote(offset=offset,
                                                    length=length))
        return text, entities


# ---------------------------------------------------------------------------
#  ۱) پیام زماندار — انتخاب بازه
# ---------------------------------------------------------------------------
TIMED_CHOOSER_HEADER = "💭 پیام های زماندار"
TIMED_CHOOSER_BODY = (
    "با انتخاب مدت زمان تعداد پیام های که\n"
    "در این مدت ارسال شوند پس از اتمام زمان کامل پاک\n"
    "خواهد شد\n"
    "«« یکی از گزینه هارو انتخاب کنید"
)


def timed_chooser(options):
    """``options``: فهرستِ ``(شماره، برچسب)`` — هر گزینه یک نقل‌قول."""
    builder = _Builder().line(TIMED_CHOOSER_HEADER).line()
    for body_line in TIMED_CHOOSER_BODY.split("\n"):
        builder.line(body_line)
    for number, label in options:
        builder.line(f"{number} - {label}", quote=True)
    return builder.build()


# ---------------------------------------------------------------------------
#  ۲) پیام زماندار — پیشرفت/پایان (همان پیامی که ویرایش می‌شود)
# ---------------------------------------------------------------------------
TIMED_PROGRESS_TITLE = "🧹 شروع پاکسازی پیام های زماندار"
TIMED_PROGRESS_DELETED = "تعداد پیام در حال پاک شدن"
TIMED_PROGRESS_REMAINING = "پیام باقی مانده"
TIMED_PROGRESS_FAILED = "ناموفق"
TIMED_PROGRESS_DURATION = "مدت زمان"
TIMED_PROGRESS_ENDED_AT = "زمان پایان"
TIMED_PROGRESS_LATE = "تاخیر"
TIMED_PROGRESS_LOCKED = "گروه برای پاکسازی زماندار قفل شد"
TIMED_PROGRESS_FINISHED = "🧹 پاکسازی پیام های زماندار انجام شد"


def _fa_number(value) -> str:
    """عدد لاتین؛ اگر عدد نبود همان رشته."""
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return str(value)


def timed_progress(*, deleted, failed, elapsed_seconds, locked=True,
                   state="running", total=None, ended_at=None, late_seconds=0):
    """پیامِ وضعیت — نه پیام جدید؛ هر بار همان پیام ویرایش می‌شود.

    به‌درخواست کارفرما تعداد **واقعی** پیام‌های پاک‌شده همیشه نوشته می‌شود
    (حتی وقتی صفر است) و خطِ «زمان پایان» (به وقت تهران) هم می‌آید تا معلوم
    باشد زمان‌بندی درست بوده است.
    """
    builder = _Builder()
    # «انجام شد» فقط وقتی که حذف واقعاً تمام شده باشد (done) یا با لغو
    # متوقف شده باشد (cancelled). در تایم‌اوت، عنوانِ «شروع» می‌ماند تا
    # وضعیتِ نیمه‌کاره به‌دروغ «انجام شد» نشان داده نشود.
    title = (TIMED_PROGRESS_FINISHED if state in {"done", "cancelled"}
             else TIMED_PROGRESS_TITLE)
    builder.line(title, quote=True)
    builder.line()
    builder.line(f"{TIMED_PROGRESS_DELETED} : {_fa_number(deleted)}")
    if total is not None:
        remaining = max(0, int(total) - int(deleted or 0))
        builder.line(f"{TIMED_PROGRESS_REMAINING} : {_fa_number(remaining)}")
    builder.line(f"{TIMED_PROGRESS_FAILED} : {_fa_number(failed)}")
    builder.line(f"{TIMED_PROGRESS_DURATION} : "
                 f"{_fa_number(max(0, elapsed_seconds))} ثانیه")
    if ended_at:
        builder.line(f"{TIMED_PROGRESS_ENDED_AT} : {ended_at}")
    if late_seconds:
        builder.line(f"{TIMED_PROGRESS_LATE} : {_fa_number(late_seconds)} ثانیه")
    if locked:
        builder.line(TIMED_PROGRESS_LOCKED)
    return builder.build()


# ---------------------------------------------------------------------------
#  ۳) پیام زماندار — «تنظیم شد»
# ---------------------------------------------------------------------------
TIMED_SET_TITLE = "⚙️ : پاکسازی زماندار پیام ها تنظیم شد"
#: در عکس، «یوزنیم ربات» و «یوزنیم کسی که تنظیم کرده» جاي‌نگهدارِ نام واقعی‌اند.
TIMED_SET_RUNNER = "انجام دهنده : {user}"
TIMED_SET_ACTOR = "تنظیم کننده : {user}"


def timed_started(*, label, bot_username="", actor_username=""):
    builder = _Builder().line(TIMED_SET_TITLE).line()
    builder.line(f"«{label}»")
    builder.line(TIMED_SET_RUNNER.format(user=bot_username or "----"))
    builder.line(TIMED_SET_ACTOR.format(user=actor_username or "----"))
    return builder.build()


# ---------------------------------------------------------------------------
#  ۴) گزارش — درخواست دلیل
# ---------------------------------------------------------------------------
REPORT_ASK_TITLE = "⚠️ کاربر : {user}"
REPORT_ASK_BODY = (
    "لطفاً دلیل گزارش خودتون رو بدون توهین و اتهام های\n"
    "غیر مجاز بنویسید تا برای مالک ارسال شود"
)


def report_ask(*, username):
    builder = _Builder()
    builder.line(REPORT_ASK_TITLE.format(user=username), quote=True).line()
    builder.line(REPORT_ASK_BODY)
    return builder.build()


# ---------------------------------------------------------------------------
#  ۵) گزارش — اطلاع به مالک + تایید/لغو
# ---------------------------------------------------------------------------
REPORT_OWNER_TITLE = "⛔️ مالک محترم: {user}"
REPORT_OWNER_BODY = "یک گزارش تخلف از سوی کاربران"
REPORT_OWNER_REPORTER = "« گزارش دهنده : {user}"
REPORT_OWNER_TARGET = "« متخلف : {user}"
REPORT_OWNER_QUESTION = (
    "آیا صحت تخلف رو تایید میکنید در صورت تایید کاربر {count}\n"
    "اخطار خواهد گرفت"
)
REPORT_CONFIRM = "◆ تایید"
REPORT_CANCEL = "◆ لغو"


def report_to_owner(*, owner_username, reporter_username, target_username,
                    warnings=2):
    builder = _Builder()
    builder.line(REPORT_OWNER_TITLE.format(user=owner_username), quote=True)
    builder.line(REPORT_OWNER_BODY)
    builder.line(REPORT_OWNER_REPORTER.format(user=reporter_username))
    builder.line(REPORT_OWNER_TARGET.format(user=target_username))
    builder.line()
    builder.line(REPORT_OWNER_QUESTION.format(count=int(warnings)))
    builder.line(REPORT_CONFIRM)
    builder.line(REPORT_CANCEL)
    return builder.build()


# ---------------------------------------------------------------------------
#  ۵الف) گزارش در پیویِ مالکِ ثبت‌شده + دکمهٔ تایید/لغو
# ---------------------------------------------------------------------------
#: کارتِ کاملی که در **پیوی مالک** فرستاده می‌شود (نه در گروه). عنوان داخل
#: نقل‌قول است و بقیه Bold — همان قاعدهٔ بقیهٔ قالب‌ها.
REPORT_PV_TITLE = "🚨 گزارش کاربر"
REPORT_PV_QUESTION = "آیا این گزارش را تایید می‌کنید؟"
REPORT_PV_APPROVED = "✅ تایید شد"
REPORT_PV_REJECTED = "❌ لغو شد"
REPORT_PV_APPROVED_NOTE = "کاربر متخلف 2 اخطار گرفت و کارت اخطار در گروه ارسال شد"
REPORT_PV_REJECTED_NOTE = "این گزارش تایید نشد؛ هیچ اخطاری ثبت نشد"
REPORT_PV_BUTTON_YES = "✅ تایید"
REPORT_PV_BUTTON_NO = "❌ لغو"


def report_pv_card(*, group, reporter, target, reason, when="",
                   group_link="در دسترس نیست", message_link="در دسترس نیست",
                   target_id="----", reporter_id="----"):
    """کارتِ گزارش برای پیوی مالک: متن + entity (Bold کل، عنوان نقل‌قول)."""
    builder = _Builder()
    builder.line(REPORT_PV_TITLE, quote=True).line()
    builder.line(f"گروه : {group}")
    builder.line(f"گزارش دهنده : {reporter}")
    builder.line(f"متخلف : {target}")
    builder.line(f"شناسه گزارش دهنده : {reporter_id}")
    builder.line(f"شناسه متخلف : {target_id}")
    if when:
        builder.line(f"زمان : {when}")
    builder.line()
    builder.line("دلیل گزارش :")
    builder.line(str(reason or "----"))
    builder.line()
    builder.line(f"لینک گروه : {group_link}")
    builder.line(f"لینک پیام : {message_link}")
    builder.line()
    builder.line(REPORT_PV_QUESTION)
    return builder.build()


def report_pv_decision(*, approved, group="", target="", reason="", when="",
                       group_link="در دسترس نیست", message_link="در دسترس نیست"):
    """همان کارت بعد از تصمیمِ مالک: نتیجه بالای کارت می‌آید و دکمه‌ها حذف."""
    builder = _Builder()
    builder.line(REPORT_PV_TITLE, quote=True).line()
    builder.line(REPORT_PV_APPROVED if approved else REPORT_PV_REJECTED)
    builder.line(REPORT_PV_APPROVED_NOTE if approved
                 else REPORT_PV_REJECTED_NOTE).line()
    if group:
        builder.line(f"گروه : {group}")
    if target:
        builder.line(f"متخلف : {target}")
    if reason:
        builder.line("دلیل گزارش :")
        builder.line(str(reason))
    if when:
        builder.line()
        builder.line(f"زمان تصمیم : {when}")
    builder.line()
    builder.line(f"لینک گروه : {group_link}")
    builder.line(f"لینک پیام : {message_link}")
    return builder.build()


# ---------------------------------------------------------------------------
#  ۵ب) پیام اخطار پس از «تایید» گزارش
# ---------------------------------------------------------------------------
REPORT_WARN_TITLE = "⚠️ کاربر : {user}"
REPORT_WARN_BODY = "شما به دلیل دریافت گزارش رفتار نادرست"
REPORT_WARN_LINE = "{count} اخطار دریافت کردید"
REPORT_WARN_TOTAL = "تعداد اخطار : {count}/{threshold}"


def report_warning(*, username, granted=2, total=2, threshold=5):
    """قالب اخطارِ بعد از تأیید گزارش — عیناً مطابق پیام تصویر کارفرما.

    عنوان («⚠️ کاربر : @…») داخل نقل‌قول، بقیه Bold. اعداد لاتین.
    """
    builder = _Builder()
    builder.line(REPORT_WARN_TITLE.format(user=username), quote=True)
    builder.line()
    builder.line(REPORT_WARN_BODY)
    builder.line(REPORT_WARN_LINE.format(count=int(granted)))
    builder.line()
    builder.line(REPORT_WARN_TOTAL.format(count=int(total),
                                          threshold=int(threshold)))
    return builder.build()


# ---------------------------------------------------------------------------
#  ۶) اختصاصی / لغو اختصاصی
# ---------------------------------------------------------------------------
EXCLUSIVE_HEADER = "← کاربر : 『 {user} 』"
EXCLUSIVE_GRANTED = (
    "تنظیم اختصاصی برای شما فعال شد میتواند\n"
    "در گروه پیام ارسال کنید"
)
EXCLUSIVE_REVOKED = "تنظیم اختصاصی شما لغو شد"
EXCLUSIVE_NOT_LOCKED = "گروه قفل نیست؛ اختصاصی لازم نیست"
EXCLUSIVE_ALREADY = "این کاربر از قبل اختصاصی است"
EXCLUSIVE_MISSING = "این کاربر در فهرست اختصاصی نیست"
EXCLUSIVE_NO_PERMISSION = "فقط مالک یا ادمین ثبت‌شده می‌تواند این دستور را بزند"
EXCLUSIVE_NO_TARGET = "روی پیام کاربر ریپلای کنید یا یوزرنیم بدهید"
#: پیام‌های خطای دقیق (بازخورد کارفرما: هر خطا باید پیامِ روشنِ خودش را
#: داشته باشد و فقط وقتی «موفق» گفته شود که RPC واقعاً انجام شده باشد).
EXCLUSIVE_BANNED_USER = "این کاربر از طرف ربات اخراج/بن شده؛ ابتدا «آزاد» کنید"
EXCLUSIVE_BOT_NO_RIGHTS = (
    "ربات در این گروه حق «افزودن ادمین» ندارد؛ ابتدا این حق را به ربات بدهید"
)
EXCLUSIVE_NO_TARGET_ENTITY = (
    "کاربر پیدا نشد؛ روی پیام خودش ریپلای کنید یا یوزرنیم را درست بدهید"
)
EXCLUSIVE_FAILED = "ارتقا انجام نشد؛ دوباره تلاش می‌شود"
EXCLUSIVE_TIMEOUT = "سرور پاسخ نداد؛ دوباره تلاش می‌شود"


def exclusive_message(*, username, kind="granted"):
    """``kind`` ∈ {granted, revoked, not_locked, already, missing,
    banned_user, bot_no_rights, no_target_entity, failed, timeout}

    هر خطا پیامِ فارسیِ خودش را دارد و «موفق» فقط با RPCِ بی‌خطا اعلام
    می‌شود؛ هیچ خطایی با قالبِ موفقیت پنهان نمی‌شود.
    """
    bodies = {
        "granted": EXCLUSIVE_GRANTED,
        "revoked": EXCLUSIVE_REVOKED,
        "not_locked": EXCLUSIVE_NOT_LOCKED,
        "already": EXCLUSIVE_ALREADY,
        "missing": EXCLUSIVE_MISSING,
        "banned_user": EXCLUSIVE_BANNED_USER,
        "bot_no_rights": EXCLUSIVE_BOT_NO_RIGHTS,
        "no_target_entity": EXCLUSIVE_NO_TARGET_ENTITY,
        "failed": EXCLUSIVE_FAILED,
        "timeout": EXCLUSIVE_TIMEOUT,
    }
    builder = _Builder()
    builder.line(EXCLUSIVE_HEADER.format(user=username), quote=True)
    body = bodies.get(kind, bodies["granted"])
    for body_line in body.split("\n"):
        builder.line(body_line)
    return builder.build()


# ---------------------------------------------------------------------------
#  ۷) تأیید دو مرحله‌ای دستورات خطرناک
# ---------------------------------------------------------------------------
# متن‌ها **عیناً** از اسکرین‌شات کارفرما هستند (همان اعراب‌گذاری و همان
# نیم‌فاصله/کشیده‌ها). ارقام لاتین‌اند. هر بخشی که در عکس نقل‌قول دارد،
# دقیقاً همان بازه به‌عنوان ``MessageEntityBlockquote`` علامت می‌خورد و کلِ
# متن Bold است.

TWO_FACTOR_HEADER = "تایید دو مرحله ای برای دستورات زیر"
#: نُه دستورِ محافظت‌شده — «●» ابتدای هر خط، عیناً مثل تصویر.
TWO_FACTOR_PROTECTED_START = "●"
TWO_FACTOR_PROTECTED_LINES = (
    "پـاکسـازی خودکـار",
    "پـاکسـازی کـامل",
    "پـاک لـیست اخـراج",
    "پـاک لـیست سکـوت",
    "ریـست آمـار",
    "تغـییر مـجازات",
    "تغـییر اخطـار",
    "سـرگرمـی فعـال",
    "لـغو کلـمـات ممـنوعه",
)
TWO_FACTOR_ASK_NEW = (
    "⚙ : یک رمز 8 رقمی بنویسید و ارسال کنید\n"
    "این رمز رو به خاطر بسپارید"
)
TWO_FACTOR_CREATED_TITLE = "رمـز ساختـه شـد 📨"
TWO_FACTOR_CREATED_BODY = (
    "از این پس برای اجرای این دستورات باید فقط رمز رو\n"
    "وارد کنید اونم فقط توسط مالک ثبت شده نه ادمین ها"
)
TWO_FACTOR_ASK_DANGER = (
    "✺ : این دستور تایید دو مرحله ای دارد\n"
    "اگر مالـک ثبت شده هستید رمز آن را وارد کنید"
)
TWO_FACTOR_DISABLED_TITLE = "⚠️ : تـایید دو مـرحلـه ای لـغو شد"
TWO_FACTOR_DISABLED_BODY = (
    "حالا ادمین های ثبت شده هم میتوانند از سایر\n"
    "دستورات هم استفاده کنند"
)
TWO_FACTOR_WRONG_TITLE = "📌 رمـز رد شد اشتباه میـباشد"
TWO_FACTOR_NOT_OWNER = "▪️رمـز شما تـایید نشد شما مالـک ثبت شده نیستید"
#: پیام‌های کمکی (در تصویر نبودند؛ طبق فهرستِ کلیدهای موردنیازِ کارفرما).
TWO_FACTOR_NEW_REQUEST = TWO_FACTOR_ASK_NEW
TWO_FACTOR_REPEAT_REQUEST = "⚙ : همان رمز 8 رقمی را یک بار دیگر ارسال کنید"
TWO_FACTOR_INVALID = "⚙ : رمز باید دقیقاً 8 رقم باشد (فقط عدد)"
TWO_FACTOR_OBVIOUS = "⚙ : این رمز خیلی ساده است؛ یک رمز 8 رقمیِ دیگر بگذارید"
TWO_FACTOR_MISMATCH = "⚙ : تکرار رمز مطابقت ندارد؛ دوباره «دو مرحله ای» را بزنید"
TWO_FACTOR_ALREADY_ON = "⚙ : تایید دو مرحله ای از قبل فعال است"
TWO_FACTOR_NOT_ON = "⚙ : تایید دو مرحله ای فعال نیست"
TWO_FACTOR_EXPIRED = "⏳ : درخواست منقضی شد؛ دستور را دوباره بزنید"
TWO_FACTOR_TOO_MANY = "🚫 : سه رمز غلط ⇒ درخواست لغو شد؛ دستور را دوباره بزنید"
TWO_FACTOR_EXECUTED = "✅ : اجرا شد"
TWO_FACTOR_FAILED = "❌ : انجام نشد"
TWO_FACTOR_LOCKOUT_TITLE = "⏳ : قفل موقت فعال شد"
TWO_FACTOR_DISABLE_REQUEST = (
    "✺ : برای لغو تایید دو مرحله ای رمز فعلی را وارد کنید"
)


def two_factor_activate_request():
    """کارتِ گام ۱: عنوان + نُه دستور داخل **یک** نقل‌قول، بعد درخواست رمز.

    عیناً مثل تصویر: نقل‌قول فقط عنوان و فهرست را می‌گیرد؛ «⚙ : …» بیرونِ
    نقل‌قول است.
    """
    builder = _Builder()
    # در تصویر، فقط عنوان داخل نقل‌قول است؛ فهرست با «●» بیرونِ آن می‌آید.
    builder.line(TWO_FACTOR_HEADER, quote=True)
    for line in TWO_FACTOR_PROTECTED_LINES:
        builder.line(f"{TWO_FACTOR_PROTECTED_START}{line}")
    builder.line()
    for line in TWO_FACTOR_ASK_NEW.split("\n"):
        builder.line(line)
    return builder.build()


def two_factor_created():
    """«رمز ساخته شد» + توضیح — عنوان داخل نقل‌قول."""
    builder = _Builder()
    builder.line(TWO_FACTOR_CREATED_TITLE, quote=True)
    builder.line()
    for line in TWO_FACTOR_CREATED_BODY.split("\n"):
        builder.line(line)
    return builder.build()


def two_factor_ask_password():
    """«این دستور تایید دو مرحله ای دارد …» — بدون نقل‌قول (مثل تصویر)."""
    builder = _Builder()
    for line in TWO_FACTOR_ASK_DANGER.split("\n"):
        builder.line(line)
    return builder.build()


def two_factor_disable_request():
    builder = _Builder()
    builder.line(TWO_FACTOR_DISABLE_REQUEST, quote=True)
    return builder.build()


def two_factor_lockout(seconds):
    """قفل موقت پس از ۵ رمز غلط (متنِ مکمل؛ در تصویر نبود)."""
    builder = _Builder()
    builder.line(TWO_FACTOR_LOCKOUT_TITLE, quote=True)
    builder.line()
    builder.line(f"بعد از {_fa_number(max(1, int(seconds)))} ثانیه دوباره "
                 "تلاش کنید")
    return builder.build()


def two_factor_wrong_password(attempts_left):
    """«📌 رمـز رد شد اشتباه میـباشد» + تعداد تلاشِ باقی‌مانده."""
    builder = _Builder()
    # عیناً مثل تصویر: بدون نقل‌قول.
    builder.line(TWO_FACTOR_WRONG_TITLE)
    builder.line()
    builder.line(f"تلاش باقی مانده : {_fa_number(max(0, int(attempts_left)))}")
    return builder.build()


def two_factor_not_registered_owner():
    builder = _Builder()
    builder.line(TWO_FACTOR_NOT_OWNER)
    return builder.build()


TWO_FACTOR_NO_REGISTERED_OWNER = (
    "▪️این گروه مالک ثبت شده ندارد؛ اول با دستور «ثبت مالک» مالک را ثبت کنید"
)


def two_factor_owner_required(registered=True):
    """فرمانِ قابلیت از کسی که مالکِ ثبت‌شده نیست.

    اگر گروه **هیچ** مالکِ ثبت‌شده‌ای ندارد، به‌جای پیامِ «شما مالک نیستید»
    می‌گوید اول باید «ثبت مالک» انجام شود (وگرنه کاربر نمی‌فهمد چرا هیچ‌کس
    نمی‌تواند رمز بگذارد).
    """
    if not registered:
        builder = _Builder()
        builder.line(TWO_FACTOR_NO_REGISTERED_OWNER)
        return builder.build()
    return two_factor_not_registered_owner()


def two_factor_gate_owner_only():
    """دستورِ خطرناک از غیرمالک وقتی قفل روشن است (عیناً پیامِ تصویر)."""
    return two_factor_ask_password()


def two_factor_failed(detail=""):
    """«❌ : انجام نشد» + دلیلِ کوتاه (برای عیب‌یابیِ کارفرما)."""
    builder = _Builder()
    builder.line(TWO_FACTOR_FAILED)
    if detail:
        builder.line()
        builder.line(str(detail)[:180])
    return builder.build()


def two_factor_message(kind="executed"):
    """قالب‌های تک‌خطی/دوستانه با نقل‌قولِ عنوان (مثل بقیهٔ قالب‌ها).

    ``kind`` ∈ {new_request, repeat_request, invalid, obvious, mismatch,
    already_on, not_on, disabled, wrong, not_owner, expired, too_many,
    executed, failed}
    """
    titles = {
        "new_request": TWO_FACTOR_NEW_REQUEST,
        "repeat_request": TWO_FACTOR_REPEAT_REQUEST,
        "invalid": TWO_FACTOR_INVALID,
        "obvious": TWO_FACTOR_OBVIOUS,
        "mismatch": TWO_FACTOR_MISMATCH,
        "already_on": TWO_FACTOR_ALREADY_ON,
        "not_on": TWO_FACTOR_NOT_ON,
        "wrong": TWO_FACTOR_WRONG_TITLE,
        "not_owner": TWO_FACTOR_NOT_OWNER,
        "expired": TWO_FACTOR_EXPIRED,
        "too_many": TWO_FACTOR_TOO_MANY,
        "executed": TWO_FACTOR_EXECUTED,
        "failed": TWO_FACTOR_FAILED,
    }
    if kind == "disabled":
        return two_factor_disabled()
    body = titles.get(kind, TWO_FACTOR_EXECUTED)
    builder = _Builder()
    for line in body.split("\n"):
        builder.line(line)
    return builder.build()


def two_factor_disabled():
    """«⚠️ : تـایید دو مـرحلـه ای لـغو شد» + توضیح — عنوان در نقل‌قول."""
    builder = _Builder()
    builder.line(TWO_FACTOR_DISABLED_TITLE, quote=True)
    builder.line()
    for line in TWO_FACTOR_DISABLED_BODY.split("\n"):
        builder.line(line)
    return builder.build()


#: سطرهای «لیست ادمینی» — عیناً به همان شکلِ درخواستیِ کارفرما.
TWO_FACTOR_HELP_TITLE = (
    "⏰ : برای تایید دو مرحله ای دستورات خطرناک بنویسید"
)
TWO_FACTOR_HELP_COMMANDS = ("دو مرحله ای", "لغو دو مرحله ای")


#: رزروِ قالب‌های آیندهٔ کارفرما (فقط جای‌گذاری؛ هیچ متنی اختراع نمی‌شود).
FUTURE: dict = {}


# ---------------------------------------------------------------------------
#  ۹) «متخلف» / «لغو متخلف» — عیناً مطابق اسکرین‌شات کارفرما
# ---------------------------------------------------------------------------
# در تصویر کارفرما: خطِ عنوان («⛔️ کاربر : @…») داخل نقل‌قول سروش‌پلاس و
# کلِ متن Bold است (همان قاعدهٔ باقی قالب‌ها). ارقام لاتین.
VIOLATOR_HEADER = "⛔️ کـاربـر : {user}"
VIOLATOR_MARKED_BODY = (
    "در لیست متخلف قرار گرفت\n"
    "از این پس پیام های کاربر پاک خواهد شد"
)
VIOLATOR_UNMARKED_BODY = (
    "از لیست متخلف معاف شد\n"
    "از این پس کاربر میتواند پیام ارسال کند"
)
#: پیام‌های خطای دقیق — هر خطا پیامِ فارسیِ خودش را دارد و «موفق» فقط با
#: RPC/ثبتِ بی‌خطا اعلام می‌شود.
VIOLATOR_ALREADY = "این کاربر از قبل در لیست متخلف گروه است"
VIOLATOR_MISSING = "این کاربر در لیست متخلف گروه نیست"
VIOLATOR_PROTECTED = "این کاربر محافظت شده است و نمیتواند متخلف شود"
VIOLATOR_NO_PERMISSION = "فقط مالک یا ادمین ثبت شده میتواند این دستور را بزند"
VIOLATOR_NO_TARGET = "روی پیام کاربر ریپلای کنید"
#: «لغو متخلف @یوزرنیم» وقتی یوزرنیم به هیچ کاربری resolve نشود.
VIOLATOR_USERNAME_NOT_FOUND = "کاربری با این یوزرنیم پیدا نشد"
VIOLATOR_BOT_NO_RIGHTS = (
    "ربات در این گروه حق حذف پیام ندارد؛\n"
    "ابتدا این حق را به ربات بدهید"
)
VIOLATOR_CREATOR_UNKNOWN = "مالک گروه خوانده نشد؛ ثبت انجام نشد"
VIOLATOR_NO_TARGET_ENTITY = "کاربر پیدا نشد؛ روی پیام خودش ریپلای کنید"
VIOLATOR_FAILED = "ثبت انجام نشد؛ دوباره تلاش میشود"
VIOLATOR_TIMEOUT = "سرور پاسخ نداد؛ دوباره تلاش میشود"
#: اطلاعٍ ساعتی به مالک وقتی ربات حقِ حذف را از دست داده است.
VIOLATOR_RIGHTS_LOST_TITLE = "⛔️ ربات حق حذف پیام متخلفان را ندارد"
VIOLATOR_RIGHTS_LOST_BODY = (
    "حذف پیام های کاربران متخلف انجام نمیشود؛\n"
    "مالک محترم حق حذف پیام ها را به ربات بدهید"
)

_VIOLATOR_BODIES = {
    "marked": VIOLATOR_MARKED_BODY,
    "unmarked": VIOLATOR_UNMARKED_BODY,
    "already": VIOLATOR_ALREADY,
    "missing": VIOLATOR_MISSING,
    "protected": VIOLATOR_PROTECTED,
    "bot_no_rights": VIOLATOR_BOT_NO_RIGHTS,
    "creator_unknown": VIOLATOR_CREATOR_UNKNOWN,
    "no_target_entity": VIOLATOR_NO_TARGET_ENTITY,
    "username_not_found": VIOLATOR_USERNAME_NOT_FOUND,
    "failed": VIOLATOR_FAILED,
    "timeout": VIOLATOR_TIMEOUT,
}


def violator_message(*, username, kind="marked"):
    """قالبِ «متخلف/لغو متخلف» و خطاها — عیناً مثل تصویر کارفرما.

    ``kind`` ∈ {marked, unmarked, already, missing, protected,
    bot_no_rights, creator_unknown, no_target_entity, username_not_found,
    failed, timeout}

    عنوان داخل نقل‌قول، بقیهٔ متن Bold (کلِ پیام Bold است).
    """
    builder = _Builder()
    builder.line(VIOLATOR_HEADER.format(user=username), quote=True)
    body = _VIOLATOR_BODIES.get(kind, VIOLATOR_MARKED_BODY)
    for body_line in body.split("\n"):
        builder.line(body_line)
    return builder.build()


def violator_rights_lost():
    """اطلاع به مالک: ربات حقِ حذف پیام را ندارد (عنوان در نقل‌قول)."""
    builder = _Builder()
    builder.line(VIOLATOR_RIGHTS_LOST_TITLE, quote=True)
    for body_line in VIOLATOR_RIGHTS_LOST_BODY.split("\n"):
        builder.line(body_line)
    return builder.build()


# ---------------------------------------------------------------------------
#  ۱۰) «محدودیت تعداد پیام» — عیناً مطابق اسکرین‌شات کارفرما
# ---------------------------------------------------------------------------
MESSAGE_LIMIT_SET_TITLE = "محدودیت تعداد پیام تنظیم شد"
MESSAGE_LIMIT_USER_LINE = "🔐 کاربر : {user}"
MESSAGE_LIMIT_COUNT_LINE = "🔐 محدودیت ارسال : {limit} پیام"

MESSAGE_LIMIT_REACHED_HEADER = "🔐 کاربر : {user}"
MESSAGE_LIMIT_REACHED_BODY = (
    "شما به محدویت ارسال\n"
    "« {limit} » پیام رسیدید دستررسی ارسال پیام برای شما\n"
    "بسته میشود"
)

MESSAGE_LIMIT_LOCKED_BODY = (
    "این کاربر قفل محدودیت پیام دارد\n"
    "روی پیامش ریپلای کنید بنویسید"
)
MESSAGE_LIMIT_LOCKED_QUOTE = "🔐 »» لغو محدودیت پیام"

MESSAGE_LIMIT_CANCELLED_TEXT = "« 🔐 » محدودیت لغو شد"

#: محلِ اتصالِ صریح برای هر قالبِ تکمیلیِ آینده (فعلاً هیچ پیامِ خطا/هشدارِ
#: طراحی‌شده از سمت ربات ارسال نمی‌شود؛ فقط چهار قالبِ اسکرین‌شات فعال‌اند).
MESSAGE_LIMIT_EXTRA_TEMPLATES: dict = {}


def message_limit_set(*, username, limit):
    """قالب ۱: ثبت/به‌روزرسانی محدودیت پیام (کل متن Bold، خط اول داخل نقل‌قول)."""
    builder = _Builder()
    builder.line(MESSAGE_LIMIT_SET_TITLE, quote=True)
    builder.line()
    builder.line(MESSAGE_LIMIT_USER_LINE.format(user=username))
    builder.line(MESSAGE_LIMIT_COUNT_LINE.format(limit=int(limit)))
    return builder.build()


def message_limit_reached(*, username, limit):
    """قالب ۲: رسیدن به سقف مجاز و اعمال میوت.

    مطابق اسکرین‌شات: خطِ «🔐 کاربر : @...» داخل نقل‌قول (بدون Bold) و بدنهٔ
    سه‌خطی زیرِ آن کامل Bold است.
    """
    header = MESSAGE_LIMIT_REACHED_HEADER.format(user=username)
    body = MESSAGE_LIMIT_REACHED_BODY.format(limit=int(limit))
    prefix = header + "\n"
    text = prefix + body
    entities = [
        MessageEntityBlockquote(offset=0, length=u16(header)),
        MessageEntityBold(offset=u16(prefix), length=u16(body)),
    ]
    return text, entities


def message_limit_locked_notice():
    """قالب ۳: جلوگیری از باز شدن با «آزاد» یا «رفع سکوت»."""
    prefix = MESSAGE_LIMIT_LOCKED_BODY + "\n"
    text = prefix + MESSAGE_LIMIT_LOCKED_QUOTE
    entities = [
        MessageEntityBold(offset=0, length=u16(text)),
        MessageEntityBlockquote(
            offset=u16(prefix),
            length=u16(MESSAGE_LIMIT_LOCKED_QUOTE),
        ),
    ]
    return text, entities


def message_limit_cancelled():
    """قالب ۴: لغو محدودیت پیام (کلِ خط Bold، بدون نقل‌قول)."""
    text = MESSAGE_LIMIT_CANCELLED_TEXT
    entities = [MessageEntityBold(offset=0, length=u16(text))]
    return text, entities


def message_limit_optional_template(kind: str, **context):
    """نقطهٔ اتصالِ قالب‌های اختیاری آینده؛ اگر قالبی تعریف نشده ``None``."""
    factory = MESSAGE_LIMIT_EXTRA_TEMPLATES.get(kind)
    if callable(factory):
        return factory(**context)
    return None


# ---------------------------------------------------------------------------
#  ۱۱) خاموشی گروه (قفل خودکار زمان‌بندی‌شده) — عیناً مطابق اسکرین‌شات کارفرما
# ---------------------------------------------------------------------------
GROUP_SHUTDOWN_PROMPT_HEADER = "⚙️ : قفل خودکار گروه و خاموشی فعالیت"
GROUP_SHUTDOWN_PROMPT_BODY = (
    "لطفا ساعت قفل خودکار رو به صورت زیر بنویسید\n"
    "دستورات قابل قبول ✓\n"
    "مثال »» 3:10:10\n"
    "مثال »» 20 دقیقه\n"
    "مثال »» 3 ساعت\n"
    "گروه در همان ساعت / دقیقه / ثانیه قفل خواهد شد"
)

GROUP_SHUTDOWN_SCHEDULED_TEXT = "🕓 : قفل خودکار فعالیت در گروه تنظیم شد"

GROUP_SHUTDOWN_EXECUTED_HEADER = "🔐 قفل خودکار انجام شد ✓"
GROUP_SHUTDOWN_EXECUTED_BODY = "زمان فعالیت در این گروه به پایان رسید"

#: جایگاه‌های آماده برای قالب‌های اختیاری (بدون تولید متن اضافی خارج از اسکرین‌شات).
GROUP_SHUTDOWN_EXTRA_TEMPLATES: dict = {
    "unauthorized": None,
    "invalid_input": None,
    "duration_too_long": None,
    "already_locked": None,
    "api_error": None,
    "cancelled": None,
}


def group_shutdown_prompt():
    """قالب ۱: درخواست زمان خاموشی پس از دستور «خاموشی گروه».

    مطابق اسکرین‌شات: کل متن Bold است و خط عنوانِ اول داخل نقل‌قول سروش‌پلاس.
    """
    text = GROUP_SHUTDOWN_PROMPT_HEADER + "\n" + GROUP_SHUTDOWN_PROMPT_BODY
    entities = [
        MessageEntityBold(offset=0, length=u16(text)),
        MessageEntityBlockquote(
            offset=0,
            length=u16(GROUP_SHUTDOWN_PROMPT_HEADER),
        ),
    ]
    return text, entities


def group_shutdown_scheduled():
    """قالب ۲: تأیید ثبت زمان‌بندی خاموشی گروه (کل خط Bold، بدون نقل‌قول)."""
    text = GROUP_SHUTDOWN_SCHEDULED_TEXT
    entities = [MessageEntityBold(offset=0, length=u16(text))]
    return text, entities


def group_shutdown_executed():
    """قالب ۳: اعلان انجام قفل خودکار در لحظهٔ رسیدن زمان خاموشی.

    مطابق اسکرین‌شات: خط اول («🔐 قفل خودکار انجام شد ✓») هم Bold و هم داخل
    نقل‌قول است؛ خط دوم («زمان فعالیت در این گروه به پایان رسید») عادی است.
    """
    prefix = GROUP_SHUTDOWN_EXECUTED_HEADER + "\n"
    text = prefix + GROUP_SHUTDOWN_EXECUTED_BODY
    header_len = u16(GROUP_SHUTDOWN_EXECUTED_HEADER)
    entities = [
        MessageEntityBold(offset=0, length=header_len),
        MessageEntityBlockquote(offset=0, length=header_len),
    ]
    return text, entities


def group_shutdown_optional_template(kind: str, **context):
    """نقطهٔ اتصالِ قالب‌های اختیاری آینده؛ اگر قالبی تعریف نشده ``None``."""
    factory = GROUP_SHUTDOWN_EXTRA_TEMPLATES.get(kind)
    if callable(factory):
        return factory(**context)
    return None


# ---------------------------------------------------------------------------
#  ۱۱ب) بازگشایی گروه (باز شدن خودکار زمان‌بندی‌شده) — عیناً مطابق اسکرین‌شات
# ---------------------------------------------------------------------------
#  ترتیبِ خط‌ها دقیقاً مثل عکس: عنوان، خطِ «مثال دستوری ⏰» و بعد سه نمونه که
#  هر کدام در نقل‌قولِ جداگانهٔ خودش است. متنِ هر نمونه به ترتیبِ منطقی
#  «شماره - زمان» نوشته شده تا در سروش‌پلاس دقیقاً مثل عکس راست‌به‌چپ رندر شود
#  (همان چیزی که در تصویر کارفرما دیده می‌شود).
GROUP_REOPEN_PROMPT_TITLE = "بازگشایی خودکار گروه چه زمانی انجام شود"
GROUP_REOPEN_PROMPT_EXAMPLES_TITLE = "مثال دستوری ⏰"
GROUP_REOPEN_PROMPT_EXAMPLES = (
    "1 - 3 ساعت",
    "2 - 1:30:20",
    "3 - 20 دقیقه",
)

GROUP_REOPEN_SCHEDULED_HEADER = "بازگشایی خودکار تنظیم شد"
#: «✅ 3 ساعت دیگر گروه رو به صورت خودکار باز میکنم» — زمان از همان ورودیِ مدیر.
GROUP_REOPEN_SCHEDULED_BODY = "✅ {duration} دیگر گروه رو به صورت خودکار باز میکنم"

GROUP_REOPEN_EXECUTED_HEADER = "بازگشایی خودکار گروه انجام شد"
GROUP_REOPEN_EXECUTED_BODY = "✅ میتوانید پیام ارسال کنید دوستان من"

GROUP_REOPEN_ALREADY_OPEN_TEXT = "❗ گروه شما در حال حاضر باز است"

#: جایگاه‌های آماده برای قالب‌های اختیاری (همان الگوی «خاموشی گروه»).
GROUP_REOPEN_EXTRA_TEMPLATES: dict = {
    "unauthorized": None,
    "invalid_input": None,
    "duration_too_long": None,
    "cancelled": None,
    "api_error": None,
}


def fa_duration(seconds) -> str:
    """مدت زمان به فارسی و خوانا («3 ساعت»، «1 ساعت و 30 دقیقه»، «20 دقیقه»)."""
    total = max(0, int(seconds or 0))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    if hours:
        parts.append(f"{hours} ساعت")
    if minutes:
        parts.append(f"{minutes} دقیقه")
    if secs:
        parts.append(f"{secs} ثانیه")
    return " و ".join(parts) if parts else "0 ثانیه"


def group_reopen_prompt():
    """قالب ۱: درخواست زمان بازگشایی پس از دستور «بازگشایی گروه».

    مطابق اسکرین‌شات: کل متن Bold است و فقط سه خطِ نمونه، هر کدام در
    نقل‌قولِ جداگانهٔ سروش‌پلاس قرار می‌گیرند (عنوان‌ها بدون نقل‌قول‌اند).
    """
    builder = _Builder()
    builder.line(GROUP_REOPEN_PROMPT_TITLE)
    builder.line(GROUP_REOPEN_PROMPT_EXAMPLES_TITLE)
    for example in GROUP_REOPEN_PROMPT_EXAMPLES:
        builder.line(example, quote=True)
    return builder.build()


def group_reopen_scheduled(seconds=None, raw_duration: str | None = None):
    """قالب ۲: تأیید ثبت زمان‌بندی بازگشایی خودکار (کل متن Bold، بدون نقل‌قول).

    خطِ دوم همان چیزی است که در اسکرین‌شات دیده می‌شود:
    «✅ 3 ساعت دیگر گروه رو به صورت خودکار باز میکنم». مدت زمان از ثانیهٔ
    نهاییِ محاسبه‌شده ساخته می‌شود تا برای هر ورودی («180 دقیقه»، «3:00:00»،
    «10800 ثانیه») همیشه یک متنِ خوانا و یکسان تولید شود.
    """
    duration = fa_duration(seconds) if seconds is not None else (
        str(raw_duration or "").strip() or fa_duration(0)
    )
    text = (
        GROUP_REOPEN_SCHEDULED_HEADER
        + "\n"
        + GROUP_REOPEN_SCHEDULED_BODY.format(duration=duration)
    )
    entities = [MessageEntityBold(offset=0, length=u16(text))]
    return text, entities


def group_reopen_executed():
    """قالب ۳: اعلان انجام بازگشایی خودکار در لحظهٔ رسیدن زمان.

    مطابق اسکرین‌شات: خط اول («بازگشایی خودکار گروه انجام شد») داخل نقل‌قول و
    کل متن Bold است؛ خط دوم («✅ میتوانید پیام ارسال کنید دوستان من») عادی است.
    """
    prefix = GROUP_REOPEN_EXECUTED_HEADER + "\n"
    text = prefix + GROUP_REOPEN_EXECUTED_BODY
    header_len = u16(GROUP_REOPEN_EXECUTED_HEADER)
    entities = [
        MessageEntityBold(offset=0, length=u16(text)),
        MessageEntityBlockquote(offset=0, length=header_len),
    ]
    return text, entities


def group_reopen_already_open():
    """قالب ۴: وقتی گروه واقعاً قفل نیست («❗ گروه شما در حال حاضر باز است»)."""
    text = GROUP_REOPEN_ALREADY_OPEN_TEXT
    entities = [MessageEntityBold(offset=0, length=u16(text))]
    return text, entities


def group_reopen_optional_template(kind: str, **context):
    """نقطهٔ اتصالِ قالب‌های اختیاری آینده؛ اگر قالبی تعریف نشده ``None``."""
    factory = GROUP_REOPEN_EXTRA_TEMPLATES.get(kind)
    if callable(factory):
        return factory(**context)
    return None


# ---------------------------------------------------------------------------
#  🎒 مرخصی ادمین — عیناً مطابق اسکرین‌شات‌های کارفرما
# ---------------------------------------------------------------------------
#: ۱) راهنمای نوشتن (پاسخِ «مرخصی» بدون مدت یا با مدتِ نامعتبر)
LEAVE_ASK_HEADER = ("👒 : سلام ادمین گرامی لطفاً ساعت یا دقیقه ای که نیستید رو "
                    "برای من بنویسید نحوه نوشتن")
LEAVE_ASK_EXAMPLES = ("««« مرخصی 30 دقیقه", "««« مرخصی 2 ساعت")
LEAVE_ASK_WARNING = (
    "⚠️ : هشدار بعد از تایین مدت ربات به حالت مدیریت پیشرفته و "
    "سخت\u200cگیرانه گروه خواهد رفت\n"
    "از بازی ها نمیتوانید استفاده کنید تا سرعت دهی ربات بیشتر باشد اگر نیاز "
    "به مرخصی ندارید انتخاب نکنید"
)

#: ۲) تأییدِ ثبت
LEAVE_SET_TITLE = "🎒 مرخصی شما تنظیم شد"
LEAVE_SET_DURATION = "زمان استراحت :"
LEAVE_SET_ADMIN = "ادمین :"
LEAVE_SET_SUBSTITUTE = "جایگزین فعالیت :"
LEAVE_SET_BODY = (
    "تا شما برگردید من کار های شما رو به حالت پیشرفته خواهم برد و به بهترین "
    "نحوه مدیریت خود را انجام خواهم داد قابلیت های که به صورت خودکار در نبود "
    "شما روشن خواهد شد"
)
LEAVE_SET_FEATURES = ("🔶 ضد کانال", "🔶 کلمات ممنوعه", "🔶 ضد اسپم سنگین")

#: ۳) یادآوریِ دقیقهٔ ۱۷
LEAVE_REMINDER_QUOTE = "👒 سلام : {user}"
LEAVE_REMINDER_BODY = "نمیخای از مرخصی بیای خستم شد 🥲"

#: ۴) لغو
LEAVE_CANCELLED = ("🔐 : مرخصی ادمین لغو شد\n"
                   "ربات به حالت عادی مدیریت بازگشت")

#: ۵) پایانِ خودکار
LEAVE_ENDED_QUOTE = "سلام دوست من : {user}"
LEAVE_ENDED_BODY = ("مرخصیت به پایان رسید به فعالیت برگرد\n"
                    "🔐ربات به حالت مدیریت عادی بازگشت")


def leave_ask():
    builder = _Builder().line(LEAVE_ASK_HEADER)
    for example in LEAVE_ASK_EXAMPLES:
        builder.line(example, quote=True)
    builder.line().line().line()
    for row in LEAVE_ASK_WARNING.split("\n"):
        builder.line(row)
    return builder.build()


def _leave_field(label, value):
    value = str(value or "").strip()
    return f"{label} {value}" if value else label


def leave_set(*, duration="", admin="", substitute=""):
    builder = _Builder().line(LEAVE_SET_TITLE, quote=True).line()
    builder.line(_leave_field(LEAVE_SET_DURATION, duration))
    builder.line(_leave_field(LEAVE_SET_ADMIN, admin))
    builder.line(_leave_field(LEAVE_SET_SUBSTITUTE, substitute))
    builder.line()
    builder.line(LEAVE_SET_BODY)
    for feature in LEAVE_SET_FEATURES:
        builder.line(feature, quote=True)
    return builder.build()


def leave_reminder(user):
    builder = _Builder().line(LEAVE_REMINDER_QUOTE.format(user=user),
                              quote=True)
    builder.line(LEAVE_REMINDER_BODY)
    return builder.build()


def leave_cancelled():
    builder = _Builder()
    for row in LEAVE_CANCELLED.split("\n"):
        builder.line(row)
    return builder.build()


def leave_ended(user):
    builder = _Builder().line(LEAVE_ENDED_QUOTE.format(user=user), quote=True)
    for row in LEAVE_ENDED_BODY.split("\n"):
        builder.line(row)
    return builder.build()


#: ۶) بازی‌ها در مدتِ مرخصی — یک پاراگراف، کل متن Bold، بدون نقل‌قول
LEAVE_GAMES_BLOCKED = (
    "««« ⚙️ »»» بازی های روباه در حال حاضر غیر فعال می\u200cباشد من در حال "
    "مدیریت پیشرفته گروه هستم به محض برگشتن ادمینی که مرخصی گرفت میتوانید "
    "دوباره از بازی ها استفاده کنید در حال حاضر برای بهتر شدن عملکرد و سرعت "
    "دهی بازی های من غیر فعال می\u200cباشد"
)


def leave_games_blocked():
    return _Builder().line(LEAVE_GAMES_BLOCKED).build()


# ---------------------------------------------------------------------------
#  ⚙️ محدودیت دستورات ادمین‌ها — متن‌ها دقیقاً مطابق نمونه‌های مالک
# ---------------------------------------------------------------------------
class _SpanBuilder:
    """مثل ``_Builder`` ولی Bold فقط روی خط‌هایی که خواسته شده."""

    def __init__(self):
        self.lines = []
        self.bolds = []
        self.quotes = []

    def line(self, text="", quote=False, bold=False):
        start = u16("\n".join(self.lines)) + 1 if self.lines else 0
        self.lines.append(text)
        if text and bold:
            self.bolds.append((start, u16(text)))
        if text and quote:
            self.quotes.append((start, u16(text)))
        return self

    def build(self):
        entities = [MessageEntityBold(offset=o, length=n)
                    for o, n in self.bolds]
        entities += [MessageEntityBlockquote(offset=o, length=n)
                     for o, n in self.quotes]
        return "\n".join(self.lines), entities


RESTRICT_START_TITLE = "⚙️سیستم محدودیت دستورات ادمین ها"
RESTRICT_START_BODY = ("یکی از ادمین های ثبت شده زیر را انتخاب کنید گزینه "
                       "مورد نظر عدد ارسال کنید")
RESTRICT_START_ROW = "⚙️{index} - {user}"
RESTRICT_ADMIN_CHOSEN = "🔐ادمین انتخاب شده : {user}"
RESTRICT_ASK_COMMAND = (
    "کدام دستور رو انتخاب میکنید ؟\n"
    "این ادمین نتواند ازش استفاده کند اسم دستور رو بفرستید "
    "اگر دستورات رو نمی‌دانید از قسمت لیست ادمینی مطاله کنید"
)
RESTRICT_DONE_TITLE = "⚙️ دستور انتخاب شد"
RESTRICT_DONE_ADMIN = "ادمین محدود شده : {user}"
RESTRICT_DONE_COMMAND = "نام دستور : {command}"
RESTRICT_DONE_ACTOR = "انجام دهنده : {actor}"
RESTRICT_DONE_HINT = "🔶 برای لغو محدودیت دستور زیر را بفرستید"
RESTRICT_DONE_CANCEL = "»» لغو دستور"
UNRESTRICT_START_TITLE = "⚙️لغو دستور های ادمین ها"
UNRESTRICT_START_BODY = "لیست ادمین های محدود شده انتخاب کنید"
UNRESTRICT_START_ROW = "{index}ـ {user}"
UNRESTRICT_ADMIN_CHOSEN = "⚙️ادمین انتخاب شده : {user}"
UNRESTRICT_PICK_BODY = ("دستوراتی که ازشون محدود هست برای لغو یک گزینه را "
                        "ارسال کنید")
UNRESTRICT_PICK_ROW = "{index} ـ {command}"
UNRESTRICT_DONE = "🔐 محدودیت دستور لغو شد"
RESTRICT_BLOCKED = ("⚙️ : شما نمیتوانید از این دستور استفاده کنید\n"
                    "دسترسی شما توسط مالک محدود شده")


def restrict_start(users):
    builder = _SpanBuilder().line(RESTRICT_START_TITLE, quote=True)
    builder.line().line().line(RESTRICT_START_BODY).line()
    for index, user in enumerate(users, 1):
        builder.line(RESTRICT_START_ROW.format(index=index, user=user))
    return builder.build()


def restrict_ask_command(user):
    builder = _SpanBuilder().line(
        RESTRICT_ADMIN_CHOSEN.format(user=user), quote=True)
    for row in RESTRICT_ASK_COMMAND.split("\n"):
        builder.line(row, bold=True)
    return builder.build()


def restrict_done(*, user, command, actor):
    builder = _SpanBuilder().line(RESTRICT_DONE_TITLE, bold=True)
    builder.line(RESTRICT_DONE_ADMIN.format(user=user), quote=True)
    builder.line(RESTRICT_DONE_COMMAND.format(command=command), quote=True)
    builder.line(RESTRICT_DONE_ACTOR.format(actor=actor), quote=True)
    builder.line().line().line()
    builder.line(RESTRICT_DONE_HINT)
    builder.line(RESTRICT_DONE_CANCEL, bold=True)
    return builder.build()


def unrestrict_start(users):
    builder = _SpanBuilder().line(UNRESTRICT_START_TITLE, quote=True)
    builder.line(UNRESTRICT_START_BODY, bold=True)
    for index, user in enumerate(users, 1):
        builder.line(UNRESTRICT_START_ROW.format(index=index, user=user))
    return builder.build()


def unrestrict_pick(user, commands):
    builder = _SpanBuilder().line(
        UNRESTRICT_ADMIN_CHOSEN.format(user=user), quote=True)
    builder.line(UNRESTRICT_PICK_BODY, bold=True).line()
    for index, command in enumerate(commands, 1):
        builder.line(UNRESTRICT_PICK_ROW.format(index=index, command=command))
    return builder.build()


def unrestrict_done():
    return _SpanBuilder().line(UNRESTRICT_DONE, bold=True).build()


RESTRICT_UNKNOWN_COMMAND = "⛔️ : این دستور وجود ندارد یا اشتباه نوشتید"


def restrict_unknown_command():
    return _Builder().line(RESTRICT_UNKNOWN_COMMAND).build()


def restrict_blocked():
    return _Builder().line(RESTRICT_BLOCKED).build()


# ---------------------------------------------------------------------------
#  ۱۱) «یوزرنیم اختصاصی» — عیناً مطابق اسکرین‌شات‌های کارفرما
# ---------------------------------------------------------------------------
# قواعد: کلِ متن Bold است؛ هر بخشِ نقل‌قول دقیقاً همان بازهٔ
# ``MessageEntityBlockquote`` را می‌گیرد؛ ارقام لاتین‌اند؛ بینِ گزینه‌های
# لیست فاصلهٔ خالی نیست. روی «@FOX…» (و در منوی مدیریت روی «@نام») یک
# ``InputMessageEntityMentionName`` ساخته می‌شود تا کلیک روی آن مستقیم به
# پروفایلِ همان کاربر برود — مثل نامِ نمایشیِ کاربرِ بدونِ یوزرنیم.
# این تابع‌ها ``(text, entities, mentions)`` برمی‌گردانند؛ ``mentions`` =
# فهرستِ ``(offset_u16, length_u16, user_id)`` و تبدیل به entity واقعی در
# لایهٔ دستور انجام می‌شود (چون InputUser لازم دارد).
SPECIAL_USERNAME_CREATED_QUOTE = "یوزرنیم اختصاصی ساخته شد"
SPECIAL_USERNAME_CREATED_LINE = "▨ @{code} • {name} ▨"
SPECIAL_USERNAME_CREATED_COMMANDS = (
    "« لیست یوزرنیم",
    "« لغو یوزرنیم",
)
SPECIAL_USERNAME_CREATED_BODY = (
    "برای انتخاب دستورات امنیتی و دیدن لیست یوزنیم\n"
    "دستور لیست یوزنیم رو بنویسید"
)
#: هشدارِ «کاربر یوزرنیم دارد» — عیناً یک خطِ منطقی (در کلاینت دوسطری می‌شود).
SPECIAL_USERNAME_HAS_USERNAME = (
    "⚠️ : این کاربر یوزنیم دارد و اختصاصی براش ساخته نخواهد شد "
    "فقط کاربرانی که یوزنیم ندارند"
)
SPECIAL_USERNAME_LIST_QUOTE = "لیست یوزرنیم های اختصاصی"
SPECIAL_USERNAME_LIST_MANAGE_BODY = (
    "برای انتخاب و اعمال دستورات مدیریتی روی کاربران\n"
    "بدون یوزنیم یکی از گزینه هارو ارسال کنید"
)
SPECIAL_USERNAME_LIST_REVOKE_BODY = "برای لغو یکی از گزینه هارو انتخاب کنید"
SPECIAL_USERNAME_MENU_HEADER = "کاربر اختصاصی : @{name} • {code}"
SPECIAL_USERNAME_MENU_BODY = "یکی از دستورات مدیریتی رو انتخاب کنید"
#: برچسب‌های منوی مدیریت — عیناً و به همان ترتیبِ اسکرین‌شات.
SPECIAL_USERNAME_ACTIONS = (
    "لغو ادمین",
    "سکوت",
    "اخراج",
    "وی آی پی vip",
    "متخلف",
    "ثبت ادمین",
    "پاک کامل",
    "رفع سکوت",
    "آزاد",
    "مجاز کردن هوش روباه fox",
    "لغو vip",
    "اختصاصی",
    "ادمین گروه",
)
SPECIAL_USERNAME_REVOKED_QUOTE = "یوزرنیم اختصاصی لغو شد"
SPECIAL_USERNAME_LEFT_BODY = (
    "کاربر از گروه خارج شد و یوزرنیم اختصاصیش لغو شد"
)
SPECIAL_USERNAME_ALREADY_QUOTE = "این کاربر از قبل یوزرنیم اختصاصی دارد"
SPECIAL_USERNAME_EMPTY_BODY = "لیست یوزرنیم های اختصاصی خالی است"
SPECIAL_USERNAME_NO_PERMISSION = (
    "فقط مالک یا ادمین ثبت شده میتواند این دستور را بزند"
)
SPECIAL_USERNAME_NO_TARGET = "روی پیام کاربر ریپلای کنید"
SPECIAL_USERNAME_BAD_CHOICE = "عدد معتبری نیست؛ یکی از گزینه هارو ارسال کنید"
SPECIAL_USERNAME_NOT_FOUND = "کاربر پیدا نشد؛ روی پیام خودش ریپلای کنید"
SPECIAL_USERNAME_ACTION_FAILED = "انجام دستور ناموفق بود"
SPECIAL_USERNAME_NO_RECENT_MESSAGE = (
    "پیام اخیر کاربر پیدا نشد؛ دستور انجام نشد"
)


def _special_mention(text, needle, user_id, *, start=0):
    """بازهٔ UTF-16ِ اولین ``needle`` از ``start`` به بعد، یا ``None``."""
    if not needle or user_id is None:
        return None
    index = text.find(needle, start)
    if index < 0:
        return None
    return (u16(text[:index]), u16(needle), user_id)


def _code_and_name_mentions(text, code, name, user_id):
    """منشن روی «@کد» و روی نامِ نمایشیِ بعدِ آن؛ هر دو کلیک ⇒ پروفایل."""
    mentions = []
    code_needle = "@" + str(code)
    code_index = text.find(code_needle)
    name_start = 0
    if code_index >= 0:
        mentions.append((u16(text[:code_index]), u16(code_needle), user_id))
        name_start = code_index + len(code_needle)
    if name:
        span = _special_mention(text, str(name), user_id, start=name_start)
        if span:
            mentions.append(span)
    return mentions


def special_plain(text):
    """یک خطِ Boldِ ساده (بدون نقل‌قول/منشن) — پیام‌های کمکیِ قابلیت."""
    return _Builder().line(text).build() + ([],)


def special_username_created(*, code, name, user_id):
    builder = _Builder()
    builder.line(SPECIAL_USERNAME_CREATED_QUOTE, quote=True)
    builder.line()
    builder.line(SPECIAL_USERNAME_CREATED_LINE.format(code=code, name=name))
    builder.line()
    for line in SPECIAL_USERNAME_CREATED_COMMANDS:
        builder.line(line)
    for line in SPECIAL_USERNAME_CREATED_BODY.split("\n"):
        builder.line(line)
    text, entities = builder.build()
    mentions = _code_and_name_mentions(text, code, name, user_id)
    return text, entities, mentions


def special_username_already(*, code, name, user_id):
    builder = _Builder()
    builder.line(SPECIAL_USERNAME_ALREADY_QUOTE, quote=True)
    builder.line()
    builder.line(SPECIAL_USERNAME_CREATED_LINE.format(code=code, name=name))
    text, entities = builder.build()
    mentions = _code_and_name_mentions(text, code, name, user_id)
    return text, entities, mentions


def special_username_has_username():
    return special_plain(SPECIAL_USERNAME_HAS_USERNAME)


def special_username_list(entries, *, mode="manage"):
    """``entries``: فهرستِ ``(code, name, user_id)`` به ترتیبِ نمایش."""
    builder = _Builder()
    builder.line(SPECIAL_USERNAME_LIST_QUOTE, quote=True)
    builder.line()
    for index, (code, name, _uid) in enumerate(entries, 1):
        builder.line(f"{index}- @{code} • {name}")
    builder.line()
    builder.line()
    body = (SPECIAL_USERNAME_LIST_REVOKE_BODY if mode == "revoke"
            else SPECIAL_USERNAME_LIST_MANAGE_BODY)
    for line in body.split("\n"):
        builder.line(line)
    text, entities = builder.build()
    mentions = []
    search_from = 0  # ایندکسِ کاراکتری برای find؛ آفستِ entity جدا با u16 حساب می‌شود
    for code, name, uid in entries:
        needle = "@" + str(code)
        index = text.find(needle, search_from)
        if index < 0:
            continue
        mentions.append((u16(text[:index]), u16(needle), uid))
        search_from = index + len(needle)
        # نامِ نمایشیِ بعدِ کد هم منشنِ کلیکی می‌گیرد (کلیک ⇒ پروفایل).
        if name:
            name_index = text.find(str(name), search_from)
            if name_index >= 0:
                mentions.append(
                    (u16(text[:name_index]), u16(str(name)), uid))
                search_from = name_index + len(str(name))
    return text, entities, mentions


def special_username_empty():
    builder = _Builder()
    builder.line(SPECIAL_USERNAME_LIST_QUOTE, quote=True)
    builder.line()
    builder.line(SPECIAL_USERNAME_EMPTY_BODY)
    return builder.build() + ([],)


def special_username_menu(*, code, name, user_id):
    builder = _Builder()
    header = SPECIAL_USERNAME_MENU_HEADER.format(code=code, name=name)
    builder.line(header, quote=True)
    builder.line(SPECIAL_USERNAME_MENU_BODY, quote=True)
    # نقل‌قولِ دوسطری باید **یک** entity باشد (عینِ تصویر).
    builder.quotes = [(0, u16(header) + 1 + u16(SPECIAL_USERNAME_MENU_BODY))]
    builder.line()
    for index, label in enumerate(SPECIAL_USERNAME_ACTIONS, 1):
        builder.line(f"{index}- {label}")
    text, entities = builder.build()
    mentions = []
    span = _special_mention(text, "@" + str(name), user_id)
    if span:
        mentions.append(span)
    return text, entities, mentions


def special_username_revoked(*, code, name, user_id):
    builder = _Builder()
    builder.line(SPECIAL_USERNAME_REVOKED_QUOTE, quote=True)
    builder.line()
    builder.line(SPECIAL_USERNAME_CREATED_LINE.format(code=code, name=name))
    text, entities = builder.build()
    mentions = _code_and_name_mentions(text, code, name, user_id)
    return text, entities, mentions


def special_username_left(*, code, name, user_id):
    builder = _Builder()
    builder.line(SPECIAL_USERNAME_REVOKED_QUOTE, quote=True)
    builder.line()
    builder.line(SPECIAL_USERNAME_CREATED_LINE.format(code=code, name=name))
    builder.line()
    builder.line(SPECIAL_USERNAME_LEFT_BODY)
    text, entities = builder.build()
    mentions = _code_and_name_mentions(text, code, name, user_id)
    return text, entities, mentions


# ---------------------------------------------------------------------------
#  ۱۲) «محدودیت ارسال پیام گروه» (اسلومود با سکوت) — عیناً مطابق اسکرین‌شات
# ---------------------------------------------------------------------------
GROUP_SLOWMODE_MENU_TITLE = "محدودیت ارسال پیام کاربران"
GROUP_SLOWMODE_MENU_BODY = (
    "انتخاب کنید هر چند ثانیه یک بار کاربران میتوانند\n"
    "دسترسی پیام داشته باشند"
)
GROUP_SLOWMODE_OPTION_SECONDS = (5, 10, 20, 30)
GROUP_SLOWMODE_SET_TEXT = (
    "تنظیم شد کاربران هر {seconds} ثانیه یک بار می\u200cتوانند پیام "
    "ارسال کنند \u2705"
)
GROUP_SLOWMODE_CANCELLED_TEXT = "محدودیت ارسال پیام کاربران لغو شد \u2705"
GROUP_SLOWMODE_WARNING_HEADER = "\u26a0\ufe0f کاربر : {user}"
GROUP_SLOWMODE_WARNING_BODY = (
    "این گروه محدودیت ارسال پیام داد\n"
    "شما هر {seconds} ثانیه یک بار میتوانید پیام بدهید"
)


def group_slowmode_menu():
    """قالبِ منوی انتخابِ فاصله: عنوان و هر گزینه داخل نقل‌قول، کلِ متن Bold."""
    builder = _Builder()
    builder.line(GROUP_SLOWMODE_MENU_TITLE, quote=True)
    for body_line in GROUP_SLOWMODE_MENU_BODY.split("\n"):
        builder.line(body_line)
    for index, seconds in enumerate(GROUP_SLOWMODE_OPTION_SECONDS, 1):
        builder.line(f"{index}- {int(seconds)} ثانیه یک بار", quote=True)
    return builder.build()


def group_slowmode_set(*, seconds):
    """قالبِ «تنظیم شد»: یک خطِ Bold، بدونِ نقل‌قول."""
    builder = _Builder()
    builder.line(GROUP_SLOWMODE_SET_TEXT.format(seconds=int(seconds)))
    return builder.build()


def group_slowmode_cancelled():
    """قالبِ لغوِ محدودیتِ گروه: یک خطِ Bold، بدونِ نقل‌قول."""
    builder = _Builder()
    builder.line(GROUP_SLOWMODE_CANCELLED_TEXT)
    return builder.build()


def group_slowmode_warning(*, user, seconds):
    """هشدارِ یک‌باره به هر کاربر: خطِ «⚠️ کاربر» داخل نقل‌قول، بدنه Bold."""
    builder = _Builder()
    builder.line(GROUP_SLOWMODE_WARNING_HEADER.format(user=user), quote=True)
    for body_line in GROUP_SLOWMODE_WARNING_BODY.format(
            seconds=int(seconds)).split("\n"):
        builder.line(body_line)
    return builder.build()


# ---------------------------------------------------------------------------
#  ۱۳) «ثبت شده ها» — لیست مالکِ ثبت‌شدهٔ هر گروه (فقط مالک سراسری)
# ---------------------------------------------------------------------------
REGISTERED_OWNERS_TITLE = "ثبت شده ها"
REGISTERED_OWNERS_EMPTY_BODY = "لیست ثبت شده ها خالی است"


def registered_owners_list(rows):
    """``rows``: فهرستِ ``(برچسبِ مالک, برچسبِ گروه)`` به ترتیبِ نمایش.

    عنوان داخل نقل‌قول و کلِ متن Bold؛ هر مالک جلوی گروهِ خودش نوشته
    می‌شود. منشنِ نامِ نمایشیِ کاربرِ بدونِ یوزرنیم را فرستنده اضافه
    می‌کند (شناسه و entity در دستِ لایهٔ ارسال است).
    """
    builder = _Builder()
    builder.line(REGISTERED_OWNERS_TITLE, quote=True)
    for index, (label, group_label) in enumerate(rows, 1):
        builder.line(f"{index}- {label} • {group_label}")
    return builder.build()


def registered_owners_empty():
    """قالبِ خالی بودنِ لیست: عنوان داخل نقل‌قول، کلِ متن Bold."""
    builder = _Builder()
    builder.line(REGISTERED_OWNERS_TITLE, quote=True)
    builder.line(REGISTERED_OWNERS_EMPTY_BODY)
    return builder.build()
