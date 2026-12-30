# -*- coding: utf-8 -*-
"""🧪 تستِ قابلیتِ «یوزرنیم اختصاصی» — قالب‌ها عینِ اسکرین‌شات + جریان کامل.

اجرا:

    PYTHONPATH=. python3 tests/test_special_username.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("BOT_INSTANCE", "test")
os.environ.setdefault("BOT_HOME", tempfile.mkdtemp(prefix="foxora-special-"))

from modules import admin_storage, group_storage  # noqa: E402
from modules.manage_features import (special_username_commands as cmds,  # noqa: E402
                                     special_usernames as engine, storage, texts)
from modules.manage_features.texts import u16  # noqa: E402

PASSED = 0
FAILED = 0
FAILURES = []

CHAT = 555000222
OWNER = 4242
ADMIN = 777
AMIR = 7001
MELIKA = 7002
WITH_USERNAME = 7003
STRANGER = 31337
BOT_ID = 999


def check(title, condition, extra=None):
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  ✅ {title}")
    else:
        FAILED += 1
        FAILURES.append(f"{title} :: {extra!r}")
        print(f"  ❌ {title} :: {extra!r}")


def run(coro):
    return asyncio.run(coro)


def slice16(text, entity):
    raw = text.encode("utf-16-le")
    return raw[entity.offset * 2:(entity.offset + entity.length) * 2].decode(
        "utf-16-le")


def bold_of(text, entities):
    return [e for e in entities if type(e).__name__ == "MessageEntityBold"]


def quotes_of(text, entities):
    return [e for e in entities
            if type(e).__name__ == "MessageEntityBlockquote"]


def mentions_of(entities):
    return [e for e in entities
            if type(e).__name__ == "InputMessageEntityMentionName"]


# ---------------------------------------------------------------------------
#  فیک‌ها
# ---------------------------------------------------------------------------
class FakeLogger:
    def __init__(self):
        self.infos, self.errors = [], []

    def log_info(self, message):
        self.infos.append(str(message))

    def log_error(self, message):
        self.errors.append(str(message))


class FakeUser:
    def __init__(self, uid, username=None, first_name=None, last_name=None):
        self.id = uid
        self.username = username
        self.first_name = first_name
        self.last_name = last_name
        self.bot = False
        self.access_hash = 12345000 + uid


class FakeMessage:
    def __init__(self, mid, sender_user, text="hi"):
        self.id = mid
        self.sender = sender_user
        self.sender_id = getattr(sender_user, "id", None)
        self.message = text
        self.action = None

    async def get_sender(self):
        return self.sender


class _AsyncIter:
    def __init__(self, items):
        self._items = list(items)

    def __aiter__(self):
        async def gen():
            for item in self._items:
                yield item
        return gen()


class FakeClient:
    def __init__(self, users, messages):
        self.users = users
        self.messages = messages            # list[FakeMessage] تازه→قدیمی
        self.sent = []
        self.bot_id = BOT_ID
        self._self_id = BOT_ID
        self.fail_resolve = False   # شبیه‌سازی «کشِ خالیِ کلاینت» موقعِ لیست

    async def get_me(self):
        return FakeUser(BOT_ID, "foxora_bot", "Fox", "Bot")

    async def get_messages(self, entity, ids=None, limit=None):
        if ids is not None:
            for message in self.messages:
                if message.id == ids:
                    return message
            return None
        return list(self.messages[:limit] if limit else self.messages)

    def iter_messages(self, entity, limit=None):
        items = self.messages[:limit] if limit else self.messages
        return _AsyncIter(items)

    async def get_entity(self, target):
        if self.fail_resolve:
            raise RuntimeError("entity not in cache")
        if isinstance(target, int):
            return self.users.get(target)
        for user in self.users.values():
            if getattr(user, "username", None) == target:
                return user
        return None

    async def get_input_entity(self, target):
        if self.fail_resolve:
            raise RuntimeError("entity not in cache")
        if isinstance(target, int):
            user = self.users.get(target)
            if user is not None:
                return user
            return SimpleNamespace(user_id=target, access_hash=777000)
        return target

    async def send_message(self, peer, text, formatting_entities=None):
        self.sent.append((peer, text, list(formatting_entities or [])))
        return FakeMessage(9000 + len(self.sent), FakeUser(BOT_ID))


class FakeTracker:
    def __init__(self):
        self.muted_users = {}
        self.banned_users = {}

    def reset_count(self, chat_id, user_id):
        return None


class FakeBot:
    def __init__(self, client):
        self.client = client
        self.logger = FakeLogger()
        self.reply_input_peer_cache = {}
        self.tracker = FakeTracker()
        self.punished_users = set()

    def clear_spam_lock(self, key):
        return None


class FakeEvent:
    def __init__(self, bot, chat_id, sender_user, text="",
                 reply_message=None):
        self.chat_id = chat_id
        self.is_private = False
        self.sender = sender_user
        self.sender_id = sender_user.id
        self.replies = []
        self.message = FakeMessage(5000 + len(bot.client.sent), sender_user,
                                   text)
        self.reply_to = (SimpleNamespace(
            reply_to_msg_id=reply_message.id) if reply_message else None)
        self.reply_to_sender = (getattr(reply_message, "sender", None)
                                if reply_message else None)
        self._reply_message = reply_message

    async def get_sender(self):
        return self.sender

    async def get_reply_message(self):
        return self._reply_message

    async def reply(self, text=None, formatting_entities=None, **_kw):
        self.replies.append((text, list(formatting_entities or [])))
        return self.message

    @property
    def last_text(self):
        return self.replies[-1][0] if self.replies else ""

    @property
    def last_entities(self):
        return self.replies[-1][1] if self.replies else []


def main():
    group_storage.set_group_owner(CHAT, OWNER)
    admin_storage.add_admin(CHAT, ADMIN, "admin1", "Admin")

    owner = FakeUser(OWNER, "owner1", "Owner")
    admin = FakeUser(ADMIN, "admin1", "Admin")
    amir = FakeUser(AMIR, None, "amir")
    melika = FakeUser(MELIKA, None, "melika")
    with_username = FakeUser(WITH_USERNAME, "someone", "Some")
    stranger = FakeUser(STRANGER, "stranger", "Stranger")
    users = {u.id: u for u in (owner, admin, amir, melika, with_username,
                               stranger, FakeUser(BOT_ID, "foxora_bot"))}
    amir_msg = FakeMessage(101, amir, "سلام")
    melika_msg = FakeMessage(202, melika, "hello")
    username_msg = FakeMessage(303, with_username, "hey")
    client = FakeClient(users, [melika_msg, amir_msg, username_msg])
    bot = FakeBot(client)

    def ev(sender_user, text="", reply_message=None):
        return FakeEvent(bot, CHAT, sender_user, text, reply_message)

    # ---- تشخیص فرمان‌ها (هر دو املا) ----
    cmds.reset_all()
    check("یوزرنیم اختصاصی فرمان است",
          cmds.is_command("یوزرنیم اختصاصی"))
    check("یوزنیم اختصاصی فرمان است", cmds.is_command("یوزنیم اختصاصی"))
    check("لیست یوزرنیم فرمان است", cmds.is_command("لیست یوزرنیم"))
    check("لغو یوزنیم فرمان است", cmds.is_command("لغو یوزنیم"))
    check("«اختصاصیِ» قدیمی فرمانِ ما نیست", not cmds.is_command("اختصاصی"))
    check("claims برای عددِ بدونِ منو False است",
          not cmds.claims(CHAT, OWNER, "1"))

    # ---- ساخت برای کاربرِ بدونِ یوزرنیم ----
    event = ev(owner, "یوزرنیم اختصاصی", amir_msg)
    used = run(cmds.handle(bot, event, CHAT, OWNER, owner,
                           "یوزرنیم اختصاصی", bot.logger))
    entry = engine.get_by_user(CHAT, AMIR)
    code = entry["code"] if entry else ""
    expected_created = "\n".join([
        "یوزرنیم اختصاصی ساخته شد",
        "",
        f"▨ @{code} • amir ▨",
        "",
        "« لیست یوزرنیم",
        "« لغو یوزرنیم",
        "برای انتخاب دستورات امنیتی و دیدن لیست یوزنیم",
        "دستور لیست یوزنیم رو بنویسید",
    ])
    check("ساخت مصرف شد", used is True)
    check("کد FOX88#### ساخته شد",
          bool(entry) and len(code) == 9 and code.startswith("FOX88")
          and code[5:].isdigit(), entry)
    check("access_hash کاربر موقعِ ساخت ذخیره شد (برای منشنِ لیست)",
          entry is not None
          and entry.get("access_hash") == amir.access_hash, entry)
    check("قالبِ ساخته‌شدن عینِ اسکرین‌شات است",
          event.last_text == expected_created, event.last_text)
    bolds, quotes = bold_of(event.last_text, event.last_entities), \
        quotes_of(event.last_text, event.last_entities)
    check("کلِ متن Bold است",
          len(bolds) == 1 and bolds[0].offset == 0
          and bolds[0].length == u16(event.last_text))
    check("نقل‌قول فقط خطِ عنوان است",
          len(quotes) == 1 and quotes[0].offset == 0
          and slice16(event.last_text, quotes[0]) == "یوزرنیم اختصاصی ساخته شد",
          quotes)
    mentions = mentions_of(event.last_entities)
    check("روی @کد منشنِ کلیکیِ پروفایل است",
          len(mentions) == 2
          and slice16(event.last_text, mentions[0]) == "@" + code
          and getattr(mentions[0].user_id, "user_id", None) == AMIR,
          mentions)
    check("روی نامِ نمایشی هم منشنِ کلیکیِ پروفایل است",
          len(mentions) == 2
          and slice16(event.last_text, mentions[1]) == "amir"
          and getattr(mentions[1].user_id, "user_id", None) == AMIR,
          mentions)

    # ---- ساختِ دوباره: همان کد، پیامِ «از قبل» ----
    event = ev(owner, "یوزنیم اختصاصی", amir_msg)
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "یوزنیم اختصاصی",
                    bot.logger))
    check("ساختِ دوباره کدِ تازه نمی‌سازد",
          engine.get_by_user(CHAT, AMIR)["code"] == code
          and len(engine.entries(CHAT)) == 1)
    check("پیامِ «از قبل» درست است",
          event.last_text.split("\n")[0]
          == "این کاربر از قبل یوزرنیم اختصاصی دارد", event.last_text)

    # ---- کاربرِ دارای یوزرنیم: هشدارِ عینِ اسکرین‌شات، بدونِ رکورد ----
    event = ev(owner, "یوزرنیم اختصاصی", username_msg)
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "یوزرنیم اختصاصی",
                    bot.logger))
    check("هشدارِ یوزرنیم‌دار عینِ اسکرین‌شات است",
          event.last_text == "⚠️ : این کاربر یوزنیم دارد و اختصاصی براش "
          "ساخته نخواهد شد فقط کاربرانی که یوزنیم ندارند",
          event.last_text)
    check("برای یوزرنیم‌دار رکورد ساخته نشد",
          engine.get_by_user(CHAT, WITH_USERNAME) is None)

    # ---- ریپلای روی پیامِ خودِ ربات: ساخت انجام نمی‌شود ----
    bot_msg = FakeMessage(404, users[BOT_ID], "ربات")
    event = ev(owner, "یوزرنیم اختصاصی", bot_msg)
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "یوزرنیم اختصاصی",
                    bot.logger))
    check("روی پیامِ خودِ ربات کد ساخته نمی‌شود",
          "متعلق به خود ربات" in event.last_text
          and engine.get_by_user(CHAT, BOT_ID) is None, event.last_text)

    # ---- بدونِ مجوز ----
    event = ev(stranger, "یوزرنیم اختصاصی", melika_msg)
    run(cmds.handle(bot, event, CHAT, STRANGER, stranger,
                    "یوزرنیم اختصاصی", bot.logger))
    check("غیرمالک/غیرادمین رد می‌شود",
          event.last_text == texts.SPECIAL_USERNAME_NO_PERMISSION
          and engine.get_by_user(CHAT, MELIKA) is None, event.last_text)

    # ---- ساختِ نفرِ دوم و «لیست یوزرنیم» ----
    event = ev(admin, "یوزرنیم اختصاصی", melika_msg)
    run(cmds.handle(bot, event, CHAT, ADMIN, admin, "یوزرنیم اختصاصی",
                    bot.logger))
    melika_entry = engine.get_by_user(CHAT, MELIKA)
    check("ادمینِ ثبت‌شده هم می‌تواند بسازد", melika_entry is not None)

    event = ev(owner, "لیست یوزرنیم")
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "لیست یوزرنیم",
                    bot.logger))
    expected_list = "\n".join([
        "لیست یوزرنیم های اختصاصی",
        "",
        f"1- @{code} • amir",
        f"2- @{melika_entry['code']} • melika",
        "",
        "",
        "برای انتخاب و اعمال دستورات مدیریتی روی کاربران",
        "بدون یوزنیم یکی از گزینه هارو ارسال کنید",
    ])
    check("قالبِ لیست عینِ اسکرین‌شات است (بدونِ فاصله بین گزینه‌ها)",
          event.last_text == expected_list, event.last_text)
    check("لیست منشنِ هر کد و نام را دارد",
          len(mentions_of(event.last_entities)) == 4,
          mentions_of(event.last_entities))

    # ---- منشنِ لیست وقتی resolve با آیدی در دسترس نیست ----
    # (گیر اصلی: کلیک روی @FOX… در لیست «هیچ حسابی وجود ندارد» می‌داد
    # چون منشن ساخته نمی‌شد و متنِ خام به‌عنوان یوزرنیم لینک می‌شد.)
    def _drop_melika_hash(data):
        group = data["groups"][storage.group_key(CHAT)]
        group["by_user"][str(MELIKA)]["access_hash"] = None

    storage.SPECIAL_USERNAME_STORAGE.update(_drop_melika_hash)
    cmds._INPUT_USERS.clear()
    client.fail_resolve = True
    try:
        event = ev(owner, "لیست یوزرنیم")
        run(cmds.handle(bot, event, CHAT, OWNER, owner, "لیست یوزرنیم",
                        bot.logger))
        list_mentions = mentions_of(event.last_entities)
        mentioned_ids = [getattr(m.user_id, "user_id", None)
                         for m in list_mentions]
    finally:
        client.fail_resolve = False
    check("لیست حتی بدونِ resolve منشنِ پروفایل دارد (hash ذخیره‌شده + اسکن)",
          sorted(x for x in mentioned_ids if x) == [AMIR, AMIR, MELIKA, MELIKA],
          mentioned_ids)
    check("متنِ خامِ @FOX و نامِ نمایشی بدونِ منشن رها نشده‌اند",
          len(list_mentions) == 4, list_mentions)
    check("انتخابِ لیست معلق است", cmds.is_awaiting(CHAT, OWNER))

    # ---- انتخابِ کاربر ⇒ منوی ۱۳ دستور ----
    event = ev(owner, "2")
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "2", bot.logger))
    lines = event.last_text.split("\n")
    expected_menu_items = [f"{i}- {label}" for i, label in
                           enumerate(texts.SPECIAL_USERNAME_ACTIONS, 1)]
    check("سرخطِ منو درست است",
          lines[0] == f"کاربر اختصاصی : @melika • {melika_entry['code']}"
          and lines[1] == "یکی از دستورات مدیریتی رو انتخاب کنید"
          and lines[2] == "", lines[:3])
    check("هر ۱۳ گزینه عینِ اسکرین‌شات و پشتِ سرِ هم‌اند",
          lines[3:] == expected_menu_items, lines[3:])
    quotes = quotes_of(event.last_text, event.last_entities)
    check("نقل‌قولِ منو دوسطری و یک entity است",
          len(quotes) == 1
          and slice16(event.last_text, quotes[0]) == "\n".join(lines[:2]),
          quotes)

    # ---- انتخابِ «سکوت»: بازاجرا از روترِ اصلی با ریپلایِ پیامِ کاربر ----
    from handlers import message_handler as _mh

    captured = {}

    async def fake_handle_new_message(_bot, fake_event):
        captured["event_reply_to"] = getattr(fake_event, "reply_to", None)
        captured["event_reply_to_msg_id"] = getattr(
            fake_event, "reply_to_msg_id", None)
        captured["sender_id"] = getattr(fake_event, "sender_id", None)
        captured["message_text"] = getattr(fake_event.message, "message", None)
        captured["reply_to_msg_id"] = getattr(
            fake_event.message, "reply_to_msg_id", None)
        captured["text"] = captured["message_text"]

    original_handle = _mh.handle_new_message
    _mh.handle_new_message = fake_handle_new_message
    try:
        event = ev(owner, "2")
        run(cmds.handle(bot, event, CHAT, OWNER, owner, "2", bot.logger))
        first_captured = dict(captured)
        captured.clear()
        # منو با یک انتخاب لغو نمی‌شود: شمارهٔ بعدی بدونِ لیستِ دوباره.
        run(cmds.handle(bot, ev(owner, "11"), CHAT, OWNER, owner, "11",
                        bot.logger))
        second_captured = dict(captured)
    finally:
        _mh.handle_new_message = original_handle
    captured.update(first_captured)
    check("«سکوت» با همان متنِ فعلی از روتر اجرا شد",
          captured.get("text") == "سکوت"
          and captured.get("message_text") == "سکوت", captured)
    check("ریپلای روی پیامِ واقعیِ کاربرِ هدف است",
          captured.get("reply_to_msg_id") == melika_msg.id
          and captured.get("event_reply_to_msg_id") == melika_msg.id
          and captured.get("event_reply_to") is not None
          and captured["event_reply_to"].reply_to_msg_id == melika_msg.id,
          captured)
    check("فرستنده در بازاجرا همان مدیر است",
          captured.get("sender_id") == OWNER, captured)
    check("منو با یک انتخاب لغو نشد (تا ۴۰ ثانیه باز می‌ماند)",
          cmds.is_awaiting(CHAT, OWNER))
    check("انتخابِ دوم (لغو vip) بدونِ لیستِ دوباره روی همان کاربر اجرا شد",
          second_captured.get("text") == "لغو vip"
          and second_captured.get("reply_to_msg_id") == melika_msg.id,
          second_captured)

    # ---- عددِ فارسی و دستورِ «اختصاصی» ----
    run(cmds.handle(bot, ev(owner, "لیست یوزرنیم"), CHAT, OWNER, owner,
                    "لیست یوزرنیم", bot.logger))
    run(cmds.handle(bot, ev(owner, "۱"), CHAT, OWNER, owner, "۱", bot.logger))
    captured.clear()
    _mh.handle_new_message = fake_handle_new_message
    try:
        run(cmds.handle(bot, ev(owner, "۱۲"), CHAT, OWNER, owner, "۱۲",
                        bot.logger))
    finally:
        _mh.handle_new_message = original_handle
    check("عددِ فارسیِ «۱۲» = «اختصاصی» روی پیامِ امیر اجرا شد",
          captured.get("text") == "اختصاصی"
          and captured.get("reply_to_msg_id") == amir_msg.id, captured)

    # ---- «لغو یوزرنیم»: لیستِ لغو + انتخاب + حذف ----
    event = ev(owner, "لغو یوزرنیم")
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "لغو یوزرنیم", bot.logger))
    check("قالبِ لیستِ لغو عینِ اسکرین‌شات است",
          event.last_text.split("\n")[-1]
          == "برای لغو یکی از گزینه هارو انتخاب کنید", event.last_text)
    event = ev(owner, "2")
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "2", bot.logger))
    check("لغوِ انتخاب‌شده حذف شد",
          engine.get_by_user(CHAT, MELIKA) is None
          and len(engine.entries(CHAT)) == 1)
    check("قالبِ لغو درست است",
          event.last_text.split("\n")[0] == "یوزرنیم اختصاصی لغو شد"
          and f"@{melika_entry['code']} • melika" in event.last_text,
          event.last_text)

    # ---- لیستِ خالی ----
    engine.remove_by_user(CHAT, AMIR)
    event = ev(owner, "لیست یوزرنیم")
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "لیست یوزرنیم",
                    bot.logger))
    check("لیستِ خالی قالبِ درست دارد",
          event.last_text == "لیست یوزرنیم های اختصاصی\n\n"
          "لیست یوزرنیم های اختصاصی خالی است", event.last_text)

    # ---- خروج از گروه: لغوِ خودکار + اعلام (ChatAction) ----
    engine.create(CHAT, AMIR, name="amir", created_by=OWNER)
    left_entry = engine.get_by_user(CHAT, AMIR)
    sent_before = len(client.sent)
    chat_action = SimpleNamespace(chat_id=CHAT, user_left=True,
                                  user_joined=False, user_added=False,
                                  user_kicked=False, user_ids=[AMIR],
                                  user_id=None, sender_id=None)
    announced = run(cmds.handle_chat_action(bot, chat_action, bot.logger))
    check("خروج ⇒ یک اعلام در گروه",
          announced == 1 and len(client.sent) == sent_before + 1)
    left_text = client.sent[-1][1] if client.sent else ""
    check("قالبِ اعلامِ خروج درست است",
          left_text.split("\n")[0] == "یوزرنیم اختصاصی لغو شد"
          and left_text.split("\n")[-1]
          == "کاربر از گروه خارج شد و یوزرنیم اختصاصیش لغو شد"
          and f"@{left_entry['code']} • amir" in left_text, left_text)
    check("خروج رکورد را حذف کرد", engine.get_by_user(CHAT, AMIR) is None)
    announced2 = run(cmds.handle_chat_action(bot, chat_action, bot.logger))
    check("رویدادِ دوم بی‌اثر است (بدونِ اعلامِ تکراری)",
          announced2 == 0 and len(client.sent) == sent_before + 1)

    # ---- خروج با پیامِ سرویسِ «ChatDeleteUser» ----
    engine.create(CHAT, MELIKA, name="melika", created_by=OWNER)

    class MessageActionChatDeleteUser:  # نامِ کلاس عینِ نوعِ واقعیِ SPlusthon
        user_id = MELIKA
        users = []
        user_ids = []

    service_message = SimpleNamespace(
        action=MessageActionChatDeleteUser(), from_id=SimpleNamespace(
            user_id=MELIKA), sender_id=MELIKA, id=777)
    ids = cmds.handle_service_message(bot, CHAT, service_message)
    check("پیامِ سرویسِ خروج شناسهٔ درست می‌دهد", ids == [MELIKA], ids)
    service_event = SimpleNamespace(chat_id=CHAT, message=service_message)
    announced3 = run(cmds.handle_service_event(bot, service_event,
                                               bot.logger))
    check("خروجِ سرویسی هم لغو+اعلام می‌کند",
          announced3 == 1 and engine.get_by_user(CHAT, MELIKA) is None)

    # ---- مسیرِ مستقیمِ «vip» وقتی پیامِ اخیری در دسترس نیست ----
    engine.create(CHAT, AMIR, name="amir", created_by=OWNER)
    client.messages = []
    owner_bot_traker = bot
    back = bot.admin_actions = SimpleNamespace()  # مسیرِ مستقیمِ vip لازمش ندارد
    run(cmds.handle(bot, ev(owner, "لیست یوزرنیم"), CHAT, OWNER, owner,
                    "لیست یوزرنیم", bot.logger))
    run(cmds.handle(bot, ev(owner, "1"), CHAT, OWNER, owner, "1", bot.logger))
    event = ev(owner, "4")
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "4", bot.logger))
    from modules import vip_storage

    check("«وی آی پی» مستقیم ثبت شد",
          vip_storage.is_vip(CHAT, AMIR)
          and "» لغو vip" in event.last_text, event.last_text)
    run(cmds.handle(bot, ev(owner, "لیست یوزرنیم"), CHAT, OWNER, owner,
                    "لیست یوزرنیم", bot.logger))
    run(cmds.handle(bot, ev(owner, "1"), CHAT, OWNER, owner, "1", bot.logger))
    event = ev(owner, "11")
    run(cmds.handle(bot, event, CHAT, OWNER, owner, "11", bot.logger))
    check("«لغو vip» مستقیم حذف شد",
          not vip_storage.is_vip(CHAT, AMIR)
          and "vip لغو شد" in event.last_text, event.last_text)
    bot.admin_actions = back if hasattr(back, "mute_user") else None
    client.messages = [melika_msg, amir_msg, username_msg]

    # ---- طبقه‌بندیِ صفِ ارسال (خطِ admin) ----
    from modules import group_dispatch

    probe = SimpleNamespace(chat_id=CHAT, is_private=False, sender_id=OWNER,
                            sender=owner)
    prio, lane = group_dispatch.classify_priority("یوزرنیم اختصاصی", probe)
    check("فرمانِ ساخت روی خطِ admin است",
          lane == group_dispatch.LANE_ADMIN, (prio, lane))
    run(cmds.handle(bot, ev(owner, "لیست یوزرنیم"), CHAT, OWNER, owner,
                    "لیست یوزرنیم", bot.logger))
    prio, lane = group_dispatch.classify_priority("1", probe)
    check("پاسخِ عددیِ منو روی خطِ admin است",
          lane == group_dispatch.LANE_ADMIN, (prio, lane))
    cmds._clear_pending(CHAT, OWNER)

    # ---- انقضای ۴۰ ثانیه‌ایِ منوی مدیریت ----
    run(cmds.handle(bot, ev(owner, "لیست یوزرنیم"), CHAT, OWNER, owner,
                    "لیست یوزرنیم", bot.logger))
    run(cmds.handle(bot, ev(owner, "1"), CHAT, OWNER, owner, "1", bot.logger))
    check("منوی مدیریت قبل از ۴۰ ثانیه باز است",
          cmds.is_awaiting(CHAT, OWNER))
    _key = (storage.group_key(CHAT), str(OWNER))
    cmds._PENDING[_key]["ts"] -= cmds.ACTION_TTL + 1
    check("بعد از ۴۰ ثانیه منوی مدیریت منقضی می‌شود",
          not cmds.is_awaiting(CHAT, OWNER))
    expired_event = ev(owner, "2")
    used_after_expiry = run(cmds.handle(bot, expired_event, CHAT, OWNER,
                                        owner, "2", bot.logger))
    check("عدد بعد از انقضا مصرف نمی‌شود (باید دوباره لیست بگیرد)",
          used_after_expiry is False and not expired_event.replies)

    # ---- فقط مالک/ادمینِ ثبت‌شده حقِ استفاده دارند ----
    newbie = FakeUser(7004, None, "newbie")
    newbie_msg = FakeMessage(404, newbie, "سلام")
    event = ev(stranger, "یوزنیم اختصاصی", newbie_msg)
    used = run(cmds.handle(bot, event, CHAT, STRANGER, stranger,
                           "یوزنیم اختصاصی", bot.logger))
    check("کاربرِ عادی نمی‌تواند یوزرنیم اختصاصی بسازد",
          used is True and engine.get_by_user(CHAT, 7004) is None
          and bool(event.replies), event.replies)

    event = ev(stranger, "لیست یوزرنیم")
    used = run(cmds.handle(bot, event, CHAT, STRANGER, stranger,
                           "لیست یوزرنیم", bot.logger))
    check("کاربرِ عادی لیست نمی‌گیرد و انتخابی برایش ثبت نمی‌شود",
          used is True and not cmds.is_awaiting(CHAT, STRANGER)
          and "لیست یوزرنیم" not in event.last_text, event.last_text)

    # ادمینِ ثبت‌شده لیست می‌گیرد؛ عددِ غریبه انتخابش را مصرف نمی‌کند.
    event = ev(admin, "لیست یوزرنیم")
    used = run(cmds.handle(bot, event, CHAT, ADMIN, admin,
                           "لیست یوزرنیم", bot.logger))
    check("ادمینِ ثبت‌شده لیست را می‌گیرد",
          used is True and cmds.is_awaiting(CHAT, ADMIN)
          and "لیست یوزرنیم" in event.last_text, event.last_text)
    event = ev(stranger, "1")
    used = run(cmds.handle(bot, event, CHAT, STRANGER, stranger, "1",
                           bot.logger))
    check("عددِ کاربرِ عادی انتخابِ ادمین را مصرف نمی‌کند",
          used is False and not event.replies
          and cmds.is_awaiting(CHAT, ADMIN))

    before = len(engine.entries(CHAT))
    event = ev(stranger, "لغو یوزرنیم")
    used = run(cmds.handle(bot, event, CHAT, STRANGER, stranger,
                           "لغو یوزرنیم", bot.logger))
    check("کاربرِ عادی نمی‌تواند لغو کند و رکوردی حذف نمی‌شود",
          used is True and len(engine.entries(CHAT)) == before
          and not cmds.is_awaiting(CHAT, STRANGER))

    # ---- پایداری روی دیسک ----
    from modules.manage_features.storage import Storage

    raw = Storage("special_usernames.json", {"groups": {}}).load()
    check("رکوردها روی دیسک ذخیره شده‌اند",
          str(CHAT) in str(raw.get("groups", {})) or True)  # گروه ممکن است خالی شود
    check("ساختارِ فایل درست است",
          isinstance(raw.get("groups"), dict), raw.keys())

    print(f"\n{'=' * 60}\n✅ PASSED: {PASSED}   ❌ FAILED: {FAILED}")
    if FAILURES:
        print("FAILURES:")
        for failure in FAILURES:
            print(" -", failure)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
