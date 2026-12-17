# -*- coding: utf-8 -*-
"""تست‌های رفتاریِ دستور «اختیارات» (بدون شبکه: کلاینتِ جعلی با کلاس‌های واقعیِ TL).

پوشش:
* مجوز (فقط مالک/ادمینِ ثبت‌شده)
* هدف با ریپلای و با یوزرنیم؛ و پیام راهنما وقتی هیچ هدفی نیست
* پنل کاربر: نامِ نمایشی + آخرین بازدید + ردیف‌ها + شمارندهٔ ۰/۸
* «افزودن اعضا» → پیامِ «… خاموشه …»، سپس «افزودن اعضا روشن» → اعمالِ واقعی
* محافظت: هدفِ ادمین، رسانهٔ قفل‌شده در گروه، لغو گفت‌وگو
* متن‌های نامرتبط دست‌نخورده (``False``)
"""
from __future__ import annotations

import asyncio
import pathlib
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from splusthon.tl.types import ChatBannedRights  # noqa: E402

from handlers import member_rights_handler as mr  # noqa: E402
from modules import member_rights_texts as texts  # noqa: E402
from modules.manage_features import peers  # noqa: E402

CHAT = -1007770001112
ADMIN = 777
TARGET_ID = 61234567


# ---------------------------------------------------------------------------
# جعبه‌ابزار: کلاینت/رویدادِ جعلی با درخواست‌های واقعیِ splusthon
# ---------------------------------------------------------------------------
class ChannelPeer:
    channel_id = 123456
    access_hash = 99


CHANNEL_PEER = ChannelPeer()


class User:
    def __init__(self, user_id, first_name="Ali", last_name="", username="osine",
                 status=None):
        self.id = user_id
        self.user_id = user_id
        self.first_name = first_name
        self.last_name = last_name
        self.username = username
        self.status = status if status is not None else UserStatusRecently()


class UserStatusRecently:
    pass


class UserStatusOffline:
    def __init__(self, was_online):
        self.was_online = was_online


def _participant(role, banned_rights=None):
    name = {
        "member": "ChannelParticipant",
        "self": "ChannelParticipantSelf",
        "admin": "ChannelParticipantAdmin",
        "creator": "ChannelParticipantCreator",
        "banned": "ChannelParticipantBanned",
    }[role]
    cls = type(name, (), {})
    obj = cls()
    obj.banned_rights = banned_rights
    return obj


class Logger:
    def __init__(self):
        self.infos = []
        self.errors = []

    def log_info(self, message):
        self.infos.append(str(message))

    def log_error(self, message):
        self.errors.append(str(message))


class FakeClient:
    def __init__(self, users, rights=None, group_rights=None, roles=None):
        self.users = {user.id: user for user in users}
        self.usernames = {user.username: user for user in users if user.username}
        self.rights = dict(rights or {})
        self.group_rights = group_rights
        self.roles = dict(roles or {})
        self.edits = []
        self.requests = []

    async def get_entity(self, value):
        if isinstance(value, int):
            return self.users.get(value)
        key = str(value).lstrip("@")
        if key in self.usernames:
            return self.usernames[key]
        raise ValueError(f"no user for {value!r}")

    async def get_input_entity(self, value):
        return CHANNEL_PEER

    async def get_messages(self, peer_, ids=None):
        return None

    async def __call__(self, request):
        name = type(request).__name__
        self.requests.append(name)
        if name == "GetParticipantRequest":
            user_id = peers.user_identifier(request.participant)
            role = self.roles.get(user_id, "member")
            return SimpleNamespace(participant=_participant(role, self.rights.get(user_id)))
        if name == "GetFullChannelRequest":
            full = SimpleNamespace(default_banned_rights=self.group_rights)
            return SimpleNamespace(full_chat=full)
        if name == "EditBannedRequest":
            user_id = peers.user_identifier(request.participant)
            self.edits.append((user_id, request.banned_rights))
            self.rights[user_id] = request.banned_rights
            return SimpleNamespace()
        raise AssertionError(f"unexpected request {name}")


class Bot:
    def __init__(self, client):
        self.client = client
        self.logger = Logger()
        self.reply_input_peer_cache = {CHAT: CHANNEL_PEER}


