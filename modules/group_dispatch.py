"""Per-group incoming-message dispatcher with isolated lanes.

SPlusthon starts a task for every NewMessage.  A spam wave in one chat then
spawns hundreds of concurrent handlers that all fight for the same RPC
sender, so admin commands stall.

This dispatcher keeps **isolated workers per (chat_id, lane)**:

* ``admin``     — owner/moderation commands; never dropped; 1 worker per chat (serial, preserves order)
* ``command``   — public/user commands (help, games, shop); never dropped; 1 worker per chat
* ``normal``    — ordinary chat / spam; capped by ``max_pending_normal``; **6 concurrent workers per chat** by default

Lanes of the same group run at the same time, so mute/ban/lock do not wait
for a heavy normal job.  Different chats stay independent.
Normal lane uses multiple workers per chat so a burst in one chat
(15×150ms) is absorbed in roughly 400ms instead of ~2200ms.

Heavy background work (spam cleanup, moderation callbacks, notice expiry,
delete batches, flush) never goes through this dispatcher; each has its
own per-chat queue/worker and is fire-and-forget via ``asyncio.create_task``
so it cannot fill the normal message queue.

Classification is text-only: no await, no RPC, no file I/O.
"""
import asyncio
import contextvars
import inspect
import os
import time

try:
    from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
    _HAS_OUTGOING = True
except ImportError:
    _HAS_OUTGOING = False
    DISPATCH_ACTIVE_VAR = contextvars.ContextVar("fallback", default=False)

try:
    from modules.group_id import normalize_group_id
    _HAS_NORMALIZE = True
except ImportError:
    _HAS_NORMALIZE = False
    def normalize_group_id(v):
        try:
            return str(int(v))
        except Exception:
            return str(v)

def _chat_key(chat_id):
    """Hashable key for chat. Never use InputPeer directly as dict key."""
    if chat_id is None:
        return "0"
    # Try to extract numeric id from InputPeerChannel etc.
    for attr in ("channel_id", "chat_id", "user_id", "id"):
        try:
            val = getattr(chat_id, attr, None)
            if isinstance(val, int):
                return normalize_group_id(val) if _HAS_NORMALIZE else str(val)
            if val is not None:
                try:
                    ival = int(val)
                    return normalize_group_id(ival) if _HAS_NORMALIZE else str(ival)
                except Exception:
                    return str(val)
        except Exception:
            continue
    try:
        ival = int(chat_id)
        return normalize_group_id(ival) if _HAS_NORMALIZE else str(ival)
    except Exception:
        pass
    try:
        from splusthon import utils as _sutils
        peer = _sutils.get_peer_id(chat_id)
        if peer is not None:
            try:
                return normalize_group_id(peer) if _HAS_NORMALIZE else str(int(peer))
            except Exception:
                return str(peer)
    except Exception:
        pass
    try:
        return str(chat_id)
    except Exception:
        return "0"

def _key_for_dict(chat_id):
    return _chat_key(chat_id)

PRIORITY_ADMIN = 0
PRIORITY_COMMAND = 1
PRIORITY_NORMAL = 2

LANE_ADMIN = "admin"
LANE_COMMAND = "command"
LANE_NORMAL = "normal"

