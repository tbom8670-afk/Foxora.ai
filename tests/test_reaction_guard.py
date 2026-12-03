# -*- coding: utf-8 -*-
"""Offline regression tests for the global «ربات ریکت زن» reaction guard."""
import asyncio
import functools
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("BOT_HOME", tempfile.mkdtemp(prefix="reaction_guard_test_"))
os.environ.setdefault("BOT_INSTANCE", "reaction_guard_test")

from splusthon.tl import types  # noqa: E402
from modules import reaction_guard as rg  # noqa: E402
from modules.profile_guard import story_guard as story  # noqa: E402
from modules.manage_features.queue import PerGroupQueue  # noqa: E402


# ---------------------------------------------------------------------------
#  fixtures / helpers
# ---------------------------------------------------------------------------
class User:
    def __init__(self, id, first_name="", last_name="", username=None,
                 access_hash=1):
        self.id = id
        self.first_name = first_name
        self.last_name = last_name
        self.username = username
        self.access_hash = access_hash


class UserFull:
    def __init__(self, user, about=None):
        self.users = [user]
        self.full_user = NS(about=about)


class Client:
    def __init__(self, full=None):
        self.full = full
        self.calls = []
        self.sent = []

    async def __call__(self, request):
        self.calls.append(request)
        if isinstance(self.full, Exception):
            raise self.full
        return self.full

    async def get_input_entity(self, peer):
        return peer

    async def send_message(self, target, text, **kwargs):
        self.sent.append((target, text, kwargs))
        return NS(id=len(self.sent))


class UpdateEditMessage:
    def __init__(self, message):
        self.message = message


class Logger:
    def __init__(self):
        self.info = []
        self.errors = []

    def log_info(self, message):
        self.info.append(message)

    def log_error(self, message):
        self.errors.append(message)

    def log_action(self, *args, **kwargs):
        pass


def run_async(coro_func):
    """Run an async test body with ``asyncio.run`` (no pytest-asyncio needed)."""
    @functools.wraps(coro_func)
    def wrapper(*args, **kwargs):
        return asyncio.run(coro_func(*args, **kwargs))
    return wrapper


def make_bot(full=None, ban=True):
    client = Client(full)
    actions = NS(force_ban_user=AsyncMock(return_value=ban))
    return NS(client=client, bot_account_id=999, admin_actions=actions,
              logger=Logger(), notice_cleanup=None)


#: ``(chat_id, sent, text, ttl)`` for every scheduled notice cleanup.
CLEANUP_CALLS = []
#: The real scheduler (the autouse fixture replaces it with a recorder).
REAL_SCHEDULE_NOTICE_CLEANUP = rg._schedule_notice_cleanup


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    rg.reset_for_tests()
    CLEANUP_CALLS.clear()

    def _record(bot, chat_id, sent, text, ttl):
        CLEANUP_CALLS.append((chat_id, sent, text, ttl))

    monkeypatch.setattr(rg, "_schedule_notice_cleanup", _record)
    monkeypatch.setattr(rg, "QUEUE", PerGroupQueue(
        "reaction_guard_test", max_pending_per_key=16, max_pending_total=64,
        max_keys=64, task_timeout=30))
    monkeypatch.setattr(rg, "_group_ok", lambda chat_id: True)
    monkeypatch.setattr(rg, "_local_exempt", lambda *args, **kwargs: False)
    monkeypatch.setattr(rg, "_exempt", AsyncMock(return_value=False))
    monkeypatch.setattr(rg, "rpc_min_interval", lambda: 0.0)
    monkeypatch.setattr(story, "_fetch_caption",
                        AsyncMock(return_value=(None, False)))
    from modules import full_user_shared
    full_user_shared.clear()
    yield
    rg.reset_for_tests()
    full_user_shared.clear()


def emoji(value="👍"):
    return types.ReactionEmoji(emoticon=value)


def reaction_update(*, chat_id=1234, msg_id=10, entries=(), counts=(),
                    peer=None):
    """``entries``: ``(user_id, date, reaction[, my])``."""
    recent = []
    for entry in entries:
        user_id, date, reaction = entry[0], entry[1], entry[2]
        my = entry[3] if len(entry) > 3 else False
        recent.append(types.MessagePeerReaction(
            peer_id=types.PeerUser(user_id), date=date, reaction=reaction,
            my=my))
    results = [types.ReactionCount(reaction=reaction, count=count)
               for reaction, count in counts]
    return types.UpdateMessageReactions(
        peer=peer if peer is not None else types.PeerChannel(chat_id),
        msg_id=msg_id,
        reactions=types.MessageReactions(results=results,
                                         recent_reactions=recent or None))


