"""Tests for one-time registered-owner transfer and screenshot formatting."""
import asyncio
import json
from types import SimpleNamespace

import modules.group_storage as group_storage
from modules import owner_transfer as transfer
from modules.admin_help_builder import (
    build_section_messages, MessageEntityBold, MessageEntityBlockquote,
)

CHAT = -770011
OWNER = 11001
TARGET = 22002


class Event:
    is_private = False
    def __init__(self, user_id, text):
        self.sender_id = user_id
        self.message = SimpleNamespace(message=text)
        self.sent = []
    async def reply(self, text, **kwargs):
        self.sent.append((text, kwargs))
        return SimpleNamespace(id=len(self.sent))


class Client:
    def __init__(self):
        self.users = {
            "newowner": SimpleNamespace(id=TARGET, username="newowner"),
            "original": SimpleNamespace(id=OWNER, username="original"),
            TARGET: SimpleNamespace(id=TARGET, username="newowner"),
            OWNER: SimpleNamespace(id=OWNER, username="original"),
        }
    async def get_entity(self, value):
        if value not in self.users:
            raise ValueError("not found")
        return self.users[value]


class Logger:
    def log_error(self, _message):
        pass


def _bot():
    return SimpleNamespace(client=Client(), logger=Logger())


def _u16_slice(text, entity):
    raw = text.encode("utf-16-le")
    return raw[entity.offset * 2:(entity.offset + entity.length) * 2].decode("utf-16-le")


def test_section_seven_has_exact_transfer_label_and_quote():
    messages = build_section_messages(7)
    text = "\n\n".join(chunk for chunk, _ in messages)
    entities = [entity for _, chunk_entities in messages for entity in chunk_entities]
    assert "برای انتقال مالکیت ربات به فرد دیگه بنویسید\nانتقال مالکیت" in text
    assert "بازپس گیری مالکیت" not in text
    bold = [_u16_slice(text, entity) for entity in entities if isinstance(entity, MessageEntityBold)]
    quotes = [_u16_slice(text, entity) for entity in entities if isinstance(entity, MessageEntityBlockquote)]
    assert "برای انتقال مالکیت ربات به فرد دیگه بنویسید" in bold
    assert "انتقال مالکیت" in bold
    assert "انتقال مالکیت" in quotes
    assert not hasattr(transfer, "RECLAIM_COMMAND")


def test_screenshot_payload_has_only_requested_bold_spans():
    text, entities = transfer.guide_payload()
    bold_text = [_u16_slice(text, entity) for entity in entities if type(entity).__name__ == "MessageEntityBold"]
    assert any("شما در هر گروه فقط یک بار میتوانید مالکیت" in span for span in bold_text)
    assert "مالک ثبت شده جدید هم در همین گروه فقط یک بار میتواند انتقال بدهد" in text
    assert "اگر بخواهد میتواند مالکیت را دوباره به شما برگرداند" in text
    choice_start = len(text[:text.index("• تایید")].encode("utf-16-le")) // 2
    choice_end = len(text.encode("utf-16-le")) // 2
    assert all(entity.offset + entity.length <= choice_start or entity.offset >= choice_end
               for entity in entities if type(entity).__name__ == "MessageEntityBold")

    sent, sent_entities = transfer._finished_payload("@newowner")
    bold_spans = [_u16_slice(sent, entity) for entity in sent_entities if type(entity).__name__ == "MessageEntityBold"]
    assert "کانال ما :" not in " ".join(bold_spans)
    assert "کانال راهنما 1 :" not in " ".join(bold_spans)
    assert any("مالک جدید ربات : @newowner" in span for span in bold_spans)


def test_new_owner_can_voluntarily_transfer_back_but_no_one_can_transfer_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(group_storage, "FILE", tmp_path / "groups.json")
    group_storage._cache = None
    group_storage._cache_mtime = None
    monkeypatch.setattr(transfer, "DATA_FILE", tmp_path / "ownership.json")
    transfer._PENDING.clear()
    group_storage.set_group_owner(CHAT, OWNER)
    bot = _bot()

    async def transfer_to(actor, target):
        begin = Event(actor, transfer.TRANSFER_COMMAND)
        assert await transfer.handle(bot, begin, CHAT, actor, transfer.TRANSFER_COMMAND)
        assert "آیا برای ادامه تایید میکنید ؟" in begin.sent[-1][0]
        assert begin.sent[-1][1]["formatting_entities"]
        confirm = Event(actor, "تایید")
        assert await transfer.handle(bot, confirm, CHAT, actor, "تایید")
        assert "یوزنیم فرد مورد نظر" in confirm.sent[-1][0]
        target_msg = Event(actor, target)
        assert await transfer.handle(bot, target_msg, CHAT, actor, target)
        return target_msg.sent[-1]

    async def run():
        final_text, final_kwargs = await transfer_to(OWNER, "@newowner")
        assert group_storage.get_group_owner(CHAT) == TARGET
        assert "مالک جدید ربات : @newowner" in final_text
        assert "کانال ما : @ai_fox" in final_text
        assert final_kwargs["formatting_entities"]

        # مالک قبلی دیگر مجوز انتقال/بازپس‌گیری ندارد؛ فقط مالک فعلی تصمیم می‌گیرد.
        former = Event(OWNER, transfer.TRANSFER_COMMAND)
        assert await transfer.handle(bot, former, CHAT, OWNER, transfer.TRANSFER_COMMAND)
        assert "فقط مالک ثبت‌شدهٔ همین گروه" in former.sent[-1][0]

        # مالک جدید داوطلبانه، با همان فرمان عادی، مالکیت را به نفر قبلی برمی‌گرداند.
        await transfer_to(TARGET, "@original")
        assert group_storage.get_group_owner(CHAT) == OWNER

        # مالک قبلی سهمیهٔ انتقالش قبلاً مصرف کرده؛ برگشت مالکیت سهمیه را احیا نمی‌کند.
        exhausted = Event(OWNER, transfer.TRANSFER_COMMAND)
        assert await transfer.handle(bot, exhausted, CHAT, OWNER, transfer.TRANSFER_COMMAND)
        assert "قبلاً استفاده شده" in exhausted.sent[-1][0]

        data = json.loads((tmp_path / "ownership.json").read_text(encoding="utf8"))
        assert data["group_users"][str(CHAT)][str(OWNER)]["transfers"] == 1
        assert data["group_users"][str(CHAT)][str(TARGET)]["transfers"] == 1
        assert all("reclaims" not in row for row in data["users"].values())
    asyncio.run(run())