# Exact Persian admin/owner commands.
_ADMIN_EXACT = frozenset({
    # ⚙️ محدودیتِ دستورهای ادمین‌ها (فقط مالک).
    "محدودیت دستورات", "لغو دستور",
    "بن", "اخراج", "قفل", "باز", "پاک", "پاک کامل", "پاکسازی رسانه", "purge", "purge user",
    # 🕹️ «اختصاصی» فقط مالک/ادمینِ ثبت‌شده ⇒ خط admin (نه صف عادی).
    "اختصاصی", "لغو اختصاصی",
    "سکوت", "رفع سکوت", "آزاد", "اخطار",
    "ثبت ادمین", "لغو ادمین", "برکناری ادمین", "ریست ادمین ها",
    "ادمین گروه", "لغو ادمین گروه", "پنل گروه", "انصراف پنل", "لغو پنل",
    "فعال", "غیر فعال", "فعال سازی",
    "ثبت گروه", "حذف گروه", "ثبت مالک", "لغو مالک", "برکناری مالک",
    "انتقال مالکیت",
    "لیست انقضا", "مهلت گروه", "صفر",
    "هوش مصنوعی فعال", "هوش مصنوعی خاموش",
    "مجاز", "غیرمجاز", "غیر مجاز", "لیست هوش مصنوعی",
    "پاکسازی خودکار", "لاگ مدیریتی", "سرگرمی فعال",
    "ثبت قوانین", "حذف قوانین",
    "ریست آمار", "ریست اخراجی ها", "برسی اخراجی ها", "بررسی اخراجی ها",
    "ایجاد کال", "قطع کال",
    "حذف اخطار", "حذف اخطارها",
    "اطلاع رسانی", "تایید", "✅ تایید", "انصراف", "لغو", "❌ لغو",
    "تنظیم پس زمینه",
    "لیست ادمین", "لیست ادمینی", "تگ ادمین ها", "تگ کاربران", 
    "سنجاق",
    "فعال کلمات ممنوعه", "لغو کلمات ممنوعه",
    "سابقه ها", "سابقه‌ها",
    "تغییر اخطار", "تغییر مجازات",
    # 📊 گزارش رشد/ریزش اعضا — دستور مدیریتی (مالک/ادمین)، نه پیام عادی.
    "نمودار",
    # دستور تشخیصی مالک باید حتی زیر بار سنگین از لاین admin برود.
    "وضعیت ربات", "پینگ ربات", "پینگ",
    # Clipboard management is a protected admin lane so it never waits
    # behind ordinary spam traffic.
    "کپی بورد", "کپی",
    "لیست سکوت", "پاک لیست سکوت", "لیست اخراج", "پاک لیست اخراج",
    # ⏰ «تأیید دو مرحله‌ای دستورات خطرناک» — فرمانِ مالک و پیامِ رمز نباید
    # پشتِ صف عادی/هرزنگاری بمانند (رمز باید بی‌درنگ بررسی و پاک شود).
    "دو مرحله ای", "لغو دو مرحله ای",
    "لیست فیلتر اسم", "لیست فیلتر نام", "فیلترهای اسم",
    "فیلتر اسم", "لغو اسم", "فیلتر نام", "لغو نام",
    # عضویت اجباری کانال — دستور مدیریتی، نه پیام عادی
    "کانال من", "حذف کانال من", "وضعیت کانال",
    "تنظیم عضویت اجباری", "لغو عضویت اجباری",
    "تست عضویت", "تست عضویت کانال", "تشخیص عضویت",
    "راهنمای کانال", "راهنمای اجرا",
    # محدودیت تعداد پیام — دستور مدیریتی
    "محدودیت پیام", "لغو محدودیت پیام", "لغو محدودیت",
    # خاموشی خودکار گروه — دستور مدیران مجاز همان گروه
    "خاموشی گروه", "لغو خاموشی گروه", "لغو خاموشی",
    # بازگشایی خودکار گروه — دستور مالک و ادمین‌های ثبت‌شدهٔ همان گروه
    "بازگشایی گروه", "لغو بازگشایی گروه", "لغو بازگشایی",
    # 🎒 مرخصی ادمین
    "مرخصی", "لغو مرخصی",
    # 🆔 یوزرنیم اختصاصی (هر دو املا) — مدیریتیِ مالک/ادمینِ ثبت‌شده
    "یوزرنیم اختصاصی", "یوزنیم اختصاصی",
    "لیست یوزرنیم", "لیست یوزنیم",
    "لغو یوزرنیم", "لغو یوزنیم",
    # ⏱️ محدودیت ارسال پیام گروه (اسلومود با سکوت) — مالک/ادمینِ ثبت‌شده
    "محدودیت پیام گروه", "لغو محدودیت گروه",
    # 👑 «ثبت شده ها» — فقط مالکِ سراسریِ اصلی (روتر تطبیق می‌دهد)
    "ثبت شده ها", "ثبت شده",
})

#: پیشوندهای خطِ دستور برای «اختصاصی @user».
_COMMAND_PREFIXES_MANAGE = ("اختصاصی ", "لغو اختصاصی ", "مرخصی ")

_ADMIN_PREFIXES = (
    "کانال من ", "وضعیت کانال ", "تنظیم عضویت اجباری ",
    "تست عضویت ", "تشخیص عضویت ",
    "لغو عضویت اجباری ", "حذف کانال من ",
    "محدودیت پیام ",
    "خاموشی گروه ",
    "بازگشایی گروه ",
    "تنظیم عکس ", "لغو عکس ",
    "پاک ", "بن ", "اخراج ", "سکوت ",
    "سکوت نام", "اخراج نام",
    "فیلتر اسم", "لغو اسم", "فیلتر نام", "لغو نام",
    "لغو فیلتر اسم", "حذف فیلتر اسم", "رفع فیلتر اسم",
    "رفع سکوت", "آزاد ",
    "ثبت ادمین", "لغو ادمین", "برکناری ادمین",
    "مجاز ", "غیر مجاز", "غیرمجاز",
    "!", "/", ".",
)

# Public / user commands.  Checked only after admin so «ثبت ادمین» stays admin.
_COMMAND_EXACT = frozenset({
    "راهنما", "help", "پس زمینه", "ارسال موسیقی",
    "لیست بازی", "لیست بازی ها", "لیست بازی‌ها", "بازی ها", "بازی‌ها",
    "لیست کاربران",
    "موجودی", "فروشگاه", "انتقال سکه",
    "رتبه ها", "رتبه‌ها", "امتیاز من", "راهنمای امتیاز",
    "آمارم", "آمار گپ", "آمار گروه",
    "بیوگرافی", "جک", "دانستنی", "تیکه کلام", "تیکه‌کلام", "ترجمه", "یاد آوری",
    "حافظه من", "حذف اسم", "قوانین",
    "حدس ایموجی", "حدس جمله", "ساخت جمله", "معما", "حدس پرچم",
    "سرنخ", "سه سرنخ", "کلمه ناقص", "کلمه مرتبط",
    "مین یاب", "بهترین جواب", "نبرد", "بخند یا بباز",
    "جعبه شانسی", "خون آشام", "خون‌آشام",
    "اسم فامیل", "اسم چین", "جدولستان", "پازل کلمه", "چهار گزینه ای", "جای خالی", "چیستان", "تصحیح کلمات",
    "کی بیشتر بلده", "دروغ یا حقیقت",
    "بمب سرعت", "بمب ساعتی", "بمب سرعت روباه",
    "کارگاه", "زامبی", "گروه آخرالزمان", "دادگاه", "دادگاه روباه",
    # 🧬 «پاکسازی کامل» یک دستورِ مدیریتی است و باید روی خط «دستور» بماند.
    "پاکسازی کامل",
    # 🗂️ سه قابلیت جدید: «اختصاصی»/«پیام زماندار» مدیریتی‌اند و «گزارش»
    # عمومی است؛ هر سه باید از صف عادی جدا بمانند تا زیر بار هرزنگاری گم نشوند.
    "پیام زماندار", "لغو پیام زماندار",
    "گزارش",
    # «شرکت» همان واژهٔ ثبت‌نام/پیوستن بازی‌هاست (بقا، خون آشام، نبرد،
    # کارگاه، زامبی و دادگاه روباه). مثل بقیهٔ دستورهای بازی باید در خط
    # «دستور» بماند؛ وگرنه پیام کوتاهِ تکراریِ عضو عادی در لایهٔ هرزنگاری
    # بلعیده و حذف می‌شد و بازی فقط برای مالک/ادمین کار می‌کرد.
    "شرکت",
    "جرعت", "جرات", "جرئت", "حقیقت", "حقیقت بگو",
    "ربات", "روباه",
    "سطح گروه", "پیام سنجاق",
    "تست دکمه", "دانلود عکس",
    "ثبت اصل", "اصلم",
})