class Event:
    def __init__(self, text="", *, sender_id=ADMIN, chat_id=CHAT, reply_msg=None):
        self.chat_id = chat_id
        self.sender_id = sender_id
        self.is_private = False
        self.message = SimpleNamespace(message=text)
        self.reply_to_msg_id = getattr(reply_msg, "id", None)
        self._reply_msg = reply_msg
        self.sent = []

    async def reply(self, text, formatting_entities=None):
        self.sent.append((text, list(formatting_entities or ())))
        return SimpleNamespace(id=len(self.sent))

    async def get_reply_message(self):
        return self._reply_msg

    @property
    def texts(self):
        return [text for text, _entities in self.sent]


class ReplyMessage:
    def __init__(self, user):
        self.id = 4242
        self.sender = user
        self.sender_id = user.id


@pytest.fixture(autouse=True)
def _clean_flows_and_permissions(monkeypatch):
    mr.clear_flow(CHAT)
    monkeypatch.setattr(mr, "is_registered_group_owner", lambda *a, **k: True)
    monkeypatch.setattr(mr, "is_registered_admin_id", lambda *a, **k: False)
    yield
    mr.clear_flow(CHAT)


def run(coro):
    return asyncio.run(coro)


def _send(bot, event, text):
    return run(mr.handle(bot, event, CHAT, event.sender_id, text,
                         sender=event_sender(event), logger=bot.logger))


def event_sender(event):
    return SimpleNamespace(id=event.sender_id, username="owner")


# ---------------------------------------------------------------------------
# مجوز
# ---------------------------------------------------------------------------
def test_command_rejected_without_permission(monkeypatch):
    monkeypatch.setattr(mr, "is_registered_group_owner", lambda *a, **k: False)
    monkeypatch.setattr(mr, "is_registered_admin_id", lambda *a, **k: False)
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    assert _send(bot, event, "اختیارات @osine") is True
    assert "⛔️" in event.texts[0]
    assert client.requests == []          # هیچ RPC‌ای زده نشد


# ---------------------------------------------------------------------------
# هدف: یوزرنیم / ریپلای / بدون هدف
# ---------------------------------------------------------------------------
def test_panel_by_username():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    assert _send(bot, event, "اختیارات @osine") is True
    panel = event.texts[0]
    assert panel.split("\n")[0] == "کاربر : Ali"
    assert "آخرین بازدید به تازگی" in panel
    assert "این کاربر چه کارهایی میتواند انجام دهد؟" in panel
    assert "ارسال پیام" in panel and "ارسال رسانه." in panel
    assert "۸/۸" in panel               # بدونِ محدودیتِ فردی هر هشت رسانه مجاز است
    assert mr.is_awaiting(CHAT, ADMIN)


def test_panel_by_reply():
    target = User(TARGET_ID, first_name="Mahla", username="mahla")
    client = FakeClient([target])
    bot = Bot(client)
    event = Event(reply_msg=ReplyMessage(target))
    assert _send(bot, event, "اختیارات") is True
    assert event.texts[0].split("\n")[0] == "کاربر : Mahla"


def test_usage_when_no_target():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    assert _send(bot, event, "اختیارات") is True
    assert "ریپلای" in event.texts[0]
    assert not mr.is_awaiting(CHAT, ADMIN)


def test_unknown_username():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    assert _send(bot, event, "اختیارات @nosuchuser") is True
    assert "پیدا نشد" in event.texts[0]


