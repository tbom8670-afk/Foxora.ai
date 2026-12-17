# -*- coding: utf-8 -*-
"""تست‌های قالب‌های «اختیارات کاربر» و «رسانه ها».

اجرا:
    python -m pytest -q tests_member_rights_texts.py
یا بدون pytest:
    python tests_member_rights_texts.py
"""
from __future__ import annotations

import datetime as dt
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from modules import member_rights_texts as T


# ----------------------------- ابزار تست -----------------------------
def _segments(text: str):
    """[(utf16_start, utf16_end, line_text), ...] برای هر خط."""
    result = []
    position = 0
    for line in text.split("\n"):
        length = len(line.encode("utf-16-le")) // 2
        result.append((position, position + length, line))
        position += length + 1
    return result


def _whole_line_entities(text, entities, cls_name):
    """آفست‌های entityهایی که کل یک خط را پوشش می‌دهند → مجموعهٔ ایندکس خط."""
    covered = set()
    for entity in entities:
        if type(entity).__name__ != cls_name:
            continue
        for index, (start, end, line) in enumerate(_segments(text)):
            if start == entity.offset and end - start == entity.length and line:
                covered.add(index)
    return covered


def _entity_inside_text(text, entity) -> bool:
    return 0 <= entity.offset and entity.offset + entity.length <= len(
        text.encode("utf-16-le")) // 2 and entity.length > 0


def _slice_u16(text, offset, length):
    units = text.encode("utf-16-le")
    return units[offset * 2:(offset + length) * 2].decode("utf-16-le")


ALLOWED_ALL_ON = {flag: True for flag in T.BANNED_RIGHT_FLAGS}
ALLOWED_MEDIA_OFF = dict(ALLOWED_ALL_ON, send_photos=False, send_videos=False, send_docs=False,
                         send_audios=False, send_voices=False, send_roundvideos=False)


# ----------------------------- پنل رسانه -----------------------------
def test_media_panel_structure():
    text, entities = T.media_panel(ALLOWED_ALL_ON)
    lines = text.split("\n")

    assert lines[0] == "رسانه ها"
    assert lines[1] == ""
    assert lines[-1] == "مثال « ارسال لینک خاموش »"
    assert lines[-2] == "⚠️ برای تغییر هرکدام به این صورت دستور رو بفرستید"

    separator = ("- " * T.SEPARATOR_DASHES).rstrip()
    # ۹ ردیف + ۸ جداکننده
    assert lines.count(separator) == len(T.MEDIA_PANEL_ROWS) - 1

    for label, _flags in T.MEDIA_PANEL_ROWS:
        assert any(line.startswith(label) for line in lines), label

    # همهٔ entityها داخل متن‌اند
    assert all(_entity_inside_text(text, e) for e in entities)


def test_media_panel_states_follow_flags():
    text_on, _ = T.media_panel(ALLOWED_ALL_ON)
    assert "عکس ها" in text_on
    assert T.MARK_OFF not in text_on  # همه روشن → هیچ مربع سیاهی نیست
    assert T.STATE_OFF not in [l.split()[-1] for l in text_on.split("\n") if l]
    assert text_on.count(T.MARK_ON) == len(T.MEDIA_PANEL_ROWS)

    text_off, _ = T.media_panel(ALLOWED_MEDIA_OFF)
    photo_line = next(l for l in text_off.split("\n") if l.startswith("عکس ها"))
    assert T.MARK_OFF in photo_line and T.STATE_OFF in photo_line
    poll_line = next(l for l in text_off.split("\n") if l.startswith("نظرسنجی ها."))
    assert T.MARK_ON in poll_line and T.STATE_ON in poll_line

    # ردیفِ روشن حتی وقتی همه‌چیز بسته است نباید «خاموش» بگیرد
    assert text_off.count(T.MARK_OFF) == 6
    assert text_off.count(T.MARK_ON) == 3


def test_media_panel_bold_and_quote_cover():
    text, entities = T.media_panel(ALLOWED_ALL_ON)
    lines = text.split("\n")
    bold = _whole_line_entities(text, entities, "MessageEntityBold")
    quoted = [e for e in entities if type(e).__name__ == "MessageEntityBlockquote"]

    separator = ("- " * T.SEPARATOR_DASHES).rstrip()
    for index, line in enumerate(lines):
        if not line or line == separator:
            assert index not in bold
            continue
        assert index in bold, f"خط bold نشده: {line!r}"

    # دو بلوک نقل‌قول: تیتر و راهنمای پایانی (دو خط چسبیده = یک entity)
    assert len(quoted) == 2
    assert _slice_u16(text, quoted[0].offset, quoted[0].length) == "رسانه ها"
    tail = _slice_u16(text, quoted[1].offset, quoted[1].length)
    assert tail.startswith("⚠️ برای تغییر هرکدام")
    assert tail.endswith("»")


