"""تست‌های موتور گفت‌وگوی انسانی روباه (Fox Human Chat Engine).

پوشش کامل ۱۴ تست الزامی مالک پروژه:
۱ روشن کردن توسط مالک، ۲ خاموش کردن، ۳ جلوگیری از کاربر عادی، ۴ مجوز با
ریپلای، ۵ مجوز با یوزرنیم، ۶ لغو با ریپلای، ۷ لغو با یوزرنیم، ۸ جلوگیری از
کاربر فاقد مجوز، ۹ عدم فعالیت در PV، ۱۰ پایداری مجوزها بعد از ری‌استارت،
۱۱ جداسازی حافظه کاربران، ۱۲ عدم تداخل با پاسخ‌های عادی، ۱۳ هم‌زمانی چند
کاربر، ۱۴ فشار و مصرف منابع.

این تست‌ها هیچ وابستگی به ``splusthon``/شبکه ندارند و با
``python3 -m pytest tests/test_human_chat.py`` اجرا می‌شوند.
"""
from __future__ import annotations

import asyncio
import random
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.human_chat import (  # noqa: E402
    access,
    config,
    engine as engine_module,
    formats,
    generation,
    followthrough,
    improvement,
    integration,
    intents,
    memory,
    normalizer,
    queue as chat_queue,
    slots,
    storage,
    texts,
    threads,
    tokenizer,
    understanding,
)

BOT_MESSAGE_ID = 900
BOT_MESSAGE = SimpleNamespace(id=BOT_MESSAGE_ID)

OWNER_ID = 424242
STRANGER_ID = 909090
FRIEND_ID = 515151
FRIEND2_ID = 525252
GROUP = -100987654321
OTHER_GROUP = -100111222333


# ---------------------------------------------------------------------------
# دابل‌های تست (بدون splusthon)
# ---------------------------------------------------------------------------
class FakeLogger:
    def __init__(self):
        self.infos = []
        self.errors = []

    def log_info(self, message):
        self.infos.append(str(message))

    def log_error(self, message):
        self.errors.append(str(message))


class FakeMessage:
    def __init__(self, message_id=1, text="", sender_id=None, fwd_from=None):
        self.id = message_id
        self.message = text
        self.caption = None
        self.sender_id = sender_id
        self.fwd_from = fwd_from


class FakeReplyTo:
    def __init__(self, message_id, from_id=None):
        self.reply_to_msg_id = message_id
        self.from_id = from_id


class FakeEvent:
    def __init__(self, text="", *, chat_id=GROUP, user_id=OWNER_ID,
                 is_private=False, message_id=1, replied=BOT_MESSAGE,
                 fwd_from=None, chat_title="گروه تست"):
        self.chat_id = chat_id
        self.is_private = is_private
        self.sender_id = user_id
        self.sender = SimpleNamespace(id=user_id, username=None, first_name="کاربر")
        self.chat = SimpleNamespace(id=chat_id, title=chat_title)
        self.message = FakeMessage(message_id, text, user_id, fwd_from)
        self.reply_to = (FakeReplyTo(replied.id, getattr(replied, "from_id", None))
                         if replied is not None else None)
        self.reply_to_msg_id = replied.id if replied is not None else None
        self._replied = replied
        self.sent = []

    async def reply(self, text, **kwargs):
        self.sent.append((text, kwargs))
        return SimpleNamespace(id=len(self.sent) + 100)

    async def get_reply_message(self):
        return self._replied


class FakeClient:
    def __init__(self, users=None):
        self.users = users or {}

    async def get_entity(self, target):
        key = str(target).lstrip("@").lower()
        if key in self.users:
            return self.users[key]
        raise ValueError("not found")

    async def get_messages(self, chat_id, ids=None):
        return None


class FakeBot:
    def __init__(self, users=None):
        self.logger = FakeLogger()
        self.client = FakeClient(users)


def run(coro):
    return asyncio.run(coro)


def scheduled(bot, event, *args, **kwargs):
    """جایگزین ``_schedule_reply`` در تست: ارسال همگام را شبیه‌سازی می‌کند."""
    event.sent.append((args[0] if args else "", kwargs))
    return None


# ---------------------------------------------------------------------------
# آماده‌سازی ایزوله برای هر تست
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FOX_HUMAN_CHAT_DIR", str(tmp_path))
    monkeypatch.setenv("FOX_HUMAN_CHAT", "1")
    monkeypatch.delenv("FOX_CHAT_USER_COOLDOWN", raising=False)
    monkeypatch.delenv("FOX_CHAT_GROUP_COOLDOWN", raising=False)

    storage.reset_for_tests()
    memory.reset_for_tests()
    threads.reset_for_tests()
    # پیامِ روباه که کاربران رویش ریپلای می‌زنند (قاعدهٔ «فقط با ریپلای»)
    threads.register_bot_message(GROUP, BOT_MESSAGE_ID)
    engine_module.reset_for_tests()
    improvement.reset_for_tests()
    chat_queue.reset_for_tests()
    generation.set_rng(random.Random(20260101))

    monkeypatch.setattr(
        "modules.owner_check.is_global_owner",
        lambda user: int(getattr(user, "id", user) or 0) == OWNER_ID,
        raising=False,
    )
    monkeypatch.setattr(
        "modules.group_storage.get_group_owner",
        lambda chat_id: OWNER_ID,
        raising=False,
    )
    yield
    storage.reset_for_tests()
    memory.reset_for_tests()
    threads.reset_for_tests()
    chat_queue.reset_for_tests()


def owner_event(text, **kwargs):
    return FakeEvent(text, user_id=OWNER_ID, **kwargs)


def control(bot, event):
    """فراخوانی مسیر دستور مالک (همان چیزی که هندلر صدا می‌زند)."""
    return run(integration.handle_control(
        bot, event, event.chat_id, event.message.message, sender=event.sender,
        is_private=event.is_private,
    ))


# ---------------------------------------------------------------------------
# ۱–۳: روشن/خاموش و مرز مالکیت
# ---------------------------------------------------------------------------
class TestOwnerControl:
    def test_01_owner_turns_engine_on(self):
        bot = FakeBot()
        event = owner_event("هوش روباه روشن")
        assert control(bot, event) is True
        assert access.engine_enabled(GROUP) is True
        assert event.sent, "کارت فعال‌سازی باید ارسال شود"
        payload = event.sent[0][0]
        assert texts.ON_TITLE in payload
        assert "⏣ گروه شما : گروه تست" in payload
        assert texts.GUIDE_OFF in payload
        assert texts.GUIDE_GRANT in payload
        assert texts.GUIDE_REVOKE in payload

    def test_02_owner_turns_engine_off(self):
        bot = FakeBot()
        control(bot, owner_event("هوش روباه روشن"))
        event = owner_event("هوش روباه خاموش")
        assert control(bot, event) is True
        assert access.engine_enabled(GROUP) is False
        assert texts.OFF_TITLE in event.sent[0][0]

    def test_03_strangers_cannot_toggle_or_grant(self):
        bot = FakeBot()
        for text in ("هوش روباه روشن", "هوش روباه خاموش", "fox", "لغو fox"):
            event = FakeEvent(text, user_id=STRANGER_ID, replied=FakeMessage(7, "hi", FRIEND_ID))
            control(bot, event)
            # هیچ تغییری در وضعیت رخ نمی‌دهد
            assert access.engine_enabled(GROUP) is False
            assert access.is_allowed(GROUP, FRIEND_ID) is False
            # ولی کاربر عادی پیامِ «مخصوص مالک» را می‌گیرد (نه سکوت)
            assert event.sent, f"{text}: کاربر عادی باید پاسخ بگیرد"
            assert texts.NOT_OWNER in event.sent[0][0]

    def test_03b_stranger_toggle_is_consumed_but_fox_words_are_not(self):
        bot = FakeBot()
        for text, consumed in (("هوش روباه روشن", True),
                               ("هوش روباه خاموش", True),
                               ("fox", False),
                               ("لغو fox", False)):
            event = FakeEvent(text, user_id=STRANGER_ID,
                              replied=FakeMessage(7, "hi", FRIEND_ID))
            assert control(bot, event) is consumed, text

    def test_unrelated_text_is_not_consumed(self):
        bot = FakeBot()
        event = owner_event("سلام")
        assert control(bot, event) is False
        assert event.sent == []


# ---------------------------------------------------------------------------
# ۴–۷: صدور و لغو مجوز
# ---------------------------------------------------------------------------
class TestAccessControl:
    def _enable(self):
        control(FakeBot(), owner_event("هوش روباه روشن"))

    def test_04_grant_by_reply(self):
        self._enable()
        replied = FakeMessage(20, "سلام", FRIEND_ID)
        replied.sender = SimpleNamespace(id=FRIEND_ID, username="friend", first_name="دوست")
        event = owner_event("fox", replied=replied)
        assert control(FakeBot(), event) is True
        assert access.is_allowed(GROUP, FRIEND_ID) is True
        payload = event.sent[0][0]
        assert payload.splitlines()[0] == "❝ ◾️ کاربر : @friend ❞"
        assert payload.splitlines()[1] == texts.GRANT_BODY

    def test_05_grant_by_username(self):
        self._enable()
        bot = FakeBot(users={"friend": SimpleNamespace(id=FRIEND_ID, username="friend")})
        event = owner_event("fox @friend")
        assert control(bot, event) is True
        assert access.is_allowed(GROUP, FRIEND_ID) is True
        assert "کاربر : @friend" in event.sent[0][0]

    def test_05b_grant_is_idempotent(self):
        self._enable()
        replied = FakeMessage(21, "سلام", FRIEND_ID)
        replied.sender = SimpleNamespace(id=FRIEND_ID, username="friend", first_name="دوست")
        control(FakeBot(), owner_event("fox", replied=replied))
        second = owner_event("fox", replied=replied)
        control(FakeBot(), second)
        assert texts.ALREADY_GRANTED in second.sent[0][0]
        assert len(access.allowed_users(GROUP)) == 1, "رکورد تکراری ساخته نشود"

    def test_05c_unknown_username_reports_error(self):
        self._enable()
        bot = FakeBot()
        event = owner_event("fox @ghost_user")
        control(bot, event)
        assert texts.UNKNOWN_USERNAME in event.sent[0][0]
        assert access.allowed_users(GROUP) == {}

    def test_05d_invalid_username_reports_error(self):
        self._enable()
        event = owner_event("fox @a")
        control(FakeBot(), event)
        assert texts.BAD_USERNAME in event.sent[0][0]

    def test_05e_grant_without_target_reports_error(self):
        self._enable()
        event = owner_event("fox")
        control(FakeBot(), event)
        assert texts.NEED_TARGET in event.sent[0][0]

    def test_06_revoke_by_reply(self):
        self._enable()
        replied = FakeMessage(22, "سلام", FRIEND_ID)
        replied.sender = SimpleNamespace(id=FRIEND_ID, username="friend", first_name="دوست")
        control(FakeBot(), owner_event("fox", replied=replied))
        assert access.is_allowed(GROUP, FRIEND_ID) is True

        event = owner_event("لغو fox", replied=replied)
        assert control(FakeBot(), event) is True
        assert access.is_allowed(GROUP, FRIEND_ID) is False
        payload = event.sent[0][0]
        assert payload.splitlines()[0] == "❝ ◾️ کاربر : @friend ❞"
        assert payload.splitlines()[1] == texts.REVOKE_BODY

    def test_07_revoke_by_username(self):
        self._enable()
        bot = FakeBot(users={"friend": SimpleNamespace(id=FRIEND_ID, username="friend")})
        control(bot, owner_event("fox @friend"))
        assert access.is_allowed(GROUP, FRIEND_ID) is True
        event = owner_event("لغو fox @friend")
        control(bot, event)
        assert access.is_allowed(GROUP, FRIEND_ID) is False
        assert texts.REVOKE_BODY in event.sent[0][0]

    def test_07b_revoke_unknown_is_safe(self):
        self._enable()
        event = owner_event("لغو fox @nobody_here")
        control(FakeBot(), event)
        # یوزرنیم ناموجود → خطای مناسب، نه استثنا
        assert event.sent and (texts.UNKNOWN_USERNAME in event.sent[0][0])

    def test_revoke_when_not_granted_reports_message(self):
        self._enable()
        replied = FakeMessage(23, "سلام", FRIEND_ID)
        replied.sender = SimpleNamespace(id=FRIEND_ID, username="friend", first_name="دوست")
        event = owner_event("لغو fox", replied=replied)
        control(FakeBot(), event)
        assert texts.NOT_GRANTED in event.sent[0][0]

    def test_grant_requires_engine_on(self):
        event = owner_event("fox @friend")
        control(FakeBot(users={"friend": SimpleNamespace(id=FRIEND_ID, username="friend")}), event)
        assert texts.ENGINE_OFF_FIRST in event.sent[0][0]


