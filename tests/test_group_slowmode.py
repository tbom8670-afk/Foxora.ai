# -*- coding: utf-8 -*-
"""🧪 تستِ «محدودیت ارسال پیام گروه» — قالب‌ها عینِ اسکرین‌شات + چرخهٔ سکوت.

اجرا:

    PYTHONPATH=. python3 tests/test_group_slowmode.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("BOT_INSTANCE", "test")
os.environ.setdefault("BOT_HOME", tempfile.mkdtemp(prefix="foxora-slowmode-"))

from modules import admin_storage, group_storage, manual_mute_storage  # noqa: E402
from modules.manage_features import (group_slowmode as engine,  # noqa: E402
                                     group_slowmode_commands as cmds)
from modules.manage_features.texts import u16  # noqa: E402

PASSED = 0
FAILED = 0
FAILURES = []

CHAT = 555000333
CHAT2 = 555000444
OWNER = 4242
ADMIN = 777
EROAL = 8001
MELIKA = 8002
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


def slice16(text, entity):
    raw = text.encode("utf-16-le")
    return raw[entity.offset * 2:(entity.offset + entity.length) * 2].decode(
        "utf-16-le")


def bold_of(entities):
    return [e for e in entities if type(e).__name__ == "MessageEntityBold"]


def quotes_of(text, entities):
    return [slice16(text, e) for e in entities
            if type(e).__name__ == "MessageEntityBlockquote"]


def is_bold_whole(text, entities):
    bolds = bold_of(entities)
    return len(bolds) == 1 and bolds[0].offset == 0 \
        and bolds[0].length == u16(text)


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
    _next = 100

    def __init__(self, sender_user, text="hi"):
        FakeMessage._next += 1
        self.id = FakeMessage._next
        self.sender = sender_user
        self.sender_id = getattr(sender_user, "id", None)
        self.message = text
        self.action = None

    async def get_sender(self):
        return self.sender


class FakeClient:
    def __init__(self):
        self.sent = []          # (peer, text, entities)
        self.deleted = []       # ids
        self.bot_id = BOT_ID

    async def get_me(self):
        return FakeUser(BOT_ID, "foxora_bot", "Fox", "Bot")

    async def send_message(self, peer, text, formatting_entities=None):
        self.sent.append((peer, text, list(formatting_entities or [])))
        return FakeMessage(FakeUser(BOT_ID))

    async def delete_messages(self, peer, ids):
        self.deleted.extend(list(ids))
        return True


class FakeAdminActions:
    """ضبطِ صداهای سکوت/رفع‌ِسکوتِ موتور (همان مسیرِ واقعیِ AdminActions)."""

    def __init__(self):
        self.mutes = []         # (chat_id, user_id, duration_seconds)
        self.unmutes = []       # (chat_id, user_id)

    async def mute_user(self, chat_id, user_id, duration_seconds=None, *,
                        user=None, chat=None):
        self.mutes.append((chat_id, user_id, duration_seconds))
        return True

    async def unmute_user(self, chat_id, user_id, *, user=None, chat=None,
                          strict_ack=False):
        self.unmutes.append((chat_id, user_id))
        return True


class FakeTracker:
    def __init__(self):
        self.muted_users = {}
        self.banned_users = {}


class FakeBot:
    def __init__(self, client):
        self.client = client
        self.logger = FakeLogger()
        self.reply_input_peer_cache = {}
        self.tracker = FakeTracker()
        self.punished_users = set()
        self.bot_account_id = BOT_ID
        self.admin_actions = FakeAdminActions()


class FakeEvent:
    def __init__(self, chat_id, sender_user, text=""):
        self.chat_id = chat_id
        self.is_private = False
        self.sender = sender_user
        self.sender_id = sender_user.id
        self.replies = []
        self.deleted = False
        self.message = FakeMessage(sender_user, text)
        self.chat = SimpleNamespace(id=chat_id)

    async def get_sender(self):
        return self.sender

    async def reply(self, text=None, formatting_entities=None, **_kw):
        self.replies.append((text, list(formatting_entities or [])))
        return self.message

    async def delete(self):
        self.deleted = True
        return True

    @property
    def last_text(self):
        return self.replies[-1][0] if self.replies else ""

    @property
    def last_entities(self):
        return self.replies[-1][1] if self.replies else []


EXPECTED_MENU = "\n".join([
    "محدودیت ارسال پیام کاربران",
    "انتخاب کنید هر چند ثانیه یک بار کاربران میتوانند",
    "دسترسی پیام داشته باشند",
    "1- 5 ثانیه یک بار",
    "2- 10 ثانیه یک بار",
    "3- 20 ثانیه یک بار",
    "4- 30 ثانیه یک بار",
])
EXPECTED_SET_5 = ("تنظیم شد کاربران هر 5 ثانیه یک بار می\u200cتوانند پیام "
                  "ارسال کنند \u2705")
EXPECTED_SET_10 = ("تنظیم شد کاربران هر 10 ثانیه یک بار می\u200cتوانند پیام "
                   "ارسال کنند \u2705")
EXPECTED_CANCELLED = "محدودیت ارسال پیام کاربران لغو شد \u2705"
EXPECTED_WARNING_5 = "\n".join([
    "\u26a0\ufe0f کاربر : @eroal",
    "این گروه محدودیت ارسال پیام داد",
    "شما هر 5 ثانیه یک بار میتوانید پیام بدهید",
])


async def poll_until(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.03)
    return bool(predicate())


async def scenario():
    cmds.reset_all()
    owner = FakeUser(OWNER, "owner1", "Owner")
    admin = FakeUser(ADMIN, "admin1", "Admin")
    eroal = FakeUser(EROAL, "eroal", "Eroal")
    melika = FakeUser(MELIKA, None, "melika")
    stranger = FakeUser(STRANGER, "stranger", "Stranger")
    client = FakeClient()
    bot = FakeBot(client)
    actions = bot.admin_actions

    def ev(sender_user, text="", chat_id=CHAT):
        return FakeEvent(chat_id, sender_user, text)

    # ---- تشخیص فرمان‌ها ----
    check("«محدودیت پیام گروه» فرمان است", cmds.is_command("محدودیت پیام گروه"))
    check("«لغو محدودیت گروه» فرمان است", cmds.is_command("لغو محدودیت گروه"))
    check("«محدودیت پیام» قدیمی فرمانِ ما نیست",
          not cmds.is_command("محدودیت پیام"))
    check("claims برای عددِ بدونِ منو False است",
          not cmds.claims(CHAT, OWNER, "1"))

    # ---- کاربرِ عادی: بی‌پاسخ ولی مصرف‌شده ----
    event = ev(stranger, "محدودیت پیام گروه")
    used = await cmds.handle(bot, event, CHAT, STRANGER, stranger,
                             "محدودیت پیام گروه", bot.logger)
    check("دستورِ کاربرِ عادی مصرف شد ولی پاسخی نگرفت",
          used is True and not event.replies, event.replies)

    # ---- مالک منو را می‌گیرد: قالب عینِ اسکرین‌شات ----
    event = ev(owner, "محدودیت پیام گروه")
    used = await cmds.handle(bot, event, CHAT, OWNER, owner,
                             "محدودیت پیام گروه", bot.logger)
    check("بازکردنِ منو مصرف شد", used is True)
    check("قالبِ منو عینِ اسکرین‌شات است", event.last_text == EXPECTED_MENU,
          repr(event.last_text))
    check("کلِ متنِ منو Bold است", is_bold_whole(event.last_text, event.last_entities))
    check("نقل‌قول‌های منو: عنوان + هر ۴ گزینه (بدون خطِ خالی)",
          quotes_of(event.last_text, event.last_entities) == [
              "محدودیت ارسال پیام کاربران",
              "1- 5 ثانیه یک بار", "2- 10 ثانیه یک بار",
              "3- 20 ثانیه یک بار", "4- 30 ثانیه یک بار"],
          quotes_of(event.last_text, event.last_entities))
    check("در انتظارِ انتخاب است", cmds.is_awaiting(CHAT, OWNER))
    check("claims عدد در حالتِ انتظار", cmds.claims(CHAT, OWNER, "1"))

    # ---- عددِ نامعتبر مصرف نمی‌شود و منو می‌ماند ----
    event = ev(owner, "9")
    used = await cmds.handle(bot, event, CHAT, OWNER, owner, "9", bot.logger)
    check("عددِ نامعتبر مصرف نشد", used is False and not event.replies)
    check("منو بعد از عددِ نامعتبر پابرجاست", cmds.is_awaiting(CHAT, OWNER))

    # ---- انتخابِ ۱ ← ۵ ثانیه؛ قالبِ «تنظیم شد» ----
    event = ev(owner, "1")
    used = await cmds.handle(bot, event, CHAT, OWNER, owner, "1", bot.logger)
    check("انتخاب مصرف شد", used is True)
    check("قالبِ تنظیم عینِ اسکرین‌شات است", event.last_text == EXPECTED_SET_5,
          repr(event.last_text))
    check("کلِ متنِ تنظیم Bold و بدونِ نقل‌قول است",
          is_bold_whole(event.last_text, event.last_entities)
          and not quotes_of(event.last_text, event.last_entities))
    check("فاصلهٔ گروه ۵ ثانیه شد", engine.interval_for(CHAT) == 5)
    check("بعد از انتخاب دیگر در انتظار نیست", not cmds.is_awaiting(CHAT, OWNER))

    # ---- گروهِ دیگر دست‌نخورده ----
    event2 = ev(eroal, "سلام", chat_id=CHAT2)
    consumed = await engine.observe_message(
        bot, event2, CHAT2, EROAL, sender=eroal, logger=bot.logger)
    check("گروهِ بدونِ محدودیت: پیام رد می‌شود و سکوتی نیست",
          consumed is False and not actions.mutes)

    # ---- پیامِ اولِ کاربرِ عادی: سکوت + هشدارِ یک‌باره ----
    event = ev(eroal, "سلام")
    consumed = await engine.observe_message(
        bot, event, CHAT, EROAL, sender=eroal, logger=bot.logger)
    check("پیامِ مجازِ اول رد شد (حذف نشد)", consumed is False and not event.deleted)
    ok = await poll_until(lambda: len(actions.mutes) == 1 and client.sent)
    check("بلافاصله سکوتِ ۵ ثانیه‌ای اعمال شد",
          ok and actions.mutes[0] == (CHAT, EROAL, 5.0), actions.mutes)
    check("هشدار دقیقاً یک بار فرستاده شد", len(client.sent) == 1, client.sent)
    if client.sent:
        _peer, wtext, went = client.sent[0]
        check("قالبِ هشدار عینِ اسکرین‌شات است", wtext == EXPECTED_WARNING_5,
              repr(wtext))
        check("هشدار: کلِ متن Bold و فقط خطِ ⚠️ داخلِ نقل‌قول است",
              is_bold_whole(wtext, went)
              and quotes_of(wtext, went) == ["\u26a0\ufe0f کاربر : @eroal"],
              quotes_of(wtext, went))
    state = engine.get_state(CHAT)
    rec = state["users"].get(str(EROAL), {})
    check("چرخهٔ سکوت ثبت شد (muted و موعدِ رفع)",
          rec.get("muted") is True and rec.get("unmute_at") is not None, rec)

    # ---- پیامِ زودهنگام: حذف می‌شود، سکوت/هشدارِ تازه ندارد ----
    event = ev(eroal, "زود")
    consumed = await engine.observe_message(
        bot, event, CHAT, EROAL, sender=eroal, logger=bot.logger)
    check("پیامِ زودهنگام مصرف و حذف شد", consumed is True and event.deleted)
    check("پیامِ زودهنگام سکوتِ تازه‌ای نساخت", len(actions.mutes) == 1)
    check("هشدار تکرار نشد", len(client.sent) == 1)

    # ---- سرِ موعد: سریع از سکوت درمی‌آید ----
    with engine._STATE_LOCK:
        urec = engine._USERS[engine.storage.group_key(CHAT)][str(EROAL)]
        urec["last_at"] -= 10
        urec["unmute_at"] = time.time() - 1
    await engine.wait_idle(timeout=5)
    check("بعد از ۵ ثانیه کاربر از سکوت درآمد", actions.unmutes == [(CHAT, EROAL)],
          actions.unmutes)
    state = engine.get_state(CHAT)
    check("موعدِ چرخه پاک شد", state["users"][str(EROAL)]["unmute_at"] is None)

    # ---- پیامِ بعدی: چرخهٔ تازه، ولی هشدارِ تازه نه ----
    event = ev(eroal, "دوباره")
    consumed = await engine.observe_message(
        bot, event, CHAT, EROAL, sender=eroal, logger=bot.logger)
    ok = await poll_until(lambda: len(actions.mutes) == 2)
    check("پیامِ بعدِ فاصله دوباره سکوت گرفت",
          consumed is False and ok, actions.mutes)
    check("برای همان کاربر هشدارِ دوم فرستاده نشد", len(client.sent) == 1)

    # ---- تایمرِ واقعیِ کوتاه: آزادیِ خودکار ----
    await engine.set_interval(bot, CHAT, 0.3, actor_id=OWNER, logger=bot.logger)
    actions.mutes.clear()
    actions.unmutes.clear()
    client.sent.clear()
    event = ev(eroal, "تستِ سریع")
    consumed = await engine.observe_message(
        bot, event, CHAT, EROAL, sender=eroal, logger=bot.logger)
    ok = await poll_until(lambda: len(actions.mutes) == 1)
    check("در فعال‌سازیِ تازه هشدار ریست شد و دوباره آمد",
          consumed is False and ok and len(client.sent) == 1,
          (actions.mutes, client.sent))
    await engine.wait_idle(timeout=5)
    check("رفعِ سکوت خودکار و سریع انجام شد", actions.unmutes == [(CHAT, EROAL)],
          actions.unmutes)

    # ---- معافیتِ مالک و ادمینِ ثبت‌شده ----
    await engine.set_interval(bot, CHAT, 5, actor_id=OWNER, logger=bot.logger)
    actions.mutes.clear()
    for who, uid in ((owner, OWNER), (admin, ADMIN)):
        event = ev(who, "پیامِ مدیر")
        consumed = await engine.observe_message(
            bot, event, CHAT, uid, sender=who, logger=bot.logger)
        check(f"مدیر/مالک معاف است ({uid})",
              consumed is False and not actions.mutes)
    check("برای مدیرها هیچ سکوتی ثبت نشد", not actions.mutes)

    # ---- سکوتِ مستقل هنگامِ رفعِ اسلومود باز نمی‌شود ----
    event = ev(melika, "سلام")
    consumed = await engine.observe_message(
        bot, event, CHAT, MELIKA, sender=melika, logger=bot.logger)
    ok = await poll_until(lambda: len(actions.mutes) == 1)
    check("کاربرِ بدونِ یوزرنیم هم چرخه گرفت", consumed is False and ok)
    ok = await poll_until(
        lambda: any("کاربر : melika" in t for _p, t, _e in client.sent))
    _mt, _me = next(((_t, _e) for _p, _t, _e in client.sent
                     if "کاربر : melika" in _t), ("", []))
    _mentions = [e for e in _me
                 if type(e).__name__ == "InputMessageEntityMentionName"]
    check("نامِ نمایشیِ کاربرِ بدونِ یوزرنیم منشنِ کلیکیِ پروفایل است",
          ok and len(_mentions) == 1
          and slice16(_mt, _mentions[0]) == "melika"
          and getattr(_mentions[0].user_id, "user_id", None) == MELIKA,
          _mentions)
    cycle = engine.get_state(CHAT)["users"][str(MELIKA)]["cycle"]
    manual_mute_storage.add_manual_mute(CHAT, MELIKA, None, "melika")
    actions.unmutes.clear()
    finished = await engine._finish_cycle(bot, CHAT, MELIKA, cycle,
                                          logger=bot.logger)
    check("با سکوتِ دستیِ مستقل، اسلومود رفعِ سکوت نکرد",
          finished is False and not actions.unmutes, actions.unmutes)
    manual_mute_storage.remove_manual_mute(CHAT, MELIKA)

    # ---- لغوِ محدودیت گروه ----
    event = ev(owner, "لغو محدودیت گروه")
    used = await cmds.handle(bot, event, CHAT, OWNER, owner,
                             "لغو محدودیت گروه", bot.logger)
    check("لغو مصرف شد و قالبش آمد",
          used is True and event.last_text == EXPECTED_CANCELLED,
          repr(event.last_text))
    check("کلِ متنِ لغو Bold است",
          is_bold_whole(event.last_text, event.last_entities))
    check("بعد از لغو محدودیتی نیست", engine.interval_for(CHAT) is None)

    # ---- لغوِ دوباره: بی‌صدا ----
    event = ev(owner, "لغو محدودیت گروه")
    used = await cmds.handle(bot, event, CHAT, OWNER, owner,
                             "لغو محدودیت گروه", bot.logger)
    check("لغوِ بدونِ محدودیتِ فعال پاسخی ندارد",
          used is True and not event.replies)

    # ---- انتخاب با رقمِ فارسی ----
    await cmds.handle(bot, ev(owner, "محدودیت پیام گروه"), CHAT, OWNER, owner,
                      "محدودیت پیام گروه", bot.logger)
    event = ev(owner, "۲")
    await cmds.handle(bot, event, CHAT, OWNER, owner, "۲", bot.logger)
    check("رقمِ فارسیِ «۲» یعنی ۱۰ ثانیه",
          event.last_text == EXPECTED_SET_10 and engine.interval_for(CHAT) == 10,
          repr(event.last_text))
    await engine.cancel_interval(bot, CHAT, actor_id=OWNER, logger=bot.logger)

    # ---- انقضای انتخاب ----
    await cmds.handle(bot, ev(owner, "محدودیت پیام گروه"), CHAT, OWNER, owner,
                      "محدودیت پیام گروه", bot.logger)
    key = (engine.storage.group_key(CHAT), str(OWNER))
    cmds._PENDING[key]["ts"] -= cmds.PENDING_TTL + 1
    check("بعد از انقضا دیگر در انتظار نیست", not cmds.is_awaiting(CHAT, OWNER))
    event = ev(owner, "1")
    used = await cmds.handle(bot, event, CHAT, OWNER, owner, "1", bot.logger)
    check("عدد بعد از انقضا مصرف نمی‌شود", used is False and not event.replies)

    # ---- لاینِ دیسپچ: فرمان و پاسخِ عددی admin می‌مانند ----
    from modules.group_dispatch import (LANE_ADMIN, PRIORITY_ADMIN,  # noqa: E402
                                        classify_priority)
    fake_event = SimpleNamespace(chat_id=CHAT, sender_id=OWNER,
                                 is_private=False, sender=owner)
    check("«محدودیت پیام گروه» روی خطِ admin است",
          classify_priority("محدودیت پیام گروه", fake_event)
          == (PRIORITY_ADMIN, LANE_ADMIN))
    check("«لغو محدودیت گروه» روی خطِ admin است",
          classify_priority("لغو محدودیت گروه", fake_event)
          == (PRIORITY_ADMIN, LANE_ADMIN))
    await cmds.handle(bot, ev(owner, "محدودیت پیام گروه"), CHAT, OWNER, owner,
                      "محدودیت پیام گروه", bot.logger)
    check("پاسخِ عددیِ منو روی خطِ admin است",
          classify_priority("1", fake_event) == (PRIORITY_ADMIN, LANE_ADMIN))

    # ---- پایداری روی دیسک ----
    await cmds.handle(bot, ev(owner, "4"), CHAT, OWNER, owner, "4", bot.logger)
    from modules.manage_features.storage import Storage
    raw = Storage("group_message_limits.json", {"groups": {}}).load()
    group = (raw.get("groups") or {}).get(str(CHAT)) or {}
    check("فاصله روی دیسک ذخیره شد", group.get("interval") == 30, raw)
    await engine.cancel_interval(bot, CHAT, actor_id=OWNER, logger=bot.logger)

    # ---- فقط مالک/ادمینِ ثبت‌شده حقِ استفاده دارند ----
    event = ev(stranger, "محدودیت پیام گروه")
    used = await cmds.handle(bot, event, CHAT, STRANGER, stranger,
                             "محدودیت پیام گروه", bot.logger)
    check("کاربرِ عادی نه منو می‌گیرد نه انتخابی برایش ثبت می‌شود",
          used is True and not event.replies
          and not cmds.is_awaiting(CHAT, STRANGER)
          and engine.interval_for(CHAT) is None)

    event = ev(admin, "محدودیت پیام گروه")
    used = await cmds.handle(bot, event, CHAT, ADMIN, admin,
                             "محدودیت پیام گروه", bot.logger)
    check("ادمینِ ثبت‌شده منو را می‌گیرد",
          used is True and event.last_text == EXPECTED_MENU
          and cmds.is_awaiting(CHAT, ADMIN))

    event = ev(stranger, "1")
    used = await cmds.handle(bot, event, CHAT, STRANGER, stranger, "1",
                             bot.logger)
    check("عددِ کاربرِ عادی انتخابِ ادمین را مصرف نمی‌کند",
          used is False and not event.replies
          and cmds.is_awaiting(CHAT, ADMIN)
          and engine.interval_for(CHAT) is None)

    event = ev(admin, "2")
    used = await cmds.handle(bot, event, CHAT, ADMIN, admin, "2", bot.logger)
    check("ادمینِ ثبت‌شده انتخاب می‌کند و محدودیت تنظیم می‌شود",
          used is True and event.last_text == EXPECTED_SET_10
          and engine.interval_for(CHAT) == 10)

    event = ev(stranger, "لغو محدودیت گروه")
    used = await cmds.handle(bot, event, CHAT, STRANGER, stranger,
                             "لغو محدودیت گروه", bot.logger)
    check("کاربرِ عادی نمی‌تواند محدودیت را لغو کند",
          used is True and not event.replies
          and engine.interval_for(CHAT) == 10)

    event = ev(owner, "لغو محدودیت گروه")
    used = await cmds.handle(bot, event, CHAT, OWNER, owner,
                             "لغو محدودیت گروه", bot.logger)
    check("مالکِ ثبت‌شده لغو می‌کند",
          used is True and event.last_text == EXPECTED_CANCELLED
          and engine.interval_for(CHAT) is None)
    await engine.wait_idle(timeout=3)


def main():
    group_storage.set_group_owner(CHAT, OWNER)
    admin_storage.add_admin(CHAT, ADMIN, "admin1", "Admin")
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
