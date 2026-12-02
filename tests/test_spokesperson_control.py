"""Offline tests for the per-group public spokesperson switch."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules import admin_storage, group_storage, spokesperson_control as sc
from modules.admin_help_builder import (
    ADMIN_HELP_TEXT,
    ADMIN_HELP_ENTITIES,
    MessageEntityBold,
    MessageEntityBlockquote,
    _u16,
)


CHAT = -1001234567890


@pytest.fixture(autouse=True)
def isolate_files(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "FILE", tmp_path / "spokesperson_mode.json")
    monkeypatch.setattr(sc, "_cache", None)
    monkeypatch.setattr(sc, "_cache_mtime", None)
    monkeypatch.setattr(group_storage, "FILE", tmp_path / "groups.json")
    monkeypatch.setattr(group_storage, "_cache", None)
    monkeypatch.setattr(group_storage, "_cache_mtime", None)
    monkeypatch.setattr(admin_storage, "FILE", tmp_path / "admins.json")
    monkeypatch.setattr(admin_storage, "_cache", None)
    monkeypatch.setattr(admin_storage, "_cache_mtime", None)


def slice_u16(text, offset, length):
    raw = text.encode("utf-16-le")
    return raw[offset * 2:(offset + length) * 2].decode("utf-16-le")


def test_default_is_enabled_and_disabling_filters_only_smalltalk():
    assert sc.is_enabled(CHAT) is True
    assert sc.blocks_public_reply(CHAT, "سلام") is False
    assert sc.blocks_public_reply(CHAT, "ربات") is False
    assert sc.blocks_public_reply(CHAT, "راهنما") is False

    sc.set_enabled(CHAT, False)
    assert sc.is_enabled(CHAT) is False
    for phrase in ("سلام", "خوبی", "چطوری", "چخبر", "چه خبر", "روباه"):
        assert sc.blocks_public_reply(CHAT, phrase) is True
    assert sc.blocks_public_reply(CHAT, "ربات") is False
    assert sc.blocks_public_reply(CHAT, "راهنما") is False
    assert sc.blocks_public_reply(-100999, "سلام") is False

    sc.reset_cache()
    assert sc.is_enabled(CHAT) is False  # persists across a fresh cache/process
    sc.set_enabled(CHAT, True)
    assert sc.blocks_public_reply(CHAT, "سلام") is False


def test_help_block_has_requested_text_and_formatting():
    heading = "🦊برای روشن / خاموش کردن سخنگوی ربات بنویسید"
    commands = "سخنگو روشن\nسخنگو خاموش"
    full = f"{heading}\n{commands}"
    assert full in ADMIN_HELP_TEXT
    assert any(
        isinstance(entity, MessageEntityBold)
        and slice_u16(ADMIN_HELP_TEXT, entity.offset, entity.length) == full
        for entity in ADMIN_HELP_ENTITIES
    )
    assert any(
        isinstance(entity, MessageEntityBlockquote)
        and slice_u16(ADMIN_HELP_TEXT, entity.offset, entity.length) == commands
        for entity in ADMIN_HELP_ENTITIES
    )
    assert _u16(full) > len(full)  # emoji offsets are UTF-16 units


class FakeEvent:
    is_private = False

    def __init__(self, user_id):
        self.sender_id = user_id
        self.sender = SimpleNamespace(id=user_id, username=None)
        self.replies = []

    async def reply(self, text, **kwargs):
        self.replies.append(text)


def test_only_registered_owner_or_admin_can_toggle_and_commands_are_consumed():
    async def scenario():
        group_storage.set_group_owner(CHAT, 501)
        admin_storage.add_admin(CHAT, 502)

        owner = FakeEvent(501)
        assert await sc.handle_early_message(owner, CHAT, "سخنگو خاموش") is True
        assert owner.replies == [sc.DISABLED_NOTICE]
        assert sc.is_enabled(CHAT) is False
        assert await sc.handle_early_message(FakeEvent(80), CHAT, "سلام") is True

        admin = FakeEvent(502)
        assert await sc.handle_early_message(admin, CHAT, "سخنگو روشن") is True
        assert admin.replies == [sc.ENABLED_NOTICE]
        assert sc.is_enabled(CHAT) is True

        stranger = FakeEvent(503)
        assert await sc.handle_early_message(stranger, CHAT, "سخنگو خاموش") is True
        assert stranger.replies == []
        assert sc.is_enabled(CHAT) is True

    asyncio.run(scenario())