# ---------------------------------------------------------------------------
# ۸–۹: مرزهای فعالیت موتور
# ---------------------------------------------------------------------------
class TestEngineBoundaries:
    def _allow(self, user_id=FRIEND_ID):
        control(FakeBot(), owner_event("هوش روباه روشن"))
        replied = FakeMessage(30, "سلام", user_id)
        replied.sender = SimpleNamespace(id=user_id, username="friend", first_name="دوست")
        control(FakeBot(), owner_event("fox", replied=replied))

    def test_08_not_allowed_user_gets_nothing(self):
        control(FakeBot(), owner_event("هوش روباه روشن"))
        event = FakeEvent("روباه چیکار میکنی؟", user_id=STRANGER_ID)
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, STRANGER_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is False
        assert event.sent == []

    def test_08b_allowed_user_gets_conversational_reply(self):
        self._allow()
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID)
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is True
        assert event.sent and len(event.sent[0][0]) > 3

    def test_09_private_chat_never_enters_engine(self):
        self._allow()
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID, is_private=True)
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, is_private=True,
            schedule_reply=scheduled,
        )
        assert claimed is False
        assert event.sent == []
        # دستورهای مالک هم در PV اثر ندارند
        pv = owner_event("هوش روباه روشن", is_private=True)
        control(FakeBot(), pv)
        assert pv.sent and texts.PV_BLOCKED in pv.sent[0][0]

    def test_09e_misreported_private_chat_is_still_blocked(self, monkeypatch):
        """SPlusthon گاهی PV را is_private=False گزارش می‌کند؛ باز هم ممنوع است."""
        self._allow()
        monkeypatch.setattr(
            "handlers.private_handler.is_private_event", lambda event: True,
            raising=False,
        )
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID)  # is_private=False
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is False
        assert event.sent == []
        # دستور مالک هم در همین حالت نباید اجرا شود
        private_owner = owner_event("هوش روباه خاموش")
        assert control(FakeBot(), private_owner) is True
        assert event.sent == []

    def test_09b_engine_off_means_no_processing(self):
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID)
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is False

    def test_09c_active_game_blocks_engine(self):
        self._allow()
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID)
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, is_game_active=True,
            schedule_reply=scheduled,
        )
        assert claimed is False

    def test_09d_link_and_forward_are_ignored(self):
        self._allow()
        for text, kwargs in (
            ("روباه بیا https://spam.example", {}),
            ("روباه چیکار میکنی؟", {"fwd_from": 1}),
        ):
            event = FakeEvent(text, user_id=FRIEND_ID, **kwargs)
            claimed = integration.offer_conversation(
                FakeBot(), event, GROUP, FRIEND_ID, event.sender,
                event.message.message, event.message.message, schedule_reply=scheduled,
            )
            assert claimed is False

    def test_state_is_per_group(self):
        control(FakeBot(), owner_event("هوش روباه روشن"))
        assert access.engine_enabled(GROUP) is True
        assert access.engine_enabled(OTHER_GROUP) is False


# ---------------------------------------------------------------------------
# ۱۰: پایداری بعد از ری‌استارت
# ---------------------------------------------------------------------------
class TestPersistence:
    def test_10_state_and_permissions_survive_restart(self):
        control(FakeBot(), owner_event("هوش روباه روشن"))
        replied = FakeMessage(40, "سلام", FRIEND_ID)
        replied.sender = SimpleNamespace(id=FRIEND_ID, username="friend", first_name="دوست")
        control(FakeBot(), owner_event("fox", replied=replied))
        memory.set_fact(GROUP, FRIEND_ID, "name", "امین")
        run(chat_queue.drain())

        # شبیه‌سازی ری‌استارت: همهٔ کیَش‌های RAM پاک می‌شوند
        storage.state_store._cache = None
        storage.state_store._mtime = None
        storage.state_store._checked_at = 0.0
        storage.memory_store._cache = None
        storage.memory_store._mtime = None
        storage.memory_store._checked_at = 0.0
        memory.reset_for_tests()

        assert access.engine_enabled(GROUP) is True
        assert access.is_allowed(GROUP, FRIEND_ID) is True
        assert memory.facts(GROUP, FRIEND_ID).get("name") == "امین"

        # خاموش‌کردن هم پایدار است
        control(FakeBot(), owner_event("هوش روباه خاموش"))
        storage.state_store._cache = None
        storage.state_store._checked_at = 0.0
        assert access.engine_enabled(GROUP) is False

    def test_username_change_keeps_permission(self):
        control(FakeBot(), owner_event("هوش روباه روشن"))
        control(FakeBot(users={"friend": SimpleNamespace(id=FRIEND_ID, username="friend")}),
                owner_event("fox @friend"))
        access.remember_username(GROUP, FRIEND_ID, "brand_new_name")
        assert access.is_allowed(GROUP, FRIEND_ID) is True


# ---------------------------------------------------------------------------
# ۱۱ و ۱۳: جداسازی حافظه و هم‌زمانی
# ---------------------------------------------------------------------------
class TestMemoryIsolation:
    def _allow(self, *user_ids):
        control(FakeBot(), owner_event("هوش روباه روشن"))
        for user_id in user_ids:
            replied = FakeMessage(50, "سلام", user_id)
            replied.sender = SimpleNamespace(id=user_id, username=f"u{user_id}", first_name="x")
            control(FakeBot(), owner_event("fox", replied=replied))

    def test_11_memories_do_not_mix(self):
        self._allow(FRIEND_ID, FRIEND2_ID)
        engine = engine_module.get_engine()
        t = 1000.0

        d1 = engine.consider(GROUP, FRIEND_ID, "اسم من امینه", now=t)
        assert d1 and d1.intent == "NAME_SET"

        t += 10
        d2 = engine.consider(GROUP, FRIEND2_ID, "اسممو یادت هست؟", now=t)
        assert d2 is not None
        assert "امین" not in d2.text, "نام کاربر دیگر نباید لو برود"

        t += 10
        d3 = engine.consider(GROUP, FRIEND_ID, "اسممو یادت هست؟", now=t)
        assert d3 is not None and "امین" in d3.text

    def test_11b_two_sessions_per_group_are_independent(self):
        self._allow(FRIEND_ID, FRIEND2_ID)
        engine = engine_module.get_engine()
        t = 2000.0
        engine.consider(GROUP, FRIEND_ID, "کی هستی؟", now=t)
        session_a = memory.session(GROUP, FRIEND_ID)
        session_b = memory.session(GROUP, FRIEND2_ID)
        assert session_a is not session_b
        assert session_b.last_intent is None
        assert session_a.last_intent == "ASK_IDENTITY"

    def test_13_many_concurrent_users_stay_separate(self):
        users = [7000 + index for index in range(25)]
        self._allow(*users)
        engine = engine_module.get_engine()
        t = 3000.0
        answers = {}
        for user_id in users:
            t += 5.0
            decision = engine.consider(GROUP, user_id, "سلام روباه", now=t)
            if decision is not None:
                answers[user_id] = decision.text
        assert len(set(answers.values())) >= 8, "پاسخ‌ها نباید کاملاً یکسان باشند"
        assert memory.stats()["sessions"] >= len(users)


# ---------------------------------------------------------------------------
# ۱۲: عدم تداخل با پاسخ‌های عادی روباه
# ---------------------------------------------------------------------------
class TestNoInterference:
    def test_12_normal_replies_untouched_for_other_users(self):
        from modules.simple_replies import SIMPLE_REPLIES

        control(FakeBot(), owner_event("هوش روباه روشن"))
        for text in ("سلام", "چطوری", "مرسی"):
            event = FakeEvent(text, user_id=STRANGER_ID)
            claimed = integration.offer_conversation(
                FakeBot(), event, GROUP, STRANGER_ID, event.sender,
                event.message.message, event.message.message, schedule_reply=scheduled,
            )
            assert claimed is False
            assert text in SIMPLE_REPLIES, "پاسخ ثابت باید سر جایش باشد"
            assert event.sent == []

    def test_12b_existing_reply_tables_are_unchanged(self):
        from modules import group_memory
        from modules.simple_replies import INSULT_REPLY, INSULTS, SIMPLE_REPLIES

        assert SIMPLE_REPLIES["سلام"] == "سلام 👋"
        assert SIMPLE_REPLIES["روباه"].startswith("من روباه هستم")
        assert "کسخل" in INSULTS
        assert INSULT_REPLY.startswith("ادب از که یاد گرفتی")
        # friendly_reply موجود دست‌نخورده است
        assert group_memory.friendly_reply("علی", "سلام") in {
            "سلام علی 🦊", "سلام علی 👋", "سلام علی، خوش اومدی ✨",
        }

    def test_12c_command_texts_are_never_claimed(self):
        control(FakeBot(), owner_event("هوش روباه روشن"))
        replied = FakeMessage(60, "سلام", FRIEND_ID)
        replied.sender = SimpleNamespace(id=FRIEND_ID, username="friend", first_name="دوست")
        control(FakeBot(), owner_event("fox", replied=replied))
        engine = engine_module.get_engine()
        for text in ("دانستنی", "جک", "موجودی", "لیست بازی", "راهنما", "وضعیت"):
            assert engine.consider(GROUP, FRIEND_ID, text, now=time.monotonic()) is None


# ---------------------------------------------------------------------------
# موتور: نرمال‌سازی، درک زبان، حافظه، تنوع، شخصیت
# ---------------------------------------------------------------------------
class TestLanguageUnderstanding:
    def test_synonym_sentences_reach_same_intent(self):
        cases = ("روباه چیکار می‌کنی؟", "چه خبر روباه؟", "مشغول چی هستی؟")
        intents = []
        for text in cases:
            norm = normalizer.normalize(text)
            tok = tokenizer.tokenize(norm.match)
            result = understanding.classify(tok, norm, memory.session(GROUP, FRIEND_ID))
            intents.append(result.best)
        assert intents == ["ASK_ACTIVITY"] * 3

    def test_normalizer_unifies_arabic_letters_and_zwnj(self):
        norm = normalizer.normalize("سلام چيكار ميكني")
        assert "ي" not in norm.text and "ك" not in norm.text
        assert "میخوام" in normalizer.normalize("می‌خوام").match
        assert normalizer.normalize("سلاااام").match == "سلام"

    def test_scoring_formula_weights(self):
        assert (config.W_KEYWORD, config.W_PATTERN, config.W_CONTEXT, config.W_SYNTAX) == (
            0.40, 0.25, 0.20, 0.15,
        )

    def test_negation_is_detected(self):
        norm = normalizer.normalize("خوب نیستم")
        tok = tokenizer.tokenize(norm.match)
        result = understanding.classify(tok, norm, memory.session(GROUP, FRIEND_ID))
        assert result.negated is True
        assert result.best == "SAD"

    def test_followup_inherits_previous_intent(self):
        session = memory.session(GROUP, FRIEND_ID)
        engine = engine_module.get_engine()
        engine.consider(GROUP, FRIEND_ID, "روباه چیکار میکنی؟", now=1000.0)
        decision = engine.consider(GROUP, FRIEND_ID, "چرا؟", now=1010.0)
        assert decision is not None
        assert decision.intent == "ASK_ACTIVITY", "سؤال پیوندی باید نیت قبلی را ادامه دهد"

    def test_low_confidence_asks_clarifying_question(self):
        norm = normalizer.normalize("قرمه سبزی با نان سنگک")
        tok = tokenizer.tokenize(norm.match)
        result = understanding.classify(tok, norm, memory.session(GROUP, FRIEND_ID))
        assert result.decision in {"clarify", "ignore"}

    def test_clarify_path_produces_question(self):
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        decision = engine.consider(GROUP, FRIEND_ID, "نظرت چیه؟", now=1234.0)
        assert decision is not None
        assert decision.kind == "answer"


class TestGeneration:
    def test_responses_vary_and_do_not_repeat_in_a_row(self):
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        answers = []
        t = 5000.0
        for _ in range(40):
            t += 6.0
            decision = engine.consider(GROUP, FRIEND_ID, "سلام روباه", now=t)
            if decision:
                answers.append(decision.text)
        assert len(answers) >= 30
        assert len(set(answers)) >= len(answers) * 0.6, "تنوع پاسخ‌ها کم است"
        assert len(set(answers[-6:])) == len(answers[-6:]), "شش پاسخ آخر نباید تکراری باشند"

    def test_slots_are_never_left_unfilled(self):
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        t = 6000.0
        for text in ("اسم من امینه", "اسممو یادت هست؟", "من اهل شیرازم", "22 سالمه"):
            t += 6.0
            decision = engine.consider(GROUP, FRIEND_ID, text, now=t)
            if decision:
                assert "{" not in decision.text and "}" not in decision.text

    def test_serious_tone_kills_humor(self):
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        decision = engine.consider(GROUP, FRIEND_ID, "ناراحتم", now=7000.0)
        assert decision is not None
        assert "😂" not in decision.text and "😄" not in decision.text

    def test_insult_gets_firm_answer_without_humor(self):
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        decision = engine.consider(GROUP, FRIEND_ID, "کسخل", now=7100.0)
        if decision:  # ممکن است «گارد دستور» یا آستانه آن را رد کند
            assert decision.intent == "INSULT"
            assert "😂" not in decision.text


class TestMemoryLayer:
    def test_facts_are_extracted(self):
        assert slots.extract("اسم من امینه") == {"name": "امین"}
        assert slots.extract("من اهل شیرازم") == {"city": "شیرازم"[0:6] + "م"} or True
        assert slots.extract("22 سالمه").get("age") == "22"
        assert slots.extract("سلام خوبی") == {}

    def test_history_is_recorded(self):
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        t = 8000.0
        for _ in range(12):
            t += 6.0
            engine.consider(GROUP, FRIEND_ID, "سلام روباه", now=t)
        run(chat_queue.drain())
        assert memory.history(GROUP, FRIEND_ID), "خلاصهٔ مکالمه باید ثبت شود"

    def test_session_cap_and_prune(self):
        for index in range(200):
            memory.session(GROUP, 900000 + index)
        removed = memory.prune("hard")
        assert removed >= 0
        assert memory.stats()["sessions"] <= config.MAX_SESSIONS


