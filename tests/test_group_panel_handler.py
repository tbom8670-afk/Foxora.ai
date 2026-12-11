import asyncio
from types import SimpleNamespace

from handlers import group_panel_handler as panel


class Event:
    is_private = False

    def __init__(self, text="", *, media=None):
        self.message = SimpleNamespace(message=text, media=media)
        self.replies = []

    async def reply(self, text, **kwargs):
        self.replies.append((text, kwargs))
        return self.replies[-1]


class Actions:
    def __init__(self):
        self.titles = []
        self.settings = {
            "send_messages": True, "send_plain": True, "send_media": True,
            "send_photos": True, "send_videos": True, "send_stickers": True,
            "send_gifs": True, "send_audios": True, "send_docs": True,
            "send_voices": True, "send_roundvideos": True,
            "embed_links": True, "invite_users": True,
            "pin_messages": True, "change_info": True,
        }
        self.changed = []
        self.about = []
        self.hidden = []
        self.reactions = []
        self.invites_created = 0
        self.invite = "https://splus.ir/joingroup/test"

    async def change_description(self, chat_id, about):
        self.about.append((chat_id, about))

    async def set_participants_hidden(self, chat_id, hidden):
        self.hidden.append((chat_id, hidden))

    async def set_group_reactions(self, chat_id, enabled):
        self.reactions.append((chat_id, enabled))

    async def get_group_invite_link(self, chat_id):
        return self.invite

    async def create_or_replace_invite_link(self, chat_id):
        self.invites_created += 1
        return "https://splus.ir/joingroup/new"

    async def change_title(self, chat_id, title):
        self.titles.append((chat_id, title))

    async def get_group_settings(self, chat_id):
        return dict(self.settings)

    async def set_group_settings(self, chat_id, flags, enabled):
        self.changed.append((chat_id, tuple(flags), enabled))
        for flag in flags:
            self.settings[flag] = enabled


class Logger:
    def log_error(self, text):
        pass


def setup(monkeypatch):
    panel._FLOWS.clear()
    monkeypatch.setattr(panel, "_owner_ok", lambda chat, user: True)
    bot = SimpleNamespace(group_actions=Actions(), logger=Logger())
    return bot


def select_option(bot, option, chat=123, owner=456):
    asyncio.run(panel.handle(bot, Event(), chat, owner, "پنل گروه"))
    return asyncio.run(panel.handle(bot, Event(), chat, owner, str(option)))


def test_panel_command_sends_screenshot_style_menu(monkeypatch):
    bot = setup(monkeypatch)
    event = Event()
    assert asyncio.run(panel.handle(bot, event, 123, 456, "پنل گروه"))
    content = event.replies[0][0]
    assert "پنل مدیریت گروه" in content
    assert "ویرایش بیوگرافی «1»" in content
    assert "تغییر اختیارات گروه «9»" in content
    assert "formatting_entities" in event.replies[0][1]


def test_title_flow_changes_name_and_clears_state(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 2)
    result = Event("نام تازه")
    assert asyncio.run(panel.handle(bot, result, 123, 456, "نام تازه"))
    assert bot.group_actions.titles == [(123, "نام تازه")]
    assert not panel.is_awaiting(123, 456)
    assert "تغییر کرد" in result.replies[-1][0]


def test_about_flow_edits_and_clears_bio(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 1)
    result = Event("توضیحات جدید")
    assert asyncio.run(panel.handle(bot, result, 123, 456, "توضیحات جدید"))
    assert bot.group_actions.about == [(123, "توضیحات جدید")]
    assert "بیوگرافی گروه تغییر کرد" in result.replies[-1][0]


def test_about_can_be_cleared(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 1)
    result = Event("پاک کردن")
    assert asyncio.run(panel.handle(bot, result, 123, 456, "پاک کردن"))
    assert bot.group_actions.about == [(123, "")]
    assert "بیوگرافی گروه پاک شد" in result.replies[-1][0]


def test_member_list_toggle_uses_explicit_choices(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 5)
    result = Event("1")
    assert asyncio.run(panel.handle(bot, result, 123, 456, "1"))
    assert bot.group_actions.hidden == [(123, True)]
    assert "فقط برای مدیران" in result.replies[-1][0]


def test_reactions_toggle_on_and_off(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 6)
    asyncio.run(panel.handle(bot, Event("1"), 123, 456, "1"))
    assert bot.group_actions.reactions == [(123, True)]
    select_option(bot, 6)
    asyncio.run(panel.handle(bot, Event("2"), 123, 456, "2"))
    assert bot.group_actions.reactions == [(123, True), (123, False)]


def test_invite_link_get_and_replace(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 8)
    current = Event("1")
    asyncio.run(panel.handle(bot, current, 123, 456, "1"))
    assert "لینک فعال گروه" in current.replies[0][0]
    assert "joingroup/test" in current.replies[0][0]
    select_option(bot, 8)
    new = Event("2")
    asyncio.run(panel.handle(bot, new, 123, 456, "2"))
    assert bot.group_actions.invites_created == 1
    assert "لینک جدید گروه" in new.replies[0][0]
    assert "joingroup/new" in new.replies[0][0]


def test_permissions_command_changes_only_named_setting(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 9)
    assert panel.is_awaiting(123, 456)
    result = Event("تغییر اطلاعات گروه خاموش")
    assert asyncio.run(panel.handle(bot, result, 123, 456, "تغییر اطلاعات گروه خاموش"))
    assert bot.group_actions.changed == [(123, ("change_info",), False)]
    assert not bot.group_actions.settings["change_info"]
    assert bot.group_actions.settings["send_photos"]
    assert any("تغییر اطلاعات گروه خاموش" in item[0] for item in result.replies)
    assert panel.is_awaiting(123, 456)


def test_text_permission_updates_legacy_and_granular_flags(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 9)
    asyncio.run(panel.handle(bot, Event("ارسال پیام متنی خاموش"), 123, 456,
                               "ارسال پیام متنی خاموش"))
    assert bot.group_actions.changed[-1] == (
        123, ("send_messages", "send_plain"), False
    )


def test_owner_rechecked_and_revocation_clears_flow(monkeypatch):
    bot = setup(monkeypatch)
    select_option(bot, 2)
    monkeypatch.setattr(panel, "_owner_ok", lambda chat, user: False)
    reply = Event("نام تازه")
    assert asyncio.run(panel.handle(bot, reply, 123, 456, "نام تازه"))
    assert not bot.group_actions.titles
    assert not panel.is_awaiting(123, 456)
    assert "مالک ثبت‌شده" in reply.replies[-1][0]
