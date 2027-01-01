# -*- coding: utf-8 -*-
"""تست‌های جامع قابلیت «بازگشایی گروه» (باز شدن خودکار زمان‌بندی‌شده).

پوشش:
1. تطابق دقیق متن‌ها و آفست‌های UTF-16 با اسکرین‌شات کارفرما (سه نمونهٔ
   نقل‌قول‌شده، پیام تأیید، پیام انجام، و پیام «گروه باز است»).
2. ردیف بخش ۴ («قفل‌ها») در «لیست ادمینی» دقیقاً با همان متن و قالب.
3. دسترسی: مالک سراسری، مالک ثبت‌شده و ادمین‌های همان گروه؛ رد کاربر عادی و
   عدم دسترسی به گروه دیگر.
4. درِ امن: روی گروهِ باز هیچ زمان‌بندی‌ای ثبت نمی‌شود و همان لحظه پیام
   «❗ گروه شما در حال حاضر باز است» فرستاده می‌شود.
5. اجرای دقیق در timestamp تعیین‌شده + بازگشایی واقعی با ``unlock_group``.
6. اگر گروه پیش از رسیدن زمان باز شده باشد: هیچ RPC ای زده نمی‌شود.
7. بازیابی زمان‌بندی پس از ری‌استارت ربات (اجرای سررسید گذشته).
8. مسیر صفِ ادمین برای دستور و ورودی زمان.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from splusthon.tl import types

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from handlers import message_handler
from modules import (
    admin_help_builder,
    admin_storage,
    admin_tools,
    group_actions as group_actions_mod,
    group_dispatch,
    group_storage,
    owner_check,
    runtime_db,
)
from modules.group_actions import GroupActions, clone_banned_rights, text_is_banned
from modules.manage_features import (
    group_reopen,
    group_reopen_commands,
    peers,
    texts,
)


GLOBAL_OWNER_ID = 970001
GROUP_OWNER_ID = 870002
NATIVE_ADMIN_ID = 770003
REG_ADMIN_ID = 670004
NORMAL_USER_ID = 570005
BOT_ID = 117999

CHAT_1 = -1000066001111
CHAT_2 = -1000066002222
CHAT_3 = -1000066003333


def _slice_u16(text: str, offset: int, length: int) -> str:
    raw = text.encode("utf-16-le")
    return raw[offset * 2:(offset + length) * 2].decode("utf-16-le")


def _make_user(uid: int, username: str | None, first_name: str):
    return SimpleNamespace(
        id=uid,
        access_hash=uid * 13,
        username=username,
        first_name=first_name,
        last_name="",
        bot=False,
        deleted=False,
    )


class DummyLogger:
    def __init__(self):
        self.infos: list[str] = []
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def log_info(self, msg: str):
        self.infos.append(str(msg))

    def log_error(self, msg: str):
        self.errors.append(str(msg))

    def log_warning(self, msg: str):
        self.warnings.append(str(msg))

    def log_debug(self, msg: str):
        pass

    def log_action(self, *args, **kwargs):
        pass


class FakeGroupLockClient:
    """کلاینت شبیه‌ساز با پیاده‌سازی واقعی GetFullChannel و EditChatDefaultBannedRights."""

    def __init__(self):
        self.group_rights: dict[int, types.ChatBannedRights] = {}
        self.edit_default_rights_calls: list[dict] = []
        self.sent_messages: list[dict] = []
        self.deleted_messages: list[tuple] = []
        self.always_fail_for: dict[int, Exception] = {}
        self._outgoing_sender_bot = None

    def _channel_id_of(self, target) -> int:
        if hasattr(target, "channel_id"):
            return int(target.channel_id)
        if isinstance(target, types.Channel):
            return int(target.id)
        ival = int(target)
        if ival <= -1_000_000_000_000:
            return abs(ival) - 1_000_000_000_000
        return abs(ival)

    def ensure_group(self, chat_id: int, **initial_banned_flags):
        cid = self._channel_id_of(chat_id)
        self.group_rights[cid] = clone_banned_rights(None, **initial_banned_flags)
        return cid

    def current_rights(self, chat_id: int) -> types.ChatBannedRights:
        cid = self._channel_id_of(chat_id)
        if cid not in self.group_rights:
            self.group_rights[cid] = clone_banned_rights(None)
        return self.group_rights[cid]

    async def get_input_entity(self, target):
        if isinstance(target, types.InputPeerChannel):
            return target
        cid = self._channel_id_of(target)
        return types.InputPeerChannel(channel_id=cid, access_hash=cid * 7 + 99)

    async def get_entity(self, target):
        cid = self._channel_id_of(target)
        return types.Channel(
            id=cid,
            title=f"گروه {cid}",
            photo=None,
            date=None,
            creator=False,
            broadcast=False,
            megagroup=True,
            access_hash=cid * 7 + 99,
            default_banned_rights=self.current_rights(cid),
        )

    async def send_message(self, target, text: str, formatting_entities=None, **kwargs):
        cid = self._channel_id_of(target)
        record = {
            "channel_id": cid,
            "chat_id": -(1_000_000_000_000 + cid),
            "text": text,
            "entities": list(formatting_entities or []),
        }
        self.sent_messages.append(record)
        return SimpleNamespace(id=len(self.sent_messages) + 5000, message=text)

    async def delete_messages(self, target, message_ids, **kwargs):
        self.deleted_messages.append((target, list(message_ids)))
        return SimpleNamespace(pts_count=len(message_ids))

    async def __call__(self, request):
        req_name = type(request).__name__
        if req_name in ("GetFullChannelRequest", "GetChannelsRequest"):
            ch = getattr(request, "channel", None)
            if ch is None:
                ch_list = getattr(request, "id", [])
                ch = ch_list[0]
            cid = self._channel_id_of(ch)
            chat_obj = types.Channel(
                id=cid,
                title=f"گروه {cid}",
                photo=None,
                date=None,
                creator=False,
                broadcast=False,
                megagroup=True,
                access_hash=cid * 7 + 99,
                default_banned_rights=self.current_rights(cid),
            )
            return SimpleNamespace(chats=[chat_obj], users=[])

        if req_name == "EditChatDefaultBannedRightsRequest":
            cid = self._channel_id_of(request.peer)
            chat_id = -(1_000_000_000_000 + cid)
            if chat_id in self.always_fail_for:
                raise self.always_fail_for[chat_id]
            new_rights = request.banned_rights
            self.edit_default_rights_calls.append(
                {
                    "chat_id": chat_id,
                    "channel_id": cid,
                    "send_messages": bool(getattr(new_rights, "send_messages", False)),
                    "send_plain": bool(getattr(new_rights, "send_plain", False)),
                    "send_gifs": bool(getattr(new_rights, "send_gifs", False)),
                    "embed_links": bool(getattr(new_rights, "embed_links", False)),
                    "rights": new_rights,
                }
            )
            self.group_rights[cid] = clone_banned_rights(new_rights)
            return SimpleNamespace(chats=[], users=[])

        raise NotImplementedError(f"Unhandled TL request: {req_name}")


class FakeEvent:
    _seq = 3000

    def __init__(self, *, client: FakeGroupLockClient, sender, text: str, chat_id: int = CHAT_1):
        FakeEvent._seq += 1
        self.id = FakeEvent._seq
        self.client = client
        self.chat_id = chat_id
        self.sender = sender
        self.sender_id = sender.id
        self.raw_text = text
        self.text = text
        self.is_private = False
        self.reply_to = None
        cid = abs(chat_id) - 1_000_000_000_000
        self.input_chat = types.InputPeerChannel(channel_id=cid, access_hash=cid * 7 + 99)
        self.chat = types.Channel(
            id=cid,
            title=f"گروه {cid}",
            photo=None,
            date=None,
            creator=False,
            broadcast=False,
            megagroup=True,
            access_hash=cid * 7 + 99,
            admin_rights=types.ChatAdminRights(
                ban_users=True, delete_messages=True, change_info=True
            ),
        )
        self.message = SimpleNamespace(
            id=self.id,
            message=text,
            text=text,
            sender_id=self.sender_id,
            sender=sender,
            reply_to=None,
            media=None,
            action=None,
            fwd_from=None,
            entities=[],
        )
        self.replies: list[dict] = []

    async def get_sender(self):
        return self.sender

    async def get_chat(self):
        return self.chat

    async def reply(self, text: str, formatting_entities=None, **kwargs):
        rec = {"text": text, "entities": list(formatting_entities or [])}
        self.replies.append(rec)
        return SimpleNamespace(id=self.id + 50000, message=text)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    runtime_db.close()
    db_path = tmp_path / "reopen_test.sqlite3"
    monkeypatch.setattr(runtime_db, "DB_FILE", db_path)

    owner_file = tmp_path / "owner.json"
    runtime_owner_file = tmp_path / "runtime_owner.json"
    owner_payload = {"user_id": GLOBAL_OWNER_ID, "username": "main_owner"}
    owner_file.write_text(json.dumps(owner_payload), encoding="utf-8")
    runtime_owner_file.write_text(json.dumps(owner_payload), encoding="utf-8")
    monkeypatch.setattr(owner_check, "DEPLOYMENT_FILE", owner_file)
    monkeypatch.setattr(owner_check, "RUNTIME_FILE", runtime_owner_file)
    monkeypatch.setattr(owner_check, "FILE", owner_file)
    owner_check._CACHE_SIGNATURE = None
    owner_check._CACHE_OWNER = None

    lock_state_file = tmp_path / "group_message_lock_state.json"
    monkeypatch.setattr(group_actions_mod, "_LOCK_STATE_FILE", lock_state_file)
    monkeypatch.setattr(admin_storage, "FILE", tmp_path / "admins.json")
    monkeypatch.setattr(group_storage, "FILE", tmp_path / "groups.json")
    monkeypatch.setattr(admin_tools, "_ADMIN_LOG_FILE", tmp_path / "admin_log.json")

    for cid in (CHAT_1, CHAT_2, CHAT_3):
        group_storage.activate_group(cid, f"گروه تست {cid}")
        group_storage.set_group_owner(cid, GROUP_OWNER_ID)
        admin_storage.add_admin(cid, REG_ADMIN_ID, username="reg_admin_user")

    peers.clear_caches()
    group_reopen.set_clock_for_tests(None)
    group_reopen.reset_runtime_caches()
    group_reopen_commands.clear_all_awaiting()

    logger = DummyLogger()
    client = FakeGroupLockClient()
    for cid in (CHAT_1, CHAT_2, CHAT_3):
        client.ensure_group(cid)

    actions = GroupActions(client, logger)
    bot = SimpleNamespace(
        client=client,
        logger=logger,
        bot_account_id=BOT_ID,
        group_actions=actions,
        reply_input_peer_cache={},
        native_group_admin_cache={},
        punished_users=set(),
        spam_lock={},
        is_spam_locked=lambda _k: False,
        clear_spam_lock=lambda _k: None,
        config_manager={},
        detector=SimpleNamespace(
            is_spam=lambda *_a, **_k: (False, ""),
            check_message=lambda *_a, **_k: (False, ""),
        ),
        tracker=SimpleNamespace(
            muted_users={},
            banned_users={},
            warnings={},
            increment_message=lambda *_a, **_k: None,
        ),
    )
    client._outgoing_sender_bot = bot

    users = {
        "global_owner": _make_user(GLOBAL_OWNER_ID, "main_owner", "مالک اصلی"),
        "group_owner": _make_user(GROUP_OWNER_ID, "grp_owner", "مالک گروه"),
        "native_admin": _make_user(NATIVE_ADMIN_ID, "nat_admin", "ادمین گروه"),
        "reg_admin": _make_user(REG_ADMIN_ID, "reg_admin_user", "ادمین ثبت‌شده"),
        "normal": _make_user(NORMAL_USER_ID, "normal_member", "کاربر عادی"),
    }

    yield SimpleNamespace(
        bot=bot,
        client=client,
        logger=logger,
        users=users,
        owner_file=owner_file,
        tmp_path=tmp_path,
    )

    try:
        asyncio.run(group_reopen.stop_scheduler())
    except Exception:
        pass
    group_reopen.set_clock_for_tests(None)
    group_reopen.reset_runtime_caches()
    group_reopen_commands.clear_all_awaiting()
    peers.clear_caches()
    runtime_db.close()


async def _lock(client, chat_id):
    """قفل کردن واقعی گروه از طریق همان سیستم قفل ربات."""
    cid = client._channel_id_of(chat_id)
    client.group_rights[cid] = clone_banned_rights(
        client.group_rights[cid], send_messages=True, send_plain=True
    )


# ---------------------------------------------------------------------------
#  ۱) تطابق دقیق متن‌ها با اسکرین‌شات کارفرما
# ---------------------------------------------------------------------------
def test_templates_exact_screenshot_and_utf16_entities():
    # قالب ۱: درخواست زمان بازگشایی — سه خطِ نمونه هرکدام در نقل‌قول جدا
    t1, e1 = texts.group_reopen_prompt()
    expected_t1 = (
        "بازگشایی خودکار گروه چه زمانی انجام شود\n"
        "مثال دستوری ⏰\n"
        "1 - 3 ساعت\n"
        "2 - 1:30:20\n"
        "3 - 20 دقیقه"
    )
    assert t1 == expected_t1
    bolds = [e for e in e1 if isinstance(e, types.MessageEntityBold)]
    quotes = [e for e in e1 if isinstance(e, types.MessageEntityBlockquote)]
    assert len(bolds) == 1
    assert _slice_u16(t1, bolds[0].offset, bolds[0].length) == expected_t1
    assert [ _slice_u16(t1, q.offset, q.length) for q in quotes ] == [
        "1 - 3 ساعت",
        "2 - 1:30:20",
        "3 - 20 دقیقه",
    ]

    # قالب ۲: تأیید ثبت بازگشایی خودکار (مثل عکس: «3 ساعت دیگر گروه رو …»)
    t2, e2 = texts.group_reopen_scheduled(seconds=3 * 3600)
    assert t2 == (
        "بازگشایی خودکار تنظیم شد\n"
        "✅ 3 ساعت دیگر گروه رو به صورت خودکار باز میکنم"
    )
    assert len(e2) == 1 and isinstance(e2[0], types.MessageEntityBold)
    assert _slice_u16(t2, e2[0].offset, e2[0].length) == t2
    assert not [e for e in e2 if isinstance(e, types.MessageEntityBlockquote)]

    # قالب ۳: اعلان انجام بازگشایی خودکار (خط اول نقل‌قول + Bold)
    t3, e3 = texts.group_reopen_executed()
    assert t3 == (
        "بازگشایی خودکار گروه انجام شد\n"
        "✅ میتوانید پیام ارسال کنید دوستان من"
    )
    bolds3 = [e for e in e3 if isinstance(e, types.MessageEntityBold)]
    quotes3 = [e for e in e3 if isinstance(e, types.MessageEntityBlockquote)]
    assert len(bolds3) == 1
    assert _slice_u16(t3, bolds3[0].offset, bolds3[0].length) == t3
    assert len(quotes3) == 1
    assert _slice_u16(t3, quotes3[0].offset, quotes3[0].length) == \
        "بازگشایی خودکار گروه انجام شد"

    # قالب ۴: گروهِ باز
    t4, e4 = texts.group_reopen_already_open()
    assert t4 == "❗ گروه شما در حال حاضر باز است"
    assert len(e4) == 1 and isinstance(e4[0], types.MessageEntityBold)
    assert _slice_u16(t4, e4[0].offset, e4[0].length) == t4


def test_scheduled_text_uses_human_readable_duration():
    assert texts.fa_duration(3 * 3600) == "3 ساعت"
    assert texts.fa_duration(1800) == "30 دقیقه"
    assert texts.fa_duration(3 * 3600 + 30 * 60 + 20) == "3 ساعت و 30 دقیقه و 20 ثانیه"
    # هر ورودی‌ای که به ۳ ساعت برسد، همان متنِ عکس را می‌دهد
    for raw in ("3 ساعت", "180 دقیقه", "3:00:00", "10800 ثانیه"):
        secs = group_reopen.parse_duration_seconds(raw)
        text, _entities = texts.group_reopen_scheduled(seconds=secs)
        assert text.endswith("✅ 3 ساعت دیگر گروه رو به صورت خودکار باز میکنم")


# ---------------------------------------------------------------------------
#  ۲) ردیف بخش ۴ «قفل‌ها» در لیست ادمینی
# ---------------------------------------------------------------------------
def test_admin_list_section4_has_reopen_row():
    rows = admin_help_builder._admin_rows()
    expected = "🌕 برای بازگشایی و باز شدن خودکار گروه بنویسد\nبازگشایی گروه"
    matching = [(text, entities) for text, entities in rows if text == expected]
    assert len(matching) == 1
    text, entities = matching[0]
    bold = [e for e in entities if isinstance(e, types.MessageEntityBold)]
    quotes = [e for e in entities if isinstance(e, types.MessageEntityBlockquote)]
    assert len(bold) == 1
    assert _slice_u16(text, bold[0].offset, bold[0].length) == text
    assert [_slice_u16(text, q.offset, q.length) for q in quotes] == ["بازگشایی گروه"]

    # همان ردیف در بخش ۴ (قفل‌ها) برچسب خورده است
    tagged = admin_help_builder._rows_with_sections()
    sections = [sec for sec, row_text, _e in tagged if row_text == expected]
    assert sections == [4]

    # و ردیف «خاموشی گروه» بلافاصله قبل از آن می‌آید
    texts_in_order = [row_text for _s, row_text, _e in tagged]
    shutdown_index = texts_in_order.index(
        "🌖 برای خاموشی و قفل خودکار گروه بنویسید\nخاموشی گروه"
    )
    assert texts_in_order[shutdown_index + 1] == expected


# ---------------------------------------------------------------------------
#  ۳) دسترسی: مالک سراسری، مالک ثبت‌شده و ادمین‌های همان گروه
# ---------------------------------------------------------------------------
def test_authorization_is_group_scoped(env, monkeypatch):
    from modules import native_admin_exemption

    native_roles = {(group_storage.normalize_group_id(CHAT_1), NATIVE_ADMIN_ID)}

    async def native_admin(bot, chat_id, user_id, user=None, resolved_chat=None, *, fresh=False):
        assert fresh
        return (group_storage.normalize_group_id(chat_id), user_id) in native_roles

    monkeypatch.setattr(native_admin_exemption, "is_native_admin", native_admin)

    async def run():
        # گروه باید قفل باشد تا زمان‌بندی انجام شود
        await _lock(env.client, CHAT_1)

        for role in ("global_owner", "group_owner", "reg_admin", "native_admin"):
            actor = env.users[role]
            start = FakeEvent(client=env.client, sender=actor, text="بازگشایی گروه")
            await message_handler.handle_new_message(env.bot, start)
            assert start.replies[0]["text"] == texts.group_reopen_prompt()[0]
            assert group_reopen_commands.is_awaiting(CHAT_1, actor.id)

            duration = FakeEvent(client=env.client, sender=actor, text="10 دقیقه")
            await message_handler.handle_new_message(env.bot, duration)
            assert duration.replies[0]["text"] == texts.group_reopen_scheduled(
                seconds=600
            )[0]
            assert group_reopen.get_schedule(CHAT_1)["owner_id"] == str(actor.id)

            cancel = FakeEvent(
                client=env.client, sender=actor, text="لغو بازگشایی گروه"
            )
            await message_handler.handle_new_message(env.bot, cancel)
            assert group_reopen.get_schedule(CHAT_1)["status"] == \
                group_reopen.STATUS_CANCELLED

        # کاربر عادی: هیچ پاسخی نمی‌گیرد و هیچ زمان‌بندی‌ای ساخته نمی‌شود
        normal = env.users["normal"]
        event = FakeEvent(client=env.client, sender=normal, text="بازگشایی گروه 10 دقیقه")
        await message_handler.handle_new_message(env.bot, event)
        assert not event.replies
        with pytest.raises(group_reopen.UnauthorizedOwnerError):
            await group_reopen.schedule_reopen(
                env.bot, CHAT_1, NORMAL_USER_ID, "10 دقیقه"
            )
        with pytest.raises(group_reopen.UnauthorizedOwnerError):
            await group_reopen.cancel_reopen_for_user(env.bot, CHAT_1, NORMAL_USER_ID)

        # ادمین یک گروه هرگز به گروه دیگر دسترسی ندارد
        admin_storage.remove_admin(CHAT_2, REG_ADMIN_ID)
        assert not await group_reopen.is_authorized(env.bot, CHAT_2, REG_ADMIN_ID)
        assert not await group_reopen.is_authorized(env.bot, CHAT_2, NATIVE_ADMIN_ID)

    asyncio.run(run())


# ---------------------------------------------------------------------------
#  ۴) درِ امن: گروه باز -> هیچ زمان‌بندی، فقط پیام «گروه باز است»
# ---------------------------------------------------------------------------
def test_open_group_is_rejected_with_already_open_notice(env):
    async def run():
        owner = env.users["global_owner"]
        # گروه باز است (پیش‌فرض تست)
        assert text_is_banned(env.client.current_rights(CHAT_1)) is False

        event = FakeEvent(client=env.client, sender=owner, text="بازگشایی گروه")
        await message_handler.handle_new_message(env.bot, event)

        assert len(event.replies) == 1
        assert event.replies[0]["text"] == texts.group_reopen_already_open()[0]
        assert group_reopen.get_schedule(CHAT_1) is None
        assert group_reopen_commands.is_awaiting(CHAT_1, owner.id) is False

        # حتی با ورودی زمانِ چسبیده هم زمان‌بندی ساخته نمی‌شود
        inline = FakeEvent(
            client=env.client, sender=owner, text="بازگشایی گروه 10 دقیقه"
        )
        await message_handler.handle_new_message(env.bot, inline)
        assert inline.replies[0]["text"] == texts.group_reopen_already_open()[0]
        assert group_reopen.get_schedule(CHAT_1) is None
        assert env.client.edit_default_rights_calls == []

    asyncio.run(run())


# ---------------------------------------------------------------------------
#  ۵) مسیر کامل: قفل -> زمان‌بندی -> بازگشایی خودکار در همان timestamp
# ---------------------------------------------------------------------------
def test_end_to_end_automatic_reopen_at_exact_timestamp(env):
    async def run():
        bot = env.bot
        client = env.client
        owner = env.users["global_owner"]

        fake_now = [1_800_000_000.0]
        group_reopen.set_clock_for_tests(lambda: fake_now[0])

        # گروه قفل است (با حفظ دسترسی‌های قبلیِ گیف/لینک)
        client.ensure_group(
            CHAT_1, send_messages=True, send_plain=True,
            send_gifs=True, embed_links=True,
        )

        prio, lane = group_dispatch.classify_priority("بازگشایی گروه")
        assert (prio, lane) == (group_dispatch.PRIORITY_ADMIN, group_dispatch.LANE_ADMIN)

        ev1 = FakeEvent(client=client, sender=owner, text="بازگشایی گروه")
        await message_handler.handle_new_message(bot, ev1)
        assert ev1.replies[0]["text"] == texts.group_reopen_prompt()[0]
        assert group_reopen_commands.is_awaiting(CHAT_1, owner.id) is True

        # ورودی نامعتبر: نه زمان‌بندی، نه بسته شدن وضعیت انتظار
        bad = FakeEvent(client=client, sender=owner, text="0:00:00")
        await message_handler.handle_new_message(bot, bad)
        assert group_reopen.get_schedule(CHAT_1) is None
        assert group_reopen_commands.is_awaiting(CHAT_1, owner.id) is True

        # ورودی زمان: مسیر صف ادمین و ثبت دقیق زمان
        duration = FakeEvent(client=client, sender=owner, text="3 ساعت")
        p2, l2 = group_dispatch.classify_priority("3 ساعت", duration)
        assert (p2, l2) == (group_dispatch.PRIORITY_ADMIN, group_dispatch.LANE_ADMIN)
        await message_handler.handle_new_message(bot, duration)
        assert duration.replies[0]["text"] == texts.group_reopen_scheduled(
            seconds=10800
        )[0]
        assert group_reopen_commands.is_awaiting(CHAT_1, owner.id) is False

        rec = group_reopen.get_schedule(CHAT_1)
        assert rec["duration_seconds"] == 10800
        assert rec["reopen_ts"] == pytest.approx(1_800_000_000.0 + 10800.0)
        assert rec["status"] == group_reopen.STATUS_SCHEDULED

        # یک ثانیه قبل: هیچ کاری نمی‌شود
        fake_now[0] = 1_800_010_799.0
        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()
        assert text_is_banned(client.current_rights(CHAT_1)) is True
        assert client.edit_default_rights_calls == []
        assert client.sent_messages == []

        # دقیقاً در زمان مقرر: بازگشایی واقعی
        fake_now[0] = 1_800_010_800.0
        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()

        assert len(client.edit_default_rights_calls) == 1
        call = client.edit_default_rights_calls[0]
        assert call["chat_id"] == CHAT_1
        assert call["send_messages"] is False
        assert call["send_plain"] is False
        # دسترسی‌های قبلیِ گروه دست‌نخورده می‌مانند
        assert call["send_gifs"] is True
        assert call["embed_links"] is True
        assert text_is_banned(client.current_rights(CHAT_1)) is False

        after = group_reopen.get_schedule(CHAT_1)
        assert after["status"] == group_reopen.STATUS_EXECUTED
        assert after["open_status"] == group_reopen.OPEN_OPENED
        assert after["executed_at"] == pytest.approx(fake_now[0])

        assert len(client.sent_messages) == 1
        assert client.sent_messages[0]["text"] == texts.group_reopen_executed()[0]
        assert client.sent_messages[0]["chat_id"] == CHAT_1

    asyncio.run(run())


# ---------------------------------------------------------------------------
#  ۶) اگر گروه پیش از رسیدن زمان دستی باز شود -> هیچ RPC ای زده نمی‌شود
# ---------------------------------------------------------------------------
def test_execution_skips_rpc_when_group_already_open(env):
    async def run():
        bot = env.bot
        client = env.client
        fake_now = [1_900_000_000.0]
        group_reopen.set_clock_for_tests(lambda: fake_now[0])

        await _lock(client, CHAT_2)
        await group_reopen.schedule_reopen(bot, CHAT_2, GLOBAL_OWNER_ID, "60 ثانیه")

        # مدیر گروه را دستی باز می‌کند
        cid = client._channel_id_of(CHAT_2)
        client.group_rights[cid] = clone_banned_rights(
            client.group_rights[cid], send_messages=False, send_plain=False
        )

        fake_now[0] = 1_900_000_060.0
        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()

        # هیچ درخواست تغییر حقوقی فرستاده نشده است
        assert client.edit_default_rights_calls == []
        rec = group_reopen.get_schedule(CHAT_2)
        assert rec["status"] == group_reopen.STATUS_EXECUTED
        assert rec["open_status"] == group_reopen.OPEN_ALREADY_OPEN
        assert client.sent_messages[-1]["text"] == texts.group_reopen_already_open()[0]

    asyncio.run(run())


# ---------------------------------------------------------------------------
#  ۷) پایداری و بازیابی پس از ری‌استارت
# ---------------------------------------------------------------------------
def test_recovery_after_restart_reopens_overdue_groups(env):
    async def run():
        bot = env.bot
        client = env.client
        fake_now = [2_100_000_000.0]
        group_reopen.set_clock_for_tests(lambda: fake_now[0])

        await _lock(client, CHAT_1)
        await _lock(client, CHAT_2)
        await group_reopen.schedule_reopen(bot, CHAT_1, GLOBAL_OWNER_ID, "30 ثانیه")
        await group_reopen.schedule_reopen(bot, CHAT_2, GLOBAL_OWNER_ID, "2 دقیقه")

        # خاموشی ربات و عبور ۴۵ ثانیه
        await group_reopen.stop_scheduler()
        group_reopen.reset_runtime_caches()
        fake_now[0] = 2_100_000_045.0

        state = group_reopen.recover(bot, env.logger)
        assert state["active"] == 2
        assert state["overdue"] == 1

        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()

        assert text_is_banned(client.current_rights(CHAT_1)) is False
        assert group_reopen.get_schedule(CHAT_1)["status"] == \
            group_reopen.STATUS_EXECUTED
        assert text_is_banned(client.current_rights(CHAT_2)) is True
        assert group_reopen.get_schedule(CHAT_2)["status"] == \
            group_reopen.STATUS_SCHEDULED

        fake_now[0] = 2_100_000_120.0
        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()
        assert text_is_banned(client.current_rights(CHAT_2)) is False
        assert group_reopen.get_schedule(CHAT_2)["status"] == \
            group_reopen.STATUS_EXECUTED

    asyncio.run(run())


# ---------------------------------------------------------------------------
#  ۸) زمان‌بند: تک‌تسک بودن و اجرای مستقل چند گروه
# ---------------------------------------------------------------------------
def test_single_central_scheduler_and_multi_group(env):
    async def run():
        bot = env.bot
        client = env.client
        fake_now = [2_200_000_000.0]
        group_reopen.set_clock_for_tests(lambda: fake_now[0])

        for cid in (CHAT_1, CHAT_2, CHAT_3):
            await _lock(client, cid)
        await group_reopen.schedule_reopen(bot, CHAT_1, GLOBAL_OWNER_ID, "10 ثانیه")
        await group_reopen.schedule_reopen(bot, CHAT_2, GLOBAL_OWNER_ID, "25 ثانیه")
        await group_reopen.schedule_reopen(bot, CHAT_3, GLOBAL_OWNER_ID, "25 ثانیه")

        sched_tasks = [
            t for t in asyncio.all_tasks()
            if t.get_name() == "foxora-group-reopen-scheduler"
        ]
        assert len(sched_tasks) == 1

        fake_now[0] = 2_200_000_010.0
        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()
        assert text_is_banned(client.current_rights(CHAT_1)) is False
        assert text_is_banned(client.current_rights(CHAT_2)) is True
        assert text_is_banned(client.current_rights(CHAT_3)) is True

        fake_now[0] = 2_200_000_025.0
        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()
        assert text_is_banned(client.current_rights(CHAT_2)) is False
        assert text_is_banned(client.current_rights(CHAT_3)) is False
        assert len(client.sent_messages) == 3

        # جایگزینی زمان‌بندی فعال، بدون اجرای زمان قبلی
        await _lock(client, CHAT_1)
        r1 = await group_reopen.schedule_reopen(bot, CHAT_1, GLOBAL_OWNER_ID, "5 ثانیه")
        r2 = await group_reopen.schedule_reopen(bot, CHAT_1, GLOBAL_OWNER_ID, "1 ساعت")
        assert r2["schedule_id"] == r1["schedule_id"] + 1
        base = r2["reopen_ts"]
        fake_now[0] = base - 3600 + 5
        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()
        assert text_is_banned(client.current_rights(CHAT_1)) is True

        # و در زمانِ نهایی فقط یک بار اجرا می‌شود، حتی با چند فراخوانی هم‌زمان
        fake_now[0] = base
        before = len(client.edit_default_rights_calls)
        await asyncio.gather(
            group_reopen.run_due_once(bot, env.logger),
            group_reopen.run_due_once(bot, env.logger),
            group_reopen.run_due_once(bot, env.logger),
        )
        await group_reopen.QUEUE.drain()
        assert len(client.edit_default_rights_calls) == before + 1

    asyncio.run(run())


# ---------------------------------------------------------------------------
#  ۹) دستورهای مرتبط در مسیر ادمین و مستقل از گروهِ دیگر
# ---------------------------------------------------------------------------
def test_dispatch_lane_and_cross_group_isolation(env):
    for text in ("بازگشایی گروه", "لغو بازگشایی گروه", "لغو بازگشایی",
                 "بازگشایی گروه 3 ساعت"):
        prio, lane = group_dispatch.classify_priority(text)
        assert (prio, lane) == (
            group_dispatch.PRIORITY_ADMIN, group_dispatch.LANE_ADMIN
        ), text

    async def run():
        bot = env.bot
        client = env.client
        fake_now = [2_300_000_000.0]
        group_reopen.set_clock_for_tests(lambda: fake_now[0])

        await _lock(client, CHAT_1)
        await _lock(client, CHAT_3)
        await group_reopen.schedule_reopen(bot, CHAT_1, GLOBAL_OWNER_ID, "1 ساعت")

        fake_now[0] = 2_300_000_000.0 + 3600.0
        await group_reopen.run_due_once(bot, env.logger)
        await group_reopen.QUEUE.drain()

        # فقط گروه ۱ باز شده و گروه ۳ دست‌نخورده مانده است
        assert text_is_banned(client.current_rights(CHAT_1)) is False
        assert text_is_banned(client.current_rights(CHAT_3)) is True
        assert len(client.edit_default_rights_calls) == 1

    asyncio.run(run())
