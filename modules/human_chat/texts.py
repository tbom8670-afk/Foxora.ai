"""قالب‌های متنی موتور گفت‌وگوی انسانی روباه.

این متن‌ها **دقیقاً** همان جمله‌هایی هستند که مالک پروژه تعیین کرده؛ هیچ
بازنویسی، کوتاه‌سازی یا تغییر نشانه‌ای مجاز نیست. همهٔ قالب‌ها بلوک‌های
``❝ … ❞`` هستند، بینشان خط خالی نمی‌آید و کل پیام با Bold واقعی سروش
فرستاده می‌شود. ``formats.quote_blocks`` هر خطِ ``❝ … ❞`` را به یک
**نقل‌قولِ واقعی** (``MessageEntityBlockquote``) تبدیل می‌کند و ردیف‌های
``⏣`` بیرون از نقل‌قول می‌مانند — همان چیزی که در اسکرین‌شاتِ مالک است.
"""

# ---------------------------------------------------------------------------
# عنوان‌های اصلی
# ---------------------------------------------------------------------------
ON_TITLE = "❝ هوش روباه / سخنگوی انسانی فعال شد ❞"
OFF_TITLE = "❝ هوش روباه / سخنگوی انسانی خاموش شد ❞"

# ---------------------------------------------------------------------------
# ردیف‌های اطلاعاتی (⏣)
# ---------------------------------------------------------------------------
GROUP_LINE = "⏣ گروه شما : {group}"
OWNER_LINE = "⏣ مالک ثبت شده : {owner}"
ON_TIME_LINE = "⏣ ساعت فعال سازی : {time}"
OFF_TIME_LINE = "⏣ ساعت خاموش سازی : {time}"

# ---------------------------------------------------------------------------
# راهنمای مالک (پس از روشن شدن)
# ---------------------------------------------------------------------------
GUIDE_OFF = "❝ ◾️ برای خاموش کردن | هوش روباه خاموش ❞"
GUIDE_GRANT = (
    "❝ ◾️ برای اینکه کاربران بتوانند از این قابلیت استفاده کنند "
    "روی کاربر ریپلای بزنید | fox ❞"
)
GUIDE_REVOKE = "❝ ◾️ برای لغو کاربر | لغو fox ❞"
GUIDE_ON = "❝ ◾️ برای روشن کردن | هوش روباه روشن ❞"

# ---------------------------------------------------------------------------
# مجوز کاربر
# ---------------------------------------------------------------------------
USER_LINE = "❝ ◾️ کاربر : {user} ❞"
GRANT_BODY = (
    "دسترسی استفاده از هوش انسانی روباه رو دارد با ریپلای روی پیام های من "
    "میتواند با من حرف بزند برای لغو کاربر روی پیامش ریپلای کنید بنویسید لغو fox"
)
REVOKE_BODY = "دسترسی استفاده از هوش انسانی روباه براش غیر فعال شد"

# ---------------------------------------------------------------------------
# خطاها و حالت‌های خاص
# ---------------------------------------------------------------------------
NOT_OWNER = "❝ ◾️ این دستور فقط مخصوص مالک ثبت شده است ❞"
NEED_TARGET = "❝ ◾️ روی پیام کاربر ریپلای کنید یا یوزرنیم بدهید | fox @username ❞"
BAD_USERNAME = "❝ ◾️ یوزرنیم معتبر نیست ❞"
UNKNOWN_USERNAME = "❝ ◾️ کاربری با این یوزرنیم پیدا نشد ❞"
ALREADY_GRANTED = "❝ ◾️ این کاربر از قبل دسترسی دارد | لغو fox ❞"
NOT_GRANTED = "❝ ◾️ این کاربر دسترسی ندارد ❞"
ENGINE_OFF_FIRST = "❝ ◾️ اول هوش روباه را روشن کنید | هوش روباه روشن ❞"
SELF_TARGET = "❝ ◾️ مالک همیشه دسترسی دارد؛ برای خودتان مجوز لازم نیست ❞"
PV_BLOCKED = "❝ ◾️ هوش روباه فقط در گروه ها کار میکند ❞"
SAVE_FAILED = "❝ ◾️ ثبت نشد؛ فضای ذخیره‌سازیِ ربات قابل نوشتن نیست ❞"
STATUS_TITLE = "❝ وضعیت هوش روباه ❞"
ALREADY_ON = "❝ ◾️ هوش روباه از قبل روشن است ❞"
ALREADY_OFF = "❝ ◾️ هوش روباه از قبل خاموش است ❞"

