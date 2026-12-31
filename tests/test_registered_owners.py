# -*- coding: utf-8 -*-
"""🧪 تستِ «ثبت شده ها» — لیستِ مالکِ ثبت‌شدهٔ هر گروه، فقط مالکِ سراسری.

اجرا:

    PYTHONPATH=. python3 tests/test_registered_owners.py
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

# ایزولاسیونِ کامل: این تست همهٔ گروه‌های load_groups را می‌خواند، پس
# نباید فایلِ گروه‌های مشترکِ تست‌های دیگر را ببیند.
os.environ["BOT_INSTANCE"] = "testregistered"
os.environ["SOROUSH_BOT_DATA_DIR"] = tempfile.mkdtemp(prefix="foxora-registered-")

from datetime import datetime, timedelta, timezone  # noqa: E402

from modules import admin_storage, group_expiry, group_storage, owner_check  # noqa: E402
from modules.manage_features import registered_owners_commands as cmds  # noqa: E402
from modules.manage_features.texts import u16  # noqa: E402

PASSED = 0
FAILED = 0
FAILURES = []

MAIN_ID = int(owner_check.get_owner()["user_id"])
CHAT1 = 555000111
CHAT2 = 555000222
CHAT3 = 555000333
CHAT4 = 555000444
CHAT5 = 555000555
CHAT6 = 555000666
CHAT7 = 555000777
CHAT8 = 555000888
CHAT9 = 555000999
CHAT10 = 555001010
ALI = 9101          # مالکِ دارای یوزرنیم (دو گروه)
REZA = 9102         # مالکِ بدونِ یوزرنیم
DINA = 9103         # مالکِ گروهِ منقضی (بعداً تمدید می‌شود)
GHOST = 9104        # مالکِ ناشناحتن‌شدنی (نه entity دارد نه پیام)
EBI = 9105          # مالکِ گروهِ بدونِ تاریخِ انقضا
SARA = 9106         # فقط از پیام‌های خودش در گروه پیدا می‌شود (یوزرنیم‌دار)
MARYAM = 9107       # فقط از پیام‌های خودش پیدا می‌شود (بدونِ یوزرنیم)
OMID = 9108         # فقط میانِ شرکت‌کنندگانِ گروه پیدا می‌شود
ADMIN = 777
STRANGER = 31337


def check(title, condition, extra=None):
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  ✅ {title}")
    else:
        FAILED += 1
        FAILURES.append(f"{title} :: {extra!r}")
        print(f"  ❌ {title} :: {extra!r}")


def slice16(text, entity):
    raw = text.encode("utf-16-le")
    return raw[entity.offset * 2:(entity.offset + entity.length) * 2].decode(
        "utf-16-le")


def bold_of(entities):
    return [e for e in entities if type(e).__name__ == "MessageEntityBold"]


def quotes_of(text, entities):
    return [slice16(text, e) for e in entities
            if type(e).__name__ == "MessageEntityBlockquote"]


def mentions_of(entities):
    return [e for e in entities
            if type(e).__name__ == "InputMessageEntityMentionName"]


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
    _next = 100

    def __init__(self, sender_user, text=""):
        FakeMessage._next += 1
        self.id = FakeMessage._next
        self.sender = sender_user
        self.sender_id = getattr(sender_user, "id", None)
        self.message = text
        self.action = None

    async def get_sender(self):
        return self.sender


class FakeClient:
    def __init__(self, users, group_titles, messages_by_short=None,
                 participants_by_short=None):
        self.users = users
        self.group_titles = group_titles  # short str id -> title
        self.messages_by_short = messages_by_short or {}
        self.participants_by_short = participants_by_short or {}
        self.bot_id = MAIN_ID

    async def get_messages(self, peer, limit=None, ids=None):
        if isinstance(peer, int) and peer < 0:
            short = str(abs(peer) - 1_000_000_000_000)
            rows = list(self.messages_by_short.get(short, []))
            return rows[:limit] if limit else rows
        return []

    async def get_participants(self, peer, limit=None, **_kw):
        if isinstance(peer, int) and peer < 0:
            short = str(abs(peer) - 1_000_000_000_000)
            rows = list(self.participants_by_short.get(short, []))
            return rows[:limit] if limit else rows
        return []

    async def get_entity(self, target):
        if isinstance(target, int) and target > 0:
            return self.users.get(target)
        if isinstance(target, int) and target < 0:
            short = str(abs(target) - 1_000_000_000_000)
            title = self.group_titles.get(short)
            return SimpleNamespace(title=title) if title else None
        return None


class FakeBot:
    def __init__(self, client):
        self.client = client
        self.logger = FakeLogger()
        self.reply_input_peer_cache = {}
        self.bot_account_id = MAIN_ID


class FakeEvent:
    def __init__(self, chat_id, sender_user, text=""):
        self.chat_id = chat_id
        self.is_private = False
        self.sender = sender_user
        self.sender_id = sender_user.id
        self.replies = []
        self.message = FakeMessage(sender_user, text)
        self.chat = SimpleNamespace(id=chat_id)

    async def get_sender(self):
        return self.sender

    async def reply(self, text=None, formatting_entities=None, **_kw):
        self.replies.append((text, list(formatting_entities or [])))
        return self.message

    @property
    def last_text(self):
        return self.replies[-1][0] if self.replies else ""

    @property
    def last_entities(self):
        return self.replies[-1][1] if self.replies else []


async def scenario():
    cmds.reset_all()
    main_owner = FakeUser(MAIN_ID, "osine1", "Owner")
    ali = FakeUser(ALI, "ali_1", "Ali")
    reza = FakeUser(REZA, None, "رضا")
    admin = FakeUser(ADMIN, "admin1", "Admin")
    stranger = FakeUser(STRANGER, "stranger", "Stranger")
    dina = FakeUser(DINA, "dina", "Dina")
    ebi = FakeUser(EBI, "ebi", "Ebi")
    sara = FakeUser(SARA, "sara_j", "Sara")
    maryam = FakeUser(MARYAM, None, "مریم")
    omid = FakeUser(OMID, "omid", "Omid")
    # سارا و مریم در get_entity پیدا نمی‌شوند؛ فقط پیامِ خودشان در گروه‌شان
    users = {u.id: u for u in (main_owner, ali, reza, admin, stranger, dina, ebi)}
    client = FakeClient(
        users, {str(CHAT3): "گروه سوم"},
        {str(CHAT7): [FakeMessage(sara, "سلام")],
         str(CHAT8): [FakeMessage(maryam, "سلام")]},
        {str(CHAT9): [omid]})
    bot = FakeBot(client)

    group_storage.activate_group(CHAT1, "گروه الف")
    group_storage.set_group_owner(CHAT1, ALI)
    group_storage.activate_group(CHAT2, "گروه ب")
    group_storage.set_group_owner(CHAT2, REZA)
    group_storage.set_group_owner(CHAT3, ALI)          # بدونِ عنوانِ ذخیره‌شده
    group_storage.activate_group(CHAT4, "گروه منقضی")
    group_storage.set_group_owner(CHAT4, DINA)
    group_storage.activate_group(CHAT5, "گروه شبح")
    group_storage.set_group_owner(CHAT5, GHOST)
    group_storage.activate_group(CHAT6, "گروه بدون تاریخ")
    group_storage.set_group_owner(CHAT6, EBI)
    group_storage.activate_group(CHAT7, "گروه سارا")
    group_storage.set_group_owner(CHAT7, SARA)
    group_storage.activate_group(CHAT8, "گروه مریم")
    group_storage.set_group_owner(CHAT8, MARYAM)
    group_storage.activate_group(CHAT9, "گروه امید")
    group_storage.set_group_owner(CHAT9, OMID)
    group_storage.activate_group(CHAT10, "گروه تکراری")
    group_storage.set_group_owner(CHAT10, ALI)
    # رکوردِ تکراری با کلیدِ راو: رکوردِ authoritative همان راو است و
    # مالکِ زیرِ کلیدِ کوتاه (REZA) نباید ردیفِ جدا بسازد.
    _data = group_storage.load_groups()
    _raw10 = -(1_000_000_000_000 + CHAT10)
    _data[str(_raw10)] = dict(_data[str(CHAT10)])
    _data[str(CHAT10)]["owner_id"] = REZA
    group_storage.save_groups(_data)
    # تاریخِ انقضا: گروه‌های ۱/۲/۳/۵/۷/۸/۹/۱۰ فعال، ۴ منقضی، ۶ بدونِ تاریخ
    for chat in (CHAT1, CHAT2, CHAT3, CHAT5, CHAT7, CHAT8, CHAT9, CHAT10):
        assert group_expiry.set_expiry(chat, "یک ماه") is not None
    assert group_expiry.set_expiry(
        CHAT4, "یک ماه",
        now=datetime.now(timezone.utc) - timedelta(days=40)) is not None

    def ev(sender_user, text=""):
        return FakeEvent(CHAT1, sender_user, text)

    check("شناسهٔ مالکِ سراسری همان owner.json است", MAIN_ID == 71984794, MAIN_ID)
    check("فرمان شناخته می‌شود (املای فاصله‌دار)", cmds.is_command("ثبت شده ها"))
    check("فرمان شناخته می‌شود (املای نیم‌فاصله‌دار)",
          cmds.is_command("ثبت‌شده‌ها"))
    check("claims برای فرمان درست است", cmds.claims(CHAT1, MAIN_ID, "ثبت شده ها"))

    # ---- فقط مالکِ سراسری ----
    for who, uid, title in ((ali, ALI, "مالکِ گروه نمی‌تواند"),
                            (admin, ADMIN, "ادمینِ ثبت‌شده نمی‌تواند"),
                            (stranger, STRANGER, "کاربرِ عادی نمی‌تواند")):
        event = ev(who, "ثبت شده ها")
        used = await cmds.handle(bot, event, CHAT1, uid, who, "ثبت شده ها",
                                 bot.logger)
        check(f"{title} از «ثبت شده ها» استفاده کند",
              used is True and not event.replies, event.replies)

    # ---- مالکِ سراسری: لیستِ کامل ----
    event = ev(main_owner, "ثبت شده ها")
    used = await cmds.handle(bot, event, CHAT1, MAIN_ID, main_owner,
                             "ثبت شده ها", bot.logger)
    expected = "\n".join([
        "ثبت شده ها",
        "1- @ali_1 • گروه الف",
        "2- رضا • گروه ب",
        "3- @ali_1 • گروه سوم",
        "4- @sara_j • گروه سارا",
        "5- مریم • گروه مریم",
        "6- @omid • گروه امید",
        "7- @ali_1 • گروه تکراری",
    ])
    check("دستورِ مالکِ سراسری مصرف شد", used is True)
    check("قالبِ لیست ثبت شده ها درست است", event.last_text == expected,
          repr(event.last_text))
    bolds = bold_of(event.last_entities)
    check("کلِ متن Bold است",
          len(bolds) == 1 and bolds[0].offset == 0
          and bolds[0].length == u16(event.last_text))
    check("نقل‌قول فقط عنوان است",
          quotes_of(event.last_text, event.last_entities) == ["ثبت شده ها"],
          quotes_of(event.last_text, event.last_entities))
    mentions = mentions_of(event.last_entities)
    check("نامِ نمایشیِ بدونِ یوزرنیم منشنِ پروفایل دارد (رضا و مریم)",
          len(mentions) == 2
          and [slice16(event.last_text, m) for m in mentions] == ["رضا", "مریم"]
          and [getattr(m.user_id, "user_id", None) for m in mentions]
          == [REZA, MARYAM],
          mentions)
    check("گروهِ منقضی/شبح/بدونِ تاریخ در لیست نیست",
          all(t not in event.last_text
              for t in ("گروه منقضی", "گروه شبح", "گروه بدون تاریخ")))
    check("هیچ شناسهٔ عددیِ مالک یا گروهی در متن نیست",
          all(str(uid) not in event.last_text
              for uid in (ALI, REZA, DINA, GHOST, EBI, SARA, MARYAM, OMID)))

    # ---- لاینِ دیسپچ ----
    from modules.group_dispatch import (LANE_ADMIN, PRIORITY_ADMIN,  # noqa: E402
                                        classify_priority)
    fake_event = SimpleNamespace(chat_id=CHAT1, sender_id=MAIN_ID,
                                 is_private=False, sender=main_owner)
    check("«ثبت شده ها» روی خطِ admin است",
          classify_priority("ثبت شده ها", fake_event)
          == (PRIORITY_ADMIN, LANE_ADMIN))

    # ---- در پیوی هم کار می‌کند (مسیرِ private_handler) ----
    from handlers.private_handler import try_handle_registered_owners

    pv_event = FakeEvent(CHAT1, main_owner, "ثبت شده ها")
    pv_event.is_private = True
    handled = await try_handle_registered_owners(bot, pv_event)
    check("در پیویِ مالکِ سراسری لیست می‌آید",
          handled is True and pv_event.last_text == expected,
          repr(pv_event.last_text))

    pv_stranger = FakeEvent(CHAT1, stranger, "ثبت شده ها")
    pv_stranger.is_private = True
    handled = await try_handle_registered_owners(bot, pv_stranger)
    check("غریبه در پیوی هم پاسخی نمی‌گیرد",
          handled is True and not pv_stranger.replies)

    # ---- تمدیدِ انقضا: گروه برمی‌گردد (به‌روزرسانیِ زندهٔ لیست) ----
    assert group_expiry.set_expiry(CHAT4, "یک ماه") is not None
    event = ev(main_owner, "ثبت شده ها")
    await cmds.handle(bot, event, CHAT1, MAIN_ID, main_owner, "ثبت شده ها",
                      bot.logger)
    check("بعد از تمدید، گروه دوباره در لیست می‌آید",
          "@dina • گروه منقضی" in event.last_text
          and "4- @dina" in event.last_text, repr(event.last_text))

    # ---- انتقالِ مالکیت: فقط مالکِ جدید، یک ردیف ----
    group_storage.set_group_owner(-(1_000_000_000_000 + CHAT10), REZA)
    cmds.reset_all()
    event = ev(main_owner, "ثبت شده ها")
    await cmds.handle(bot, event, CHAT1, MAIN_ID, main_owner, "ثبت شده ها",
                      bot.logger)
    check("بعد از انتقال مالکیت فقط مالکِ جدید می‌آید",
          event.last_text.count("گروه تکراری") == 1
          and "رضا • گروه تکراری" in event.last_text
          and "@ali_1 • گروه تکراری" not in event.last_text,
          repr(event.last_text))

    # ---- لیستِ خالی ----
    for chat in (CHAT1, CHAT2, CHAT3, CHAT4, CHAT5, CHAT6, CHAT7, CHAT8, CHAT9):
        group_storage.remove_group_owner(chat)
    group_storage.remove_group_owner(CHAT10)
    group_storage.remove_group_owner(-(1_000_000_000_000 + CHAT10))
    cmds.reset_all()
    event = ev(main_owner, "ثبت شده ها")
    await cmds.handle(bot, event, CHAT1, MAIN_ID, main_owner, "ثبت شده ها",
                      bot.logger)
    check("قالبِ خالی درست است",
          event.last_text == "ثبت شده ها\nلیست ثبت شده ها خالی است",
          repr(event.last_text))


def main():
    admin_storage.add_admin(CHAT1, ADMIN, "admin1", "Admin")
    asyncio.run(scenario())
    print(f"\n{'=' * 60}\n✅ PASSED: {PASSED}   ❌ FAILED: {FAILED}")
    if FAILURES:
        print("FAILURES:")
        for failure in FAILURES:
            print(" -", failure)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