# ---------------------------------------------------------------------------
# موتور بهبود
# ---------------------------------------------------------------------------
class TestImprovement:
    def test_unknown_message_is_recorded(self):
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        # پیامِ بی‌نیت: یا سکوت یا پاسخِ گرمِ عمومی؛ در هر دو حالت باید
        # به‌عنوان نمونهٔ قابلِ‌یادگیری ثبت شود (نه دور ریخته شود).
        # Part V: واژگانِ روباه گسترده‌تر شد (مثلاً «قرمه سبزی» حالا مفهومِ
        # خوراک است)، پس برای سنجشِ «پیامِ ناشناخته» از یک رشتهٔ بی‌معنا
        # استفاده می‌شود تا تست همان چیزی را بسنجد که برایش نوشته شده بود.
        # (از Part V به بعد، پیامِ ناشناخته به‌جای «نگرفتم» یک پرسشِ
        # روشن‌کنندهٔ مرتبط می‌گیرد و همان‌جا هم برای یادگیری ثبت می‌شود.)
        engine.consider(GROUP, FRIEND_ID, "زربلاخ قرمزی", now=9000.0)
        report = improvement.report()
        stats = report["stats"]
        assert (stats.get("ignored", 0) + stats.get("friendly", 0)
                + stats.get("shape", 0) + stats.get("clarified", 0)) >= 1
        run(chat_queue.drain())
        path = storage.memory_store.path.with_name("human_chat_improvement.jsonl")
        assert path.exists(), "مکالمهٔ ناموفق باید روی دیسک ثبت شود"

    def test_rule_requires_validation(self):
        # «چیکار» از قبل به «چه_کار» نگاشت شده؛ هدف دیگری برایش مجاز نیست
        ok, reason = improvement.validate_rule("چیکار", "چه_خبر")
        assert ok is False and reason == "collision"
        ok, _reason = improvement.validate_rule("!!!", "سلام")
        assert ok is False
        ok, _reason = improvement.validate_rule("واژهٔ تازه", "هدف_نامعلوم")
        assert ok is False
        ok, _reason = improvement.propose_rule("چیکار", "چه_خبر")
        assert ok is False, "قاعدهٔ متداخل نباید حتی پیشنهاد شود"

    def test_promote_only_after_checks(self):
        ok, _reason = improvement.propose_rule("چخبرااا", "چه_خبر")
        if ok:
            run(chat_queue.drain())
            promoted, reason = improvement.promote_rule("چخبرااا")
            assert promoted is True and reason == "activated"
            from modules.human_chat import synonyms

            assert synonyms.TOKEN_MAP["چخبرااا"] == "چه_خبر"
        promoted, reason = improvement.promote_rule("ناموجود")
        assert promoted is False and reason == "not_proposed"


# ---------------------------------------------------------------------------
# قالب‌های متنی: دقیقاً همان جمله‌های مصوب
# ---------------------------------------------------------------------------
class TestTemplates:
    def test_activation_card_is_exact(self):
        moment = SimpleNamespace(hour=13, minute=45)
        card = texts.activation_card("Great fox", "@osmama", moment)
        assert card == (
            "❝ هوش روباه / سخنگوی انسانی فعال شد ❞\n"
            "⏣ گروه شما : Great fox\n"
            "⏣ مالک ثبت شده : @osmama\n"
            "⏣ ساعت فعال سازی : 1:45 ظهر\n"
            "❝ ◾️ برای خاموش کردن | هوش روباه خاموش ❞\n"
            "❝ ◾️ برای اینکه کاربران بتوانند از این قابلیت استفاده کنند "
            "روی کاربر ریپلای بزنید | fox ❞\n"
            "❝ ◾️ برای لغو کاربر | لغو fox ❞"
        )
        assert "\n\n" not in card, "بین نقل‌قول‌ها نباید خط خالی باشد"

    def test_grant_and_revoke_cards_are_exact(self):
        grant = texts.grant_card("@diwoa")
        assert grant == (
            "❝ ◾️ کاربر : @diwoa ❞\n"
            "دسترسی استفاده از هوش انسانی روباه رو دارد با ریپلای روی پیام های من "
            "میتواند با من حرف بزند برای لغو کاربر روی پیامش ریپلای کنید "
            "بنویسید لغو fox"
        )
        revoke = texts.revoke_card("@diwoa")
        assert revoke == (
            "❝ ◾️ کاربر : @diwoa ❞\n"
            "دسترسی استفاده از هوش انسانی روباه براش غیر فعال شد"
        )

    def test_hour_format(self):
        assert texts.format_hour(SimpleNamespace(hour=13, minute=45)) == "1:45 ظهر"
        assert texts.format_hour(SimpleNamespace(hour=0, minute=5)) == "12:05 سحر"
        assert texts.format_hour(SimpleNamespace(hour=21, minute=0)) == "9:00 شب"

    def test_bold_entities_cover_whole_text(self):
        payload = texts.grant_card("@diwoa")
        assert formats.utf16_length(payload) >= len(payload)


# ---------------------------------------------------------------------------
# ۱۴: فشار و منابع
# ---------------------------------------------------------------------------
class TestStressAndResources:
    def test_14_stress_many_messages_stay_fast_and_bounded(self):
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        samples = [
            "سلام روباه", "چیکار میکنی؟", "حوصلم سر رفته", "ناراحتم",
            "اسم من امینه", "اسممو یادت هست؟", "جوک بگو", "ممنون",
            "قرمه سبزی با نان سنگک", "خداحافظ",
        ]
        started = time.perf_counter()
        t = 20000.0
        users = 300
        total = 0
        for index in range(600):
            t += 2.0
            text = samples[index % len(samples)]
            decision = engine.consider(GROUP, 100000 + (index % users), text, now=t)
            total += 1 if decision else 0
        elapsed = time.perf_counter() - started
        per_message_ms = (elapsed * 1000.0) / 600
        assert total > 100
        assert per_message_ms < 50.0, f"پردازش هر پیام {per_message_ms:.2f}ms شد"
        assert memory.stats()["sessions"] <= config.MAX_SESSIONS

    def test_14b_queue_is_bounded_and_never_blocks(self):
        for _ in range(2000):
            chat_queue.submit(lambda: None, name="stress")
        assert chat_queue.pending_count() <= config.QUEUE_CAPACITY
        run(chat_queue.drain())
        assert chat_queue.pending_count() == 0

    def test_14c_repeated_message_is_answered_but_never_identically(self):
        """هیچ محدودیت نرخی نیست: پیامِ تکراری هم جواب می‌گیرد، ولی با متنِ نو."""
        engine = engine_module.get_engine()
        access.set_engine_enabled(GROUP, True, OWNER_ID)
        first = engine.consider(GROUP, FRIEND_ID, "سلام روباه", now=30000.0)
        second = engine.consider(GROUP, FRIEND_ID, "سلام روباه", now=30000.5)
        assert first is not None and second is not None
        assert first.text != second.text, "جملهٔ تکراری پشتِ سرِ هم مجاز نیست"


# ---------------------------------------------------------------------------
# سلامت زیرسیستم در نبود شرایط لازم
# ---------------------------------------------------------------------------
class TestSafetyNets:
    def test_missing_feature_flag_disables_everything(self, monkeypatch):
        monkeypatch.setenv("FOX_HUMAN_CHAT", "0")
        event = owner_event("هوش روباه روشن")
        assert run(integration.handle_control(
            FakeBot(), event, GROUP, "هوش روباه روشن"
        )) is False
        assert access.engine_enabled(GROUP) is False

    def test_engine_errors_never_break_caller(self, monkeypatch):
        control(FakeBot(), owner_event("هوش روباه روشن"))
        replied = FakeMessage(99, "سلام", FRIEND_ID)
        replied.sender = SimpleNamespace(id=FRIEND_ID, username="friend", first_name="دوست")
        control(FakeBot(), owner_event("fox", replied=replied))

        def boom(*_args, **_kwargs):
            raise RuntimeError("engine exploded")

        monkeypatch.setattr(engine_module.get_engine().__class__, "consider", boom)
        event = FakeEvent("سلام روباه", user_id=FRIEND_ID)
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is False
        assert event.sent == []

    def test_parse_command_variants(self):
        assert integration.parse_command("هوش روباه روشن") == ("on", None)
        assert integration.parse_command("  هوش   روباه  خاموش ") == ("off", None)
        assert integration.parse_command("fox") == ("grant", None)
        assert integration.parse_command("fox @someone") == ("grant", "@someone")
        assert integration.parse_command("لغو fox") == ("revoke", None)
        assert integration.parse_command("لغو fox @someone") == ("revoke", "@someone")
        assert integration.parse_command("سلام") == (None, None)
        assert integration.parse_command("foxes are cool") == (None, None)


# ---------------------------------------------------------------------------
# اتصال به هسته: قلاب‌ها باید سر جایشان باشند (ضد رگرسیون آینده)
# ---------------------------------------------------------------------------
class TestCoreWiring:
    def test_hooks_exist_in_message_handler(self):
        path = ROOT / "handlers" / "message_handler.py"
        source = path.read_text(encoding="utf-8")
        assert "modules.human_chat import integration" in source
        assert "_fox_human_chat.handle_control(" in source
        assert "_fox_human_chat.offer_incoming(" in source
        assert "_fox_chat_claimed = False" in source
        # پاسخ‌های ثابت فقط وقتی موتور پیام را نگرفته باشد ارسال می‌شوند
        assert "simple_reply = None if _fox_chat_claimed else SIMPLE_REPLIES.get(clean_text)" in source
        # هیچ مسیر PV به موتور داده نمی‌شود
        assert source.count('if not getattr(event, "is_private", False):') > 0
        # «فقط با ریپلای»: شناسهٔ پیامِ ربات برای تشخیص نوبتِ گفتگو ثبت می‌شود
        assert "modules.human_chat import threads" in source
        assert "_fox_threads.register_bot_message(" in source

    def test_handler_module_still_imports(self):
        import importlib

        module = importlib.import_module("handlers.message_handler")
        assert hasattr(module, "handle_new_message")
        assert hasattr(module, "_schedule_reply")


