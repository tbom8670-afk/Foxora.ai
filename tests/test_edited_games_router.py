# -*- coding: utf-8 -*-
"""تست‌های سطحِ روتر برای سه بازیِ ویرایش‌پیامی.

قانون‌هایی که اینجا قفل می‌شوند:

* کلِ دور **یک** پیام است: یک ``send_message`` و بعد فقط ``edit_message``
  روی همان شناسهٔ پیام — هیچ پیامِ جانشینی فرستاده نمی‌شود (باگِ «صدتا پیام»).
* جایزه از مسیرِ موجودِ اقتصاد و **یک بار** پرداخت می‌شود و سطرِ
  «موجودی برنز شما : N» در کارت می‌آید.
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

_MESSAGE_IDS = iter(range(500, 100000))


# ---------------------------------------------------------------------------
# ابزارِ تست
# ---------------------------------------------------------------------------
class FakeMessage:
    def __init__(self, message_id):
        self.id = message_id
        self.message_id = message_id


class FakeEvent:
    def __init__(self, text="", user_id=1):
        self.raw_text = text
        self.text = text
        self.sender_id = user_id
        self.sent = []

    async def reply(self, text, **kwargs):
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

    async def send_message(self, peer, text, **kwargs):
        message_id = next(_MESSAGE_IDS)
        self.sent.append((peer, message_id, text, kwargs))
        return FakeMessage(message_id)

    async def edit_message(self, peer, message_id, text, **kwargs):
        self.edits.append((message_id, text, kwargs))
        return FakeMessage(message_id)


class FakeBot:
    """bot با client و جایزهٔ تست (همان قلابِ ``award_coins``)."""

    def __init__(self):
        self.client = FakeClient()
        self.payouts = []

    def award_coins(self, chat_id, user_id, name, amount):
        self.payouts.append((chat_id, user_id, amount))
        return amount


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


def _isolate_all(tmp_path):
    heartino.ACK_SECONDS = 0.0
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
    heartino.game_progress = FakeProgress()


def _started_message_id(bot):
    assert len(bot.client.sent) == 1, "باید دقیقاً یک پیام فرستاده شود"
    return bot.client.sent[0][1]


# ---------------------------------------------------------------------------
# ذهن خوان
# ---------------------------------------------------------------------------
def test_mind_reader_uses_one_message_and_no_username_line(tmp_path):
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
        return mind_reader.current(chat_id, user_id)

    state = asyncio.run(scenario())
    assert state is not None and state["phase"] == "answer"
    message_id = _started_message_id(bot)
    assert event.sent == []                       # هیچ پیامِ دوم/جانشینی
    assert {row[0] for row in bot.client.edits} == {message_id}
    first_text = bot.client.sent[0][2]
    assert "آماده باش" in first_text
    assert "@" not in first_text                  # یوزرنیم حذف شده است
    prompts = [text for _mid, text, _kw in bot.client.edits]
    assert "چه اعدادی مشاهده کردی؟ به همان ترتیب وارد کن." in prompts[-1]
    assert "مهلت" in prompts[-1]


def test_mind_reader_pays_once_and_shows_the_bronze_balance(tmp_path):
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
        first = await router.handle_message(bot, event, chat_id, user_id,
                                            FakeSender(user_id), answer)
        second = await router.handle_message(bot, event, chat_id, user_id,
                                             FakeSender(user_id), answer)
        return first, second

    first, second = asyncio.run(scenario())
    assert first is True and second is False
    assert bot.payouts == [(chat_id, user_id, mind_reader.REWARD)]
    assert len(bot.client.sent) == 1
    assert "موجودی برنز شما : 4" in bot.client.edits[-1][1]


def test_mind_reader_interrupted_display_is_closed_honestly(tmp_path):
    """اگر نمایش در میانهٔ ری‌استارت از بین برود، دور بسته می‌شود و پولی نمی‌رود."""
    _isolate_all(tmp_path)
    bot, event = FakeBot(), FakeEvent("ذهن خوان", user_id=47)
    chat_id, user_id = -4009, 47
    state = mind_reader.start(chat_id, user_id, "هدیه", mode="numbers", count=3)
    state["phase"] = "showing"
    state["created_at"] = 1.0
    state["message_id"] = 777
    mind_reader.STORE.put(state)

    handled = asyncio.run(router.handle_message(
        bot, event, chat_id, user_id, FakeSender(user_id), "۱۲۰ ۱۳۰ ۱۸۰"))

    assert handled is True
    assert bot.payouts == []
    assert mind_reader.has_active(chat_id, user_id) is False
    assert bot.client.edits and bot.client.edits[0][0] == 777
    assert "نیمه‌کاره" in bot.client.edits[0][1]


# ---------------------------------------------------------------------------
# رمزنگار
# ---------------------------------------------------------------------------
def test_codebreaker_edits_one_message_through_three_layers(tmp_path):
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

    asyncio.run(scenario())
    message_id = _started_message_id(bot)
    assert event.sent == []
    assert {row[0] for row in bot.client.edits} == {message_id}
    assert bot.payouts == [(chat_id, user_id, codebreaker.REWARD)]


def test_codebreaker_cards_match_the_template(tmp_path):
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
    first = bot.client.sent[0][2]
    assert "رمز نگاری سه لایه دارد" in first
    assert "مهلت 30 ثانیه" in first
    assert "بین حروف" in first
    # حروفِ استخر با فاصله و داخلِ نقل‌قول (entity در تستِ view بررسی می‌شود).
    assert " " in first.split("\n")[1]
    last = bot.client.edits[-1][1]
    assert "برنده شدی و رمز هارو با موفقیت شکستی" in last
    assert "جایزه : 10 سکه برنز" in last
    assert "موجودی برنز شما : 10" in last


# ---------------------------------------------------------------------------
# قلبینو
# ---------------------------------------------------------------------------
def test_heartino_card_layout_and_single_payment(tmp_path):
    _isolate_all(tmp_path)
    bot, event = FakeBot(), FakeEvent("قلبینو", user_id=45)
    chat_id, user_id = -4005, 45

    async def scenario():
        await router.start_heartino(bot, event, chat_id, user_id,
                                    FakeSender(user_id))
        state = heartino.current(chat_id, user_id)
        for question in state["questions"]:
            await router.handle_message(bot, event, chat_id, user_id,
                                        FakeSender(user_id), question["answer"])
        return state

    asyncio.run(scenario())
    message_id = _started_message_id(bot)
    assert event.sent == []
    assert {row[0] for row in bot.client.edits} == {message_id}
    assert bot.payouts == [(chat_id, user_id, heartino.REWARD)]

    first = bot.client.sent[0][2]
    lines = first.split("\n")
    assert lines[0] == "❤️❤️❤️❤️"
    assert "چهار قلب داری پس به سوالات درست جواب بده" in lines[1]
    assert lines[2] == "🕐 سوال 1/5"
    assert lines[3] == "🕐 مهلت 20 ثانیه"
    last = bot.client.edits[-1][1]
    assert "برنده شدی و هر 5 سوال رو درست جواب دادی" in last
    assert "موجودی برنز شما : 10" in last


def test_heartino_wrong_answer_costs_a_heart_and_pays_nothing(tmp_path):
    _isolate_all(tmp_path)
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
    cards = [text for _mid, text, _kw in bot.client.edits]
    assert "🖤🖤🖤🖤" in cards[-1]
    assert "قلب هات تموم شد" in cards[-1]


# ---------------------------------------------------------------------------
# جداسازیِ کاربران و سکوتِ بقیه
# ---------------------------------------------------------------------------
def test_two_users_never_share_a_session(tmp_path):
    _isolate_all(tmp_path)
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
        assert await router.handle_message(bot, first_event, chat_id, 99,
                                           FakeSender(99), "سلام") is False
        return first, second

    first, second = asyncio.run(scenario())
    assert first["questions"] and second["questions"]
    assert len(bot.client.sent) == 2


def test_messages_from_users_without_a_session_are_ignored(tmp_path):
    _isolate_all(tmp_path)
    chat_id = -4008
    assert router.answers_for(chat_id, 60) is False
    assert router.active_count(chat_id) == 0
    handled = asyncio.run(router.handle_message(
        FakeBot(), FakeEvent(""), chat_id, 60, FakeSender(60), "یک پیام عادی"))
    assert handled is False


def test_heartino_correct_answer_acks_then_asks_the_next_question(tmp_path):
    """جوابِ درست ⇒ همان پیام اول «درست گفتی» را نشان می‌دهد، بعد سؤالِ بعد."""
    _isolate_all(tmp_path)
    heartino.ACK_SECONDS = 0.0
    bot, event = FakeBot(), FakeEvent("قلبینو", user_id=48)
    chat_id, user_id = -4010, 48

    async def scenario():
        await router.start_heartino(bot, event, chat_id, user_id,
                                    FakeSender(user_id))
        state = heartino.current(chat_id, user_id)
        answer = state["questions"][0]["answer"]
        await router.handle_message(bot, event, chat_id, user_id,
                                    FakeSender(user_id), answer)
        return state["message_id"], answer

    message_id, answer = asyncio.run(scenario())
    texts = [text for mid, text, _kw in bot.client.edits if mid == message_id]
    assert heartino.ACK in texts[-2]
    assert answer in texts[-2]
    assert "🕐 سوال 2/5" in texts[-1]
    assert len(bot.client.sent) == 1
