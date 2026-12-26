"""«تغییر اسپم»: مقادیرِ حالتِ عادی، پنلِ مالک و ضداسپمِ ویدیو. آفلاین."""
from types import SimpleNamespace
import asyncio

import pytest

from modules import gif_spam_detector as gifd
from modules import spam_history as sh
from modules import spam_settings as settings
from modules import spam_settings_panel as panel
from modules import video_spam_detector as videod

OWNER_ID = 999


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path):
    path = tmp_path / "spam_settings.json"
    settings._reset_for_test(path)
    gifd.reset_all()
    videod.reset_all_counters()
    sh.MESSAGE_HISTORY.clear()
    yield
    # حالتِ حافظه‌ای به پیش‌فرض برگردد تا تست‌های بعدی آلوده نشوند.
    settings._reset_for_test(None)
    gifd.reset_all()
    videod.reset_all_counters()
    sh.MESSAGE_HISTORY.clear()


class FakeEvent:
    def __init__(self):
        self.replies = []

    async def reply(self, text, formatting_entities=None):
        self.replies.append((text, formatting_entities or []))


def _owner(monkeypatch):
    monkeypatch.setattr(panel, "is_global_owner", lambda uid: uid == OWNER_ID)


def _video_message(mime="video/mp4"):
    return SimpleNamespace(
        document=SimpleNamespace(mime_type=mime, attributes=[]),
        media=None, video=object(), gif=False, animation=None)


def _gif_message():
    return SimpleNamespace(
        document=SimpleNamespace(mime_type="image/gif", attributes=[]),
        media=None, video=None, gif=True, animation=None)


# ---------------------------------------------------------------------------
def test_defaults_match_previous_bot_behaviour():
    assert settings.get_text() == (3, 30)
    assert settings.get_gif_limit() == 6
    assert settings.get_video() == (3, 30)
    assert settings.GIF_MUTE_SECONDS == 10800
    assert settings.VIDEO_MUTE_SECONDS == 10800


def test_text_setting_persists_and_drives_is_repeat(tmp_path):
    assert settings.set_text(3, 50) == (3, 50)
    # شبیه‌سازیِ ری‌استارت: از همان فایل دوباره خوانده می‌شود.
    settings._reset_for_test(tmp_path / "spam_settings.json")
    assert settings.get_text() == (3, 50)

    clock = {"t": 1000.0}
    real_time = sh.time
    sh.time = SimpleNamespace(monotonic=lambda: clock["t"])
    try:
        for index, stamp in enumerate((1000.0, 1020.0, 1040.0)):
            clock["t"] = stamp
            sh.save_history_message(-100, 42, index + 1, "سلام")
        # با پنجرهٔ ۵۰ هر سه داخل‌اند؛ با ۳۰ پیامِ اول بیرون بود.
        assert sh.is_repeat(-100, 42, "سلام") is True
    finally:
        sh.time = real_time


def test_gif_and_video_settings_drive_detectors():
    settings.set_gif(2)
    gifd.reset_counters()
    assert gifd.track_gif(-100, 7, 1) == ([], False)
    assert gifd.track_gif(-100, 7, 2) == ([1, 2], True)

    settings.set_video(2, 20)
    videod.reset_all_counters()
    assert videod.track_video(-100, 7, 1, now=100.0) == ([], False)
    assert videod.track_video(-100, 7, 2, now=125.0) == ([], False)  # پنجره گذشته
    assert videod.track_video(-100, 7, 3, now=130.0) == ([2, 3], True)


def test_video_detection_excludes_gif_and_plain():
    assert videod.is_video_message(_video_message()) is True
    assert videod.is_video_message(_gif_message()) is False
    assert videod.is_video_message(SimpleNamespace(message="سلام")) is False
    assert videod.is_video_message(None) is False


# ---------------------------------------------------------------------------
def test_non_owner_gets_nothing(monkeypatch):
    asyncio.run(_test_non_owner_gets_nothing_async(monkeypatch))


async def _test_non_owner_gets_nothing_async(monkeypatch):
    monkeypatch.setattr(panel, "is_global_owner", lambda uid: False)
    monkeypatch.setattr(panel, "get_group_owner", lambda chat_id: None)
    event = FakeEvent()
    handled = await panel.handle(SimpleNamespace(), event, -100, 123, "تغییر اسپم")
    assert handled is False
    assert event.replies == []


def test_owner_menu_then_selection(monkeypatch):
    asyncio.run(_test_owner_menu_then_selection_async(monkeypatch))


async def _test_owner_menu_then_selection_async(monkeypatch):
    _owner(monkeypatch)
    bot = SimpleNamespace()
    event = FakeEvent()
    assert await panel.handle(bot, event, -100, OWNER_ID, "تغییر اسپم") is True
    text, entities = event.replies[-1]
    assert "\n\n" not in text
    assert text.splitlines() == [
        "سیستم خودکار اسپم گروه",
        "انتخاب کنید کدام مورد اسپم را میخواهید تغییر دهید یا مشاهده کنید در چه حالتی می‌باشد",
        "1- پیام متنی - پیام های ارسالی",
        "2- گیف ها",
        "3- ویدیو ها",
    ]
    assert entities and entities[0].offset == 0
    assert {type(e).__name__ for e in entities} == {
        "MessageEntityBlockquote", "MessageEntityBold"}

    event2 = FakeEvent()
    assert await panel.handle(bot, event2, -100, OWNER_ID, "2") is True
    text2, _entities2 = event2.replies[-1]
    assert text2.splitlines()[0] == "تغییر اسپم گیف"
    assert "{ 6 }" in text2
    assert text2.splitlines()[-1] == "اسپم گیف 4"
    assert "\n\n" not in text2