def now():
    return datetime.now(timezone.utc)


async def drain():
    for _ in range(50):
        pending = [task for task in rg._tasks if not task.done()]
        if not pending:
            await asyncio.sleep(0)
            if not [task for task in rg._tasks if not task.done()]:
                return
        await asyncio.gather(*pending, return_exceptions=True)
    raise AssertionError("reaction guard tasks did not finish")


# ---------------------------------------------------------------------------
#  message template
# ---------------------------------------------------------------------------
def test_notice_template_is_exact():
    text, entities = rg.notice("@oera")
    # No blank line and no two-space line between the quote and the warning.
    assert text == ("⊜ کاربر : @oera \n"
                    "اخراج خودکار شد | دلیل : ربات ریکت زن  ")
    assert "\n\n" not in text and "  \n" not in text


def test_notice_entities_quote_header_and_bold_body():
    text, entities = rg.notice("@oera")
    text.encode("utf-16-le")

    def slice_entity(entity):
        raw = text.encode("utf-16-le")
        return raw[entity.offset * 2:(entity.offset + entity.length) * 2].decode("utf-16-le")

    quotes = [e for e in entities if type(e).__name__ == "MessageEntityBlockquote"]
    bolds = [e for e in entities if type(e).__name__ == "MessageEntityBold"]
    assert len(quotes) == 1 and len(bolds) == 2
    # The whole first line (user + username) is inside the quote.
    assert slice_entity(quotes[0]) == "⊜ کاربر : @oera "
    # Only «کاربر» is bold on the first line.
    assert slice_entity(bolds[0]) == "کاربر"
    # The second text is fully bold and the reason is only «ربات ریکت زن».
    assert slice_entity(bolds[1]) == "اخراج خودکار شد | دلیل : ربات ریکت زن"
    assert rg.BODY_TEXT.endswith("دلیل : " + rg.REASON)
    assert rg.REASON == "ربات ریکت زن"


def test_notice_label_without_username():
    text, _ = rg.notice("علی رضایی")
    assert text.startswith("⊜ کاربر : علی رضایی \n")


# ---------------------------------------------------------------------------
#  parsing and «who reacted» detection
# ---------------------------------------------------------------------------
def test_parse_update_reads_recent_reactions():
    update = reaction_update(entries=[(42, now(), emoji())],
                             counts=[(emoji(), 1)])
    parsed = rg.parse_update(update)
    assert parsed["chat_id"] == -1000000001234
    assert parsed["msg_id"] == 10
    assert [entry[0] for entry in parsed["entries"]] == [42]
    assert parsed["counts"] == {("e", "👍"): 1}
    assert parsed["is_reaction_update"] is True


def test_parse_update_ignores_private_and_other_updates():
    private = reaction_update(peer=types.PeerUser(42),
                              entries=[(42, now(), emoji())])
    assert rg.parse_update(private) is None
    assert rg.parse_update(NS(peer=types.PeerChannel(1), msg_id=1,
                              reactions=None)) is None
    assert rg.parse_update(NS(message=NS(id=1, peer_id=types.PeerChannel(1),
                                         reactions=None))) is None


def test_parse_update_skips_own_and_non_user_reactions():
    update = reaction_update(entries=[
        (42, now(), emoji(), True),                       # my=True
        (43, now(), emoji()),
    ])
    parsed = rg.parse_update(update)
    assert [entry[0] for entry in parsed["entries"]] == [43]


def test_parse_update_supports_edited_message_with_reactions():
    message = NS(id=7, peer_id=types.PeerChannel(55),
                 reactions=types.MessageReactions(
                     results=[types.ReactionCount(emoji(), 1)],
                     recent_reactions=[types.MessagePeerReaction(
                         peer_id=types.PeerUser(9), date=now(),
                         reaction=emoji())]))
    parsed = rg.parse_update(UpdateEditMessage(message=message))
    assert parsed["chat_id"] == -1000000000055
    assert parsed["msg_id"] == 7
    assert parsed["is_reaction_update"] is False


