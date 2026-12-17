# -*- coding: utf-8 -*-
"""تست‌های سطحِ روتر برای سه بازیِ ویرایش‌پیامی.

چیزهایی که اینجا تضمین می‌شوند:

* برای هر دور **فقط یک پیام** فرستاده می‌شود و همهٔ مراحل با
  ``edit_message`` روی **همان شناسهٔ پیام** انجام می‌شوند.
* جایزه از مسیرِ موجودِ اقتصاد و **یک بار** پرداخت می‌شود.
* نشستِ هر کاربر جدا است؛ پاسخِ یک کاربر به بازیِ دیگری نمی‌رود.
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from handlers import edited_games_router as router
from modules.fox_games import codebreaker, heartino, mind_reader


# ---------------------------------------------------------------------------
# ابزارِ تست
# ---------------------------------------------------------------------------
class FakeMessage:
    def __init__(self, message_id):
        self.id = message_id


class FakeReply:
    def __init__(self):
        self.id = 1


_MESSAGE_IDS = iter(range(500, 100000))


class FakeEvent:
    def __init__(self, text="", user_id=1):
        self.raw_text = text
        self.text = text
        self.sender_id = user_id
        self.sent = []

    async def reply(self, text, **kwargs):
        # هر پاسخ شناسهٔ یکتای خودش را دارد تا بشود فهمید ویرایش‌ها روی
        # همان پیامِ اول انجام شده‌اند یا پیامِ تازه‌ای فرستاده شده است.
        message = FakeMessage(message_id=next(_MESSAGE_IDS))
        self.sent.append((text, kwargs.get("formatting_entities")))
        return message


class FakeSender:
    def __init__(self, user_id=1, username="player"):
        self.id = user_id
        self.username = username
        self.first_name = username


class FakeClient:
    def __init__(self):
        self.edits = []
        self.sent = []

    async def edit_message(self, chat_id, message_id, text, **kwargs):
        self.edits.append((message_id, text))
        return FakeMessage(message_id)

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))
        return FakeMessage(message_id=999)


class FakeBot:
    def __init__(self):
        self.client = FakeClient()
        self.payouts = []

    def award_coins(self, chat_id, user_id, name, amount):
        self.payouts.append((chat_id, user_id, amount))
        return amount


def _isolate_all(tmp_path):
    for name, module in (("mind_reader", mind_reader),
                         ("codebreaker", codebreaker),
                         ("heartino", heartino)):
        store = module.STORE
        store._active.clear()
        store._locks.clear()
        store._tasks.clear()
        store.file = tmp_path / f"{name}_state.json"
        store._disk_probe = 0.0
        store._probe_interval = 0.0
    mind_reader._HISTORY = {}
    mind_reader._HISTORY_FILE = tmp_path / "mind_recent.json"
    codebreaker._PICKS._data = {}
    codebreaker._PICKS.file = tmp_path / "cb_recent.json"


class FakeProgress:
    def __init__(self):
        self.seen_map = {}

    def seen(self, chat_id, user_id, game):
        return set(self.seen_map.get((chat_id, user_id, game), set()))

    def mark_seen(self, chat_id, user_id, game, item):
        self.seen_map.setdefault((chat_id, user_id, game), set()).add(str(item))

    def start_new_cycle(self, chat_id, user_id, game):
        self.seen_map[(chat_id, user_id, game)] = set()
        return 1


# ---------------------------------------------------------------------------
# ذهن خوان
# ---------------------------------------------------------------------------
def test_mind_reader_router_uses_one_message_for_the_whole_round(tmp_path):
    _isolate_all(tmp_path)
    mind_reader.READY_SECONDS = 0.0
    mind_reader.display_speed = lambda: 0.0
    bot, event = FakeBot(), FakeEvent("ذهن خوان اعداد 3", user_id=41)
    chat_id, user_id = -4001, 41

    async def scenario():
        await router.start_mind_reader(bot, event, chat_id, user_id,
                                       FakeSender(user_id), "ذهن خوان اعداد 3")
        task = mind_reader.STORE.task_for(
            mind_reader.STORE.key(chat_id, user_id))
        if task is not None:
            await task
        state = mind_reader.current(chat_id, user_id)
        return state

    state = asyncio.run(scenario())
    assert state is not None and state["phase"] == "answer"
    # فقط یک پیام فرستاده شده است.
    assert len(event.sent) == 1
    assert bot.client.sent == []
    # همهٔ ویرایش‌ها روی همان یک پیام انجام شده‌اند.
    message_ids = {row[0] for row in bot.client.edits}
    assert message_ids == {state["message_id"]}
    assert any("چه اعدادی مشاهده کردی" in text
               for _mid, text in bot.client.edits)


def test_mind_reader_router_pays_once_for_a_correct_answer(tmp_path):
    _isolate_all(tmp_path)
    mind_reader.READY_SECONDS = 0.0
    mind_reader.display_speed = lambda: 0.0
    bot, event = FakeBot(), FakeEvent("ذهن خوان", user_id=42)
    chat_id, user_id = -4002, 42

    async def scenario():
        await router.start_mind_reader(bot, event, chat_id, user_id,
                                       FakeSender(user_id), "ذهن خوان")
        task = mind_reader.STORE.task_for(
            mind_reader.STORE.key(chat_id, user_id))
        if task is not None:
            await task
        state = mind_reader.current(chat_id, user_id)
        answer = " ".join(state["items"])
        assert await router.handle_message(bot, event, chat_id, user_id,
                                           FakeSender(user_id), answer)
        # ارسالِ دوبارهٔ همان پاسخ نباید پول بدهد.
        assert await router.handle_message(bot, event, chat_id, user_id,
                                           FakeSender(user_id), answer) is False
        return state

    asyncio.run(scenario())
    assert bot.payouts == [(chat_id, user_id, mind_reader.REWARD)]
    assert len(event.sent) == 1


# ---------------------------------------------------------------------------
# رمزنگار
# ---------------------------------------------------------------------------
def test_codebreaker_router_edits_the_same_message_across_three_stages(tmp_path):
    _isolate_all(tmp_path)
    bot, event = FakeBot(), FakeEvent("رمزنگار", user_id=43)
    chat_id, user_id = -4003, 43

    async def scenario():
        await router.start_codebreaker(bot, event, chat_id, user_id,
                                       FakeSender(user_id))
        state = codebreaker.current(chat_id, user_id)
        for stage in state["stages"]:
            await router.handle_message(bot, event, chat_id, user_id,
                                        FakeSender(user_id), stage["answer"])
        return state

    state = asyncio.run(scenario())
    assert len(event.sent) == 1
    assert {row[0] for row in bot.client.edits} == {state["message_id"]}
    assert bot.payouts == [(chat_id, user_id, codebreaker.REWARD)]
    assert after_text(bot) is not None


def after_text(bot):
    return bot.client.edits[-1][1] if bot.client.edits else None


def test_codebreaker_finished_message_carries_the_prize_line(tmp_path):
    _isolate_all(tmp_path)
    bot, event = FakeBot(), FakeEvent("رمزنگار", user_id=44)
    chat_id, user_id = -4004, 44

    async def scenario():
        await router.start_codebreaker(bot, event, chat_id, user_id,
                                       FakeSender(user_id))
        state = codebreaker.current(chat_id, user_id)
        for stage in state["stages"]:
            await router.handle_message(bot, event, chat_id, user_id,
                                        FakeSender(user_id), stage["answer"])

    asyncio.run(scenario())
    last = after_text(bot)
    assert "تبریک" in last and "گنج" in last
    assert "۱۰" in last and "سکه" in last


# ---------------------------------------------------------------------------
# قلبینو
# ---------------------------------------------------------------------------
def test_heartino_router_sends_one_message_and_pays_once(tmp_path):
    _isolate_all(tmp_path)
    heartino.game_progress = FakeProgress()
    bot, event = FakeBot(), FakeEvent("قلبینو", user_id=45)
    chat_id, user_id = -4005, 45
    collected = {}

    async def scenario():
        await router.start_heartino(bot, event, chat_id, user_id,
                                    FakeSender(user_id))
        state = heartino.current(chat_id, user_id)
        collected["message_id"] = state["message_id"]
        for question in state["questions"]:
            assert await router.handle_message(bot, event, chat_id, user_id,
                                               FakeSender(user_id),
                                               question["answer"])

    asyncio.run(scenario())
    assert len(event.sent) == 1
    assert {row[0] for row in bot.client.edits} == {collected["message_id"]}
    assert bot.payouts == [(chat_id, user_id, heartino.REWARD)]
    assert "سکه" in after_text(bot)


def test_heartino_router_loss_pays_nothing(tmp_path):
    _isolate_all(tmp_path)
    heartino.game_progress = FakeProgress()
    bot, event = FakeBot(), FakeEvent("قلبینو", user_id=46)
    chat_id, user_id = -4006, 46

    async def scenario():
        await router.start_heartino(bot, event, chat_id, user_id,
                                    FakeSender(user_id))
        for _ in range(heartino.HEARTS):
            await router.handle_message(bot, event, chat_id, user_id,
                                        FakeSender(user_id), "پاسخ نادرست")

    asyncio.run(scenario())
    assert bot.payouts == []
    assert "قلب‌ها تمام شد" in after_text(bot)


# ---------------------------------------------------------------------------
# جداسازیِ کاربران و سکوتِ بقیه
# ---------------------------------------------------------------------------
def test_two_users_never_share_a_session(tmp_path):
    _isolate_all(tmp_path)
    heartino.game_progress = FakeProgress()
    bot = FakeBot()
    chat_id = -4007
    first_event = FakeEvent("قلبینو", user_id=51)
    second_event = FakeEvent("قلبینو", user_id=52)

    async def scenario():
        await router.start_heartino(bot, first_event, chat_id, 51,
                                    FakeSender(51, "first"))
        await router.start_heartino(bot, second_event, chat_id, 52,
                                    FakeSender(52, "second"))
        first = heartino.current(chat_id, 51)
        second = heartino.current(chat_id, 52)
        assert first["run_id"] != second["run_id"]
        assert first["message_id"] != second["message_id"]
        # کاربری که نشست ندارد پیامش را نمی‌بلعد.
        assert await router.handle_message(bot, first_event, chat_id, 99,
                                           FakeSender(99), "سلام") is False
        return first, second

    first, second = asyncio.run(scenario())
    assert first["questions"] and second["questions"]


def test_messages_from_users_without_a_session_are_ignored(tmp_path):
    _isolate_all(tmp_path)
    chat_id = -4008
    assert router.answers_for(chat_id, 60) is False
    assert router.active_count(chat_id) == 0
    handled = asyncio.run(router.handle_message(
        FakeBot(), FakeEvent(""), chat_id, 60, FakeSender(60), "یک پیام عادی"))
    assert handled is False


def test_mind_reader_interrupted_display_is_closed_honestly(tmp_path):
    """اگر نمایش در میانهٔ ری‌استارت از بین برود، دور بسته می‌شود و پولی نمی‌رود."""
    _isolate_all(tmp_path)
    bot, event = FakeBot(), FakeEvent("ذهن خوان", user_id=47)
    chat_id, user_id = -4009, 47
    state = mind_reader.start(chat_id, user_id, "هدیه", mode="numbers", count=3)
    state["phase"] = "showing"
    state["created_at"] = 1.0          # خیلی قدیمی‌تر از بودجهٔ نمایش
    state["message_id"] = 777
    mind_reader.STORE.put(state)

    handled = asyncio.run(router.handle_message(
        bot, event, chat_id, user_id, FakeSender(user_id), "۱۲۰ ۱۳۰ ۱۸۰"))

    assert handled is True
    assert bot.payouts == []
    assert mind_reader.has_active(chat_id, user_id) is False
    assert bot.client.edits and bot.client.edits[0][0] == 777
    assert "نیمه‌کاره" in bot.client.edits[0][1]
