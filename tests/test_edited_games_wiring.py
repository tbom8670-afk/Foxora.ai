# -*- coding: utf-8 -*-
"""تستِ اتصالِ سه بازیِ جدید به رباتِ موجود (بدونِ ساختِ سیستمِ موازی).

اتصال‌هایی که باید همیشه برقرار بمانند:

* دستورها در ``FOX_GAME_COMMANDS`` و ``_GAME_EXACT`` ثبت باشند.
* هر سه بازی در جدولِ واحدِ جایزهٔ ``economy/rewards.py`` باشند، وگرنه
  ``award_game`` استثنای ``UnknownGame`` می‌دهد.
* ``fox_games_router.handle`` دستور را ببلعد، فقط یک پیام بفرستد و
  پیام‌های درون‌بازی را به ماژولِ درست بدهد.
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from economy import rewards as economy_rewards
from handlers import edited_games_router
from handlers import fox_games_router
from modules import group_dispatch
from modules.fox_games import codebreaker, heartino, mind_reader
from modules.fox_games.session_core import normalize_text

from tests.test_edited_games_router import (
    FakeBot,
    FakeEvent,
    FakeProgress,
    FakeSender,
    _isolate_all,
)

NEW_GAMES = (
    ("ذهن خوان", mind_reader, 4),
    ("رمزنگار", codebreaker, 10),
    ("قلبینو", heartino, 10),
)


def test_commands_are_registered_everywhere():
    for command, module, _reward in NEW_GAMES:
        assert module.COMMAND == command
        assert command in fox_games_router.FOX_GAME_COMMANDS
        assert command in edited_games_router.COMMANDS
        assert normalize_text(command) in group_dispatch._GAME_EXACT


def test_rewards_table_declares_all_three_games_as_bronze():
    for command, module, amount in NEW_GAMES:
        assert economy_rewards.amount_for(module.GAME) == amount
        assert economy_rewards.coin_for(module.GAME) == economy_rewards.BRONZE
        assert economy_rewards.label_for(module.GAME) == command
        assert economy_rewards.is_hard(module.GAME) is False


def test_router_handle_starts_each_game_with_exactly_one_message(tmp_path):
    _isolate_all(tmp_path)
    heartino.game_progress = FakeProgress()

    async def scenario():
        chat_id = -5001
        results = {}
        for index, (command, module, _amount) in enumerate(NEW_GAMES):
            user_id = 100 + index
            event = FakeEvent(command, user_id=user_id)
            bot = FakeBot()
            handled = await fox_games_router.handle(
                bot, event, chat_id, user_id, FakeSender(user_id), command)
            assert handled is True
            results[module.GAME] = {
                "cards": len(bot.client.sent),
                "replies": len(event.sent),
                "active": module.has_active(chat_id, user_id),
            }
            # هر بازی سقفِ «دو بازیِ فعال در چت» را پر می‌کند؛ برای شروعِ
            # بازیِ بعد در همین تست، نشست‌ها بسته می‌شوند.
            module.reset_all(chat_id)
        return results

    results = asyncio.run(scenario())
    for game, info in results.items():
        # دقیقاً یک کارت و هیچ پیامِ جانشینی از مسیر reply.
        assert info == {"cards": 1, "replies": 0, "active": True}, game


def test_in_game_answers_are_routed_only_to_the_owner(tmp_path):
    _isolate_all(tmp_path)
    heartino.game_progress = FakeProgress()

    async def scenario():
        chat_id = -5002
        bot = FakeBot()
        owner_event = FakeEvent("قلبینو", user_id=201)
        await fox_games_router.handle(bot, owner_event, chat_id, 201,
                                      FakeSender(201), "قلبینو")
        state = heartino.current(chat_id, 201)
        first_index = state["index"]
        message_id = state["message_id"]
        answer = state["questions"][0]["answer"]

        # کاربرِ دیگر همان گروه: پیامش بلعیده نمی‌شود.
        stranger = await fox_games_router.handle(
            bot, FakeEvent(answer, user_id=202), chat_id, 202,
            FakeSender(202), answer)
        assert stranger is False

        # صاحبِ نشست: پاسخش به بازی می‌رسد.
        routed = await fox_games_router.handle(
            bot, owner_event, chat_id, 201, FakeSender(201), answer)
        assert routed is True
        live = heartino.current(chat_id, 201)
        return first_index, live["index"], message_id

    first_index, _, message_id = asyncio.run(scenario())
    assert first_index == 0
    assert message_id is not None


def test_mind_reader_parameterised_command_starts_the_game(tmp_path):
    _isolate_all(tmp_path)
    mind_reader.READY_SECONDS = 0.0
    mind_reader.display_speed = lambda: 0.0

    async def scenario():
        chat_id, user_id = -5003, 301
        event = FakeEvent("ذهن خوان کلمات", user_id=user_id)
        bot = FakeBot()
        handled = await fox_games_router.handle(
            bot, event, chat_id, user_id, FakeSender(user_id), "ذهن خوان کلمات")
        state = mind_reader.current(chat_id, user_id)
        task = mind_reader.STORE.task_for(
            mind_reader.STORE.key(chat_id, user_id))
        if task is not None:
            await task
        mind_reader.reset_all(chat_id)
        return handled, state, len(bot.client.sent)

    handled, state, sent = asyncio.run(scenario())
    assert handled is True
    assert state["mode"] == "words"
    assert sent == 1