def test_new_entries_only_fresh_and_unknown_before():
    def entry(user_id, date, value="👍"):
        return (user_id, ("e", value), rg._date_ts(date), emoji(value))

    fresh = entry(42, now())
    old = entry(43, now() - timedelta(hours=2))
    # First sight: only the fresh one counts; the old one is never guessed.
    assert [e[0] for e in rg._new_entries(None, [fresh, old])] == [42]
    # Already known reactions never repeat.
    previous = {(42, ("e", "👍")): None}
    assert rg._new_entries(previous, [fresh]) == []
    # Removal (entry gone) does not produce anything.
    assert rg._new_entries(previous, []) == []
    # A brand-new reaction on a message we already track is new.
    other = entry(44, now(), "❤️")
    assert [e[0] for e in rg._new_entries(previous, [fresh, other])] == [44]
    # Without a date: only new on a message whose state we already know.
    undated = (45, ("e", "👍"), None, emoji())
    assert rg._new_entries(None, [undated]) == []
    assert [e[0] for e in rg._new_entries(previous, [undated])] == [45]
    # A reaction update proves something changed right now, so undated
    # entries count even on first sight; an old message edit does not.
    assert [e[0] for e in rg._new_entries(
        None, [undated], allow_undated=True)] == [45]


# ---------------------------------------------------------------------------
#  end-to-end behaviour
# ---------------------------------------------------------------------------
@run_async
async def test_filtered_name_reactor_is_kicked_with_exact_notice():
    user = User(42, first_name="سکس", username="oera")
    bot = make_bot(UserFull(user))
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())],
                                                counts=[(emoji(), 1)]))
    await drain()
    bot.admin_actions.force_ban_user.assert_awaited_once()
    args, kwargs = bot.admin_actions.force_ban_user.await_args
    assert args == (-1000000001234, 42)
    assert kwargs["reason"] == "ربات ریکت زن"
    assert kwargs["user"] is user
    assert len(bot.client.sent) == 1
    _target, text, kwargs = bot.client.sent[0]
    assert text == ("⊜ کاربر : @oera \n"
                    "اخراج خودکار شد | دلیل : ربات ریکت زن  ")
    assert len(kwargs["formatting_entities"]) == 3


@run_async
async def test_filtered_bio_reactor_is_kicked():
    user = User(42, first_name="علی")
    bot = make_bot(UserFull(user, about="بیا تو کانال ما فیلم هست"))
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_awaited_once()
    assert "کاربر : علی " in bot.client.sent[0][1]


@run_async
async def test_filtered_story_caption_reactor_is_kicked(monkeypatch):
    user = User(42, first_name="علی", username="ali")
    bot = make_bot(UserFull(user, about="عاشق طبیعت"))
    monkeypatch.setattr(story, "_fetch_caption",
                        AsyncMock(return_value=("بیا تو کانالم", False)))
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_awaited_once()
    assert "ربات ریکت زن" in bot.client.sent[0][1]


@run_async
async def test_clean_reactor_is_never_touched():
    user = User(42, first_name="علی رضایی", username="ali")
    bot = make_bot(UserFull(user, about="عاشق طبیعت"))
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_not_awaited()
    assert bot.client.sent == []


@run_async
async def test_reactor_is_identified_only_once():
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user))
    await rg.handle_update(bot, reaction_update(
        chat_id=1, msg_id=1, entries=[(42, now(), emoji())]))
    await drain()
    await rg.handle_update(bot, reaction_update(
        chat_id=2, msg_id=2, entries=[(42, now(), emoji())]))
    await drain()
    # One getFullUser for two reactions in two groups; the kick uses the cache.
    assert len(bot.client.calls) == 1
    assert bot.admin_actions.force_ban_user.await_count == 2


@run_async
async def test_story_check_is_skipped_when_name_already_matches():
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user, about="بیا تو کانال ما فیلم هست"))
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    story._fetch_caption.assert_not_awaited()


@run_async
async def test_failed_kick_sends_no_notice_and_can_retry():
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user), ban=False)
    update = reaction_update(entries=[(42, now(), emoji())])
    await rg.handle_update(bot, update)
    await drain()
    assert bot.client.sent == []
    bot.admin_actions.force_ban_user.reset_mock()
    bot.admin_actions.force_ban_user.return_value = True
    await rg.handle_update(bot, reaction_update(
        msg_id=11, entries=[(42, now(), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_awaited_once()
    assert len(bot.client.sent) == 1


@run_async
async def test_local_exemption_skips_before_any_request(monkeypatch):
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user))
    monkeypatch.setattr(rg, "_local_exempt", lambda *args, **kwargs: True)
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    assert bot.client.calls == []
    bot.admin_actions.force_ban_user.assert_not_awaited()


@run_async
async def test_native_admin_exemption_prevents_kick(monkeypatch):
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user))
    monkeypatch.setattr(rg, "_exempt", AsyncMock(return_value=True))
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_not_awaited()
    assert bot.client.sent == []


