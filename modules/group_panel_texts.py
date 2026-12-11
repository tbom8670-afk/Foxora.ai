# -*- coding: utf-8 -*-
"""Screenshot-style text for the registered-owner group panel."""
from __future__ import annotations

try:
    from splusthon.tl.types import MessageEntityBlockquote, MessageEntityBold
except ImportError:
    MessageEntityBlockquote = MessageEntityBold = None


def _u16(text):
    return len(text.encode("utf-16-le")) // 2


class _Builder:
    def __init__(self):
        self.parts = []
        self.entities = []

    def add(self, text, *, bold=False, quote=False):
        offset = _u16("".join(self.parts))
        self.parts.append(text)
        length = _u16(text)
        if length and bold and MessageEntityBold is not None:
            self.entities.append(MessageEntityBold(offset=offset, length=length))
        if length and quote and MessageEntityBlockquote is not None:
            self.entities.append(MessageEntityBlockquote(offset=offset, length=length))
        return self

    def done(self):
        return "".join(self.parts), self.entities


def menu():
    b = _Builder()
    b.add("🦊 | Foxora.ai\n", bold=True)
    b.add("پنل مدیریت گروه", bold=True, quote=True)
    b.add("\n\n")
    rows = (
        "ویرایش بیوگرافی «1»",
        "تغییر نام گروه «2»",
        "افزودن ادمین جدید «3»",
        "تغییر عکس گروه «4»",
        "روشن / خاموش نمایش اعضا «5»",
        "روشن / خاموش واکنش‌ها «6»",
        "اخراج کردن یک کاربر «7»",
        "ارسال یا تغییر لینک گروه «8»",
        "تغییر اختیارات گروه «9»",
    )
    for index, row in enumerate(rows):
        b.add("▫️ " + row, bold=True)
        if index != len(rows) - 1:
            b.add("\n")
    b.add("\n\n━━━━━━━━━━━━━━━━━━\n", bold=True)
    b.add("🔎 یک گزینه از 1 تا 9 را انتخاب کنید", bold=True)
    b.add("\n━━━━━━━━━━━━━━━━━━", bold=True)
    return b.done()


# User-facing state means allowed (not banned). The API flag list is provided
# separately so the handler can edit only the selected restriction(s).
RIGHTS_ROWS = (
    ("ارسال پیام متنی", ("send_messages", "send_plain")),
    ("ارسال رسانه", ("send_media",)),
    ("عکس ها", ("send_photos",)),
    ("ویدیو ها", ("send_videos",)),
    ("استیکر و گیف ها", ("send_stickers", "send_gifs")),
    ("موزیک ها", ("send_audios",)),
    ("فایل ها", ("send_docs",)),
    ("پیام های صوتی", ("send_voices",)),
    ("پیام های ویدیویی", ("send_roundvideos",)),
    ("ارسال لینک", ("embed_links",)),
    ("افزودن اعضا", ("invite_users",)),
    ("سنجاق کردن پیام ها", ("pin_messages",)),
    ("تغییر اطلاعات گروه", ("change_info",)),
)


def rights_board(settings):
    b = _Builder()
    b.add("⚙️ : تغییر اختیارات گروه", bold=True)
    b.add("\n\n")
    b.add("برای تغییر هر مورد، نام آن را همراه «روشن» یا «خاموش» بفرستید.", bold=True)
    b.add("\n\n")
    for index, (label, flags) in enumerate(RIGHTS_ROWS):
        enabled = all(bool(settings.get(flag, True)) for flag in flags)
        state = "روشن" if enabled else "خاموش"
        b.add(f"▫️ {label} / {state}", bold=True)
        if index != len(RIGHTS_ROWS) - 1:
            b.add("\n")
    b.add("\n\nمثال: تغییر اطلاعات گروه خاموش", bold=True)
    b.add("\nبرای برگشت به منو: «پنل گروه»؛ برای لغو: «انصراف پنل»", bold=True)
    return b.done()


def action_prompt(option):
    prompts = {
        1: "📚 بیوگرافی یا توضیحات جدید گروه را بفرستید. برای پاک‌کردن، «پاک کردن» را بفرستید.",
        2: "📖 نام جدید گروه را بفرستید.",
        4: "🖼 عکس تازه را همین‌جا به‌صورت عکس یا فایل تصویری بفرستید.",
    }
    text = prompts.get(option, "")
    return (text, [MessageEntityBold(offset=0, length=_u16(text))]
            if text and MessageEntityBold is not None else [])


def choice_prompt(option):
    if option == 5:
        title = "🔷 نمایش اعضا؛ روشن یعنی فهرست اعضا فقط برای مدیران قابل مشاهده باشد"
    elif option == 6:
        title = "⬛ واکنش‌های گروه را انتخاب کنید"
    else:
        title = "🔗 لینک گروه را انتخاب کنید"
    if option == 8:
        rows = ("1 - دریافت لینک فعال", "2 - ساخت لینک جدید و جایگزینی لینک اصلی")
    else:
        rows = ("1 - روشن", "2 - خاموش")
    text = title + "\n\n" + "\n".join(rows)
    return (text, [MessageEntityBold(offset=0, length=_u16(text))]
            if MessageEntityBold is not None else [])


def unavailable(option):
    text = "ℹ️ این گزینه در نسخهٔ فعلی پشتیبانی نمی‌شود؛ تغییری انجام نشد."
    return (text, [MessageEntityBold(offset=0, length=_u16(text))]
            if MessageEntityBold is not None else [])


def result(text):
    return (text, [MessageEntityBold(offset=0, length=_u16(text))]
            if MessageEntityBold is not None else [])


def invite_link(link, *, replaced=False):
    heading = "✅ لینک جدید گروه (لینک اصلی قبلی جایگزین شد):\n" if replaced \
        else "🔗 لینک فعال گروه:\n"
    b = _Builder()
    b.add(heading, bold=True)
    b.add(str(link), quote=True, bold=True)
    return b.done()
