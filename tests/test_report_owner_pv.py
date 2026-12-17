# -*- coding: utf-8 -*-
"""📨 گزارش ⇒ پیوی مالکِ ثبت‌شده، تایید/لغو همان‌جا، و پیامِ گروه.

خواستهٔ کارفرما:

1. کاربر یک پیام را ریپلای می‌کند و «گزارش» می‌زند، دلیل را می‌نویسد.
2. گزارش **در پیوی مالکِ ثبت‌شده** می‌رود، با دو دکمهٔ «✅ تایید» و «❌ لغو».
3. مالک همان‌جا تصمیم می‌گیرد ⇒ تأیید = دقیقاً ۲ اخطار + کارتِ اخطار در گروه.
4. در گروه نوشته می‌شود: «گزارش شما به پیوی خصوصی مالک ثبت شده ارسال شد ✅».

تست با همان فیک‌های واقع‌نمای ``tests/test_manage_features.py`` اجرا می‌شود.
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("BOT_INSTANCE", "test")
os.environ.setdefault("BOT_HOME", tempfile.mkdtemp(prefix="foxora-report-pv-"))

from modules import group_storage                  # noqa: E402
from modules.manage_features import (report_commands, report_pv,  # noqa: E402
                                     reports, storage)

from tests.test_manage_features import (FakeBot, FakeChat, FakeEvent,  # noqa: E402
                                        FakeUser, fresh)

OWNER_ID = 4242
REPORTER_ID = 9001
TARGET_ID = 7001
CHAT_ID = -(10 ** 12) - 941


def run(coro):
    return asyncio.run(coro)


class FakeCallback:
    """کالبکِ دکمهٔ اینلاین (همان چیزی که SPlusthon می‌دهد)."""

    def __init__(self, data, user):
        self.data = data
        self.sender = user
        self.sender_id = user.id
        self.chat_id = user.id              # در پیوی، چت = خودِ کاربر
        self.is_private = True
        self.answers = []
        self.edits = []

    async def answer(self, text=None, **_kwargs):
        self.answers.append(text)
        return True

    async def get_sender(self):
        return self.sender

    async def edit(self, text, formatting_entities=None, buttons=None,
                   **_kwargs):
        self.edits.append((text, list(formatting_entities or []), buttons))
        return type("Sent", (), {"id": 1})()


def setup():
    fresh()
    group_storage.set_group_owner(CHAT_ID, OWNER_ID)
    report_pv.reset_all()
    chat = FakeChat(CHAT_ID, locked=False)
    users = {REPORTER_ID: FakeUser(REPORTER_ID, "reporter"),
             TARGET_ID: FakeUser(TARGET_ID, "bad"),
             OWNER_ID: FakeUser(OWNER_ID, "owner")}
    bot = FakeBot(chat, users)
    bot.client.reply_sender_id = TARGET_ID
    return bot, users


def submit_report(bot, users):
    """«گزارش» + دلیل ⇒ پروندهٔ در انتظار تصمیمِ مالک."""
    reporter = users[REPORTER_ID]
    holder = {}

    async def scenario():
        event = FakeEvent(CHAT_ID, reporter, "گزارش", reply_to_id=7000)
        await report_commands.handle(bot, event, CHAT_ID, REPORTER_ID,
                                     reporter, "گزارش", bot.logger)
        reason_event = FakeEvent(CHAT_ID, reporter, "توهین کرد")
        await report_commands.handle(bot, reason_event, CHAT_ID, REPORTER_ID,
                                     reporter, "توهین کرد", bot.logger)
        holder["replies"] = reason_event.replies
        holder["cases"] = reports.cases_of(CHAT_ID)
        return holder

    run(scenario())
    assert len(holder["cases"]) == 1, holder["cases"]
    return holder["cases"][0], holder["replies"]


def test_report_card_goes_to_the_owner_private_chat():
    bot, users = setup()
    case, group_replies = submit_report(bot, users)

    # ۱) کارت در پیویِ مالک رفته است (نه در گروه)
    owner_sends = [item for item in bot.client.sent
                   if getattr(item[0], "id", item[0]) == OWNER_ID]
    assert owner_sends, bot.client.sent
    _target, text, _entities, _sent_id = owner_sends[0]
    assert text.startswith("🚨 گزارش کاربر"), text
    assert "@reporter" in text
    assert "@bad" in text
    assert "توهین کرد" in text
    # هیچ‌وقت شناسهٔ گروه به‌جای کاربر فرستاده نمی‌شود.
    assert all(getattr(item[0], "id", None) == OWNER_ID
               for item in bot.client.sent), bot.client.sent

    # ۲) کارتِ قدیمیِ «مالک محترم» در گروه نیامده است
    assert not [t for t, _e in group_replies if "مالک محترم" in t], group_replies

    # ۳) پیامِ دقیقِ کارفرما در گروه
    assert group_replies, "گروه باید پیام تایید ارسال را بگیرد"
    assert group_replies[-1][0] == report_pv.SENT_NOTICE, group_replies[-1][0]
    assert report_pv.SENT_NOTICE == (
        "گزارش شما به پیوی خصوصی مالک ثبت شده ارسال شد ✅")

    # ۴) پرونده منتظر تصمیم است و برای مالک به خاطر سپرده شده
    assert case["state"] == "pending"
    assert report_pv.pending_for(OWNER_ID)["case_id"] == case["case_id"]


def test_owner_approves_with_the_button():
    bot, users = setup()
    case, _replies = submit_report(bot, users)
    owner = users[OWNER_ID]
    callback = FakeCallback(
        report_pv.callback_data(CHAT_ID, case["case_id"], True), owner)

    handled = run(report_pv.handle_callback(bot, callback))

    assert handled is True
    decided = reports.get_case(CHAT_ID, case["case_id"])
    assert decided["state"] == "approved", decided
    assert bot.tracker.get_count(CHAT_ID, TARGET_ID) == 2
    # تأیید به مالک گفته می‌شود و کارتِ پیوی هم به «تایید شد» تغییر می‌کند
    assert callback.answers == [report_pv.texts.REPORT_PV_APPROVED] or \
        callback.answers[-1] == report_pv.texts.REPORT_PV_APPROVED
    assert callback.edits and "تایید شد" in callback.edits[-1][0]
    assert callback.edits[-1][2] is None          # دکمه‌ها برداشته می‌شوند
    # کارتِ اخطار در گروه ارسال شد
    warning = [text for target, text, _e, _i in bot.client.sent
               if "اخطار دریافت کردید" in text]
    assert warning, bot.client.sent
    assert warning[0].startswith("⚠️ کاربر : "), warning[0].split("\n")[0]


def test_owner_cancels_with_the_button():
    bot, users = setup()
    case, _replies = submit_report(bot, users)
    owner = users[OWNER_ID]
    callback = FakeCallback(
        report_pv.callback_data(CHAT_ID, case["case_id"], False), owner)

    run(report_pv.handle_callback(bot, callback))

    decided = reports.get_case(CHAT_ID, case["case_id"])
    assert decided["state"] == "rejected", decided
    assert bot.tracker.get_count(CHAT_ID, TARGET_ID) == 0
    assert callback.answers[-1] == report_pv.texts.REPORT_PV_REJECTED
    assert "لغو شد" in callback.edits[-1][0]
    assert not [text for _t, text, _e, _i in bot.client.sent
                if "اخطار دریافت کردید" in text]


def test_someone_else_cannot_decide():
    bot, users = setup()
    case, _replies = submit_report(bot, users)
    stranger = FakeUser(5151, "stranger")
    callback = FakeCallback(
        report_pv.callback_data(CHAT_ID, case["case_id"], True), stranger)

    run(report_pv.handle_callback(bot, callback))

    assert reports.get_case(CHAT_ID, case["case_id"])["state"] == "pending"
    assert bot.tracker.get_count(CHAT_ID, TARGET_ID) == 0
    assert "مالک" in str(callback.answers[-1]), callback.answers


def test_second_click_does_not_warn_twice():
    bot, users = setup()
    case, _replies = submit_report(bot, users)
    owner = users[OWNER_ID]
    data = report_pv.callback_data(CHAT_ID, case["case_id"], True)

    run(report_pv.handle_callback(bot, FakeCallback(data, owner)))
    second = FakeCallback(data, owner)
    run(report_pv.handle_callback(bot, second))

    assert bot.tracker.get_count(CHAT_ID, TARGET_ID) == 2
    assert "قبلاً" in str(second.answers[-1]), second.answers
    warnings = [text for _t, text, _e, _i in bot.client.sent
                if "اخطار دریافت کردید" in text]
    assert len(warnings) == 1, warnings


def test_typed_confirm_in_private_chat_works_as_fallback():
    bot, users = setup()
    case, _replies = submit_report(bot, users)
    owner = users[OWNER_ID]
    event = FakeEvent(owner.id, owner, "تایید")
    event.is_private = True

    handled = run(report_pv.handle_decision_text(bot, event, "تایید"))

    assert handled is True
    assert reports.get_case(CHAT_ID, case["case_id"])["state"] == "approved"
    assert bot.tracker.get_count(CHAT_ID, TARGET_ID) == 2
    assert event.replies and event.replies[-1][0] == \
        report_pv.texts.REPORT_PV_APPROVED


def test_callback_payload_round_trip():
    data = report_pv.callback_data(-100200300, "abc123", True)
    assert len(data) <= 64
    assert report_pv.parse_callback(data) == (-100200300, "abc123", True)
    assert report_pv.parse_callback(
        report_pv.callback_data(-100200300, "abc123", False)) == \
        (-100200300, "abc123", False)
    # کلیدهای دیگر (مثل دکمهٔ تست) نباید مصرف شوند
    assert report_pv.parse_callback(b"test_button") is None
    assert report_pv.parse_callback(b"rpv:bad:abc:1") is None
    assert report_pv.parse_callback(b"rpv:1:abc:9") is None


def test_falls_back_to_group_card_when_owner_pv_is_unreachable():
    """اگر پیوی مالک در دسترس نباشد، قابلیت نباید بی‌صدا از کار بیفتد."""
    bot, users = setup()

    async def broken(*_args, **_kwargs):
        raise ConnectionError("no private chat")

    original = report_pv.deliver
    report_pv.deliver = broken
    try:
        _case, group_replies = submit_report(bot, users)
    finally:
        report_pv.deliver = original

    assert [t for t, _e in group_replies if "مالک محترم" in t], group_replies
    assert not [t for t, _e in group_replies if t == report_pv.SENT_NOTICE]


def test_pending_owner_map_is_cleared_after_a_decision():
    bot, users = setup()
    case, _replies = submit_report(bot, users)
    owner = users[OWNER_ID]
    run(report_pv.handle_callback(bot, FakeCallback(
        report_pv.callback_data(CHAT_ID, case["case_id"], False), owner)))
    assert report_pv.pending_for(OWNER_ID) is None


def test_storage_and_case_are_the_existing_ones():
    """هیچ انبارِ موازی ساخته نشده است."""
    assert report_pv.reports is reports
    assert report_pv.storage is storage
    bot, users = setup()
    case, _replies = submit_report(bot, users)
    assert case["owner_id"] == str(OWNER_ID)
    assert reports.get_case(CHAT_ID, case["case_id"])["reason"] == "توهین کرد"


def test_private_handler_routes_the_report_button():
    """سیم‌کشیِ واقعی: ``handlers.private_handler`` دکمهٔ گزارش را می‌شناسد."""
    from handlers import private_handler

    bot, users = setup()
    case, _replies = submit_report(bot, users)
    owner = users[OWNER_ID]
    callback = FakeCallback(
        report_pv.callback_data(CHAT_ID, case["case_id"], True), owner)

    assert run(private_handler._report_callback(bot, callback)) is True
    assert reports.get_case(CHAT_ID, case["case_id"])["state"] == "approved"

    # کلیدهای دیگر (مثل دکمهٔ تست) به ماژول گزارش نمی‌خورند
    other = FakeCallback(b"test_button", owner)
    assert run(private_handler._report_callback(bot, other)) is False


def test_private_handler_text_route_requires_a_private_chat():
    from handlers import private_handler

    bot, users = setup()
    submit_report(bot, users)
    owner = users[OWNER_ID]
    group_event = FakeEvent(CHAT_ID, owner, "تایید")     # گروه، نه پیوی
    assert run(private_handler.try_handle_owner_report_decision(
        bot, group_event)) is False