_COMMAND_PREFIXES = (
    "ثبت اسم ", "شخصیت ", "فونت ", "جستجو ",
)

_MEDIA_PURGE_SELECTION_LABELS = frozenset({
    "فایل", "فایل ها", "فایلها", "گیف", "گیف ها", "گیفها",
    "موسیقی", "موسیقی ها", "موسیقیها", "موزیک", "موزیک ها",
    "رسانه", "رسانه ها", "رسانهها", "عکس و فیلم", "عکس و ویدیو",
    "لینک", "لینک ها", "لینکها", "لینک های گروه", "لینکهای گروه",
})
_MEDIA_PURGE_DIGITS = str.maketrans({
    **{chr(ord("۰") + i): str(i) for i in range(10)},
    **{chr(ord("٠") + i): str(i) for i in range(10)},
})


def _looks_like_media_purge_selection(raw):
    """فیلتر متنی ارزان تا پاسخ‌های منو فقط هنگام وجود گزینه claim شوند."""
    if raw in _MEDIA_PURGE_SELECTION_LABELS:
        return True
    value = raw.translate(_MEDIA_PURGE_DIGITS)
    if value in ("1", "2", "3", "4", "5"):
        return True
    return bool(value and value[0] in "12345" and len(value) > 1
                and value[1] in " -.)")

_LINK_MARKERS = (
    "http://", "https://", "www.", "t.me/", "telegram.me/",
    "splus.ir", "sapp.ir", "soroush.ir",
)


def normalize_dispatch_text(text):
    if not text:
        return ""
    value = str(text).replace("\u200c", " ").replace("\u200f", "").replace("\u200e", "")
    value = value.replace("ي", "ی").replace("ك", "ک")
    return " ".join(value.split())


def _is_active_group_panel_input(event):
    if event is None or getattr(event, "is_private", False):
        return False
    try:
        from handlers.group_panel_handler import is_awaiting
        return is_awaiting(
            getattr(event, "chat_id", None), _event_user_id(event)
        )
    except Exception:
        return False


def _is_active_member_rights_input(event):
    """گفت‌وگوی بازِ «اختیارات» روی خط admin می‌ماند (نه صف عادی)."""
    if event is None or getattr(event, "is_private", False):
        return False
    chat_id = getattr(event, "chat_id", None)
    user_id = _event_user_id(event)
    if chat_id is None or user_id is None:
        return False
    try:
        from handlers import member_rights_handler
        return member_rights_handler.is_awaiting(chat_id, user_id)
    except Exception:  # noqa: BLE001
        return False