def test_owner_direct_info_texts(monkeypatch):
    asyncio.run(_test_owner_direct_info_texts_async(monkeypatch))


async def _test_owner_direct_info_texts_async(monkeypatch):
    _owner(monkeypatch)
    bot = SimpleNamespace()

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, OWNER_ID, "تغییر اسپم پیام") is True
    lines = event.replies[-1][0].splitlines()
    assert lines[0] == "تغییر اسپم پیام"
    assert "{ 3 }" in lines[1]
    assert lines[-1] == "3 پیام × 10 ثانیه"

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, OWNER_ID, "تغییر اسپم ویدیو") is True
    lines = event.replies[-1][0].splitlines()
    assert lines[0] == "تغییر اسپم ویدیو"
    assert "{3 }" in lines[1]
    assert "10800 ثانیه سکوت می‌شود" in lines[1]
    assert lines[-1] == "4 ویدیو × 20 ثانیه"


def test_owner_set_commands_update_normal_mode(monkeypatch):
    asyncio.run(_test_owner_set_commands_update_normal_mode_async(monkeypatch))


async def _test_owner_set_commands_update_normal_mode_async(monkeypatch):
    _owner(monkeypatch)
    bot = SimpleNamespace()

    event = FakeEvent()
    assert await panel.handle(
        bot, event, -100, OWNER_ID, "3 پیام × 50 ثانیه") is True
    assert settings.get_text() == (3, 50)
    text, entities = event.replies[-1]
    assert text.splitlines()[0] == "✅ تنظیم شد"
    assert text.splitlines()[1] == (
        "اسپم متن از این پس 3 پیام تکراری در 50 ثانیه خواهد بود "
        "در صورتی که یک کاربر 3 پیام تکراری در طول 50 ثانیه بفرستد "
        "متخلف شناسایی خواهد شد")

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, OWNER_ID, "اسپم گیف 4") is True
    assert settings.get_gif_limit() == 4
    assert "4 گیف پی در پی" in event.replies[-1][0]

    event = FakeEvent()
    assert await panel.handle(
        bot, event, -100, OWNER_ID, "۴ ویدیو × ۲۰ ثانیه") is True
    assert settings.get_video() == (4, 20)
    assert "4 ویدیو تکراری در 20 ثانیه" in event.replies[-1][0]

    # پیامِ معمولیِ مالک دست نمی‌خورد.
    event = FakeEvent()
    assert await panel.handle(bot, event, -100, OWNER_ID, "سلام") is False
    assert event.replies == []


# ---------------------------------------------------------------------------
def _registered_owner(monkeypatch, owner_id=777):
    """فرستنده مالکِ سراسری نیست، اما مالکِ ثبت‌شدهٔ همین گروه است."""
    monkeypatch.setattr(panel, "is_global_owner", lambda uid: False)
    monkeypatch.setattr(panel, "get_group_owner", lambda chat_id: owner_id)


def test_registered_group_owner_can_use_panel(monkeypatch):
    asyncio.run(_test_registered_group_owner_can_use_panel_async(monkeypatch))


async def _test_registered_group_owner_can_use_panel_async(monkeypatch):
    _registered_owner(monkeypatch)
    bot = SimpleNamespace()

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 777, "تغییر اسپم") is True
    assert event.replies[-1][0].splitlines()[0] == "سیستم خودکار اسپم گروه"

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 777, "2") is True
    assert event.replies[-1][0].splitlines()[0] == "تغییر اسپم گیف"

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 777, "اسپم گیف 5") is True
    assert settings.get_gif_limit() == 5
    assert "5 گیف پی در پی" in event.replies[-1][0]

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 777, "۳ پیام × ۴۰ ثانیه") is True
    assert settings.get_text() == (3, 40)

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 777, "۴ ویدیو × ۲۰ ثانیه") is True
    assert settings.get_video() == (4, 20)

    # پیامِ معمولیِ مالکِ ثبت‌شده دست نمی‌خورد.
    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 777, "سلام") is False
    assert event.replies == []


def test_registered_owner_of_other_group_gets_nothing(monkeypatch):
    asyncio.run(_test_registered_owner_of_other_group_async(monkeypatch))


async def _test_registered_owner_of_other_group_async(monkeypatch):
    # مالکِ ثبت‌شدهٔ گروهِ دیگر حقِ تغییرِ اسپمِ این گروه را ندارد.
    _registered_owner(monkeypatch, owner_id=888)
    bot = SimpleNamespace()

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 777, "تغییر اسپم") is False
    assert event.replies == []

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 777, "اسپم گیف 2") is False
    assert event.replies == []
    assert settings.get_gif_limit() == 6


def test_plain_member_gets_nothing(monkeypatch):
    asyncio.run(_test_plain_member_gets_nothing_async(monkeypatch))


async def _test_plain_member_gets_nothing_async(monkeypatch):
    monkeypatch.setattr(panel, "is_global_owner", lambda uid: False)
    monkeypatch.setattr(panel, "get_group_owner", lambda chat_id: None)
    bot = SimpleNamespace()

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 555, "تغییر اسپم") is False
    assert event.replies == []

    event = FakeEvent()
    assert await panel.handle(bot, event, -100, 555, "۳ پیام × ۹۹ ثانیه") is False
    assert settings.get_text() == (3, 30)