# تبدیل ساعت به شکل «1:45 ظهر» (همان چیزی که در قالب نمونه آمده است)
_TIME_WORDS = (
    (12, "ظهر"),
    (15, "ظهر"),
    (19, "عصر"),
    (23, "شب"),
)


def format_hour(moment) -> str:
    """ساعت را به شکل ۱۲ ساعته با کلمهٔ فارسی می‌نویسد: ``1:45 ظهر``."""
    hour = int(getattr(moment, "hour", 0))
    minute = int(getattr(moment, "minute", 0))
    display = hour % 12 or 12
    word = "صبح"
    if 12 <= hour <= 15:
        word = "ظهر"
    elif 16 <= hour <= 19:
        word = "عصر"
    elif 20 <= hour <= 23:
        word = "شب"
    elif 0 <= hour <= 5:
        word = "سحر"
    return f"{display}:{minute:02d} {word}"


def activation_card(group: str, owner: str, moment) -> str:
    """کارت کامل «فعال شد» — دقیقاً طبق قالب مصوب."""
    lines = (
        ON_TITLE,
        GROUP_LINE.format(group=group),
        OWNER_LINE.format(owner=owner),
        ON_TIME_LINE.format(time=format_hour(moment)),
        GUIDE_OFF,
        GUIDE_GRANT,
        GUIDE_REVOKE,
    )
    return "\n".join(lines)


def deactivation_card(group: str, owner: str, moment) -> str:
    lines = (
        OFF_TITLE,
        GROUP_LINE.format(group=group),
        OWNER_LINE.format(owner=owner),
        OFF_TIME_LINE.format(time=format_hour(moment)),
        GUIDE_ON,
    )
    return "\n".join(lines)


def grant_card(user_label: str) -> str:
    lines = (
        USER_LINE.format(user=user_label),
        GRANT_BODY,
    )
    return "\n".join(lines)


def revoke_card(user_label: str) -> str:
    lines = (
        USER_LINE.format(user=user_label),
        REVOKE_BODY,
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# کارتِ «وضعیت هوش روباه» (ابزار تشخیصیِ مالک)
# ---------------------------------------------------------------------------
def _yes(value: bool) -> str:
    return "روشن" if value else "خاموش"


def status_card(*, group: str, enabled: bool, feature: bool, allowed: int,
                user_allowed: bool, reply_only: bool, owner: str, bot_id,
                storage_ok: bool, note: str = "") -> str:
    """کارتِ تشخیص: هر شرطِ لازم برای جواب دادنِ روباه، با وضعیتش."""
    rows = [
        STATUS_TITLE,
        f"⏣ گروه شما : {group}",
        f"⏣ مالک ثبت شده : {owner}",
        f"❝ ◾️ هوش روباه : {_yes(enabled)} ❞",
        f"❝ ◾️ کلید سراسری (FOX_HUMAN_CHAT) : {_yes(feature)} ❞",
        f"❝ ◾️ کاربران مجاز : {allowed} نفر ❞",
        f"❝ ◾️ مجوز شما : {_yes(user_allowed)} ❞",
        f"❝ ◾️ فقط با ریپلای : {_yes(reply_only)} ❞",
        f"❝ ◾️ ذخیره‌سازی وضعیت : {'سالم' if storage_ok else 'قابل نوشتن نیست'} ❞",
        f"⏣ شناسه روباه : {bot_id if bot_id else 'نامعلوم'}",
    ]
    if note:
        rows.append(f"❝ ◾️ {note} ❞")
    return "\n".join(rows)