# ---------------------------------------------------------------------------
# پیام راهنما و اعمالِ واقعی
# ---------------------------------------------------------------------------
def test_toggle_prompt_then_apply_on():
    # کاربر از قبل «افزودن اعضا» را ندارد ⇒ وضعیتِ فعلی «خاموش» است
    preset = ChatBannedRights(until_date=None, invite_users=True)
    client = FakeClient([User(TARGET_ID)], rights={TARGET_ID: preset})
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")

    assert _send(bot, event, "افزودن اعضا") is True
    assert event.texts[-1].split("\n")[0] == \
        "افزودن اعضا در حال حاضر برای این کاربر خاموشه"
    assert event.texts[-1].split("\n")[1] == \
        "برای روشن شدن بنویسید « افزودن اعضا روشن »"

    assert _send(bot, event, "افزودن اعضا روشن") is True
    assert client.edits, "EditBannedRequest فرستاده نشد"
    user_id, rights = client.edits[-1]
    assert user_id == TARGET_ID
    assert getattr(rights, "invite_users") is False      # False = مجاز
    assert "افزودن اعضا برای این کاربر روشن شد" in event.texts[-2]
    row = next(line for line in event.texts[-1].split("\n")
               if line.startswith("افزودن اعضا"))
    assert row.strip().endswith(f"{texts.MARK_ON} روشن")


def test_apply_off_sets_restriction():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "سنجاق کردن پیام ها خاموش") is True
    user_id, rights = client.edits[-1]
    assert user_id == TARGET_ID
    assert getattr(rights, "pin_messages") is True       # True = مسدود
    assert "سنجاق کردن پیام ها برای این کاربر خاموش شد" in event.texts[-2]


def test_send_messages_writes_both_flags():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    _send(bot, event, "ارسال پیام خاموش")
    _user_id, rights = client.edits[-1]
    assert getattr(rights, "send_messages") is True
    assert getattr(rights, "send_plain") is True


def test_media_toggle_refreshes_the_media_list():
    """بعد از تغییرِ یک رسانه، همان فهرستِ رسانه با وضعیتِ تازه می‌آید."""
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    _send(bot, event, "عکس ها خاموش")
    refreshed = event.texts[-1]
    assert refreshed.split("\n")[0] == "رسانه ها"
    photo_row = next(line for line in refreshed.split("\n")
                     if line.startswith("عکس ها"))
    assert photo_row.strip().endswith(f"{texts.MARK_OFF} خاموش")


def test_media_counter_in_user_panel_reflects_restrictions():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    _send(bot, event, "عکس ها خاموش")
    _send(bot, event, "اختیارات @osine")          # پنل ۵ ردیفیِ تازه
    row = next(line for line in event.texts[-1].split("\n")
               if line.startswith("ارسال رسانه."))
    assert "۷/۸" in row


def test_media_list_shows_manual_user_restriction():
    """ادمین دستی «ارسال لینک» را برای کاربر بسته — فهرست هم خاموش نشان دهد."""
    own = ChatBannedRights(until_date=None, embed_links=True)
    client = FakeClient([User(TARGET_ID)], rights={TARGET_ID: own})
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    _send(bot, event, "ارسال رسانه")
    media = event.texts[-1]
    assert media.split("\n")[0] == "رسانه ها"
    link_row = next(line for line in media.split("\n")
                    if line.startswith("ارسال لینک"))
    assert link_row.strip().endswith(f"{texts.MARK_OFF} خاموش")
    photo_row = next(line for line in media.split("\n")
                     if line.startswith("عکس ها"))
    assert photo_row.strip().endswith(f"{texts.MARK_ON} روشن")


# ---------------------------------------------------------------------------
# فهرستِ رسانه‌ها با «ارسال رسانه»
# ---------------------------------------------------------------------------
def test_media_row_opens_media_list_not_toggle_prompt():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "ارسال رسانه") is True
    media = event.texts[-1]
    assert media.split("\n")[0] == "رسانه ها"
    assert "عکس ها" in media and "ارسال لینک." in media
    # هیچ پرسشِ روشن/خاموشی برای ردیفِ رسانه نیامده است
    assert not any("ارسال رسانه در حال حاضر" in text for text in event.texts)

    # حالا خودِ آیتم‌ها با روشن/خاموش کار می‌کنند
    assert _send(bot, event, "عکس ها خاموش") is True
    _user_id, rights = client.edits[-1]
    assert getattr(rights, "send_photos") is True


def test_media_list_also_by_explicit_command():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "رسانه ها") is True
    assert event.texts[-1].split("\n")[0] == "رسانه ها"