def test_media_panel_single_blank_line_between_blocks():
    text, _ = T.media_panel(ALLOWED_ALL_ON)
    lines = text.split("\n")
    assert lines[1] == ""      # تیتر | یک اینتر
    assert lines[-3] == ""     # آخرین ردیف | یک اینتر | بلوک راهنما
    assert lines[-2].startswith("⚠️")
    assert "\n\n\n" not in text


# ----------------------------- پنل کاربر -----------------------------
def test_user_panel_structure_and_thin_lines():
    allowed = dict(ALLOWED_ALL_ON, invite_users=False, pin_messages=False, change_info=False)
    text, entities = T.user_panel("Ali", "آخرین بازدید به تازگی", allowed)
    lines = text.split("\n")

    assert lines[0] == "کاربر : Ali"
    assert lines[1] == "آخرین بازدید به تازگی"
    assert lines[2] == ""
    assert lines[3] == T.HEADER_ASK
    assert lines[4] == ""
    assert lines[5].startswith("ارسال پیام")
    assert lines[9].startswith("تغییر اطلاعات گروه.")
    assert lines[10] == ""
    assert lines[11] == "مدت زمان"
    assert lines[12] == "همیشه"
    assert lines[13] == ""
    assert lines[14] == "⚠️ برای تغییر هرکدام فقط اسم قابلیت رو بفرستید"
    assert lines[15] == "برای مثال « افزودن اعضا »"
    assert "\n\n\n" not in text

    bold = _whole_line_entities(text, entities, "MessageEntityBold")
    assert 1 not in bold          # «آخرین بازدید …» نازک است
    assert 12 not in bold         # «همیشه» نازک است
    for index in (0, 3, 5, 6, 7, 8, 9, 11, 14, 15):
        assert index in bold, index


def test_user_panel_states_and_media_counter():
    allowed = dict(ALLOWED_ALL_ON, invite_users=False, pin_messages=False, change_info=False)
    text, _ = T.user_panel("Ali", "آخرین بازدید به تازگی", allowed)
    lines = [line for line in text.split("\n") if line]

    def row(label):
        return next(line for line in lines if line.startswith(label))

    assert T.STATE_ON in row("ارسال پیام")
    assert "۸/۸" in row("ارسال رسانه.")               # همهٔ رسانه‌ها مجاز
    assert T.STATE_OFF in row("افزودن اعضا")
    assert T.STATE_OFF in row("سنجاق کردن پیام ها.")
    assert T.STATE_OFF in row("تغییر اطلاعات گروه.")

    text_one, _ = T.user_panel("Ali", "x", ALLOWED_MEDIA_OFF)
    assert "۲/۸" in text_one                       # استیکر/گیف و نظرسنجی باز مانده‌اند

    closed = dict(ALLOWED_ALL_ON, **{flag: False for _label, flags in T.MEDIA_ROWS
                                     for flag in flags})
    text_zero, _ = T.user_panel("Ali", "x", closed)
    zero_row = next(line for line in text_zero.split("\n") if line.startswith("ارسال رسانه."))
    assert "۰/۸" in zero_row
    assert T.MARK_COUNT in zero_row and T.MARK_OFF not in zero_row


def test_user_panel_quotes():
    text, entities = T.user_panel("Ali", "آخرین بازدید به تازگی", ALLOWED_ALL_ON)
    quoted = [e for e in entities if type(e).__name__ == "MessageEntityBlockquote"]
    assert len(quoted) == 3  # تیتر، ردیف‌ها، مدت زمان (بلوک پایانی نقل‌قول نیست)
    header = _slice_u16(text, quoted[0].offset, quoted[0].length)
    assert header == "کاربر : Ali\nآخرین بازدید به تازگی"
    rows = _slice_u16(text, quoted[1].offset, quoted[1].length)
    assert rows.startswith("ارسال پیام") and "تغییر اطلاعات گروه." in rows
    duration = _slice_u16(text, quoted[2].offset, quoted[2].length)
    assert duration == "مدت زمان\nهمیشه"


def test_user_panel_name_is_display_name_only():
    text, _ = T.user_panel("Ali", "آخرین بازدید دیروز", ALLOWED_ALL_ON)
    assert text.split("\n")[0] == "کاربر : Ali"
    assert "@" not in text.split("\n")[0]