@run_async
async def test_exemption_error_is_treated_as_exempt(monkeypatch):
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user))
    monkeypatch.setattr(rg, "_exempt", AsyncMock(side_effect=RuntimeError("x")))
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_not_awaited()


@run_async
async def test_inactive_group_is_ignored(monkeypatch):
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user))
    monkeypatch.setattr(rg, "_group_ok", lambda chat_id: False)
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    assert bot.client.calls == []
    bot.admin_actions.force_ban_user.assert_not_awaited()


@run_async
async def test_own_reaction_and_old_reaction_are_ignored():
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user))
    await rg.handle_update(bot, reaction_update(
        entries=[(999, now(), emoji(), True)]))            # the bot itself
    await rg.handle_update(bot, reaction_update(
        msg_id=12, entries=[(42, now() - timedelta(days=1), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_not_awaited()
    assert bot.client.calls == []


@run_async
async def test_reaction_removal_and_repeat_do_not_retrigger():
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user))
    fresh = now()
    await rg.handle_update(bot, reaction_update(
        entries=[(42, fresh, emoji())], counts=[(emoji(), 1)]))
    await drain()
    assert bot.admin_actions.force_ban_user.await_count == 1
    # Same reaction delivered again (duplicate update) → nothing.
    await rg.handle_update(bot, reaction_update(
        entries=[(42, fresh, emoji())], counts=[(emoji(), 1)]))
    # Reaction removed → nothing.
    await rg.handle_update(bot, reaction_update(counts=[]))
    await drain()
    assert bot.admin_actions.force_ban_user.await_count == 1
    assert len(bot.client.sent) == 1


@run_async
async def test_other_user_reaction_is_not_attributed_to_the_wrong_user():
    offender = User(42, first_name="سکس", username="oera")
    clean = User(43, first_name="علی", username="ali")
    bot = make_bot(UserFull(offender))
    # The update lists both reactors; only the real new reactor is processed.
    await rg.handle_update(bot, reaction_update(entries=[
        (42, now() - timedelta(minutes=30), emoji()),
        (43, now(), emoji()),
    ]))
    await drain()
    bot.admin_actions.force_ban_user.assert_not_awaited()
    # When the offender is the one who just reacted, the kick targets them.
    bot.client.full = UserFull(offender)
    await rg.handle_update(bot, reaction_update(
        msg_id=20, entries=[(42, now(), emoji())]))
    await drain()
    args, kwargs = bot.admin_actions.force_ban_user.await_args
    assert args[1] == 42
    assert kwargs["user"] is offender
    assert clean.id == 43


@run_async
async def test_unknown_profile_never_punishes():
    bot = make_bot(RuntimeError("boom"))
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_not_awaited()
    assert bot.client.sent == []


@run_async
async def test_reaction_list_fallback_identifies_the_reactor(monkeypatch):
    user = User(42, first_name="سکس", username="oera")
    bot = make_bot(RuntimeError("no full user"))
    calls = []

    async def fake_fetch(bot_, chat_id, msg_id, reaction, limit=100):
        calls.append((chat_id, msg_id, reaction))
        return ([(42, ("e", "👍"), rg._date_ts(now()), emoji())], {42: user})

    monkeypatch.setattr(rg, "_fetch_reactors", fake_fetch)
    # The server sent counts only: who reacted is unknown from the update.
    await rg.handle_update(bot, reaction_update(counts=[(emoji(), 1)]))
    await drain()
    assert calls and calls[0][1] == 10
    bot.admin_actions.force_ban_user.assert_awaited_once()
    assert bot.client.sent[0][1].startswith("⊜ کاربر : @oera ")


@run_async
async def test_disabled_switch(monkeypatch):
    user = User(42, first_name="سکس")
    bot = make_bot(UserFull(user))
    monkeypatch.setenv("REACTION_GUARD_ENABLED", "0")
    await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
    await drain()
    bot.admin_actions.force_ban_user.assert_not_awaited()


# ---------------------------------------------------------------------------
#  direct kick must bypass the group's «mute» punishment mode
# ---------------------------------------------------------------------------
@run_async
async def test_force_ban_user_ignores_mute_mode(monkeypatch):
    from modules import banned_storage, punishment_mode
    from modules.admin_actions import AdminActions

    monkeypatch.setattr(punishment_mode, "is_mute", lambda chat_id: True)
    monkeypatch.setattr(banned_storage, "add_banned",
                        lambda *args, **kwargs: None)

    class BanClient:
        def __init__(self):
            self.bans = []
            self.mutes = []

        async def get_input_entity(self, value):
            return value

        async def get_me(self):
            return NS(id=999)

        async def edit_permissions(self, chat, user, **kwargs):
            self.bans.append((chat, user, kwargs))

    client = BanClient()
    actions = AdminActions(client, Logger(), NS(get=lambda *a: True),
                           bot_account_id=999)
    ok = await actions.force_ban_user(-1000000001234, 42, reason="ربات ریکت زن",
                                      user=User(42))
    assert ok is True
    assert len(client.bans) == 1
    assert client.bans[0][2]["view_messages"] is False
    assert client.bans[0][2]["until_date"] is None
    assert client.mutes == []


@pytest.mark.parametrize("about", [None, "عاشق طبیعت"])
def test_clean_verdict_is_cached_even_without_bio(about):
    async def go():
        user = User(42, first_name="علی", username="ali")
        bot = make_bot(UserFull(user, about=about))
        await rg.handle_update(bot, reaction_update(
            chat_id=1, msg_id=1, entries=[(42, now(), emoji())]))
        await drain()
        await rg.handle_update(bot, reaction_update(
            chat_id=2, msg_id=2, entries=[(42, now(), emoji())]))
        await drain()
        assert len(bot.client.calls) == 1
        bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(go())


def test_register_receives_raw_update_from_real_client():
    """The raw handler really receives UpdateMessageReactions from SPlusthon."""
    async def go():
        from splusthon import SoroushClient

        class RealClient(SoroushClient):
            def __init__(self, full):
                super().__init__("mem", 1, "x")
                self.full = full
                self.sent = []
                self.calls = []

            async def __call__(self, request):
                self.calls.append(request)
                return self.full

            async def get_input_entity(self, peer):
                return peer

            async def send_message(self, target, text, **kwargs):
                self.sent.append((target, text, kwargs))
                return NS(id=len(self.sent))

        user = User(42, first_name="سکس", username="oera")
        client = RealClient(UserFull(user))
        client._mb_entity_cache.set_self_user(999, False, 1)
        bot = NS(client=client, bot_account_id=999, logger=Logger(),
                 admin_actions=NS(force_ban_user=AsyncMock(return_value=True)),
                 notice_cleanup=None)
        assert rg.register(bot) is True
        await client._dispatch_update(reaction_update(
            entries=[(42, now(), emoji())], counts=[(emoji(), 1)]))
        await drain()
        bot.admin_actions.force_ban_user.assert_awaited_once()
        assert [type(call).__name__ for call in client.calls] == [
            "GetFullUserRequest"]
        assert client.sent[0][1] == ("⊜ کاربر : @oera \n"
                                     "اخراج خودکار شد | دلیل : ربات ریکت زن  ")
    asyncio.run(go())


def test_real_reactions_list_request_is_parsed():
    """``messages.MessageReactionsList`` shape: ``reactions`` + ``users``."""
    async def go():
        user = User(42, first_name="سکس", username="oera")
        requested = []

        class ListClient(Client):
            async def __call__(self, request):
                requested.append(request)
                return NS(
                    count=2,
                    reactions=[
                        types.MessagePeerReaction(
                            peer_id=types.PeerUser(42), date=now(),
                            reaction=emoji()),
                        types.MessagePeerReaction(
                            peer_id=types.PeerChannel(7), date=now(),
                            reaction=emoji()),
                    ],
                    chats=[], users=[user], next_offset=None)

        bot = make_bot()
        bot.client = ListClient(None)
        entries, users = await rg._fetch_reactors(bot, -1000000001234, 10, None)
        assert len(requested) == 1
        assert type(requested[0]).__name__ == "GetMessageReactionsListRequest"
        assert requested[0].id == 10
        # Channel reactors are never treated as users.
        assert [entry[0] for entry in entries] == [42]
        assert users[42] is user
    asyncio.run(go())


def test_label_is_single_line():
    user = User(42, first_name="علی\nرضایی", username=None)
    text, _ = rg.notice(rg._label(user))
    assert text.startswith("⊜ کاربر : علی رضایی \n")
    assert rg._label(User(43)) == "43"


# ---------------------------------------------------------------------------
#  automatic 60-second deletion of the notice
# ---------------------------------------------------------------------------
def test_notice_ttl_default_is_60_seconds(monkeypatch):
    monkeypatch.delenv("REACTION_GUARD_NOTICE_TTL", raising=False)
    assert rg.notice_ttl() == 60
    monkeypatch.setenv("REACTION_GUARD_NOTICE_TTL", "120")
    assert rg.notice_ttl() == 120
    monkeypatch.setenv("REACTION_GUARD_NOTICE_TTL", "0")
    assert rg.notice_ttl() == 0


def test_notice_is_scheduled_for_cleanup_after_60_seconds():
    async def go():
        user = User(42, first_name="سکس", username="oera")
        bot = make_bot(UserFull(user))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        assert len(bot.client.sent) == 1
        assert len(CLEANUP_CALLS) == 1
        chat_id, sent, text, ttl = CLEANUP_CALLS[0]
        assert chat_id == -1000000001234
        assert sent is not None
        assert ttl == 60
        assert text == bot.client.sent[0][1]
    asyncio.run(go())


def test_notice_cleanup_can_be_disabled(monkeypatch):
    async def go():
        monkeypatch.setenv("REACTION_GUARD_NOTICE_TTL", "0")
        user = User(42, first_name="سکس")
        bot = make_bot(UserFull(user))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        assert len(bot.client.sent) == 1
        assert CLEANUP_CALLS == []
    asyncio.run(go())


def test_notice_cleanup_custom_ttl(monkeypatch):
    async def go():
        monkeypatch.setenv("REACTION_GUARD_NOTICE_TTL", "120")
        user = User(42, first_name="سکس")
        bot = make_bot(UserFull(user))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        assert [call[3] for call in CLEANUP_CALLS] == [120]
    asyncio.run(go())


def test_no_cleanup_is_scheduled_when_kick_fails():
    async def go():
        user = User(42, first_name="سکس")
        bot = make_bot(UserFull(user), ban=False)
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        assert bot.client.sent == []
        assert CLEANUP_CALLS == []
    asyncio.run(go())


def test_cleanup_scheduler_uses_dedicated_timer_and_backup(monkeypatch):
    from modules.profile_guard import cleanup as pg_cleanup

    dedicated = []
    monkeypatch.setattr(
        pg_cleanup, "schedule",
        lambda bot, chat_id, sent, *, ttl=None, text=None:
            dedicated.append((chat_id, sent, ttl, text)))

    class Backup:
        def __init__(self):
            self.rows = []

        def schedule(self, chat_id, message_id, *, ttl=None, now=None):
            self.rows.append((chat_id, message_id, ttl))
            return True

    backup = Backup()
    bot = NS(notice_cleanup=backup, logger=Logger())
    sent = NS(id=77)
    REAL_SCHEDULE_NOTICE_CLEANUP(bot, -1000000001234, sent, "متن", 60)
    assert dedicated == [(-1000000001234, sent, 60, "متن")]
    assert backup.rows == [(-1000000001234, sent, 60)]

    # Without a send result only the dedicated timer runs (it can resolve by
    # text); the general service must not log a missing-id error.
    REAL_SCHEDULE_NOTICE_CLEANUP(bot, -1000000001234, None, "متن", 60)
    assert len(dedicated) == 2 and len(backup.rows) == 1

    # A failing scheduler never breaks the kick flow.
    def boom(*args, **kwargs):
        raise RuntimeError("x")
    monkeypatch.setattr(pg_cleanup, "schedule", boom)
    backup.schedule = boom
    REAL_SCHEDULE_NOTICE_CLEANUP(bot, -1000000001234, sent, "متن", 60)


# ---------------------------------------------------------------------------
#  diagnostics: every decision is logged
# ---------------------------------------------------------------------------
def logged(bot):
    return " | ".join(bot.logger.info + bot.logger.errors)


def test_reaction_update_is_logged_with_its_shape():
    async def go():
        user = User(42, first_name="بیو چک", username="oera")
        bot = make_bot(UserFull(user))
        await rg.handle_update(bot, reaction_update(
            entries=[(42, now(), emoji())], counts=[(emoji(), 1)]))
        await drain()
        text = logged(bot)
        assert "REACTION GUARD update chat_id=-1000000001234 msg_id=10" in text
        assert "reactors=1 dated=1" in text
        assert "REACTION GUARD match chat_id=-1000000001234 user_id=42 kind=name" in text
        assert "REACTION GUARD kicked chat_id=-1000000001234 user_id=42 kind=name" in text
    asyncio.run(go())


def test_clean_reaction_logs_the_reason_for_skipping():
    async def go():
        bot = make_bot(UserFull(User(42, first_name="علی")))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        text = logged(bot)
        assert "skip chat_id=-1000000001234 user_id=42 reason=clean" in text
        bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(go())


def test_failed_kick_is_logged_as_an_error():
    async def go():
        bot = make_bot(UserFull(User(42, first_name="بیو چک")), ban=False)
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        assert any("kick failed chat_id=-1000000001234 user_id=42"
                   in line for line in bot.logger.errors)
        assert bot.client.sent == []
    asyncio.run(go())


def test_exemptions_and_inactive_groups_are_logged(monkeypatch):
    async def go():
        bot = make_bot(UserFull(User(42, first_name="بیو چک")))
        monkeypatch.setattr(rg, "_local_exempt", lambda *a, **k: True)
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        assert "reason=local-exempt" in logged(bot)
        assert bot.client.calls == []

        bot = make_bot(UserFull(User(42, first_name="بیو چک")))
        monkeypatch.setattr(rg, "_local_exempt", lambda *a, **k: False)
        monkeypatch.setattr(rg, "_exempt", AsyncMock(return_value=True))
        await rg.handle_update(bot, reaction_update(
            msg_id=11, entries=[(42, now(), emoji())]))
        await drain()
        assert "reason=native-admin-exempt" in logged(bot)
        bot.admin_actions.force_ban_user.assert_not_awaited()

        bot = make_bot(UserFull(User(42, first_name="بیو چک")))
        monkeypatch.setattr(rg, "_exempt", AsyncMock(return_value=False))
        monkeypatch.setattr(rg, "_group_ok", lambda chat_id: False)
        await rg.handle_update(bot, reaction_update(
            msg_id=12, entries=[(42, now(), emoji())]))
        await drain()
        assert "reason=group-inactive" in logged(bot)
        assert bot.client.calls == []
    asyncio.run(go())


def test_debug_mode_adds_verbose_lines(monkeypatch):
    async def go():
        monkeypatch.setenv("REACTION_GUARD_DEBUG", "1")
        assert rg.debug() is True
        bot = make_bot(UserFull(User(42, first_name="علی")))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        assert "DEBUG identify user_id=42 full=yes user=yes" in logged(bot)
        monkeypatch.setenv("REACTION_GUARD_DEBUG", "0")
        assert rg.debug() is False
    asyncio.run(go())


# ---------------------------------------------------------------------------
#  servers that do not send a reaction date
# ---------------------------------------------------------------------------
def test_undated_reaction_update_still_kicks():
    async def go():
        user = User(42, first_name="بیو چک", username="oera")
        bot = make_bot(UserFull(user))
        await rg.handle_update(bot, reaction_update(
            entries=[(42, None, emoji())], counts=[(emoji(), 1)]))
        await drain()
        bot.admin_actions.force_ban_user.assert_awaited_once()
        assert "dated=0" in logged(bot)
    asyncio.run(go())


def test_undated_edit_of_an_old_message_never_kicks():
    async def go():
        bot = make_bot(UserFull(User(42, first_name="بیو چک")))
        message = NS(
            id=10, peer_id=types.PeerChannel(1234),
            reactions=types.MessageReactions(
                results=[types.ReactionCount(reaction=emoji(), count=1)],
                recent_reactions=[types.MessagePeerReaction(
                    peer_id=types.PeerUser(42), date=None, reaction=emoji())]))
        await rg.handle_update(bot, UpdateEditMessage(message))
        await drain()
        bot.admin_actions.force_ban_user.assert_not_awaited()
        assert bot.client.calls == []
    asyncio.run(go())


def test_undated_list_fallback_still_kicks(monkeypatch):
    async def go():
        user = User(42, first_name="بیو چک", username="oera")
        bot = make_bot(RuntimeError("no full user"))

        async def fake_fetch(bot_, chat_id, msg_id, reaction, limit=100):
            return ([(42, ("e", "👍"), None, emoji())], {42: user})

        monkeypatch.setattr(rg, "_fetch_reactors", fake_fetch)
        await rg.handle_update(bot, reaction_update(counts=[(emoji(), 1)]))
        await drain()
        bot.admin_actions.force_ban_user.assert_awaited_once()
        assert "list chat_id=-1000000001234 msg_id=10" in logged(bot)
    asyncio.run(go())


def test_trace_mode_reports_every_raw_update_type(monkeypatch):
    async def go():
        from splusthon import SoroushClient

        class RealClient(SoroushClient):
            def __init__(self):
                super().__init__("mem", 1, "x")

        monkeypatch.setenv("REACTION_GUARD_TRACE", "1")
        client = RealClient()
        client._mb_entity_cache.set_self_user(999, False, 1)
        bot = NS(client=client, bot_account_id=999, logger=Logger(),
                 admin_actions=None, notice_cleanup=None)
        assert rg.register(bot) is True
        assert "trace=on" in logged(bot)
        await client._dispatch_update(reaction_update(
            entries=[(42, None, emoji())], counts=[(emoji(), 1)]))
        await client._dispatch_update(NS())          # unknown shape
        await client._dispatch_update(reaction_update(counts=[(emoji(), 1)]))
        text = logged(bot)
        assert "trace new update type=UpdateMessageReactions" in text
        assert "trace new update type=SimpleNamespace" in text
        assert "trace update type=UpdateMessageReactions" in text
        assert "recent=1 dated=0" in text
        assert "recent=0 dated=0" in text
    asyncio.run(go())


# ---------------------------------------------------------------------------
#  sexual emojis in the name (lips / heart / droplets) and links in the bio
# ---------------------------------------------------------------------------
def test_name_with_lips_and_heart_emojis_is_kicked():
    async def go():
        # The profile from the report: «تینا 💋💘» with a link in the bio.
        user = User(42, first_name="تینا 💋💘", username="tina")
        bot = make_bot(UserFull(
            user, about="https://splus.ir/joiningroup/AXTI3lVYyE4CwFGA5fKPng"))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        bot.admin_actions.force_ban_user.assert_awaited_once()
        assert "user_id=42 kind=name" in logged(bot)
        assert bot.client.sent[0][1].startswith("⊜ کاربر : @tina \n")
    asyncio.run(go())


def test_heart_emoji_counts_with_and_without_variation_selector():
    async def go():
        for index, name in enumerate((
                "تینا ❤️", "تینا ❤", "سارا ♥️", "مینا 💘", "رضا 💧",
                "علی 👄", "نگار 💔")):
            # A kicked user is not processed again for DONE_TTL; reset state.
            rg.reset_for_tests()
            bot = make_bot(UserFull(User(42, first_name=name)))
            await rg.handle_update(bot, reaction_update(
                msg_id=20 + index, entries=[(42, now(), emoji())]))
            await drain()
            assert bot.admin_actions.force_ban_user.await_count == 1, name
    asyncio.run(go())


def test_plain_name_without_those_emojis_is_not_flagged():
    async def go():
        bot = make_bot(UserFull(User(42, first_name="تینا")))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        bot.admin_actions.force_ban_user.assert_not_awaited()
        assert "reason=clean" in logged(bot)
    asyncio.run(go())


def test_bio_link_alone_is_a_match():
    async def go():
        user = User(42, first_name="تینا", username="tina")
        bot = make_bot(UserFull(
            user, about="آخرین بازدید به تاریخ چه زمانی؟\n"
                        "https://splus.ir/joiningroup/AXTI3lVYyE4CwFGA5fKPng"))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        bot.admin_actions.force_ban_user.assert_awaited_once()
        assert "user_id=42 kind=bio-link" in logged(bot)
    asyncio.run(go())


def test_bio_link_switch_can_be_turned_off(monkeypatch):
    async def go():
        monkeypatch.setenv("REACTION_GUARD_BIO_LINK", "0")
        assert rg.bio_link_enabled() is False
        user = User(42, first_name="تینا")
        bot = make_bot(UserFull(user, about="https://splus.ir/joiningroup/ABC"))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        bot.admin_actions.force_ban_user.assert_not_awaited()
        assert "reason=clean" in logged(bot)
    asyncio.run(go())


def test_bio_without_link_is_not_a_match():
    async def go():
        bot = make_bot(UserFull(User(42, first_name="تینا"),
                                about="آخرین بازدید به تاریخ چه زمانی؟"))
        await rg.handle_update(bot, reaction_update(entries=[(42, now(), emoji())]))
        await drain()
        bot.admin_actions.force_ban_user.assert_not_awaited()
    asyncio.run(go())