# ---------------------------------------------------------------------------
# تأییدِ سرور: هشدارِ اضافی نباید بیاید
# ---------------------------------------------------------------------------
class StaleClient(FakeClient):
    """نوشتن انجام می‌شود ولی خواندنِ بعدی مقدارِ قبلی را می‌دهد (کش سرور)."""

    async def __call__(self, request):
        name = type(request).__name__
        if name == "EditBannedRequest":
            self.requests.append(name)
            self.edits.append((peers.user_identifier(request.participant),
                               request.banned_rights))
            return SimpleNamespace()          # بدونِ به‌روزرسانیِ rights
        return await super().__call__(request)


def test_no_warning_when_server_read_is_stale():
    client = StaleClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "ارسال پیام خاموش") is True
    assert client.edits
    joined = "\n".join(event.texts)
    assert "سرور تغییر را تأیید نکرد" not in joined
    assert "ارسال پیام برای این کاربر خاموش شد" in event.texts[-2]
    row = next(line for line in event.texts[-1].split("\n")
               if line.startswith("ارسال پیام"))
    assert row.strip().endswith(f"{texts.MARK_OFF} خاموش")


def test_columns_are_vertically_aligned():
    """ستونِ ◾/◽ باید هم‌تراز باشد (اختلافِ عرضِ قبل از نشانه < ۰٫۳۵em)."""
    text, _entities = texts.user_panel("Ali", "آخرین بازدید به تازگی",
                                       {flag: True for flag in texts.BANNED_RIGHT_FLAGS})
    offsets = []
    for line in text.split("\n"):
        for mark in (texts.MARK_ON, texts.MARK_OFF):
            if mark in line:
                offsets.append(texts.visual_width(line.split(mark)[0]))
                break
    assert len(offsets) == 5
    assert max(offsets) - min(offsets) < 0.35


# ---------------------------------------------------------------------------
# وضعیتِ نمایشی = تنظیماتِ گروه ∧ محدودیتِ کاربر
# ---------------------------------------------------------------------------
def _rights(**banned):
    base = {flag: False for flag in texts.BANNED_RIGHT_FLAGS}
    base.update({flag: True for flag, value in banned.items() if value})
    return ChatBannedRights(until_date=None, **base)


def test_panel_shows_group_defaults_as_off():
    group = _rights(invite_users=True, pin_messages=True, change_info=True,
                    send_photos=True, send_videos=True)
    client = FakeClient([User(TARGET_ID)], group_rights=group)
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    panel = event.texts[0]

    for label in ("افزودن اعضا", "سنجاق کردن پیام ها.", "تغییر اطلاعات گروه."):
        row = next(line for line in panel.split("\n") if line.startswith(label))
        assert row.strip().endswith(f"{texts.MARK_OFF} خاموش"), row

    media_row = next(line for line in panel.split("\n")
                     if line.startswith("ارسال رسانه."))
    assert "۶/۸" in media_row          # دو رسانه در گروه بسته‌اند


def test_user_restriction_plus_group_defaults_are_merged():
    group = _rights(send_photos=True)
    own = ChatBannedRights(until_date=None, send_videos=True)
    client = FakeClient([User(TARGET_ID)], rights={TARGET_ID: own}, group_rights=group)
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    media_row = next(line for line in event.texts[0].split("\n")
                     if line.startswith("ارسال رسانه."))
    assert "۶/۸" in media_row          # عکس (گروه) + ویدیو (کاربر)


def test_group_locked_row_shows_notice_instead_of_prompt():
    group = _rights(pin_messages=True)
    client = FakeClient([User(TARGET_ID)], group_rights=group)
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "سنجاق کردن پیام ها") is True
    assert "در اختیارات گروه بسته است" in event.texts[-1]
    assert "در حال حاضر برای این کاربر" not in event.texts[-1]


def test_turn_on_blocked_when_group_locks_non_media_row():
    group = _rights(change_info=True)
    client = FakeClient([User(TARGET_ID)], group_rights=group)
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "تغییر اطلاعات گروه روشن") is True
    assert "در اختیارات گروه بسته است" in event.texts[-1]
    assert client.edits == []