def classify_priority(text, event=None):
    """Return ``(priority, kind)`` from text and O(1) active-flow state."""
    raw = normalize_dispatch_text(text)
    if not raw:
        if _is_active_group_panel_input(event) or _is_active_command_photo_input(event):
            return PRIORITY_ADMIN, LANE_ADMIN
        return PRIORITY_NORMAL, LANE_NORMAL
    if raw in _ADMIN_EXACT:
        return PRIORITY_ADMIN, LANE_ADMIN
    # ⚙️ «اختیارات» و ادامهٔ گفت‌وگویش (نامِ قابلیت / روشن / خاموش)
    if raw == "اختیارات" or raw.startswith("اختیارات "):
        return PRIORITY_ADMIN, LANE_ADMIN
    if _is_active_member_rights_input(event):
        return PRIORITY_ADMIN, LANE_ADMIN
    if _is_active_group_panel_input(event):
        return PRIORITY_ADMIN, LANE_ADMIN
    if raw.startswith(_ADMIN_PREFIXES):
        return PRIORITY_ADMIN, LANE_ADMIN
    if raw in _COMMAND_EXACT:
        return PRIORITY_COMMAND, LANE_COMMAND
    # پاسخِ منوی «پاکسازی رسانه» (عدد یا نام دسته) هم مثل فرمان ادمین
    # از صف عادی جدا می‌ماند؛ claims فقط state درون‌حافظه‌ای را می‌خواند.
    if event is not None and _looks_like_media_purge_selection(raw):
        try:
            from modules.media_purge import service as _media_purge
            if _media_purge.claims(
                getattr(event, "chat_id", None), _event_user_id(event), raw
            ):
                return PRIORITY_ADMIN, LANE_ADMIN
        except Exception:
            pass
    if raw in ("تغییر نام", "نام پیش فرض", "نام پیش‌فرض") or raw.startswith("تغییر نام "):
        return PRIORITY_COMMAND, LANE_COMMAND
    # Owner-configured commands not yet listed above must not fall into the
    # droppable normal/chat lane. The index is memory-only after startup.
    try:
        from handlers.command_photo_handler import photo_for
        if photo_for(raw) is not None:
            return PRIORITY_COMMAND, LANE_COMMAND
        from handlers.command_template_handler import has_template
        if has_template(raw):
            return PRIORITY_COMMAND, LANE_COMMAND
    except Exception:
        pass
    # فراخوانی مستقیم روباه نباید پشت موج پیام‌های عادی بماند.
    if raw.startswith(("روباه ", "روباه،", "روباه,", "ربات ", "ربات،", "ربات,")):
        return PRIORITY_COMMAND, LANE_COMMAND
    if raw.startswith(_COMMAND_PREFIXES_MANAGE):
        return PRIORITY_ADMIN, LANE_ADMIN
    if _is_active_special_username_input(event):
        return PRIORITY_ADMIN, LANE_ADMIN
    if _is_active_group_slowmode_input(event):
        return PRIORITY_ADMIN, LANE_ADMIN
    if _is_active_group_shutdown_input(event):
        return PRIORITY_ADMIN, LANE_ADMIN
    if _is_active_group_reopen_input(event):
        return PRIORITY_ADMIN, LANE_ADMIN
    if _is_active_group_admin_input(event):
        return PRIORITY_ADMIN, LANE_ADMIN
    if (_is_active_background_input(event) or _is_active_command_photo_input(event)
            or _is_active_reset_admin_input(event)):
        return PRIORITY_ADMIN, LANE_ADMIN
    if raw.startswith(_COMMAND_PREFIXES):
        return PRIORITY_COMMAND, LANE_COMMAND
    # پاسخ/ثبت‌نام داخل یک بازیِ در جریان (دادگاه روباه، بقا، زامبی، …) هم
    # روی خط «دستور» می‌رود. دلیل: صف عادیِ هر گروه می‌تواند پر/سرریز شود
    # و پیام کوتاه بازیکنِ عادی در لایهٔ هرزنگاری حذف می‌شد؛ نتیجه این بود
    # که بازی فقط برای مالک/ادمین کار می‌کرد.
    if raw in ("لری", "ترکی", "رپ", "عاشقانه", "بلوچی", "عربی", "کردی") and event is not None:
        try:
            from handlers.music_gallery_handler import is_pending
            if is_pending(getattr(event, "chat_id", None), _event_user_id(event)):
                return PRIORITY_COMMAND, LANE_COMMAND
        except Exception:
            pass
    if _is_active_game_answer(event):
        return PRIORITY_COMMAND, LANE_COMMAND
    return PRIORITY_NORMAL, LANE_NORMAL


# 🎮 دستورهای بازی/سرگرمی. فقط برای «اولویت ارسال زیر فشار» استفاده می‌شود؛
# مسیر و صفِ اجرای خودِ دستور هیچ تغییری نمی‌کند.
_GAME_EXACT = frozenset(normalize_dispatch_text(word) for word in (
    "لیست بازی", "لیست بازی ها", "لیست بازی‌ها", "بازی ها", "بازی‌ها",
    "جک", "دانستنی", "تیکه کلام", "تیکه‌کلام",
    "حدس ایموجی", "حدس جمله", "ساخت جمله", "معما", "حدس پرچم",
    "سرنخ", "سه سرنخ", "کلمه ناقص", "کلمه مرتبط",
    "مین یاب", "بهترین جواب", "نبرد", "بخند یا بباز", "بقا",
    "جعبه شانسی", "خون آشام", "خون‌آشام",
    "اسم فامیل", "اسم چین", "جدولستان", "پازل کلمه", "چهار گزینه ای",
    "جای خالی", "چیستان", "تصحیح کلمات",
    "کی بیشتر بلده", "دروغ یا حقیقت",
    "بمب سرعت", "بمب ساعتی", "بمب سرعت روباه",
    "کارگاه", "زامبی", "گروه آخرالزمان", "دادگاه", "دادگاه روباه",
    "مرکز فرماندهی", "مرکز فرماندهی روباه",
    # 🧠 ذهن خوان / 🔐 رمزنگار / 💛 قلبینو (همهٔ مراحل با ویرایشِ یک پیام)
    "ذهن خوان", "رمزنگار", "قلبینو",
    "شرکت", "جرعت", "جرات", "جرئت", "حقیقت", "حقیقت بگو",
))


def is_game_message(text, event=None):
    """True only for game/fun commands and answers inside a running game.

    Admin and management commands are never games, whatever the chat state.
    """
    raw = normalize_dispatch_text(text)
    if not raw:
        return False
    priority, kind = classify_priority(raw, event)
    if kind != LANE_COMMAND or priority != PRIORITY_COMMAND:
        return False
    if raw in _GAME_EXACT:
        return True
    if raw in _COMMAND_EXACT or raw.startswith(_COMMAND_PREFIXES):
        return False
    if raw.startswith(("روباه ", "روباه،", "روباه,", "ربات ", "ربات،", "ربات,")):
        return False
    return bool(_is_active_game_answer(event))


def _event_user_id(event):
    user_id = getattr(event, "sender_id", None)
    if user_id is None:
        sender = getattr(event, "sender", None)
        user_id = getattr(sender, "id", None)
    return user_id


def _is_active_special_username_input(event):
    """پاسخِ عددیِ منوی «یوزرنیم اختصاصی» روی خطِ admin می‌ماند."""
    if event is None or getattr(event, "is_private", False):
        return False
    chat_id = getattr(event, "chat_id", None)
    user_id = _event_user_id(event)
    if chat_id is None or user_id is None:
        return False
    try:
        from modules.manage_features import special_username_commands

        return special_username_commands.is_awaiting(chat_id, user_id)
    except Exception:  # noqa: BLE001
        return False


