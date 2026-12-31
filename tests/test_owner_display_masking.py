"""مالکِ ربات همیشه مالکِ اصلی است؛ هم‌مالکِ پشتیبانی مخفی می‌ماند.

احرازِ هویتِ پشتیبانی به‌عنوان مالکِ سراسریِ دوم دست‌نخورده است؛ فقط
هیچ متنِ نمایشیِ ربات او را مالکِ ربات نشان نمی‌دهد.
"""
import asyncio
from pathlib import Path
from types import SimpleNamespace

from modules import owner_check
from modules.support_access import SUPPORT_USER_ID, SUPPORT_USERNAME

ROOT = Path(__file__).resolve().parents[1]
MAIN_ID = 71984794


def test_main_owner_display_is_main_owner():
    assert owner_check.main_owner_username() != SUPPORT_USERNAME
    assert owner_check.main_owner_display() == "@osine1"
    # حتی اگر کانفیگِ مالکِ اصلی اشتباهی پشتیبانی را نشان دهد.
    original = owner_check.get_owner
    owner_check.get_owner = lambda: {
        "user_id": SUPPORT_USER_ID, "username": SUPPORT_USERNAME}
    try:
        assert owner_check.main_owner_username() == "osine1"
        assert owner_check.main_owner_display() == "@osine1"
    finally:
        owner_check.get_owner = original


def test_support_identity_masking():
    support = SimpleNamespace(id=SUPPORT_USER_ID, username="someone")
    assert owner_check.is_support_identity(support) is True
    assert owner_check.is_support_identity(
        SimpleNamespace(id=1, username="@Support_Fox")) is True
    assert owner_check.is_support_identity(
        SimpleNamespace(id=MAIN_ID, username="osine1")) is False
    assert owner_check.mask_support_owner_display(
        support, "@support_fox") == "@osine1"
    assert owner_check.mask_support_owner_display(
        SimpleNamespace(id=5, username="ali"), "@ali") == "@ali"
    # پشتیبانی از نظرِ دسترسی همچنان مالکِ سراسریِ دوم است (مخفی، نه حذف‌شده).
    assert owner_check.is_global_owner(SUPPORT_USER_ID) is True


def test_owner_denied_reply_shows_main_owner():
    from handlers import message_handler as handler

    class Event:
        def __init__(self):
            self.replies = []

        async def reply(self, text):
            self.replies.append(text)

    async def scenario():
        original_owner = owner_check.get_owner
        original_group_owner = handler.get_group_owner
        owner_check.get_owner = lambda: {
            "user_id": SUPPORT_USER_ID, "username": SUPPORT_USERNAME}
        handler.get_group_owner = lambda chat_id: None
        try:
            event = Event()
            await handler._owner_permission_denied_reply(
                SimpleNamespace(), event, -100)
            return event.replies
        finally:
            owner_check.get_owner = original_owner
            handler.get_group_owner = original_group_owner

    replies = asyncio.run(scenario())
    assert replies[0].splitlines()[0] == "⛔️فقط مالک اصلی ربات : @osine1"
    assert "support_fox" not in replies[0]


def test_registered_owner_display_masks_support():
    from handlers import message_handler as handler

    support_entity = SimpleNamespace(
        id=SUPPORT_USER_ID, username=SUPPORT_USERNAME,
        first_name="Support", last_name="Fox")

    class Client:
        async def get_entity(self, user_id):
            return support_entity

    async def scenario():
        original = handler.get_group_owner
        handler.get_group_owner = lambda chat_id: SUPPORT_USER_ID
        try:
            return await handler._get_owner_display(
                SimpleNamespace(client=Client()), -100)
        finally:
            handler.get_group_owner = original

    assert asyncio.run(scenario()) == "@osine1"


def test_bot_owner_texts_do_not_name_support():
    handler_text = (ROOT / "handlers" / "message_handler.py").read_text(
        encoding="utf-8")
    report_text = (ROOT / "modules" / "manage_features"
                   / "report_commands.py").read_text(encoding="utf-8")
    assert "support_fox" not in handler_text
    assert "support_fox" not in report_text
    # هر دو پیامِ «ثبت گروه» مالکِ ربات را مالکِ اصلی نشان می‌دهند.
    assert handler_text.count(
        "**مالک ربات** : ❨ {main_owner_display()}❩") == 2
    assert "await _group_main_owner_display(" not in handler_text
    assert "@{main_owner_username()}" in handler_text