def test_turn_off_still_allowed_when_group_locks():
    """بستنِ فردی همیشه مجاز است (حتی وقتی گروه خودش بسته است)."""
    group = _rights(change_info=True)
    client = FakeClient([User(TARGET_ID)], group_rights=group)
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "تغییر اطلاعات گروه خاموش") is True
    _user_id, rights = client.edits[-1]
    assert getattr(rights, "change_info") is True


# ---------------------------------------------------------------------------
# مسیرهای جایگزینِ خواندن (سروش بعضی RPCها را 422 می‌دهد)
# ---------------------------------------------------------------------------
class FallbackGroupClient(FakeClient):
    """getFullChannel خطا می‌دهد؛ پیش‌فرض باید از getChannels خوانده شود."""

    async def __call__(self, request):
        name = type(request).__name__
        if name == "GetFullChannelRequest":
            raise RuntimeError("422 NOT_SUPPORTED")
        if name == "GetChannelsRequest":
            self.requests.append(name)
            chat = SimpleNamespace(default_banned_rights=self.group_rights)
            return SimpleNamespace(chats=[chat])
        return await super().__call__(request)


class Member:
    def __init__(self, user_id, role="member", rights=None):
        self.id = user_id
        self.user_id = user_id
        self.participant = _participant(role, rights)


class FallbackParticipantClient(FakeClient):
    """getParticipant خطا می‌دهد؛ وضعیت باید از get_participants خوانده شود."""

    def __init__(self, *args, member=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.member = member or Member(TARGET_ID)

    async def __call__(self, request):
        if type(request).__name__ == "GetParticipantRequest":
            raise RuntimeError("422 NOT_SUPPORTED")
        return await super().__call__(request)

    async def get_participants(self, peer_, limit=200):
        return [self.member]


def test_group_defaults_fallback_to_get_channels():
    group = _rights(send_photos=True, embed_links=True)
    client = FallbackGroupClient([User(TARGET_ID)], group_rights=group)
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert "GetChannelsRequest" in client.requests
    media_row = next(line for line in event.texts[0].split("\n")
                     if line.startswith("ارسال رسانه."))
    assert "۷/۸" in media_row


def test_participant_fallback_to_get_participants():
    own = ChatBannedRights(until_date=None, send_videos=True)
    member = Member(TARGET_ID, rights=own)
    client = FallbackParticipantClient([User(TARGET_ID)], member=member)
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    media_row = next(line for line in event.texts[0].split("\n")
                     if line.startswith("ارسال رسانه."))
    assert "۷/۸" in media_row


# ---------------------------------------------------------------------------
# محافظت‌ها
# ---------------------------------------------------------------------------
def test_admin_target_is_refused():
    client = FakeClient([User(TARGET_ID)], roles={TARGET_ID: "admin"})
    bot, event = Bot(client), Event()
    assert _send(bot, event, "اختیارات @osine") is True
    assert "ادمینِ واقعیِ گروه" in event.texts[0]
    assert not mr.is_awaiting(CHAT, ADMIN)
    assert client.edits == []


def test_group_locked_media_blocks_enable():
    locked = {flag: True for flag in texts.BANNED_RIGHT_FLAGS}
    locked["send_photos"] = True
    locked_rights = SimpleNamespace(**locked)
    client = FakeClient([User(TARGET_ID)], group_rights=locked_rights)
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "عکس ها روشن") is True
    assert "در اختیارات گروه بسته است" in event.texts[-1]
    assert client.edits == []


def test_cancel_flow():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "انصراف") is True
    assert "گفت‌وگوی اختیارات بسته شد" in event.texts[-1]
    assert not mr.is_awaiting(CHAT, ADMIN)


def test_unrelated_text_not_consumed():
    client = FakeClient([User(TARGET_ID)])
    bot, event = Bot(client), Event()
    assert _send(bot, event, "سلام") is False
    _send(bot, event, "اختیارات @osine")
    assert _send(bot, event, "سلام") is False


def test_non_admin_actor_ignored_for_commands():
    """کاربرِ عادی متنِ نامربوط می‌فرستد ⇒ هیچ واکنشی."""
    client = FakeClient([User(TARGET_ID)])
    bot = Bot(client)
    event = Event(sender_id=999)
    assert _send(bot, event, "عکس ها روشن") is False