def _is_active_group_slowmode_input(event):
    """پاسخِ عددیِ منوی «محدودیت پیام گروه» روی خطِ admin می‌ماند."""
    if event is None or getattr(event, "is_private", False):
        return False
    chat_id = getattr(event, "chat_id", None)
    user_id = _event_user_id(event)
    if chat_id is None or user_id is None:
        return False
    try:
        from modules.manage_features import group_slowmode_commands

        return group_slowmode_commands.is_awaiting(chat_id, user_id)
    except Exception:  # noqa: BLE001
        return False


def _is_active_group_shutdown_input(event):
    """آیا مدیر مجاز در حال وارد کردن مدت زمان برای «خاموشی گروه» است؟ (O(1) بدون I/O)"""
    if event is None or getattr(event, "is_private", False):
        return False
    chat_id = getattr(event, "chat_id", None)
    user_id = _event_user_id(event)
    if chat_id is None or user_id is None:
        return False
    try:
        from modules.manage_features import group_shutdown_commands

        return group_shutdown_commands.is_awaiting(chat_id, user_id)
    except Exception:
        return False


def _is_active_group_reopen_input(event):
    """آیا مدیر مجاز در حال وارد کردن مدت زمان برای «بازگشایی گروه» است؟ (O(1))"""
    if event is None or getattr(event, "is_private", False):
        return False
    chat_id = getattr(event, "chat_id", None)
    user_id = _event_user_id(event)
    if chat_id is None or user_id is None:
        return False
    try:
        from modules.manage_features import group_reopen_commands

        return group_reopen_commands.is_awaiting(chat_id, user_id)
    except Exception:  # noqa: BLE001
        return False


def _is_active_group_admin_input(event):
    """Keep a registered owner's pending title/rights on the admin lane."""
    if event is None or getattr(event, "is_private", False):
        return False
    chat_id = getattr(event, "chat_id", None)
    user_id = _event_user_id(event)
    if chat_id is None or user_id is None:
        return False
    try:
        from handlers import group_admin_handler
        return group_admin_handler.is_awaiting(chat_id, user_id)
    except Exception:
        return False


def _is_active_command_photo_input(event):
    """Pending owner photo goes to the admin lane, even without a caption."""
    if event is None or getattr(event, "is_private", False):
        return False
    try:
        from handlers import command_photo_handler
        return command_photo_handler.is_awaiting(
            getattr(event, "chat_id", None), _event_user_id(event))
    except Exception:
        return False


def _is_active_reset_admin_input(event):
    """Keep the registered owner's text selections on the admin lane."""
    if event is None or getattr(event, "is_private", False):
        return False
    try:
        from handlers import reset_registered_admins
        return reset_registered_admins.is_awaiting(
            getattr(event, "chat_id", None), _event_user_id(event))
    except Exception:
        return False


def _is_active_background_input(event):
    """The global owner's pending photo must not be lost on the normal lane."""
    if event is None or getattr(event, "is_private", False):
        return False
    try:
        from handlers import background_handler
        return background_handler.is_awaiting(
            getattr(event, "chat_id", None), _event_user_id(event))
    except Exception:
        return False


def _is_active_game_answer(event):
    """آیا این پیام، پیام یک بازیِ در جریان در همان گروه است؟

    برای دادگاه روباه دقیق‌تر عمل می‌کند: فقط پنج بازیکن همان پرونده
    (یا زمان ثبت‌نام، همهٔ اعضا) پاسخ بازی محسوب می‌شوند؛ بقیهٔ اعضای گروه
    مسیر عادی moderation خودشان را دارند.
    """
    chat_id = getattr(event, "chat_id", None)
    if chat_id is None or getattr(event, "is_private", False):
        return False
    # Dedicated per-user games must reach the command lane even when no
    # group-wide Fox game exists; otherwise normal spam traffic can drop
    # their 30-second answers before the game handler sees them.
    user_id = _event_user_id(event)
    if user_id is not None:
        try:
            from modules.three_guess_games import game as _three
            if _three.active(chat_id, user_id):
                return True
        except Exception:
            pass
    # 🧠 ذهن خوان / 🔐 رمزنگار / 💛 قلبینو هم مثلِ بازی‌های کاربرمحورِ دیگر
    # باید پاسخ‌شان به خطِ «دستور» برسد؛ وگرنه در سکوتِ گروه گم می‌شود.
    if user_id is not None:
        try:
            from handlers import edited_games_router as _edited_games
            if _edited_games.answers_for(chat_id, user_id):
                return True
        except Exception:
            pass
    try:
        from handlers.fox_games_router import any_active
        if not any_active(chat_id):
            return False
    except Exception:
        return False
    user_id = _event_user_id(event)
    # 🦊 «مرکز فرماندهی روباه»: فقط متن‌های خود بازی (ثبت‌نام/خرید/حمله/دفاع)
    # برای شرکت‌کننده‌های همان مسابقه روی خط «دستور» می‌روند. پیام دیگرِ همان
    # کاربر همان مسیر عادی moderation خودش را دارد.
    try:
        from handlers import fox_command_router as _fox_command
        raw = ""
        message = getattr(event, "message", None)
        if message is not None:
            raw = getattr(message, "message", None) or getattr(message, "caption", None) or ""
        if _fox_command.bypass(chat_id, user_id, raw):
            return True
    except Exception:
        pass
    try:
        from modules.court_game import game as court_game
        session = court_game.session_of(chat_id)
    except Exception:
        session = None
    if session:
        players = session.get("players") or []
        if not players or session.get("phase") == court_game.PHASE_JOINING:
            return True
        if user_id is None:
            return False
        return any(int(row.get("user_id") or 0) == int(user_id)
                   for row in players)
    return True