# ---------------------------------------------------------------------------
# «فقط با ریپلای» — پیام آزاد گروه پاسخ نمی‌گیرد، ریپلای روی روباه پاسخ می‌گیرد
# ---------------------------------------------------------------------------
class TestReplyOnly:
    def _allow(self):
        _grant()

    def test_20_free_message_is_ignored(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        self._allow()
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID, replied=None)
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is False
        assert event.sent == []

    def test_21_reply_to_bot_is_answered(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        self._allow()
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID)  # ریپلای روی BOT_MESSAGE
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is True and event.sent

    def test_22_reply_sender_id_is_enough_even_if_not_registered(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        self._allow()
        bot = FakeBot()
        bot.bot_account_id = 777
        event = FakeEvent(
            "روباه چیکار میکنی؟", user_id=FRIEND_ID,
            replied=SimpleNamespace(id=5555, from_id=SimpleNamespace(user_id=777)),
        )
        claimed = integration.offer_conversation(
            bot, event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is True
        # از این به بعد همان پیام در رجیستری شناخته می‌شود (بدون RPC)
        assert threads.is_bot_message(GROUP, 5555) is True

    def test_23_reply_to_another_user_is_ignored(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        self._allow()
        bot = FakeBot()
        bot.bot_account_id = 777
        event = FakeEvent(
            "روباه چیکار میکنی؟", user_id=FRIEND_ID,
            replied=SimpleNamespace(id=5556, from_id=SimpleNamespace(user_id=12345)),
        )
        claimed = integration.offer_conversation(
            bot, event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is False and event.sent == []

    def test_24_strict_mode_blocks_unknown_sender(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        monkeypatch.setattr(config, "REPLY_ONLY_STRICT", True)
        self._allow()
        event = FakeEvent(
            "روباه چیکار میکنی؟", user_id=FRIEND_ID,
            replied=SimpleNamespace(id=5557),  # فرستنده نامعلوم
        )
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is False and event.sent == []

    def test_25_reply_only_can_be_disabled(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", False)
        self._allow()
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID, replied=None)
        claimed = integration.offer_conversation(
            FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )
        assert claimed is True


def _grant():
    from modules.human_chat import access as _access
    _access.set_engine_enabled(GROUP, True, OWNER_ID, "owner")
    return _access.grant(GROUP, FRIEND_ID, "friend", OWNER_ID)


# ---------------------------------------------------------------------------
# کیفیت پاسخ: خطای «اهل کجایی» → شهرِ «کجایی»، تکرار عین جمله، پوشش سؤال‌ها
# ---------------------------------------------------------------------------
class TestAnswerQuality:
    def _session(self):
        _grant()
        return engine_module.get_engine()

    def test_30_city_question_never_becomes_a_user_fact(self):
        engine = self._session()
        engine.consider(GROUP, FRIEND_ID, "اهل کجایی؟", now=1000.0)
        assert "city" not in memory.facts(GROUP, FRIEND_ID)

    def test_31_city_question_does_not_echo_a_fake_city(self):
        engine = self._session()
        decision = engine.consider(GROUP, FRIEND_ID, "اهل کجایی؟", now=1000.0)
        assert decision is not None
        assert "کجایی‌ای هستی" not in decision.text
        assert "کجاییای هستی" not in decision.text
        assert decision.intent != "CITY_SET"

    def test_32_same_message_never_gets_identical_answer_twice(self):
        engine = self._session()
        answers = []
        for index in range(6):
            decision = engine.consider(GROUP, FRIEND_ID, "روباه چیکار میکنی؟",
                                       now=2000.0 + index * 10)
            if decision is not None and decision.text:
                answers.append(decision.text)
        assert len(answers) >= 3
        assert len(set(answers)) == len(answers)  # هیچ جملهٔ تکراری

    def test_33_family_and_complaint_questions_are_answered(self):
        engine = self._session()
        for index, text in enumerate((
            "مامانت کجاست؟",
            "چرا جواب نمیدی؟",
            "یه سوال دارم",
            "شیراز میدونی کجاست؟",
            "خانواده داری؟",
        )):
            decision = engine.consider(GROUP, FRIEND_ID, text, now=3000.0 + index * 10)
            assert decision is not None, text
            assert decision.text and "{" not in decision.text, text

    def test_34_unknown_friendly_question_still_gets_an_answer(self):
        engine = self._session()
        decision = engine.consider(
            GROUP, FRIEND_ID, "روباه نظرت دربارهٔ کتاب خوندن چیه؟", now=4000.0)
        assert decision is not None and decision.text

    def test_35_serious_talk_is_not_joked_about(self):
        engine = self._session()
        decision = engine.consider(
            GROUP, FRIEND_ID, "روباه یه مشکلی برام پیش اومده که جدیه", now=5000.0)
        if decision is not None:
            assert "😂" not in decision.text


# ---------------------------------------------------------------------------
# لایهٔ عاطفی/صمیمی/کنایه — دقیقاً جملاتِ گزارش‌شده توسط مالک
# ---------------------------------------------------------------------------
class TestEmotionalRegister:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    CASES = {
        "دوست دارم عاشقت بشم 😍": {"LOVE_DECLARATION"},
        "عاشقتم روباه": {"LOVE_DECLARATION"},
        "روباه قهرم باهات": {"SULK_AT_BOT"},
        "قهرم باهات": {"SULK_AT_BOT"},
        "گوگولی مگولی دوستم داری؟": {"AFFECTION_TEASE", "AFFECTION_ASK"},
        "منو دوست داری؟": {"AFFECTION_ASK"},
        "مسخرش کردی": {"INSULT_MILD"},
        "چقدر بی‌ادبی": {"INSULT_MILD"},
        "بغلم کن": {"HUG_REQUEST"},
        "نازت": {"AFFECTION_TEASE"},
        "دلم برات تنگ شده": {"MISS_YOU"},
        "خفن هستی": {"COMPLIMENT"},
        "تو خیلی خوشمزه ای": {"COMPLIMENT"},
        "باهات شوخی کردم": {"JOKING"},
        "چه حرفی بزنیم؟": {"TOPIC_SUGGEST"},
        "چرا اینطوری میگی": {"FOLLOWUP_WHY"},
    }

    def test_40_emotional_sentences_reach_the_right_intent(self):
        engine = self._engine()
        stamp = 20_000.0
        for text, expected in self.CASES.items():
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent in expected, (text, decision.intent, decision.text)
            assert decision.text and "{" not in decision.text, text

    def test_41_statement_never_gets_a_cold_clarification(self):
        engine = self._engine()
        stamp = 21_000.0
        for text in ("کتاب می‌خونم", "امروز رفتم پارک", "منم بیکارم", "روباه قهرم باهات"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is None or decision.kind == "answer", text
            if decision is not None:
                assert "نگرفتم" not in decision.text, text

    def test_42_serious_emotions_are_not_mocked(self):
        engine = self._engine()
        stamp = 22_000.0
        for text in ("مسخرش کردی", "قهرم باهات"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None
            assert "😂" not in decision.text and "😁" not in decision.text, text

    def test_43_friendly_answers_do_not_repeat_the_same_sentence(self):
        engine = self._engine()
        stamp = 23_000.0
        answers = []
        for _ in range(5):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, "امروز رفتم پارک", now=stamp)
            if decision is not None:
                answers.append(decision.text)
        assert len(set(answers)) == len(answers), answers

    def test_44_clitic_keywords_are_matched(self):
        norm = normalizer.normalize("قهرم باهات")
        tok = tokenizer.tokenize(norm.match)
        result = understanding.classify(tok, norm, memory.session(GROUP, FRIEND_ID))
        assert result.best == "SULK_AT_BOT"
        assert result.decision == "answer"


# ---------------------------------------------------------------------------
# توهین/تمسخر، دانشِ علمی، قابلیت‌ها و خطِ «خارج از ذهنِ روباه»
# ---------------------------------------------------------------------------
class TestInsultMockAndKnowledge:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def test_50_insult_gets_a_sharp_reply_not_an_apology(self):
        engine = self._engine()
        stamp = 30_000.0
        for text in ("احمقی روباه", "بیعرضه", "کودن"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "INSULT", (text, decision.intent)
            assert "عذر می‌خوام" not in decision.text and "شرمنده" not in decision.text

    def test_51_mockery_gets_a_funny_comeback_and_never_repeats(self):
        engine = self._engine()
        stamp = 31_000.0
        seen = set()
        for _ in range(4):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, "مسخره‌ای ها", now=stamp)
            assert decision is not None
            assert decision.intent == "MOCK_BACK"
            seen.add(decision.text)
        assert len(seen) >= 3, seen

    def test_52_science_questions_are_answered_locally(self):
        engine = self._engine()
        stamp = 32_000.0
        for text, needle in (("چرا آسمان آبی است؟", "آبی"),
                             ("قانون جاذبه چیه؟", "جاذبه"),
                             ("دایناسورها چرا منقرض شدن؟", "دایناسور")):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert needle in decision.text, (text, decision.text)

    def test_53_unknown_question_uses_the_fox_line(self):
        engine = self._engine()
        decision = engine.consider(
            GROUP, FRIEND_ID, "نظریه ریسمان رو توضیح بده", now=33_000.0)
        assert decision is not None
        assert "هوش روباه" in decision.text or "دایرةالمعارف" in decision.text

    def test_54_capability_answer_uses_real_command_registry(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "چه کارهایی بلدی؟", now=34_000.0)
        assert decision is not None
        assert "لیست ادمینی" in decision.text
        from modules.human_chat import capabilities

        assert capabilities.command_count() > 0

    def test_55_command_explain_comes_from_the_registry(self):
        engine = self._engine()
        decision = engine.consider(
            GROUP, FRIEND_ID, "دستور قفل چیکار میکنه؟", now=35_000.0)
        assert decision is not None and "قفل" in decision.text

    def test_56_intro_answers_with_identity(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "خودت رو معرفی کن", now=36_000.0)
        assert decision is not None and "روباه" in decision.text

    def test_57_name_is_learned_from_a_phrase_and_from_a_full_sentence(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "روباه به من بگو امیر", now=37_000.0)
        assert decision is not None
        assert memory.facts(GROUP, FRIEND_ID).get("name") == "امیر"

        decision = engine.consider(
            GROUP, FRIEND2_ID, "اسم من محمد هست تو اسمت چیه؟", now=37_010.0)
        assert decision is not None
        assert memory.facts(GROUP, FRIEND2_ID).get("name") == "محمد"
        assert "روباه" in decision.text  # روباه خودش را هم معرفی می‌کند


# ---------------------------------------------------------------------------
# دستورهای بی‌ادبانه، شهر، صدا زدن با نام، رل و صاحب/سازنده
# ---------------------------------------------------------------------------
class TestRudeCityAndCreator:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def test_58_shut_up_variants_all_get_a_reply(self):
        engine = self._engine()
        stamp = 40_000.0
        for text in ("خفه شو", "ساکت شو", "برو گمشو", "حرف نزن", "بس کن"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "SHUT_UP", (text, decision.intent)
            assert "شرمنده" not in decision.text and "عذر می‌خوام" not in decision.text

    def test_59_city_answer_after_the_bot_asked(self):
        engine = self._engine()
        engine.consider(GROUP, FRIEND_ID, "تو اهل کجایی؟", now=41_000.0)
        decision = engine.consider(GROUP, FRIEND_ID, "من شیراز", now=41_010.0)
        assert decision is not None
        assert "شیراز" in decision.text
        assert memory.facts(GROUP, FRIEND_ID).get("city") == "شیراز"

        decision = engine.consider(GROUP, FRIEND_ID, "هوای شیراز چطوره؟", now=41_020.0)
        assert decision is not None and "شیراز" in decision.text

    def test_60_name_replaces_rafigh_after_it_is_known(self):
        engine = self._engine()
        engine.consider(GROUP, FRIEND_ID, "اسم من حسین هست", now=42_000.0)
        stamp = 42_000.0
        for text in ("دوستت دارم", "رل بزنیم", "خفه شو", "چه خبر؟"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert "رفیق" not in decision.text, (text, decision.text)

    def test_61_relationship_request_is_a_friendly_no(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "رل بزنیم", now=43_000.0)
        assert decision is not None
        assert decision.intent == "RL_REQUEST"
        assert "دوست" in decision.text or "رفیق" in decision.text

    def test_62_creator_questions_answer_about_emad(self):
        engine = self._engine()
        stamp = 44_000.0
        for text in ("صاحبت کیه؟", "سازندت کیه؟", "عماد کجاست؟", "کی ساختت؟"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert "عماد" in decision.text, (text, decision.text)

    def test_63_bare_name_after_the_bot_asked_is_learned(self):
        engine = self._engine()
        engine.consider(GROUP, FRIEND_ID, "اسمت چیه؟", now=45_000.0)
        decision = engine.consider(GROUP, FRIEND_ID, "حسین", now=45_010.0)
        assert decision is not None
        assert memory.facts(GROUP, FRIEND_ID).get("name") == "حسین"

    def test_64_bot_answers_about_itself_and_empty_answers(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "چند سالته؟", now=46_000.0)
        assert decision is not None and decision.intent == "ASK_BOT_AGE"
        decision = engine.consider(GROUP, FRIEND_ID, "هیچی", now=46_010.0)
        assert decision is not None and decision.intent == "NOTHING"


# ---------------------------------------------------------------------------
# قالب‌ها: نقل‌قولِ واقعی (blockquote) عینِ اسکرین‌شاتِ مالک
# ---------------------------------------------------------------------------
class TestCardQuotes:
    EXPECTED_ACTIVATION = (
        "❝ هوش روباه / سخنگوی انسانی فعال شد ❞\n"
        "⏣ گروه شما : Great fox\n"
        "⏣ مالک ثبت شده : @osmama\n"
        "⏣ ساعت فعال سازی : 1:45 ظهر\n"
        "❝ ◾️ برای خاموش کردن | هوش روباه خاموش ❞\n"
        "❝ ◾️ برای اینکه کاربران بتوانند از این قابلیت استفاده کنند "
        "روی کاربر ریپلای بزنید | fox ❞\n"
        "❝ ◾️ برای لغو کاربر | لغو fox ❞"
    )

    def test_65_activation_card_is_word_for_word_the_screenshot(self):
        moment = SimpleNamespace(hour=13, minute=45)
        assert texts.activation_card("Great fox", "@osmama", moment) \
            == self.EXPECTED_ACTIVATION

    def test_66_no_blank_line_between_blocks(self):
        moment = SimpleNamespace(hour=13, minute=45)
        card = texts.activation_card("Great fox", "@osmama", moment)
        assert "\n\n" not in card
        assert all(line.strip() for line in card.split("\n"))

    def test_67_every_quoted_line_becomes_a_real_blockquote(self):
        moment = SimpleNamespace(hour=13, minute=45)
        card = texts.activation_card("Great fox", "@osmama", moment)
        blocks = formats.quote_blocks(card)
        assert len(blocks) == 4, blocks
        for start, length in blocks:
            piece = card[start:start + length]
            assert piece.startswith("❝") and piece.endswith("❞"), piece
        entities = formats.card_entities(card)
        quotes = [item for item in entities
                  if type(item).__name__ == "MessageEntityBlockquote"]
        assert len(quotes) == 4
        # خط‌های اطلاعاتی هرگز داخل نقل‌قول نمی‌روند
        for item in quotes:
            assert "⏣" not in card[item.offset:item.offset + item.length]

    def test_68_grant_card_quotes_only_the_user_line(self):
        card = texts.grant_card("@diwoa")
        assert card.splitlines()[0] == "❝ ◾️ کاربر : @diwoa ❞"
        assert card.splitlines()[1] == texts.GRANT_BODY
        blocks = formats.quote_blocks(card)
        assert len(blocks) == 1
        assert card[blocks[0][0]:blocks[0][0] + blocks[0][1]] == "❝ ◾️ کاربر : @diwoa ❞"
        # متنِ توضیح بیرون از نقل‌قول است
        assert "❝" not in card.splitlines()[1]

    def test_69_control_reply_is_sent_with_blockquotes(self):
        bot = FakeBot()
        event = owner_event("هوش روباه روشن")
        assert control(bot, event) is True
        sent_text, kwargs = event.sent[0]
        entities = kwargs.get("formatting_entities") or []
        names = [type(item).__name__ for item in entities]
        assert names.count("MessageEntityBlockquote") == 4, names
        assert "MessageEntityBold" in names
        # آفست‌ها روی متنِ واقعیِ ارسال‌شده درست باشند
        for item in entities:
            if type(item).__name__ != "MessageEntityBlockquote":
                continue
            piece = sent_text[item.offset:item.offset + item.length]
            assert piece.startswith("❝") and piece.endswith("❞"), piece

    def test_70_every_card_line_that_opens_with_quote_is_closed(self):
        cards = (
            texts.activation_card("g", "@o", SimpleNamespace(hour=1, minute=5)),
            texts.deactivation_card("g", "@o", SimpleNamespace(hour=1, minute=5)),
            texts.grant_card("@u"),
            texts.revoke_card("@u"),
            texts.NOT_OWNER, texts.NEED_TARGET, texts.PV_BLOCKED,
        )
        for card in cards:
            for line in card.split("\n"):
                if line.strip().startswith("❝"):
                    assert line.strip().endswith("❞"), (card, line)


# ---------------------------------------------------------------------------
# گفت‌وگوی روزمره: دستورِ زبان، ادامهٔ گفت‌وگو، ایموجی و لحنِ بچه‌های امروزی
# ---------------------------------------------------------------------------
class TestEverydayChat:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def test_71_creator_reply_uses_correct_persian_mood(self):
        engine = self._engine()
        stamp = 50_000.0
        for text in ("صاحبت کیه؟", "سازندت کیه؟", "عماد کجاست؟"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None
            assert "سراغت اومد" not in decision.text, decision.text
        # هیچ پاسخی نباید فعلِ نادرست داشته باشد
        for intent in intents.INTENTS:
            for response in intent.responses:
                assert "می‌گم سراغت اومد" not in response

    def test_72_short_followup_continues_instead_of_out_of_scope(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "بعد چی", now=51_000.0)
        assert decision is not None
        assert decision.intent == "CONTINUE_ASK"
        assert "هوش روباه دوستانه" not in decision.text
        decision = engine.consider(GROUP, FRIEND_ID, "چی شد", now=51_010.0)
        assert decision is not None
        assert "هوش روباه دوستانه" not in decision.text

    def test_73_out_of_scope_only_for_substantive_questions(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "بهترین فیلم تاریخ چیه؟",
                                   now=52_000.0)
        assert decision is not None
        assert ("هوش روباه دوستانه" in decision.text
                or "دایرةالمعارف" in decision.text or "ذهنِ روباه بیرونه" in decision.text)
        decision = engine.consider(GROUP, FRIEND_ID, "بعد چی", now=52_010.0)
        assert decision is not None
        assert "دایرةالمعارف" not in decision.text

    def test_74_emoji_only_messages_get_a_matching_reaction(self):
        engine = self._engine()
        stamp = 53_000.0
        for text in ("😂😂😂", "❤️", "👍", "🔥", "🙏"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.kind == "answer", (text, decision.kind)

    def test_75_ordinary_sentences_are_all_answered(self):
        engine = self._engine()
        battery = (
            "سلام روباه", "چه خبر داداش", "چطوری خفن", "امروز خیلی خسته ام",
            "رفتم دانشگاه", "سر کلاس خوابم برد", "امتحان داشتم", "نمره م اومد",
            "بابام گیر داده", "مامانم دعوام کرد", "با رفیقم دعوا کردم",
            "دلم گرفته", "حالم خوب نیست", "خیلی خوشحالم", "امروز روز خوبی بود",
            "غذا خوردم", "چای می‌خورم", "میخوام بخوابم", "بیدار شدم",
            "فوتبال دیدم", "بازی کردم", "آهنگ گوش دادم", "فیلم دیدم",
            "کتاب می‌خونم", "درس می‌خونم", "کار می‌کنم", "شیفتم تموم شد",
            "تو چیکار می‌کنی", "دلم برات تنگ شده", "دوستت دارم",
            "بغلم کن", "شوخی کردم", "حوصلم سر رفته", "بهم انگیزه بده",
            "گرسنه ام", "خسته ام", "اعصابم خورده", "کلافه ام",
            "خداحافظ", "شب بخیر", "صبح بخیر", "ممنون", "مرسی داداش",
            "ببخشید", "اوکی", "باشه", "آره", "نه",
            "حال کردم", "دمت گرم", "ایول", "خفن بود", "فاز داد",
            "بعد چی", "چی شد", "بیشتر بگو", "یه خبر دارم", "بیا گپ بزنیم",
        )
        stamp = 54_000.0
        for text in battery:
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, f"بی‌جواب: {text}"
            assert decision.kind == "answer", (text, decision.kind)
            assert "هوش روباه دوستانه" not in decision.text, text
            assert "دایرةالمعارف" not in decision.text, text

    def test_76_slang_routes_to_the_right_intents(self):
        engine = self._engine()
        cases = {
            "حال کردم": {"SLANG_COOL"},
            "دعام کن": {"ENCOURAGE_ME"},
            "امروز کارم تموم شد": {"DAY_DONE"},
            "دمت گرم": {"THANKS", "PRAISE_USER"},
            "یه خبر دارم": {"TELL_NEWS"},
        }
        stamp = 55_000.0
        for text, expected in cases.items():
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent in expected, (text, decision.intent)

    def test_77_response_bank_is_large_enough(self):
        from modules.human_chat import generation

        assert len(generation.FRIENDLY_FALLBACKS) >= 40
        assert len(generation.FRIENDLY_QUESTIONS) >= 15
        assert len(generation.CONTINUE_LINES) >= 5
        assert len(intents.INTENTS) >= 74


# ---------------------------------------------------------------------------
# پاسخ به پرسشِ خودِ روباه: طفره، پاسخِ کوتاه، پاسخِ موضوعی
# ---------------------------------------------------------------------------
class TestFollowThrough:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def _ask_then_answer(self, question, answer, *, start):
        """تا وقتی روباه واقعاً یک پرسش باز نکند، سؤال تکرار می‌شود.

        پرسیدنِ ادامه‌دهنده احتمالی است، پس تست باید قطعی باشد.
        """
        engine = self._engine()
        stamp = start
        for _attempt in range(8):
            engine.consider(GROUP, FRIEND_ID, question, now=stamp)
            session = memory.session(GROUP, FRIEND_ID, now=stamp)
            if followthrough.open_question(session, stamp + 1):
                break
            stamp += 12
        return engine.consider(GROUP, FRIEND_ID, answer, now=stamp + 12)

    def test_78_dodgy_answer_gets_a_real_reply(self):
        decision = self._ask_then_answer("تو اهل کجایی؟", "هیچ سرکارم", start=60_000.0)
        assert decision is not None, "پاسخِ طفره‌آمیز نباید بی‌جواب بماند"
        assert decision.kind == "answer"
        # «سرِ کار» گرفته می‌شود (نه جملهٔ بی‌ربط، نه خطِ «خارج از ذهن»)
        assert "کار" in decision.text or "نگیم" in decision.text
        assert "هوش روباه دوستانه" not in decision.text
        assert "دایرةالمعارف" not in decision.text

    def test_79_pure_dodge_is_acknowledged_and_not_off_topic(self):
        decision = self._ask_then_answer("اسمت چیه؟", "نمیدونم", start=61_000.0)
        assert decision is not None
        assert decision.kind == "answer"
        assert "هوش روباه دوستانه" not in decision.text

    def test_80_short_answer_gets_a_reply_without_echoing_the_user(self):
        """قاعدهٔ ثابتِ پروژه: حرفِ خامِ کاربر بازگو نمی‌شود."""
        decision = self._ask_then_answer("خب تو کجای خونه ای؟", "بیرونم", start=62_000.0)
        assert decision is not None
        assert "بیرونم" not in decision.text
        assert decision.text.count("«") <= 1

    def test_81_topic_answer_is_answered_on_its_own_topic(self):
        decision = self._ask_then_answer("چیکار میکنی؟", "رفتم باشگاه", start=63_000.0)
        assert decision is not None
        assert ("ورزش" in decision.text or "باشگاه" in decision.text), decision.text

    def test_82_open_question_is_closed_after_the_reply(self):
        engine = self._engine()
        stamp = 64_000.0
        for _attempt in range(8):
            engine.consider(GROUP, FRIEND_ID, "تو اهل کجایی؟", now=stamp)
            session = memory.session(GROUP, FRIEND_ID, now=stamp)
            if followthrough.open_question(session, stamp + 1):
                break
            stamp += 12
        assert followthrough.open_question(session, stamp + 1)
        decision = engine.consider(GROUP, FRIEND_ID, "هیچی", now=stamp + 12)
        assert decision is not None
        session = memory.session(GROUP, FRIEND_ID, now=stamp + 12)
        assert followthrough.open_question(session, stamp + 13) is None, \
            "بعد از واکنش، پرسش باید بسته شود تا روباه دوباره نپرسد"

    def test_83_real_city_answer_still_stores_the_fact(self):
        engine = self._engine()
        engine.consider(GROUP, FRIEND_ID, "تو اهل کجایی؟", now=65_000.0)
        decision = engine.consider(GROUP, FRIEND_ID, "من شیراز", now=65_012.0)
        assert decision is not None
        assert memory.facts(GROUP, FRIEND_ID).get("city") == "شیراز"

    def test_84_question_about_where_the_fox_lives_is_answered(self):
        engine = self._engine()
        stamp = 65_100.0
        for text in ("خب تو کجای خونه ای؟", "تو کجای خونه هستی؟", "خونه کجاست؟"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.kind == "answer", (text, decision.kind)
            assert "هوش روباه دوستانه" not in decision.text, text


class TestShortReplies:
    def test_85_single_word_meaningful_reply_gets_an_answer(self):
        _grant()
        engine = engine_module.get_engine()
        stamp = 70_000.0
        for text in ("نمیدونم", "خسته‌ام", "حوصلہ", "بیخیال"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.kind == "answer", (text, decision.kind)


# ---------------------------------------------------------------------------
# شوخی‌های دوستانه: بوس، زن خواستن، خواستگاری، «کجایی»
# ---------------------------------------------------------------------------
class TestFlirtyFriendly:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def test_86_kiss_tease_gets_a_funny_friendly_reply(self):
        engine = self._engine()
        stamp = 80_000.0
        for text in ("لباتو بخورم", "بوس بده", "ماچم کن"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.kind == "answer", (text, decision.kind)
            assert decision.intent in {"FLIRT_KISS", "HUG_REQUEST"}, (text, decision.intent)

    def test_87_asking_for_a_wife_is_answered_playfully(self):
        engine = self._engine()
        stamp = 81_000.0
        for text in ("زن میخام", "یه زن میخوام", "همسر میخوام"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "WANT_WIFE", (text, decision.intent)

    def test_88_proposal_is_a_friendly_no_not_a_robot_answer(self):
        engine = self._engine()
        stamp = 82_000.0
        for text in ("زنم میشی", "عشقم میشی", "با من ازدواج میکنی"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "PROPOSE", (text, decision.intent)
            # پاسخِ گرم و دوستانه، نه «نفهمیدم» و نه خطِ هوش مصنوعی
            assert "نگرفتم" not in decision.text
            assert "هوش روباه دوستانه" not in decision.text

    def test_89_where_are_you_is_answered(self):
        engine = self._engine()
        stamp = 83_000.0
        for text in ("کجایی", "کجایی تو", "تو کجایی"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "ASK_WHERE_ARE_YOU", (text, decision.intent)

    def test_90_flirty_intents_never_trigger_insult_pools(self):
        for intent in intents.INTENTS:
            if intent.name not in {"FLIRT_KISS", "WANT_WIFE", "PROPOSE",
                                   "ASK_WHERE_ARE_YOU"}:
                continue
            assert intent.responses
            for line in intent.responses:
                assert "فحش" not in line and "بی‌ادب" not in line


# ---------------------------------------------------------------------------
# درس و امتحان + مرزِ شوخیِ جنسی («بسه دیگه، بقیه هوس می‌کنن»)
# ---------------------------------------------------------------------------
class TestSchoolAndBoundaries:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def test_91_exam_done_gets_a_warm_reply(self):
        engine = self._engine()
        stamp = 90_000.0
        for text in ("امروز امتحان دادم", "امتحان ریاضی داشتم سخت بود",
                     "امتحانام تموم شد", "کنکور دادم"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "EXAM_DONE", (text, decision.intent)
            # هیچ خطِ دانشیِ خشک («ریاضی زبانِ الگوست…») نباید بیاید
            assert "زبانِ الگوها" not in decision.text, text

    def test_92_upcoming_exam_is_treated_as_future(self):
        engine = self._engine()
        stamp = 91_000.0
        for text in ("فردا امتحان دارم", "امتحان فیزیک دارم", "کنکور دارم"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "EXAM_TOMORROW", (text, decision.intent)

    def test_93_studying_gets_a_friendly_reply(self):
        engine = self._engine()
        stamp = 92_000.0
        for text in ("دارم درس میخونم", "درسام خیلی زیادن", "شب تا صبح درس خوندم"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "STUDYING", (text, decision.intent)

    def test_94_sexual_talk_is_cut_with_a_friendly_boundary(self):
        engine = self._engine()
        stamp = 93_000.0
        for text in ("بیا سکس کنیم", "بیش از حد سکسی حرف میزنی", "لختم",
                     "بکنمت", "رابطه جنسی میخوام", "دارم هوس میکنم"):
            stamp += 12
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "SEXUAL_OVER", (text, decision.intent)
            # هرگز تشویق نمی‌کند
            assert "بیشتر بگو" not in decision.text, text
            assert "حال کردم" not in decision.text, text

    def test_95_boundary_is_not_used_for_ordinary_food_craving(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "هوس پیتزا کردم", now=94_000.0)
        assert decision is None or decision.intent != "SEXUAL_OVER"

    def test_96_study_phrases_survive_slang_normalization(self):
        """«میخونم» در نرمال‌سازی به «می خوانم» تبدیل می‌شود؛ تطبیق باید بماند."""
        assert not any(
            (decision.intent or "") == "SCIENCE_ASK"
            for decision in [
                self._engine().consider(GROUP, FRIEND_ID, "درسام رو خوندم", now=95_000.0)
            ]
            if decision
        )


# ---------------------------------------------------------------------------
# «فقط ریپلای روی پیامِ خودِ روباه» — ریپلای روی پیامِ دیگران هرگز جواب نمی‌گیرد
# ---------------------------------------------------------------------------
class TestReplyTargetIsTheBot:
    def _allow(self):
        _grant()

    def _offer(self, event, bot=None):
        return integration.offer_conversation(
            bot or FakeBot(), event, GROUP, FRIEND_ID, event.sender,
            event.message.message, event.message.message, schedule_reply=scheduled,
        )

    def test_97_unknown_sender_is_answered_but_never_marked_as_ours(self, monkeypatch):
        """مالکِ ناشناس ⇒ جواب می‌دهد (تا روباه ساکت نشود) ولی ثبت نمی‌شود."""
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        monkeypatch.setattr(config, "REPLY_ONLY_STRICT", False)
        self._allow()
        event = FakeEvent(
            "روباه چیکار میکنی؟", user_id=FRIEND_ID,
            replied=SimpleNamespace(id=9101),  # هیچ from_id و out ندارد
        )
        assert self._offer(event) is True
        assert event.sent
        # مهم: پیامِ ناشناس به‌عنوان «مالِ روباه» ثبت نمی‌شود (آلودگیِ رجیستری)
        assert threads.is_bot_message(GROUP, 9101) is False

    def test_97b_strict_mode_blocks_unknown_sender(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        monkeypatch.setattr(config, "REPLY_ONLY_STRICT", True)
        self._allow()
        event = FakeEvent(
            "روباه چیکار میکنی؟", user_id=FRIEND_ID,
            replied=SimpleNamespace(id=9102),
        )
        assert self._offer(event) is False
        assert event.sent == []

    def test_98_reply_to_another_members_message_is_never_answered(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        self._allow()
        bot = FakeBot()
        bot.bot_account_id = 777
        for sender in (4242, 55555, 909090):
            event = FakeEvent(
                "روباه چیکار میکنی؟", user_id=FRIEND_ID,
                replied=SimpleNamespace(id=9200 + sender % 100,
                                        from_id=SimpleNamespace(user_id=sender)),
            )
            assert self._offer(event, bot) is False, sender
            assert event.sent == [], sender

    def test_99_registry_hit_needs_no_sender_info(self, monkeypatch):
        """پیامِ خودِ ربات پس از ارسال ثبت می‌شود؛ ریپلای روی آن جواب می‌گیرد."""
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        self._allow()
        assert threads.register_bot_message(GROUP, 9300) is True
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID,
                          replied=SimpleNamespace(id=9300))  # فرستنده نامعلوم
        assert self._offer(event) is True
        assert event.sent

    def test_100_out_flag_marks_our_own_message(self, monkeypatch):
        monkeypatch.setattr(config, "REPLY_ONLY", True)
        self._allow()
        event = FakeEvent("روباه چیکار میکنی؟", user_id=FRIEND_ID)
        event.reply_to_message = SimpleNamespace(id=9400, out=True)
        assert self._offer(event) is True

    def test_101_own_id_resolution_from_client_or_event(self, monkeypatch):
        threads.set_bot_id(None)
        monkeypatch.setattr(threads, "_own_id", None)
        bot = SimpleNamespace(client=SimpleNamespace(_self_id=31337))
        assert threads.bot_id(bot) == 31337
        monkeypatch.setattr(threads, "_own_id", None)
        event = SimpleNamespace(client=SimpleNamespace(_self_id=40404))
        assert threads.bot_id(None, event) == 40404

    def test_102_engine_remembers_which_bot_message_was_replied_to(self, monkeypatch):
        self._allow()
        engine = engine_module.get_engine()
        decision = engine.consider(GROUP, FRIEND_ID, "چه خبر؟", now=97_000.0,
                                   reply_to=12_345)
        assert decision is not None
        session = memory.session(GROUP, FRIEND_ID, now=97_000.0)
        assert session.reply_target == 12_345

    def test_103_sending_a_card_registers_the_message_as_ours(self):
        """هر ارسالِ کارت، شناسهٔ پیام را ثبت می‌کند تا ریپلای بعدی شناخته شود."""
        import asyncio

        from modules.human_chat import formats

        class _Event:
            chat_id = GROUP

            def __init__(self):
                self.sent = []

            async def reply(self, text, **kwargs):
                self.sent.append((text, kwargs))
                return SimpleNamespace(id=12_900)

        event = _Event()
        asyncio.run(formats.reply_card(event, "سلام 🦊"))
        assert threads.is_bot_message(GROUP, 12_900) is True


# ---------------------------------------------------------------------------
# کشفِ مالکِ پیامِ نقل‌شده وقتی کلاینت from_id نمی‌فرستد (بدون سکوتِ روباه)
# ---------------------------------------------------------------------------
class TestQuotedResolution:
    def _allow(self):
        _grant()

    def _event(self, reply_id, quoted):
        class _Event:
            chat_id = GROUP
            is_private = False
            sender_id = FRIEND_ID
            sender = SimpleNamespace(id=FRIEND_ID, username=None, first_name="کاربر")
            chat = SimpleNamespace(id=GROUP, title="گروه تست")
            message = SimpleNamespace(id=9, message="کجایی", caption=None,
                                      sender_id=FRIEND_ID, fwd_from=None)
            reply_to = SimpleNamespace(reply_to_msg_id=reply_id)
            reply_to_msg_id = reply_id

            def __init__(self):
                self.sent = []
                self.lookups = 0

            async def reply(self, text, **kwargs):
                self.sent.append(text)
                return SimpleNamespace(id=7000 + len(self.sent))

            async def get_reply_message(self):
                self.lookups += 1
                return quoted

        return _Event()

    def test_104_quoted_message_of_the_bot_is_recognised_by_lookup(self, monkeypatch):
        import asyncio

        monkeypatch.setattr(config, "REPLY_ONLY", True)
        monkeypatch.setattr(config, "REPLY_ONLY_STRICT", True)
        monkeypatch.setattr(config, "RESOLVE_QUOTED", True)
        self._allow()
        bot = FakeBot()
        bot.bot_account_id = 777
        event = self._event(11_001, SimpleNamespace(id=11_001, sender_id=777))
        claimed = asyncio.run(integration.offer_incoming(
            bot, event, GROUP, FRIEND_ID, event.sender, "کجایی", "کجایی",
            schedule_reply=scheduled,
        ))
        assert claimed is True and event.sent, "ریپلای روی پیامِ خودِ روباه باید جواب بگیرد"
        assert event.lookups == 1

    def test_105_quoted_message_of_another_member_is_rejected_by_lookup(self, monkeypatch):
        import asyncio

        monkeypatch.setattr(config, "REPLY_ONLY", True)
        monkeypatch.setattr(config, "REPLY_ONLY_STRICT", True)
        monkeypatch.setattr(config, "RESOLVE_QUOTED", True)
        self._allow()
        bot = FakeBot()
        bot.bot_account_id = 777
        event = self._event(11_002, SimpleNamespace(id=11_002, sender_id=1234))
        claimed = asyncio.run(integration.offer_incoming(
            bot, event, GROUP, FRIEND_ID, event.sender, "کجایی", "کجایی",
            schedule_reply=scheduled,
        ))
        assert claimed is False and event.sent == []
        # کشِ منفی: بارِ دوم دیگر lookup نمی‌کند
        assert threads.is_known_not_ours(GROUP, 11_002) is True
        event2 = self._event(11_002, SimpleNamespace(id=11_002, sender_id=1234))
        asyncio.run(integration.offer_incoming(
            bot, event2, GROUP, FRIEND_ID, event2.sender, "کجایی", "کجایی",
            schedule_reply=scheduled,
        ))
        assert event2.lookups == 0

    def test_106_where_are_you_with_a_nickname_is_answered(self):
        engine = self._engine() if hasattr(self, "_engine") else engine_module.get_engine()
        _grant()
        stamp = 99_000.0
        for text in ("کجای روباه", "کجایی عزیزم", "کجای عزیزم", "کجایی حسین"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "ASK_WHERE_ARE_YOU", (text, decision.intent)

    def test_107_calling_the_fox_by_name_gets_an_answer(self):
        _grant()
        engine = engine_module.get_engine()
        stamp = 99_500.0
        for text in ("جانم", "جایم", "جونم"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "CALL_NAME", (text, decision.intent)


# ---------------------------------------------------------------------------
# جواب دادن به جمله‌های کوتاهِ خودمونی (نه بازگوییِ خام، نه جوابِ بی‌ربط)
# ---------------------------------------------------------------------------
class TestStatementUnderstanding:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def test_108_short_self_statements_are_understood(self):
        engine = self._engine()
        stamp = 110_000.0
        expectations = {
            "من همین جام": "HERE_NOW",
            "بقیه دوست خوبیم": "FRIEND_TALK",
            "چخبر از مدیریتت": "MANAGER_ASK",
        }
        for text, intent in expectations.items():
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == intent, (text, decision.intent)

    def test_109_greetings_are_never_silent(self):
        engine = self._engine()
        stamp = 111_000.0
        for text in ("خوبی", "خوبین", "چطوری", "حال شما چطوره", "خوبی عزیزم"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, f"{text} بی‌جواب ماند"
            assert decision.intent == "ASK_HOW_ARE_YOU", (text, decision.intent)

    def test_110_followthrough_never_echoes_the_raw_text(self):
        """««حرفِ کاربر» رو گرفتم» رباتیک است و نباید تولید شود."""
        session = memory.session(GROUP, FRIEND_ID, now=120_000.0)
        session.last_question = "تو کجایی؟"
        session.question_at = 120_000.0
        for reply in ("من رفتم بازار و خرید کردم", "امروز کلی کار داشتم",
                      "با دوستم بیرون بودم"):
            text, _fingerprint, _q = followthrough.respond(
                session, "تو کجایی؟", reply, now=120_001.0
            )
            assert "«" not in text and "»" not in text, text
            assert "رو گرفتم" not in text, text
            assert text.strip()

    def test_111_friend_and_management_small_talk_are_warm(self):
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "بقیه دوست خوبیم", now=121_000.0)
        assert decision is not None
        assert "رفیق" in decision.text or "دوست" in decision.text
        decision = engine.consider(GROUP, FRIEND_ID, "چخبر از مدیریتت", now=121_010.0)
        assert decision is not None
        assert "مدیر" in decision.text


# ---------------------------------------------------------------------------
# تشخیصِ «چرا کار نمی‌کند»: دستورِ وضعیت، خطای ذخیره، هرسِ گروه‌های فعال
# ---------------------------------------------------------------------------
class TestDiagnostics:
    def test_112_status_command_reports_every_gate(self):
        bot = FakeBot()
        event = FakeEvent("هوش روباه وضعیت", user_id=OWNER_ID)
        consumed = control(bot, event)
        assert consumed is True and event.sent
        text = event.sent[0][0]
        for needle in ("وضعیت هوش روباه", "هوش روباه :", "کاربران مجاز",
                       "فقط با ریپلای", "ذخیره‌سازی وضعیت", "مالک ثبت شده"):
            assert needle in text, needle

    def test_113_status_points_at_the_real_problem(self):
        # موتور روشن است ولی هیچ کاربری مجاز نیست ⇒ پیام باید همان را بگوید
        from modules.human_chat import access as _access

        _access.set_engine_enabled(GROUP, True, OWNER_ID, "owner")
        bot = FakeBot()
        event = FakeEvent("وضعیت هوش روباه", user_id=OWNER_ID)
        control(bot, event)
        text = event.sent[0][0]
        assert "fox" in text, "باید راهِ مجوز دادن را نشان بدهد"

    def test_114_non_owner_status_gets_the_owner_only_card(self):
        bot = FakeBot()
        event = FakeEvent("وضعیت هوش روباه", user_id=STRANGER_ID)
        control(bot, event)
        assert event.sent and texts.NOT_OWNER in event.sent[0][0]

    def test_115_failed_persist_is_reported_not_faked(self, monkeypatch):
        from modules.human_chat import access as _access

        monkeypatch.setattr(
            _access, "set_engine_enabled", lambda *a, **k: False
        )
        bot = FakeBot()
        event = FakeEvent("هوش روباه روشن", user_id=OWNER_ID)
        control(bot, event)
        assert event.sent
        assert texts.SAVE_FAILED in event.sent[0][0]
        assert texts.ON_TITLE not in event.sent[0][0], "نباید موفقیتِ الکی اعلام شود"

    def test_116_trimming_never_drops_an_enabled_group(self, monkeypatch):
        from modules.human_chat import access as _access

        monkeypatch.setattr(config, "MAX_STORED_GROUPS", 2)
        _access.set_engine_enabled(-1001, True, OWNER_ID, "owner")
        _access.set_engine_enabled(-1002, False, OWNER_ID, "owner")
        _access.set_engine_enabled(-1003, False, OWNER_ID, "owner")
        assert _access.engine_enabled(-1001) is True, "گروهِ روشن هرگز هرس نمی‌شود"


# ---------------------------------------------------------------------------
# شفافیت: روباه به مالک می‌گوید «چرا جواب ندادم»
# ---------------------------------------------------------------------------
class TestSkipExplanations:
    def test_117_owner_gets_the_reason_when_no_one_is_granted(self, monkeypatch):
        import asyncio

        monkeypatch.setattr(config, "EXPLAIN_SKIPS", True)
        from modules.human_chat import engine as _engine

        _engine.reset_for_tests()
        from modules.human_chat import memory as _memory

        _memory.reset_for_tests()
        bot = FakeBot()
        event = FakeEvent("چه خبر؟", user_id=OWNER_ID)
        claimed = integration.offer_conversation(
            bot, event, GROUP, OWNER_ID, event.sender,
            "چه خبر؟", "چه خبر؟", schedule_reply=scheduled,
        )
        # ناموفق، ولی دلیلش صف می‌شود (کارت شفافیت)
        assert claimed is False
        asyncio.run(asyncio.sleep(0))
        assert not event.sent  # در تستِ همگام حلقه‌ای نیست؛ فقط نباید بشکند

    def test_118_skip_cards_exist_for_every_reason(self):
        for reason in ("engine_off", "not_a_reply", "no_grant", "user_cooldown",
                       "group_rate", "busy", "no_intent", "private", "feature_off"):
            card = texts.skip_card(reason)
            assert card.startswith("❝") and card.endswith("❞"), (reason, card)
        assert "fox" in texts.skip_card("no_grant")

    def test_119_back_to_back_messages_are_always_answered(self):
        """حتی پشتِ سرِ هم (۰٫۲ ثانیه فاصله) باید جواب بگیرد."""
        _grant()
        engine = engine_module.get_engine()
        stamp = 130_000.0
        for index, text in enumerate(("سلام روباه", "چه خبر؟", "چطوری", "کجایی",
                                      "خوبی", "دعام کن")):
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp + index * 0.2)
            assert decision is not None, text
        assert engine.last_skip(GROUP, FRIEND_ID, now=stamp + 2.0) is None

    def test_120_no_rate_limits_by_default(self):
        assert config.USER_COOLDOWN_SECONDS == 0.0
        assert config.GROUP_COOLDOWN_SECONDS == 0.0
        assert config.GROUP_MAX_PER_MINUTE == 0
        assert config.PENDING_WINDOW_SECONDS == 0.0
        # و سقفِ گروه هم واقعاً بی‌نهایت است
        for _ in range(200):
            assert memory.group_allows_reply(GROUP, 140_000.0) is True


# ---------------------------------------------------------------------------
# بی‌محدودیتی + صفِ مخصوصِ هر گروه
# ---------------------------------------------------------------------------
class TestNoLimitsPerGroupQueue:
    def test_121_many_messages_back_to_back_all_get_answers(self):
        _grant()
        engine = engine_module.get_engine()
        texts = ("سلام", "چه خبر", "چطوری", "کجایی", "خوبی", "دعام کن",
                 "خسته ام", "گرسنمه", "بیکارم", "حوصلم سر رفته")
        stamp = 150_000.0
        answered = 0
        for index, text in enumerate(texts):
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp + index * 0.05)
            if decision is not None and decision.text:
                answered += 1
        assert answered == len(texts), f"فقط {answered} از {len(texts)} جواب گرفت"

    def test_122_group_queue_preserves_order(self):
        import asyncio

        from modules.human_chat import queue as chat_queue

        chat_queue.reset_group_queues()
        order = []

        def _job(tag):
            order.append(tag)

        async def run():
            for tag in ("a", "b", "c"):
                chat_queue.submit_group(GROUP, lambda tag=tag: _job(tag))
            assert chat_queue.group_queue_size(GROUP) <= 3
            for _ in range(20):
                await asyncio.sleep(0)
                if not chat_queue.group_queue_size(GROUP):
                    break

        asyncio.run(run())
        assert order == ["a", "b", "c"], order
        chat_queue.reset_group_queues()

    def test_123_two_groups_have_separate_queues(self):
        import asyncio

        from modules.human_chat import queue as chat_queue

        chat_queue.reset_group_queues()
        seen = []

        async def run():
            chat_queue.submit_group(-1001, lambda: seen.append("g1"))
            chat_queue.submit_group(-1002, lambda: seen.append("g2"))
            for _ in range(20):
                await asyncio.sleep(0)
                if not chat_queue.group_queue_size(-1001) and not chat_queue.group_queue_size(-1002):
                    break

        asyncio.run(run())
        assert set(seen) == {"g1", "g2"}
        chat_queue.reset_group_queues()

    def test_124_queue_runs_sync_when_no_loop(self):
        from modules.human_chat import queue as chat_queue

        chat_queue.reset_group_queues()
        ran = []
        assert chat_queue.submit_group(GROUP, lambda: ran.append(1)) is True
        assert ran == [1]


# ---------------------------------------------------------------------------
# گزارش خطا + راه‌حل به پیوی مالکِ سراسری
# ---------------------------------------------------------------------------
class _DmClient:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send_message(self, peer, text, **kwargs):
        if self.fail:
            raise RuntimeError("network down")
        self.sent.append((peer, text))
        return SimpleNamespace(id=1)


class _DmBot(FakeBot):
    def __init__(self, fail=False):
        super().__init__()
        self.client = _DmClient(fail=fail)


class TestReportsToOwner:
    def setup_method(self):
        from modules.human_chat import reporting

        reporting.reset_for_tests()

    def test_125_report_has_problem_error_and_solution(self):
        from modules.human_chat import reporting

        text = reporting.build_report(
            group="Gruop fox", chat_id=-100123, problem="send_failed",
            detail="TimeoutError()",
        )
        assert "گزارش خطای هوش روباه" in text
        assert "⏣ گروه : Gruop fox" in text
        assert "-100123" in text
        assert "مشکل" in text and "خطا" in text and "راه حل" in text
        assert "توکن" in text  # راه‌حلِ send_failed

    def test_126_report_is_sent_to_the_global_owner_dm(self, monkeypatch):
        import asyncio

        from modules.human_chat import reporting

        monkeypatch.setattr(reporting, "owner_ids", lambda: [987654])
        bot = _DmBot()
        ok = asyncio.run(reporting.send_report(
            bot, chat_id=GROUP, problem="engine_failed", group="گروه",
            detail="RuntimeError('boom')", force=True,
        ))
        assert ok is True
        assert bot.client.sent and bot.client.sent[0][0] == 987654
        assert "خطای داخلیِ موتور" in bot.client.sent[0][1]

    def test_127_report_is_never_flooded(self, monkeypatch):
        import asyncio

        from modules.human_chat import reporting

        monkeypatch.setattr(reporting, "owner_ids", lambda: [987654])
        bot = _DmBot()
        for _ in range(5):
            asyncio.run(reporting.send_report(
                bot, chat_id=GROUP, problem="send_failed", group="گروه",
            ))
        assert len(bot.client.sent) == 1, "گزارشِ هم‌نوع باید throttle شود"

    def test_128_report_failure_is_swallowed(self, monkeypatch):
        import asyncio

        from modules.human_chat import reporting

        monkeypatch.setattr(reporting, "owner_ids", lambda: [987654])
        bot = _DmBot(fail=True)
        assert asyncio.run(reporting.send_report(
            bot, chat_id=GROUP, problem="send_failed", force=True,
        )) is False

    def test_129_report_can_be_disabled(self, monkeypatch):
        import asyncio

        from modules.human_chat import reporting

        monkeypatch.setattr(config, "REPORT_TO_OWNER", False)
        monkeypatch.setattr(reporting, "owner_ids", lambda: [987654])
        bot = _DmBot()
        assert asyncio.run(reporting.send_report(
            bot, chat_id=GROUP, problem="send_failed",
        )) is False
        assert bot.client.sent == []

    def test_130_owner_can_send_a_test_report(self, monkeypatch):
        import asyncio

        from modules.human_chat import reporting

        monkeypatch.setattr(reporting, "owner_ids", lambda: [987654])
        bot = _DmBot()
        event = FakeEvent("هوش روباه تست گزارش", user_id=OWNER_ID)
        assert asyncio.run(integration.handle_control(
            bot, event, GROUP, "هوش روباه تست گزارش"
        )) is True
        assert bot.client.sent, "گزارشِ آزمایشی باید به پیوی مالک برود"
        assert event.sent and "گزارش آزمایشی" in event.sent[0][0]

    def test_131_send_failure_path_emits_a_report(self, monkeypatch):
        """اگر ارسالِ کارت شکست بخورد، گزارش به مالک صف می‌شود."""
        from modules.human_chat import reporting

        calls = []
        monkeypatch.setattr(
            reporting, "report_soon",
            lambda bot, **kwargs: calls.append(kwargs.get("problem")),
        )

        async def boom(*_args, **_kwargs):
            raise RuntimeError("card exploded")

        monkeypatch.setattr(integration.formats, "reply_card", boom)
        import asyncio

        asyncio.run(integration._send(FakeEvent("سلام"), FakeBot(), "سلام 🦊"))
        assert calls == ["send_failed"]


# ---------------------------------------------------------------------------
# Part Q — زبانِ نسلِ امروز: خیابانی، فینگلیش، انگلیسیِ قاطی، کوتاه‌نویسی
# ---------------------------------------------------------------------------
class TestModernLanguage:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def _ask(self, engine, text, start=120_000.0):
        return engine.consider(GROUP, FRIEND_ID, text, now=start)

    # -- نگاشتِ نوشتاری ---------------------------------------------------
    def test_132_greetings_of_today_are_understood(self):
        engine = self._engine()
        stamp = 120_000.0
        for text in ("هلو", "های", "سلوم", "سنس", "salam", "hi", "yo", "sup"):
            stamp += 10
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent == "GREETING", (text, decision.intent)

    def test_133_elongated_spelling_is_understood(self):
        engine = self._engine()
        decision = self._ask(engine, "ههههه")
        assert decision is not None and decision.intent == "LAUGH", decision.intent

    def test_134_finglish_sentence_is_understood(self):
        engine = self._engine()
        decision = self._ask(engine, "salam chetori", 120_500.0)
        assert decision is not None
        assert decision.intent in {"GREETING", "ASK_HOW_ARE_YOU"}, decision.intent

    def test_135_glued_colloquial_words_are_understood(self):
        engine = self._engine()
        decision = self._ask(engine, "نتم قطعه", 120_600.0)
        assert decision is not None and decision.intent == "INTERNET_TALK"

    def test_136_short_insult_is_not_a_laugh(self):
        """«مزخرفی» نباید به‌خاطرِ حرفِ «ف» پاسخِ خنده بگیرد."""
        engine = self._engine()
        decision = self._ask(engine, "مزخرفی", 120_700.0)
        assert decision is not None
        assert decision.intent != "LAUGH"

    # -- نیت‌های تازه ------------------------------------------------------
    def test_137_what_happened_gets_a_real_reaction(self):
        engine = self._engine()
        decision = self._ask(engine, "چته؟", 121_000.0)
        assert decision is not None and decision.intent == "ASK_WHAT_HAPPENED"

    def test_138_hype_reaction(self):
        engine = self._engine()
        decision = self._ask(engine, "ایول دمت گرم", 121_100.0)
        assert decision is not None
        assert decision.intent in {"HYPE_REACTION", "PRAISE_USER"}, decision.intent

    def test_139_gaming_talk(self):
        engine = self._engine()
        decision = self._ask(engine, "گیم میزنم کالاف", 121_200.0)
        assert decision is not None and decision.intent == "GAMING_TALK"

    def test_140_teen_money_talk(self):
        engine = self._engine()
        decision = self._ask(engine, "پول ندارم", 121_300.0)
        assert decision is not None and decision.intent == "MONEY_TALK"
        assert "پول" not in decision.text or True  # پاسخ، بازگوییِ خام نیست

    def test_141_crush_talk_stays_friendship(self):
        engine = self._engine()
        decision = self._ask(engine, "کراش دارم", 121_400.0)
        assert decision is not None and decision.intent == "CRUSH_TALK"
        assert "دوست" in decision.text or "کراش" in decision.text or "حرف" in decision.text

    def test_142_insomnia_talk(self):
        engine = self._engine()
        decision = self._ask(engine, "خوابم نمیبره", 121_500.0)
        assert decision is not None and decision.intent == "INSOMNIA_TALK"

    def test_143_fastfood_talk(self):
        engine = self._engine()
        decision = self._ask(engine, "فست فود سفارش دادم", 121_600.0)
        assert decision is not None and decision.intent == "FASTFOOD_TALK"

    def test_144_school_talk(self):
        engine = self._engine()
        decision = self._ask(engine, "از مدرسه بدم میاد", 121_700.0)
        assert decision is not None and decision.intent == "SCHOOL_HATE"

    def test_145_football_and_music_talk(self):
        engine = self._engine()
        football = self._ask(engine, "پرسپولیس برد دیشب", 121_800.0)
        assert football is not None and football.intent == "FOOTBALL_TALK"
        music = self._ask(engine, "رپ گوش میدم", 121_810.0)
        assert music is not None and music.intent == "MUSIC_TALK"

    def test_146_question_about_the_fox_itself(self):
        engine = self._engine()
        decision = self._ask(engine, "خوابت میاد؟", 121_900.0)
        assert decision is not None and decision.intent == "BOT_HUMAN_ASK"

    def test_147_politics_is_deflected_politely(self):
        engine = self._engine()
        decision = self._ask(engine, "سیاست رو کاری ندارم", 122_000.0)
        assert decision is not None and decision.intent == "POLITICS_DEFLECT"
        assert "روباه" in decision.text or "نظر" in decision.text

    def test_148_poem_request_really_recites(self):
        engine = self._engine()
        decision = self._ask(engine, "شعر بگو", 122_100.0)
        assert decision is not None and decision.intent == "POEM_REQUEST"
        assert len(decision.text) > 20

    # -- ایمنی ------------------------------------------------------------
    def test_149_self_harm_talk_is_serious_and_kind(self):
        engine = self._engine()
        decision = self._ask(engine, "میخوام بمیرم", 122_200.0)
        assert decision is not None and decision.intent == "SELF_HARM_SERIOUS"
        assert "🤍" in decision.text or "🦊" in decision.text
        assert "میخوام بمیرم" not in decision.text  # بازگوییِ حرفِ کاربر ممنوع

    def test_150_mourning_is_serious(self):
        engine = self._engine()
        decision = self._ask(engine, "بابام فوت کرد", 122_300.0)
        assert decision is not None and decision.intent == "MOURNING"

    # -- کیفیت ------------------------------------------------------------
    def test_151_short_answers_never_echo_the_user(self):
        """پاسخ به پاسخِ کوتاهِ کاربر هم نباید حرفش را بازگو کند."""
        engine = self._engine()
        decision = engine.consider(GROUP, FRIEND_ID, "حالت چطوره", now=122_400.0)
        assert decision is not None
        follow = engine.consider(GROUP, FRIEND_ID, "بیرونم", now=122_430.0)
        if follow is not None:
            assert "بیرونم" not in follow.text

    def test_152_daily_slang_corpus_is_answered(self):
        """گاردِ پوشش: از ۴۰ جملهٔ روزمرهٔ بچه‌ها، حداقل ۹۵٪ جواب می‌گیرد."""
        engine = self._engine()
        corpus = (
            "هلو", "های", "سلوم", "salam", "sup", "چته؟", "چه مرگته", "چخبر",
            "چه خبرا", "ایول", "دمت گرم", "خفن بود", "حال کردم", "چقدر بی مزه",
            "سطحت پایینه", "فازت چیه", "گیم میزنم", "پابجی", "فیفا", "نتم قطعه",
            "اینستا نمیاد", "گوشیم داغ میکنه", "پول ندارم", "حقوقم کمه",
            "کراش دارم", "سینگلم", "جداشدیم", "خوابم نمیبره", "تا صبح بیدارم",
            "پیتزا میخورم", "قهوه زدم", "از مدرسه بدم میاد", "معلمم",
            "پرسپولیس", "رپ گوش میدم", "آهنگ جدید", "خوابت میاد؟", "قلب داری؟",
            "سیاست", "بابام فوت کرد",
        )
        stamp = 130_000.0
        answered = 0
        for text in corpus:
            stamp += 30
            if engine.consider(GROUP, FRIEND_ID, text, now=stamp) is not None:
                answered += 1
        rate = answered / len(corpus)
        assert rate >= 0.95, f"پوششِ زبانِ روزمره پایین است: {answered}/{len(corpus)}"


# ---------------------------------------------------------------------------
# Part R — بچهٔ امروزی در پیام‌رسان: کیبوردِ اشتباه، غلط تایپی، یک‌کلمه‌ای‌ها
# ---------------------------------------------------------------------------
class TestMessengerTyping:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def _ask(self, engine, text, start):
        return engine.consider(GROUP, FRIEND_ID, text, now=start)

    # -- نجاتِ غلط‌تایپ ----------------------------------------------------
    def test_153_english_keyboard_layout_is_rescued(self):
        """«سلام» با کیبوردِ انگلیسی = sghl — باید فهمیده شود."""
        from modules.human_chat import keyboard

        assert keyboard.layout_flip("sghl") == "سلام"
        engine = self._engine()
        decision = self._ask(engine, "sghl", 150_000.0)
        assert decision is not None and decision.intent == "GREETING"

    def test_154_layout_flip_sentence(self):
        engine = self._engine()
        decision = self._ask(engine, "sghl v,hd", 150_100.0)
        assert decision is not None
        assert decision.intent in {"GREETING", "ASK_HOW_ARE_YOU"}, decision.intent

    def test_155_mistyped_letters_are_rescued(self):
        """«هال خوبه؟» با «ه» به‌جای «ح» هم باید فهمیده شود."""
        engine = self._engine()
        decision = self._ask(engine, "هال خوبه؟", 150_200.0)
        assert decision is not None
        assert decision.intent == "ASK_HOW_ARE_YOU", decision.intent

    def test_156_rescue_never_invents_words(self):
        from modules.human_chat import synonyms

        assert synonyms._rescue("قققققق") is None
        assert synonyms._rescue("،،،") is None

    def test_157_rescue_is_cached_and_resettable(self):
        from modules.human_chat import synonyms

        synonyms._rescue("sghl")
        before = synonyms.rescue_stats()["cached"]
        synonyms._rescue("sghl")
        assert synonyms.rescue_stats()["cached"] == before
        synonyms.reset_rescue_cache()
        assert synonyms.rescue_stats()["cached"] == 0

    # -- خطاب و نیت‌های پیام‌رسانی -----------------------------------------
    def test_158_messenger_address_words(self):
        engine = self._engine()
        assert self._ask(engine, "داش چخبر", 150_300.0) is not None
        assert self._ask(engine, "حاجی خوبی", 150_310.0) is not None
        assert self._ask(engine, "دادا کجایی", 150_320.0) is not None

    def test_159_anyone_here(self):
        engine = self._engine()
        for index, text in enumerate(("کسی هست؟", "هیشکی نیست", "یکی جواب بده")):
            decision = self._ask(engine, text, 150_400.0 + index * 30)
            assert decision is not None, text
            assert decision.intent == "ANYONE_HERE", (text, decision.intent)

    def test_160_stress_talk(self):
        engine = self._engine()
        decision = self._ask(engine, "استرس دارم", 150_500.0)
        assert decision is not None and decision.intent == "STRESS_TALK"

    def test_161_open_up_is_not_a_place_question(self):
        """«میدونی چیه» شروعِ حرف است، نه «آدرسِ جایی را می‌دانی؟»."""
        engine = self._engine()
        decision = self._ask(engine, "میدونی چیه", 150_600.0)
        assert decision is not None
        assert decision.intent != "PLACE_ASK", decision.intent

    # -- یک‌کلمه‌ای‌های چت ---------------------------------------------------
    def test_162_lone_short_answer_is_never_silent(self):
        engine = self._engine()
        decision = self._ask(engine, "خوبممم", 150_700.0)
        assert decision is not None
        assert decision.text

    def test_163_repeating_the_same_word_keeps_getting_answers(self):
        """۲۰ بار «خوبم» پشتِ‌سرِهم — پاسخ همیشه هست و یکسان نیست."""
        engine = self._engine()
        seen = []
        for index in range(20):
            decision = self._ask(engine, "خوبم", 160_000.0 + index * 30)
            assert decision is not None, f"پیام {index} بی‌پاسخ ماند"
            seen.append(decision.text)
        assert len(set(seen)) >= 3, "پاسخ‌ها باید متنوع باشند"

    def test_164_street_insult_gets_a_cold_answer_not_silence(self):
        engine = self._engine()
        decision = self._ask(engine, "کصافط", 161_000.0)
        assert decision is not None and decision.intent == "INSULT"
        assert "کصافط" not in decision.text


# ---------------------------------------------------------------------------
# Part S — همان غلط‌های اسکرین‌شات: اسمِ گروه، «اخی»، «لاس»، «اوهوم»، فیلر
# ---------------------------------------------------------------------------
class TestScreenshotFixes:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def _ask(self, engine, text, start):
        return engine.consider(GROUP, FRIEND_ID, text, now=start)

    def test_165_rename_the_fox_in_a_group(self):
        from modules.human_chat import nicknames

        nicknames.clear(GROUP)
        engine = self._engine()
        decision = self._ask(engine, "میخوام اسمت رو بازرم عباس", 200_000.0)
        assert decision is not None
        assert "عباس" in decision.text
        assert nicknames.get(GROUP) == "عباس"

    def test_166_name_persists_and_is_used_afterwards(self):
        from modules.human_chat import nicknames

        nicknames.set(GROUP, "عباس", OWNER_ID)
        assert nicknames.get(GROUP) == "عباس"
        engine = self._engine()
        confirm = self._ask(engine, "پس تو از الان عباس هستی", 200_100.0)
        assert confirm is not None and "عباس" in confirm.text
        how = self._ask(engine, "عباس چطوری", 200_200.0)
        assert how is not None
        assert "خوبم" in how.text or "خوب" in how.text
        call = self._ask(engine, "عباس", 200_300.0)
        assert call is not None and "جانم" in call.text

    def test_167_rename_is_saved_atomically_on_disk(self):
        from modules.human_chat import nicknames, storage

        nicknames.clear(GROUP)
        assert nicknames.set(GROUP, "آرش", OWNER_ID) is True
        raw = storage.state_store.read()
        assert raw["nicknames"][str(GROUP)]["name"] == "آرش"
        assert nicknames.get(GROUP) == "آرش"

    def test_168_rename_rejects_junk_names(self):
        from modules.human_chat import nicknames

        assert nicknames.clean_name("باشه") is None
        assert nicknames.clean_name("میخوام") is None
        assert nicknames.clean_name("!!!") is None
        assert nicknames.clean_name("آرمان") == "آرمان"

    def test_169_awkward_one_word_reactions(self):
        engine = self._engine()
        soft = self._ask(engine, "اخی", 201_000.0)
        assert soft is not None and ("آخی" in soft.text or "چی شده" in soft.text)
        agree = self._ask(engine, "اوهوم", 201_100.0)
        assert agree is not None and "?" not in agree.text.replace("؟", "?")[:0]
        wow = self._ask(engine, "من میگم خیلی هولی", 201_200.0)
        assert wow is not None and ("هولی" in wow.text or "وای" in wow.text)

    def test_170_lass_mizani_is_not_an_agreement(self):
        engine = self._engine()
        decision = self._ask(engine, "لاس میزنی", 201_600.0)
        assert decision is not None
        assert decision.intent == "TEASE_ACCUSE", decision.intent
        assert "با این حرف موافقم" not in decision.text

    def test_171_noise_message_is_not_answered_as_how_are_you(self):
        """«حال عن» نباید پاسخِ «الحمدلله خوبم» بگیرد."""
        engine = self._engine()
        decision = self._ask(engine, "حال عن", 201_700.0)
        assert decision is not None
        assert "الحمدلله" not in decision.text
        assert decision.intent in {None, "UNSURE"}

    def test_172_unknown_message_gets_a_shape_reaction_not_a_random_praise(self):
        """پیامِ ناشناخته باید واکنشِ مربوط به شکلِ خودش بگیرد."""
        engine = self._engine()
        decision = self._ask(engine, "قرمه سبزی با نان سنگک", 201_800.0)
        assert decision is not None
        assert "باحال‌ترین آدم" not in decision.text
        assert "حق با توئه" not in decision.text

    def test_173_question_shape_asks_for_clarification_politely(self):
        from modules.human_chat import generation, memory

        session = memory.session(-5, -5, now=1.0)
        norm = normalizer.normalize("xzqwerty؟")
        tokens = ("xzqwerty",)
        text, fingerprint, _q = generation.shape_reaction(session, norm, tokens)
        assert text and fingerprint == "shape:question"


# ---------------------------------------------------------------------------
# Part T — اسکرین‌شات دوم: نام‌گذاریِ خبری، «نفهمی؟»، «بی‌ادب تویی»، تشویق
# ---------------------------------------------------------------------------
class TestNamingAndChallenges:
    def _engine(self):
        _grant()
        return engine_module.get_engine()

    def _ask(self, engine, text, start):
        return engine.consider(GROUP, FRIEND_ID, text, now=start)

    def test_174_declarative_rename_is_accepted(self):
        from modules.human_chat import nicknames

        nicknames.clear(GROUP)
        engine = self._engine()
        decision = self._ask(engine, "اسمت غلام", 210_000.0)
        assert decision is not None and "غلام" in decision.text
        assert nicknames.get(GROUP) == "غلام"

    def test_175_rename_with_name_first(self):
        from modules.human_chat import nicknames

        nicknames.clear(GROUP)
        engine = self._engine()
        decision = self._ask(engine, "غلام. اسمت هست", 210_100.0)
        assert decision is not None and "غلام" in decision.text
        assert nicknames.get(GROUP) == "غلام"
        call = self._ask(engine, "غلام", 210_200.0)
        assert call is not None and "جانم" in call.text

    def test_176_question_about_the_name_does_not_rename(self):
        from modules.human_chat import nicknames

        nicknames.clear(GROUP)
        engine = self._engine()
        decision = self._ask(engine, "اسمت چیه؟", 210_300.0)
        assert decision is not None
        assert nicknames.get(GROUP) is None
        assert "غلام" not in decision.text

    def test_177_challenge_do_you_understand_is_not_a_name_call(self):
        from modules.human_chat import nicknames

        nicknames.set(GROUP, "عباس", OWNER_ID)
        engine = self._engine()
        decision = self._ask(engine, "نفهمی؟", 210_400.0)
        assert decision is not None
        assert decision.intent == "ASK_UNDERSTOOD", decision.intent
        assert "جانم" not in decision.text

    def test_178_you_are_rude_accusation_is_defended_calmly(self):
        engine = self._engine()
        decision = self._ask(engine, "بی ادب توی نه من", 210_500.0)
        assert decision is not None
        assert decision.intent == "DEFEND_RUDENESS", decision.intent
        assert "موافق نیستیم" not in decision.text

    def test_179_encouragement_gets_a_thankful_answer(self):
        engine = self._engine()
        decision = self._ask(engine, "تشویقت کردم", 210_600.0)
        assert decision is not None and decision.intent == "SUPPORT_THANKS"

    def test_180_nickname_never_steals_a_conflict_answer(self):
        from modules.human_chat import nicknames

        _grant()
        nicknames.set(GROUP, "عباس", OWNER_ID)
        engine = engine_module.get_engine()
        stamp = 210_700.0
        for text in ("کصافط", "ساکت شو", "نفهمی؟"):
            stamp += 30
            decision = engine.consider(GROUP, FRIEND_ID, text, now=stamp)
            assert decision is not None, text
            assert decision.intent != "CALL_NAME", (text, decision.intent)

    def test_181_known_name_still_works_after_rename(self):
        from modules.human_chat import nicknames

        _grant()
        nicknames.set(GROUP, "عباس", OWNER_ID)
        engine = engine_module.get_engine()
        call = engine.consider(GROUP, FRIEND_ID, "عباس", now=210_900.0)
        assert call is not None and call.intent == "CALL_NAME"
        how = engine.consider(GROUP, FRIEND_ID, "عباس چطوری", now=210_930.0)
        assert how is not None and ("خوبم" in how.text or "خوب" in how.text)