def test_only_registered_owner_can_start_not_global_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(group_storage, "FILE", tmp_path / "groups.json")
    group_storage._cache = None
    group_storage._cache_mtime = None
    monkeypatch.setattr(transfer, "DATA_FILE", tmp_path / "ownership.json")
    transfer._PENDING.clear()
    group_storage.set_group_owner(CHAT, OWNER)

    async def run():
        outsider = Event(99999, transfer.TRANSFER_COMMAND)
        assert await transfer.handle(_bot(), outsider, CHAT, 99999, transfer.TRANSFER_COMMAND)
        assert "فقط مالک ثبت‌شدهٔ همین گروه" in outsider.sent[-1][0]
        assert group_storage.get_group_owner(CHAT) == OWNER
    asyncio.run(run())


def test_quota_is_independent_for_each_group(tmp_path, monkeypatch):
    monkeypatch.setattr(group_storage, "FILE", tmp_path / "groups.json")
    group_storage._cache = None
    group_storage._cache_mtime = None
    monkeypatch.setattr(transfer, "DATA_FILE", tmp_path / "ownership.json")
    transfer._PENDING.clear()
    other_chat = CHAT - 1
    group_storage.set_group_owner(CHAT, OWNER)
    group_storage.set_group_owner(other_chat, OWNER)
    assert transfer._commit_transfer(CHAT, OWNER, TARGET) == (True, "ok")
    assert not transfer._remaining_transfer(CHAT, OWNER)
    assert transfer._remaining_transfer(other_chat, OWNER)
    # دریافت دوباره سهمیه را احیا نمی‌کند؛ هر دو طرف در هر گروه یک بار.
    assert transfer._commit_transfer(CHAT, TARGET, OWNER) == (True, "ok")
    assert transfer._commit_transfer(CHAT, OWNER, TARGET) == (False, "limit")
    assert transfer._commit_transfer(other_chat, OWNER, TARGET) == (True, "ok")
    assert transfer._commit_transfer(other_chat, TARGET, OWNER) == (True, "ok")
    assert transfer._commit_transfer(other_chat, OWNER, TARGET) == (False, "limit")
    # سهمیه حتی پس از پاک‌شدن نشست‌ها و بارگذاری مجدد ماندگار است.
    transfer._PENDING.clear()
    assert not transfer._remaining_transfer(CHAT, OWNER)
    assert not transfer._remaining_transfer(other_chat, OWNER)


def test_legacy_global_quota_migrates_from_each_group_history(tmp_path, monkeypatch):
    path = tmp_path / "ownership.json"
    monkeypatch.setattr(transfer, "DATA_FILE", path)
    legacy = {
        "users": {str(OWNER): {"transfers": 1}},
        "groups": {str(CHAT): [
            {"from": str(OWNER), "to": str(TARGET), "type": "transfer"},
        ]},
    }
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert not transfer._remaining_transfer(CHAT, OWNER)
    assert transfer._remaining_transfer(CHAT - 1, OWNER)
    assert transfer._remaining_transfer(CHAT, TARGET)
    data = transfer._load()
    transfer._user_row(data, CHAT, OWNER)
    transfer._save(data)
    assert not transfer._remaining_transfer(CHAT, OWNER)
    assert transfer._remaining_transfer(CHAT - 1, OWNER)
    assert transfer._load()["users"] == legacy["users"]


def test_corrupt_store_does_not_reset_quota(tmp_path, monkeypatch):
    import pytest
    path = tmp_path / "ownership.json"
    monkeypatch.setattr(transfer, "DATA_FILE", path)
    for content in ("not json", "[]"):
        path.write_text(content, encoding="utf-8")
        with pytest.raises(RuntimeError):
            transfer._remaining_transfer(CHAT, OWNER)