def lane_for(priority, kind=None):
    if kind == LANE_ADMIN or int(priority) <= PRIORITY_ADMIN:
        return LANE_ADMIN
    if kind == LANE_COMMAND or int(priority) == PRIORITY_COMMAND:
        return LANE_COMMAND
    return LANE_NORMAL


def looks_like_link(text):
    value = str(text or "").lower()
    if any(marker in value for marker in _LINK_MARKERS):
        return True
    return any(ext in value for ext in (".com/", ".ir/", ".net/", ".org/"))


def _message_bits(event):
    message = getattr(event, "message", None)
    chat_id = getattr(event, "chat_id", None)
    message_id = getattr(message, "id", None) if message is not None else None
    text = ""
    if message is not None:
        text = getattr(message, "message", None) or getattr(message, "caption", None) or ""
    user_id = getattr(event, "sender_id", None)
    if user_id is None:
        sender = getattr(event, "sender", None)
        user_id = getattr(sender, "id", None)
    return chat_id, message_id, user_id, text


class GroupDispatcher:
    """Independent admin / command / normal workers per chat."""

    # Do not park a ready job behind another lane of the same chat.
    # Admin / command / normal already have separate workers; extra
    # yield only added queue_wait after Soroush had already answered.
    HIGHER_LANE_WAIT_SECONDS = 0.0

    def __init__(self, *, max_pending_normal=None, logger=None,
                 normal_concurrency=None, debug_timing=False,
                 job_timeout_seconds=None):
        if max_pending_normal is None:
            max_pending_normal = os.getenv("BOT_MAX_PENDING_NORMAL", "120")
        self.max_pending_normal = max(20, min(500, int(max_pending_normal)))
        if normal_concurrency is None:
            normal_concurrency = os.getenv(
                "BOT_NORMAL_WORKERS_PER_CHAT", "6"
            )
        try:
            self.normal_concurrency = min(
                8, max(1, int(normal_concurrency))
            )
        except (TypeError, ValueError):
            self.normal_concurrency = 6
        if job_timeout_seconds is None:
            try:
                job_timeout_seconds = float(
                    os.getenv("BOT_DISPATCH_JOB_TIMEOUT_S", "90")
                )
            except (TypeError, ValueError):
                job_timeout_seconds = 90.0
        try:
            self.job_timeout_seconds = max(
                0.0, min(600.0, float(job_timeout_seconds))
            )
        except (TypeError, ValueError):
            self.job_timeout_seconds = 90.0
        self.logger = logger
        # 📝 در حالت عادی فقط موارد به‌شدت کند ثبت می‌شوند تا نوشتن مکرر
        # روی دیسک، خودش عامل کندی نشود؛ در حالت debug (کلید
        # debug_message_pipeline در config) همان آستانه‌های قبلی کامل
        # ثبت می‌شوند. هیچ تغییری در منطق صف‌ها ایجاد نشده است.
        self.debug_timing = bool(debug_timing)
        self._queues = {}
        # key -> list[Task]  (normal lane may have up to normal_concurrency workers)
        self._workers = {}
        self._normal_pending = {}
        self._busy = set()
        self._busy_counts = {}
        self._seq = 0
        self._closed = False
        self.stats = {
            "submitted": 0,
            "admin": 0,
            "command": 0,
            "normal": 0,
            "dropped": 0,
            "processed": 0,
            "failed": 0,
            "timed_out": 0,
        }

    def pending_normal(self, chat_id):
        return int(self._normal_pending.get(_chat_key(chat_id), 0))

    def queue_size(self, chat_id):
        total = 0
        key = _chat_key(chat_id)
        for (stored_chat, _lane), queue in self._queues.items():
            if stored_chat == key:
                total += queue.qsize()
        return total

    def worker_count(self):
        return sum(
            sum(1 for t in lst if t is not None and not t.done())
            for lst in self._workers.values()
        )

    def _lane_key(self, chat_id, lane):
        return (_chat_key(chat_id), lane)

    def _desired_concurrency(self, lane):
        if lane == LANE_NORMAL:
            return self.normal_concurrency
        return 1

    def _alive_workers(self, key):
        lst = self._workers.get(key)
        if not lst:
            return []
        return [t for t in lst if t is not None and not t.done()]

    def submit(self, chat_id, factory, *, priority=PRIORITY_NORMAL, kind="normal",
               on_overflow=None):
        """Enqueue ``factory()`` on the matching lane.  Never awaits."""
        if self._closed:
            return False
        if chat_id is None:
            chat_id = 0
        lane = lane_for(priority, kind)
        # A >100-user server cleanup owns this group's command lanes.
        # Drop at enqueue time so queued commands cannot execute after the
        # operation ends. Keep normal moderation and other groups running.
        if lane != LANE_NORMAL:
            from modules.server_removed_test import locked as _removed_locked
            if _removed_locked(chat_id):
                return False
        if lane == LANE_NORMAL:
            if self._normal_pending.get(_chat_key(chat_id), 0) >= self.max_pending_normal:
                self.stats["dropped"] += 1
                try:
                    from modules.observability import MetricsCollector
                    MetricsCollector.get_instance().record_overflow("group_dispatcher", chat_id)
                except Exception:
                    pass
                if self.logger is not None:
                    self.logger.log_info(
                        "GROUP DISPATCH OVERFLOW "
                        f"chat_id={chat_id} pending={self._normal_pending.get(_chat_key(chat_id), 0)}"
                    )
                if on_overflow is not None:
                    try:
                        on_overflow()
                    except Exception as error:
                        if self.logger is not None:
                            self.logger.log_error(
                                f"GROUP DISPATCH OVERFLOW CALLBACK FAILED "
                                f"chat_id={chat_id} error={error!r}"
                            )
                return False

        key = self._lane_key(chat_id, lane)
        queue = self._queues.get(key)
        if queue is None:
            queue = asyncio.PriorityQueue()
            self._queues[key] = queue
        self._seq += 1
        queue.put_nowait(
            (int(priority), self._seq, kind or lane, factory, time.perf_counter())
        )
        self.stats["submitted"] += 1
        if lane == LANE_ADMIN:
            self.stats["admin"] += 1
        elif lane == LANE_COMMAND:
            self.stats["command"] += 1
        else:
            self._normal_pending[_chat_key(chat_id)] = self._normal_pending.get(_chat_key(chat_id), 0) + 1
            self.stats["normal"] += 1

        # Ensure enough workers for this lane (normal: up to normal_concurrency)
        workers = self._workers.get(key)
        if workers is None:
            workers = []
            self._workers[key] = workers
        # Prune done workers
        workers[:] = [t for t in workers if not t.done()]
        desired = self._desired_concurrency(lane)
        alive = len(workers)
        # Spawn if we have fewer than desired and queue has work.
        # For normal lane this scales quickly under burst (15 messages → 3 workers).
        if alive < desired:
            # For normal, spawn one per submit until desired is reached;
            # for admin/command, spawn only if none alive.
            # Also, if queue depth exceeds alive, we may need more.
            needed = desired - alive
            # If queue is deep, spawn up to needed at once (not just 1)
            # but cap to 1 per submit to avoid thundering herd on first burst.
            # We spawn 1 per submit which converges in 3 submits for normal.
            workers.append(asyncio.create_task(
                self._worker(chat_id, lane, queue)
            ))
            # If the burst enqueued 15 at once before any worker started,
            # the first worker will see a deep queue; it could still benefit
            # from extra workers, but the next submits will spawn them.
            # To handle a single bulk submit, check depth:
            if lane == LANE_NORMAL and queue.qsize() > len(workers) * 2 and len(workers) < desired:
                # Queue is still deep after spawning one, spawn one more immediately
                # (up to desired). This handles the case where 15 were enqueued
                # with a single submit loop that reuses same event loop tick.
                while len(workers) < desired and queue.qsize() > len(workers):
                    workers.append(asyncio.create_task(
                        self._worker(chat_id, lane, queue)
                    ))
        elif not workers:
            workers.append(asyncio.create_task(
                self._worker(chat_id, lane, queue)
            ))
        return True

    async def _worker(self, chat_id, lane, queue):
        if self.logger is not None:
            self.logger.log_info(
                f"GROUP DISPATCH WORKER START chat_id={chat_id} lane={lane}"
            )
        key = self._lane_key(chat_id, lane)
        try:
            while True:
                try:
                    item = await queue.get()
                except asyncio.CancelledError:
                    raise
                if len(item) == 5:
                    priority, _seq, kind, factory, enqueued_at = item
                else:
                    priority, _seq, kind, factory = item
                    enqueued_at = time.perf_counter()
                if lane == LANE_NORMAL:
                    current = self._normal_pending.get(_chat_key(chat_id), 1)
                    self._normal_pending[_chat_key(chat_id)] = max(0, current - 1)
                yield_ms = await self._yield_to_higher_lanes(chat_id, lane)
                started = time.perf_counter()
                queue_wait_ms = (started - enqueued_at) * 1000
                try:
                    from modules.observability import MetricsCollector
                    MetricsCollector.get_instance().record_queue_wait(f"dispatcher_{lane}", queue_wait_ms)
                except Exception:
                    pass
                # Track busy counts for accurate _lane_busy with concurrency
                self._busy.add(key)
                self._busy_counts[key] = self._busy_counts.get(key, 0) + 1
                # Mark that we are inside a GroupDispatcher worker so that
                # outgoing_sender can enqueue send_message/reply instead of awaiting RPC.
                # Store the priority (0=admin,1=command,2=normal) so outgoing_sender
                # can give admin/command the highest send priority.
                _dispatch_token = None
                if _HAS_OUTGOING:
                    # priority is already defined in this loop's item
                    _dispatch_token = DISPATCH_ACTIVE_VAR.set(int(priority))
                try:
                    result = factory() if factory is not None else None
                    if inspect.isawaitable(result):
                        if self.job_timeout_seconds > 0.0:
                            # A single stuck handler must not occupy the only
                            # admin/command worker in this group forever.
                            # wait_for cancels the child coroutine and this
                            # worker continues with the next queued job.
                            await asyncio.wait_for(
                                result, timeout=self.job_timeout_seconds
                            )
                        else:
                            await result
                    self.stats["processed"] += 1
                except asyncio.CancelledError:
                    raise
                except asyncio.TimeoutError:
                    self.stats["timed_out"] += 1
                    if self.logger is not None:
                        self.logger.log_error(
                            "GROUP DISPATCH JOB TIMEOUT "
                            f"chat_id={chat_id} lane={lane} kind={kind} "
                            f"timeout_s={self.job_timeout_seconds:g}"
                        )
                except Exception as error:
                    self.stats["failed"] += 1
                    if self.logger is not None:
                        self.logger.log_error(
                            "GROUP DISPATCH JOB FAILED "
                            f"chat_id={chat_id} lane={lane} kind={kind} error={error!r}"
                        )
                finally:
                    if _HAS_OUTGOING and _dispatch_token is not None:
                        try:
                            DISPATCH_ACTIVE_VAR.reset(_dispatch_token)
                        except Exception:
                            pass
                    cnt = self._busy_counts.get(key, 1) - 1
                    if cnt <= 0:
                        self._busy_counts.pop(key, None)
                        self._busy.discard(key)
                    else:
                        self._busy_counts[key] = cnt
                    queue.task_done()
                    if self.logger is not None:
                        elapsed_ms = (time.perf_counter() - started) * 1000
                        if self.debug_timing:
                            queue_wait_threshold = 50.0
                            handler_threshold = 100.0
                        else:
                            # Production timing is reported by the silent
                            # aggregate monitor; terminal timing logs are debug-only.
                            queue_wait_threshold = float("inf")
                            handler_threshold = float("inf")
                        if queue_wait_ms >= queue_wait_threshold:
                            self.logger.log_info(
                                "QUEUE WAIT TIME "
                                f"chat_id={chat_id} lane={lane} kind={kind} "
                                f"queue_wait_ms={queue_wait_ms:.1f} "
                                f"yield_ms={yield_ms:.1f}"
                            )
                        if elapsed_ms >= handler_threshold or (
                            self.debug_timing and lane != LANE_NORMAL
                        ):
                            self.logger.log_info(
                                "HANDLER TIME "
                                f"chat_id={chat_id} lane={lane} kind={kind} "
                                f"handler_ms={elapsed_ms:.1f}"
                            )
                            self.logger.log_info(
                                "GROUP DISPATCH JOB "
                                f"chat_id={chat_id} lane={lane} kind={kind} "
                                f"priority={priority} ms={elapsed_ms:.1f}"
                            )
                if queue.empty():
                    # Give a tiny window for a burst that is still being
                    # enqueued in this same tick.  Without this, a 15-message
                    # burst enqueued in a tight loop would be seen as empty
                    # by the first worker after its first item, causing it to
                    # exit before the remaining 14 are drained by the extra
                    # workers (which would then also exit early).
                    await asyncio.sleep(0)
                    if queue.empty():
                        return
        finally:
            # Remove this worker from the list
            lst = self._workers.get(key)
            if lst is not None:
                try:
                    cur_task = asyncio.current_task()
                except RuntimeError:
                    cur_task = None
                if cur_task is not None:
                    try:
                        lst.remove(cur_task)
                    except ValueError:
                        pass
                if not lst:
                    self._workers.pop(key, None)
                    # Only pop queue if truly empty (another worker may have just enqueued)
                    if queue.empty():
                        self._queues.pop(key, None)
                        if lane == LANE_NORMAL:
                            self._normal_pending.pop(_chat_key(chat_id), None)
                    elif not self._closed:
                        # Queue still has items: respawn worker immediately
                        try:
                            loop = asyncio.get_running_loop()
                            if loop.is_running():
                                self._workers[key] = [loop.create_task(
                                    self._worker(chat_id, lane, queue)
                                )]
                        except RuntimeError:
                            pass
            self._busy.discard(key)
            self._busy_counts.pop(key, None)
            # 🧮 شمارندهٔ «صفِ پر» باید هرگز از واقعیت جدا نشود. قبلاً فقط
            # وقتی صفر می‌شد که همان لحظه صف خالی باشد؛ اگر worker در
            # مسیرِ استثنا/کنسل بیرون می‌آمد، عدد تا ابد بزرگ می‌ماند و
            # دروازهٔ «صف شلوغ است» برای همان یک گروه همیشه فعال می‌شد
            # (پاسخ‌ها بی‌صدا حذف می‌شدند و بقیهٔ گروه‌ها سالم بودند).
            if lane == LANE_NORMAL:
                _pending_key = _chat_key(chat_id)
                _queued_now = 0
                _lane_queue = self._queues.get(self._lane_key(chat_id, lane))
                if _lane_queue is not None:
                    _queued_now = _lane_queue.qsize()
                if _queued_now <= 0:
                    self._normal_pending.pop(_pending_key, None)
                else:
                    self._normal_pending[_pending_key] = _queued_now

    def _lane_busy(self, chat_id, lane):
        key = self._lane_key(chat_id, lane)
        if key in self._busy:
            return True
        queue = self._queues.get(key)
        return bool(queue is not None and queue.qsize() > 0)

    async def _yield_to_higher_lanes(self, chat_id, lane):
        """Kept for log compatibility. Never sleeps; workers stay independent."""
        return 0.0

    async def join(self, timeout=None):
        """Wait until every queued job has finished (tests / shutdown)."""
        async def _wait():
            while True:
                queues = [queue for queue in self._queues.values() if queue.qsize()]
                workers = []
                for lst in self._workers.values():
                    workers.extend([t for t in lst if not t.done()])
                if not queues and not workers:
                    return
                for queue in list(self._queues.values()):
                    await queue.join()
                if workers:
                    await asyncio.gather(*workers, return_exceptions=True)
                await asyncio.sleep(0)

        if timeout is None:
            await _wait()
            return True
        try:
            await asyncio.wait_for(_wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def close(self):
        self._closed = True
        workers = []
        for lst in self._workers.values():
            workers.extend(lst)
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        self._workers.clear()
        self._queues.clear()
        self._normal_pending.clear()
        self._busy.clear()
        self._busy_counts.clear()

    def reset_for_tests(self):
        self._queues.clear()
        self._workers.clear()
        self._normal_pending.clear()
        self._busy.clear()
        self._busy_counts.clear()
        self._seq = 0
        self._closed = False
        for key in self.stats:
            self.stats[key] = 0