# ----------------------------- پیام راهنمای خاموش/روشن -----------------------------
def test_toggle_prompt_text():
    text, entities = T.toggle_prompt("افزودن اعضا", False)
    lines = text.split("\n")
    assert lines[0] == "افزودن اعضا در حال حاضر برای این کاربر خاموشه"
    assert lines[1] == "برای روشن شدن بنویسید « افزودن اعضا روشن »"
    assert all(type(e).__name__ == "MessageEntityBold" or
               type(e).__name__ == "MessageEntityBlockquote" for e in entities)

    text_on, _ = T.toggle_prompt("افزودن اعضا", True)
    assert text_on.split("\n")[0] == "افزودن اعضا در حال حاضر برای این کاربر روشنه"
    assert text_on.split("\n")[1] == "برای خاموش شدن بنویسید « افزودن اعضا خاموش »"


# ----------------------------- آخرین بازدید / مدت زمان -----------------------------
class UserStatusOnline:
    def __init__(self, expires=None):
        self.expires = expires


class UserStatusOffline:
    def __init__(self, was_online):
        self.was_online = was_online


class UserStatusRecently:
    pass


class UserStatusLastWeek:
    pass


class UserStatusLastMonth:
    pass


def test_last_seen_text():
    now = dt.datetime(2026, 12, 17, 15, 0, tzinfo=dt.timezone.utc)
    assert T.last_seen_text(UserStatusOnline()) == "آخرین بازدید : آنلاین"
    assert T.last_seen_text(UserStatusRecently()) == "آخرین بازدید به تازگی"
    assert T.last_seen_text(UserStatusLastWeek()) == "آخرین بازدید این هفته"
    assert T.last_seen_text(UserStatusLastMonth()) == "آخرین بازدید این ماه"
    assert T.last_seen_text(UserStatusOffline(now - dt.timedelta(minutes=5)), now=now) == \
        "آخرین بازدید ۵ دقیقه پیش"
    assert T.last_seen_text(UserStatusOffline(now - dt.timedelta(hours=3)), now=now) == \
        "آخرین بازدید ۳ ساعت پیش"
    assert T.last_seen_text(UserStatusOffline(now - dt.timedelta(days=1)), now=now) == \
        "آخرین بازدید دیروز"
    assert T.last_seen_text(UserStatusOffline(now - dt.timedelta(days=4)), now=now) == \
        "آخرین بازدید ۴ روز پیش"
    assert T.last_seen_text(None) == "آخرین بازدید نامشخص"


def test_duration_text():
    now = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
    assert T.duration_text(None) == "همیشه"
    assert T.duration_text(0) == "همیشه"
    assert T.duration_text(now + dt.timedelta(days=10), now=now).startswith("تا ")
    assert T.duration_text(now - dt.timedelta(days=1), now=now) == "پایان یافته"


def test_jalali_conversion_sanity():
    assert T._gregorian_to_jalali(2026, 12, 17) == (1405, 9, 26)
    assert T._gregorian_to_jalali(2024, 3, 20) == (1403, 1, 1)


# ----------------------------- سازگاری عمومی -----------------------------
def test_allowed_from_rights():
    class Rights:
        send_photos = True
        invite_users = True
        send_media = None

    allowed = T.allowed_from_rights(Rights())
    assert allowed["send_photos"] is False
    assert allowed["invite_users"] is False
    assert allowed["send_media"] is True
    assert allowed["send_stickers"] is True
    assert T.allowed_from_rights(None)["send_docs"] is True


# ----------------------------- تطبیق دستور -----------------------------
def test_find_row_and_parse_state():
    assert T.find_row("عکس ها") == ("عکس ها", ("send_photos",), "group")
    assert T.find_row("عکس ها روشن") == ("عکس ها", ("send_photos",), "group")
    assert T.find_row("سنجاق کردن پیام ها")[0] == "سنجاق کردن پیام ها."
    assert T.find_row("سنجاق کردن پیام ها")[2] == "user"
    assert T.find_row("تغییر اطلاعات   گروه")[2] == "user"
    assert T.find_row("چیز نامربوط") is None

    assert T.parse_state("عکس ها خاموش") is False
    assert T.parse_state("عکس ها روشن") is True
    assert T.parse_state("عکس ها") is None


def test_clean_label_in_prompt():
    text, _ = T.toggle_prompt("سنجاق کردن پیام ها.", True)
    assert text.split("\n")[0] == "سنجاق کردن پیام ها در حال حاضر برای این کاربر روشنه"
    assert text.split("\n")[1] == "برای خاموش شدن بنویسید « سنجاق کردن پیام ها خاموش »"


if __name__ == "__main__":
    failures = 0
    for name, func in sorted(globals().items()):
        if name.startswith("test_") and callable(func):
            try:
                func()
            except AssertionError as error:
                failures += 1
                print(f"FAIL {name}: {error}")
            else:
                print(f"ok   {name}")
    print("---", "همه موفق" if not failures else f"{failures} شکست")
    raise SystemExit(1 if failures else 0)
