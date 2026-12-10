# -*- coding: utf-8 -*-
"""تست‌های مرتبط با «پاکسازی رسانه» و فیلترهای واقعی نوع رسانه.

اجرا: ``PYTHONPATH=. python tests/test_media_purge.py``
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.media_purge import core, service, texts
from modules.group_dispatch import PRIORITY_ADMIN, classify_priority

MessageEntityBlockquote = texts.MessageEntityBlockquote
MessageEntityBold = texts.MessageEntityBold


def _slice_u16(text, entity):
    raw = text.encode("utf-16-le")
    return raw[entity.offset * 2:(entity.offset + entity.length) * 2].decode("utf-16-le")


class FakeLogger:
    def __init__(self):
        self.infos = []
        self.errors = []

    def log_info(self, value):
        self.infos.append(value)

    def log_error(self, value):
        self.errors.append(value)


class MessageEntityUrl:
    """نام کلاس باید «Url» باشد تا تشخیص لینکِ سمت کلاینت آن را ببیند."""


class FakeMessage:
    def __init__(self, message_id, text="", **media):
        self.id = message_id
        self.message = text
        self.edits = []
        # پیش‌فرض: پیام برای هر دسته‌ای «مچ» محسوب شود (همان رفتار فیلترِ
        # بی‌اعتنا به دسته در fakeهای قبلی)؛ با کلید اختیاری می‌توان رسانهٔ
        # خاصی را برای تست‌های تشخیص سمت کلاینت تغییر داد.
        self.document = media.get("document", object())
        self.gif = media.get("gif", object())
        self.audio = media.get("audio", object())
        self.photo = media.get("photo", object())
        self.video = media.get("video", object())
        self.entities = media.get("entities", [MessageEntityUrl()])


class FakeIterator:
    def __init__(self, messages, *, total=None, gate=None):
        self.messages = list(messages)
        self.total = len(self.messages) if total is None else total
        self.gate = gate
        self.index = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.gate is not None:
            await self.gate.wait()
        if self.index >= len(self.messages):
            raise StopAsyncIteration
        message = self.messages[self.index]
        self.index += 1
        return message


class FakeClient:
    def __init__(self, messages=(), *, total=None, delete_delay=0.0,
                 gates=None):
        self.messages = list(messages)
        self.total = len(self.messages) if total is None else total
        self.delete_delay = delete_delay
        self.gates = gates or {}
        self.iter_calls = []
        self.get_calls = 0
        self.delete_calls = []
        self.active_deletes = 0
        self.max_active_deletes = 0
        self.edits = []
        self.deleted_ids = []

    def iter_messages(self, entity, **kwargs):
        self.iter_calls.append((entity, dict(kwargs)))
        # صفحه‌بندی واقعی: هر فراخوانی فقط پیام‌های کوچک‌تر از offset_id را
        # با حداکثر limit و ترتیب نزولی برمی‌گرداند.
        offset = kwargs.get("offset_id") or 0
        limit = kwargs.get("limit")
        if limit is None:
            limit = len(self.messages)
        page = [message for message in self.messages
                if offset == 0 or (message.id or 0) < offset]
        page.sort(key=lambda message: message.id or 0, reverse=True)
        page = page[:limit]
        gate = self.gates.get(entity)
        return FakeIterator(page, total=self.total, gate=gate)

    async def get_messages(self, *args, **kwargs):
        self.get_calls += 1
        raise AssertionError("پاکسازی رسانه نباید تاریخچهٔ عادی بخواند")

    async def delete_messages(self, entity, ids):
        ids = list(ids)
        self.active_deletes += 1
        self.max_active_deletes = max(self.max_active_deletes,
                                      self.active_deletes)
        try:
            if self.delete_delay:
                await asyncio.sleep(self.delete_delay)
            self.delete_calls.append((entity, ids))
            self.deleted_ids.extend(ids)
            return ["ok"]
        finally:
            self.active_deletes -= 1

    async def edit_message(self, message, text, formatting_entities=None):
        message.edits.append((text, list(formatting_entities or ())))
        self.edits.append((message, text, list(formatting_entities or ())))
        return message

    async def send_message(self, chat_id, text, **kwargs):
        message = FakeMessage(900000 + len(self.edits), text)
        return message


class FakeBot:
    def __init__(self, client):
        self.client = client
        self.logger = FakeLogger()
        self.reply_input_peer_cache = {}


class FakeEvent:
    def __init__(self, chat_id, sender_id, text, message_id):
        self.chat_id = chat_id
        self.sender_id = sender_id
        self.is_private = False
        self.message = FakeMessage(message_id, text)
        self.replies = []

    async def reply(self, text, **kwargs):
        sent = FakeMessage(self.message.id + 100000 + len(self.replies), text)
        self.replies.append((text, dict(kwargs), sent))
        return sent


def test_menu_and_status_use_real_utf16_entities():
    menu_text, menu_entities = texts.menu_message()
    assert menu_text.startswith(texts.MENU_TITLE)
    menu_quotes = [
        _slice_u16(menu_text, entity)
        for entity in menu_entities
        if isinstance(entity, MessageEntityBlockquote)
    ]
    assert menu_quotes == [option for option, _ in texts.MENU_OPTIONS]
    # گزینه‌ها پشتِ سرِ هم و فقط با یک اینتر؛ نقل‌قول‌ها با خط خالی از هم
    # جدا نمی‌شوند.
    assert "\n\n" not in menu_text
    assert "\n".join(option for option, _ in texts.MENU_OPTIONS) in menu_text
    assert any(
        isinstance(entity, MessageEntityBold)
        and _slice_u16(menu_text, entity) == texts.MENU_TITLE
        for entity in menu_entities
    )
    for entity in menu_entities:
        assert entity.offset >= 0 and entity.length > 0
        assert entity.offset + entity.length <= len(menu_text.encode("utf-16-le")) // 2

    progress, entities = texts.status_message(
        "gifs", deleting=21, queued=32, identified=120, elapsed=20,
    )
    quotes = [_slice_u16(progress, entity) for entity in entities
              if isinstance(entity, MessageEntityBlockquote)]
    bolds = [_slice_u16(progress, entity) for entity in entities
             if isinstance(entity, MessageEntityBold)]
    assert quotes == ["↻ درحال پاکسازی رسانه [ گیف ها ]"]
    assert "تعداد در حال پاک شدن : [ 21 ]" in progress
    assert "تعداد در صف : [ 32 ]" in progress
    assert "تعداد شناسایی شده : [ 120 ]" in progress
    assert "زمان در حال پاکسازی : 20 ثانیه" in progress
    assert bolds == ["[ 21 ]", "[ 32 ]", "[ 120 ]", "20"]

    # دیدِ اسکن: تا اولین صفحه از سرور نرسیده «در انتظار سرور»، بعد عدد بررسی
    waiting_text, _waiting_entities = texts.status_message("files", scanned=0)
    assert "در انتظار پاسخ سرور" in waiting_text
    counted_text, counted_entities = texts.status_message(
        "files", scanned=350, state="running")
    assert "تعداد بررسی شده : [ 350 ]" in counted_text
    assert "زمان در حال پاکسازی : 0 ثانیه" in counted_text
    for entity in counted_entities:
        assert entity.offset >= 0 and entity.length > 0
        assert entity.offset + entity.length <= len(
            counted_text.encode("utf-16-le")) // 2
    counted_bolds = [
        _slice_u16(counted_text, entity)
        for entity in counted_entities
        if isinstance(entity, MessageEntityBold)
    ]
    assert "[ 350 ]" in counted_bolds

    final_text, final_entities = texts.status_message(
        "gifs", deleting=120, queued=0, identified=120, elapsed=20,
        state="done",
    )
    final_quotes = [_slice_u16(final_text, entity)
                    for entity in final_entities
                    if isinstance(entity, MessageEntityBlockquote)]
    assert final_quotes == ["پاکسازی رسانهٔ گیف ها انجام شد"]


def test_category_aliases_and_server_filters():
    expected = {
        "files": "InputMessagesFilterDocument",
        "gifs": "InputMessagesFilterGif",
        "music": "InputMessagesFilterMusic",
        "media": "InputMessagesFilterPhotoVideo",
        "links": "InputMessagesFilterUrl",
    }
    choices = ("۱", "2- گیف ها", "موسیقی ها", "۴- رسانه ها", "5- لینک ها")
    categories = [texts.category_from_choice(choice) for choice in choices]
    assert [category.key for category in categories] == [
        "files", "gifs", "music", "media", "links",
    ]
    for key, class_name in expected.items():
        assert core.filter_for(key).__name__ == class_name


def test_media_command_and_pending_choice_are_high_priority():
    assert classify_priority("پاکسازی رسانه")[0] == PRIORITY_ADMIN

    class Event:
        chat_id = -909090
        sender_id = 101

    service._remember(Event.chat_id, Event.sender_id)
    try:
        assert service.claims(Event.chat_id, Event.sender_id, "۲")
        assert classify_priority("۲", Event())[0] == PRIORITY_ADMIN
        assert not service.claims(Event.chat_id, 202, "۲")
    finally:
        service.reset_all(Event.chat_id)


def test_pipeline_pages_history_with_own_boundaries_and_batch_queue():
    async def scenario():
        messages = [FakeMessage(message_id) for message_id in range(1, 251)]
        client = FakeClient(messages, total=250, delete_delay=0.01)
        bot = FakeBot(client)
        status_message = FakeMessage(9999)
        initial, _ = texts.status_message("files")
        status = service.LiveStatus(
            bot, -303, status_message, texts.category_for_key("files"),
            initial, logger=bot.logger,
        )
        # بدون مکث بین صفحه‌ها، دسته‌ها پشتِ سر هم آماده می‌شوند تا همزمانی
        # چهار کارگر حذف (max_active_deletes) قابل بررسی باشد.
        old_wait = core.READ_WAIT_TIME
        core.READ_WAIT_TIME = 0
        try:
            result = await core.run(
                bot, -303, "files", status=status, logger=bot.logger,
                protect_ids=(1, 9999),
            )
        finally:
            core.READ_WAIT_TIME = old_wait
        return client, status_message, result

    client, status_message, result = asyncio.run(scenario())
    assert result["reason"] is None
    assert result["deleted"] == 249
    assert result["identified"] == 250
    assert result["filter"] == "InputMessagesFilterDocument"
    assert client.get_calls == 0
    # صفحه‌بندی دستی: سه صفحه (۱۰۰+۱۰۰+۵۰) و یک درخواست خالی برای پایان
    offsets = [kwargs.get("offset_id", 0)
               for _entity, kwargs in client.iter_calls]
    assert offsets == [0, 151, 51, 1]
    for entity, kwargs in client.iter_calls:
        assert entity == -303
        assert kwargs["limit"] == core.BATCH_SIZE
        assert kwargs["filter"].__name__ == "InputMessagesFilterDocument"
        assert "search" not in kwargs
    assert all(0 < len(ids) <= core.BATCH_SIZE
               for _entity, ids in client.delete_calls)
    assert len(client.delete_calls) == 3
    assert 1 not in client.deleted_ids and 9999 not in client.deleted_ids
    assert set(client.deleted_ids) == set(range(2, 251))
    assert client.max_active_deletes >= 2
    assert status_message.edits
    final_text, final_entities = status_message.edits[-1]
    assert "پاکسازی رسانهٔ فایل ها انجام شد" in final_text
    assert "تعداد بررسی شده : [ 250 ]" in final_text
    assert _slice_u16(
        final_text,
        next(entity for entity in final_entities
             if isinstance(entity, MessageEntityBlockquote)),
    ) == "پاکسازی رسانهٔ فایل ها انجام شد"
    assert not core.is_running(-303)


def test_link_purge_walks_history_and_deletes_every_match():
    async def scenario():
        messages = [FakeMessage(message_id) for message_id in range(41, 47)]
        client = FakeClient(messages, total=len(messages))
        bot = FakeBot(client)
        result = await core.run(bot, -404, "links", logger=bot.logger)
        return client, result

    client, result = asyncio.run(scenario())
    assert result["reason"] is None
    assert result["deleted"] == 6
    assert result["identified"] == 6
    assert result["filter"] == "InputMessagesFilterUrl"
    assert client.get_calls == 0
    offsets = [kwargs.get("offset_id", 0)
               for _entity, kwargs in client.iter_calls]
    assert offsets == [0, 41]
    for _entity, kwargs in client.iter_calls:
        assert kwargs["limit"] == core.BATCH_SIZE
        assert kwargs["filter"].__name__ == "InputMessagesFilterUrl"
        assert "search" not in kwargs
    assert set(client.deleted_ids) == set(range(41, 47))


class FloodWaitError(Exception):
    """شبیه‌سازی خطای طوفان سروش‌پلاس برای تست."""

    def __init__(self, seconds):
        super().__init__(f"FLOOD_WAIT_{seconds}")
        self.seconds = seconds


def test_scan_resumes_after_transient_read_error():
    class FlakyClient(FakeClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.read_failures_left = 1

        def iter_messages(self, entity, **kwargs):
            self.iter_calls.append((entity, dict(kwargs)))
            if self.read_failures_left > 0:
                self.read_failures_left -= 1
                raise FloodWaitError(0.05)
            return super().iter_messages(entity, **kwargs)

    async def scenario():
        messages = [FakeMessage(message_id) for message_id in range(1, 6)]
        client = FlakyClient(messages, total=len(messages))
        bot = FakeBot(client)
        result = await core.run(bot, -911, "gifs", logger=bot.logger)
        return client, bot, result

    client, bot, result = asyncio.run(scenario())
    assert result["reason"] is None
    assert result["deleted"] == 5
    assert set(client.deleted_ids) == {1, 2, 3, 4, 5}
    assert any("MEDIA PURGE SCAN RETRY" in line
               for line in bot.logger.errors)
    assert not core.is_running(-911)


def test_persistent_read_failure_reports_error():
    class DeadClient(FakeClient):
        def iter_messages(self, entity, **kwargs):
            self.iter_calls.append((entity, dict(kwargs)))
            raise FloodWaitError(0.01)

    async def scenario():
        client = DeadClient([FakeMessage(1)], total=1)
        bot = FakeBot(client)
        result = await core.run(bot, -912, "files", logger=bot.logger)
        return client, bot, result

    client, bot, result = asyncio.run(scenario())
    assert result["reason"] == "read_error:FloodWaitError"
    assert result["deleted"] == 0
    assert len(client.iter_calls) == core.READ_RESUME_MAX
    assert any("MEDIA PURGE SCAN RETRY" in line
               for line in bot.logger.errors)
    assert any("MEDIA PURGE SCAN FAILED" in line
               for line in bot.logger.errors)
    assert not core.is_running(-912)


def test_pages_without_matches_advance_and_later_pages_still_delete():
    """یک صفحهٔ کاملاً بدون مچ نباید عملیات را تمام کند."""

    async def scenario():
        messages = []
        for message_id in range(1, 151):
            if message_id > 50:
                # صفحه‌های جدیدتر (۱۵۰ تا ۵۱) هیچ موسیقی‌ای ندارند
                messages.append(
                    FakeMessage(message_id, audio=None, entities=[]))
            else:
                messages.append(FakeMessage(message_id))
        client = FakeClient(messages, total=len(messages))
        bot = FakeBot(client)
        result = await core.run(bot, -914, "music", logger=bot.logger)
        return client, bot, result

    client, bot, result = asyncio.run(scenario())
    assert result["reason"] is None
    assert result["scanned"] == 150
    assert result["identified"] == 50
    assert result["deleted"] == 50
    assert set(client.deleted_ids) == set(range(1, 51))
    offsets = [kwargs.get("offset_id", 0)
               for _entity, kwargs in client.iter_calls]
    assert offsets == [0, 51, 1]
    assert not core.is_running(-914)


def test_delete_waits_out_flood_and_finishes():
    class FloodOnceClient(FakeClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.floods_left = 2

        async def delete_messages(self, entity, ids):
            if self.floods_left > 0:
                self.floods_left -= 1
                raise FloodWaitError(0.05)
            return await super().delete_messages(entity, ids)

    async def scenario():
        client = FloodOnceClient(
            [FakeMessage(message_id) for message_id in range(1, 4)],
            total=3,
        )
        bot = FakeBot(client)
        result = await core.run(bot, -913, "media", logger=bot.logger)
        return client, bot, result

    client, bot, result = asyncio.run(scenario())
    assert result["reason"] is None
    assert result["deleted"] == 3
    assert result["failed"] == 0
    assert set(client.deleted_ids) == {1, 2, 3}
    assert any("MEDIA PURGE DELETE RPC ERROR" in line
               for line in bot.logger.errors)


def test_client_side_matcher_covers_each_category():
    def build(**kwargs):
        base = {"id": 1, "message": ""}
        base.update(kwargs)
        return type("FakeMatchMessage", (), base)()

    # لینک‌ها: متن، entity و پیش‌نمایش وب
    assert core.message_matches(
        build(message="ببین https://x.com/y"), "links")
    assert core.message_matches(
        build(message="اینجا", entities=[type("MessageEntityUrl", (), {})()]),
        "links")
    assert core.message_matches(
        build(media=type("MessageMediaWebPage", (), {})()), "links")
    assert not core.message_matches(build(message="متن ساده"), "links")

    # بقیهٔ دسته‌ها بر اساس نوع رسانه
    document, gif, audio = object(), object(), object()
    photo, video = object(), object()
    assert core.message_matches(build(document=document), "files")
    assert not core.message_matches(build(message="سند ندارد"), "files")
    assert core.message_matches(build(gif=gif), "gifs")
    assert core.message_matches(build(audio=audio), "music")
    assert not core.message_matches(build(), "music")
    assert core.message_matches(build(photo=photo), "media")
    assert core.message_matches(build(video=video), "media")
    assert not core.message_matches(build(), "media")

    try:
        core.message_matches(build(), "unknown-category")
    except ValueError:
        pass
    else:
        raise AssertionError("دستهٔ ناشناخته باید ValueError بدهد")


def test_unauthorized_command_is_denied_before_menu_or_scan():
    async def scenario():
        old_allowed = service.start_allowed
        service.start_allowed = lambda *args, **kwargs: False
        service.reset_all()
        core.reset_all()
        try:
            client = FakeClient([FakeMessage(1)], total=1)
            bot = FakeBot(client)
            event = FakeEvent(-606, 800, "پاکسازی رسانه", 6001)
            await service.handle(
                bot, event, event.chat_id, event.sender_id,
                type("Sender", (), {"username": "not_registered"})(),
                "پاکسازی رسانه", bot.logger,
            )
            return event, client
        finally:
            service.start_allowed = old_allowed
            service.reset_all()
            core.reset_all()

    event, client = asyncio.run(scenario())
    assert len(event.replies) == 1
    assert event.replies[0][0] == texts.NO_PERMISSION
    assert not client.iter_calls and not client.delete_calls


def test_progress_is_edited_during_slow_deletes():
    async def scenario():
        old_interval = core.STATUS_INTERVAL
        core.STATUS_INTERVAL = 0.005
        core.reset_all()
        try:
            client = FakeClient(
                [FakeMessage(message_id) for message_id in range(1, 6)],
                total=5,
                delete_delay=0.04,
            )
            bot = FakeBot(client)
            status_message = FakeMessage(9900)
            initial, _ = texts.status_message("gifs")
            status = service.LiveStatus(
                bot, -707, status_message, texts.category_for_key("gifs"),
                initial, logger=bot.logger,
            )
            result = await core.run(
                bot, -707, "gifs", status=status, logger=bot.logger,
            )
            return status_message, result
        finally:
            core.STATUS_INTERVAL = old_interval
            core.reset_all()

    status_message, result = asyncio.run(scenario())
    assert result["deleted"] == 5
    assert len(status_message.edits) >= 2  # progress + final on same message
    assert any("↻ درحال پاکسازی رسانه" in text
               for text, _entities in status_message.edits[:-1])
    assert "پاکسازی رسانهٔ گیف ها انجام شد" in status_message.edits[-1][0]


def test_one_undeletable_id_does_not_stop_the_filtered_batch():
    class MessageIdInvalidError(Exception):
        pass

    class InvalidIdClient(FakeClient):
        async def delete_messages(self, entity, ids):
            if 5 in ids:
                raise MessageIdInvalidError("invalid message id")
            return await super().delete_messages(entity, ids)

    async def scenario():
        client = InvalidIdClient(
            [FakeMessage(message_id) for message_id in range(1, 8)],
            total=7,
        )
        bot = FakeBot(client)
        status_message = FakeMessage(9901)
        initial, _ = texts.status_message("media")
        status = service.LiveStatus(
            bot, -808, status_message, texts.category_for_key("media"),
            initial, logger=bot.logger,
        )
        result = await core.run(
            bot, -808, "media", status=status, logger=bot.logger,
        )
        return client, status_message, result

    client, status_message, result = asyncio.run(scenario())
    assert result["deleted"] == 6 and result["failed"] == 1
    assert result["reason"] == "delete_failed"
    assert set(client.deleted_ids) == {1, 2, 3, 4, 6, 7}
    final_text, final_entities = status_message.edits[-1]
    quote = next(entity for entity in final_entities
                 if isinstance(entity, MessageEntityBlockquote))
    assert _slice_u16(final_text, quote) == "پاکسازی رسانهٔ رسانه ها انجام شد"
    assert "تعداد حذف‌نشده : [ 1 ]" in final_text


def test_groups_have_separate_media_queues_and_same_group_is_guarded():
    async def scenario():
        gates = {-401: asyncio.Event(), -402: asyncio.Event()}
        client = FakeClient((), total=0, gates=gates)
        bot = FakeBot(client)
        first = asyncio.create_task(core.run(bot, -401, "files"))
        second = asyncio.create_task(core.run(bot, -402, "gifs"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        state_a = core.active_state(-401)
        state_b = core.active_state(-402)
        assert state_a is not None and state_b is not None
        assert state_a["queue"] is not state_b["queue"]
        same_group = await core.run(bot, -401, "music")
        assert same_group["reason"] == "already_running"
        gates[-401].set()
        gates[-402].set()
        results = await asyncio.gather(first, second)
        return results

    results = asyncio.run(scenario())
    assert [result["category"] for result in results] == ["files", "gifs"]
    assert all(result["reason"] is None for result in results)


def test_fifth_menu_option_starts_link_purge_and_finishes_in_same_message():
    async def scenario():
        old_allowed = service.start_allowed
        service.start_allowed = lambda *args, **kwargs: True
        service.reset_all()
        core.reset_all()
        try:
            client = FakeClient(
                [FakeMessage(message_id) for message_id in range(1, 4)],
                total=3,
            )
            bot = FakeBot(client)
            sender = type("Sender", (), {"username": "registered_admin"})()
            command = FakeEvent(-506, 718, "پاکسازی رسانه", 5101)
            await service.handle(
                bot, command, command.chat_id, command.sender_id, sender,
                "پاکسازی رسانه", bot.logger,
            )
            assert "5- لینک ها" in command.replies[-1][0]

            choice = FakeEvent(-506, 718, "5- لینک ها", 5102)
            await service.handle(
                bot, choice, choice.chat_id, choice.sender_id, sender,
                "5- لینک ها", bot.logger,
            )
            status_message = choice.replies[-1][2]
            assert "درحال پاکسازی رسانه [ لینک ها ]" in choice.replies[-1][0]
            task = service._TASKS[service._key(choice.chat_id)]
            result = await asyncio.wait_for(task, timeout=2)
            final_text, entities = status_message.edits[-1]
            quote = next(entity for entity in entities
                         if isinstance(entity, MessageEntityBlockquote))
            return client, result, final_text, quote
        finally:
            service.start_allowed = old_allowed
            service.reset_all()
            core.reset_all()

    client, result, final_text, quote = asyncio.run(scenario())
    assert result["deleted"] == 3
    assert result["filter"] == "InputMessagesFilterUrl"
    assert [kwargs.get("offset_id", 0)
            for _entity, kwargs in client.iter_calls] == [0, 1]
    for _entity, kwargs in client.iter_calls:
        assert kwargs["filter"].__name__ == "InputMessagesFilterUrl"
    assert _slice_u16(final_text, quote) == "پاکسازی رسانهٔ لینک ها انجام شد"


def test_command_flow_sends_menu_then_edits_one_status_message():
    async def scenario():
        old_allowed = service.start_allowed
        service.start_allowed = lambda *args, **kwargs: True
        service.reset_all()
        core.reset_all()
        old_wait = core.READ_WAIT_TIME
        core.READ_WAIT_TIME = 0
        try:
            client = FakeClient(
                [FakeMessage(message_id) for message_id in range(1, 121)],
                total=120,
                delete_delay=0.002,
            )
            bot = FakeBot(client)
            command = FakeEvent(-505, 717, "پاکسازی رسانه", 5001)
            assert await service.handle(
                bot, command, command.chat_id, command.sender_id,
                type("Sender", (), {"username": "registered_admin"})(),
                "پاکسازی رسانه", bot.logger,
            )
            menu_text, menu_kwargs, menu_message = command.replies[-1]
            assert "1- فایل ها" in menu_text and "4- رسانه ها" in menu_text
            assert "formatting_entities" in menu_kwargs
            assert service.claims(command.chat_id, command.sender_id, "۲")

            choice = FakeEvent(-505, 717, "۲", 5002)
            assert await service.handle(
                bot, choice, choice.chat_id, choice.sender_id,
                type("Sender", (), {"username": "registered_admin"})(),
                "۲", bot.logger,
            )
            initial_text, initial_kwargs, status_message = choice.replies[-1]
            assert "↻ درحال پاکسازی رسانه [ گیف ها ]" in initial_text
            assert "formatting_entities" in initial_kwargs
            assert status_message.id != menu_message.id

            task = service._TASKS[service._key(choice.chat_id)]
            result = await asyncio.wait_for(task, timeout=2)
            final_text, final_entities = status_message.edits[-1]
            quote = next(entity for entity in final_entities
                         if isinstance(entity, MessageEntityBlockquote))
            assert _slice_u16(final_text, quote) == "پاکسازی رسانهٔ گیف ها انجام شد"
            assert result["deleted"] == 120
            assert [kwargs.get("offset_id", 0)
                    for _entity, kwargs in client.iter_calls] == [0, 21, 1]
            for _entity, kwargs in client.iter_calls:
                assert kwargs["limit"] == core.BATCH_SIZE
                assert kwargs["filter"].__name__ == "InputMessagesFilterGif"
            assert client.get_calls == 0
            assert not core.is_running(choice.chat_id)
        finally:
            service.start_allowed = old_allowed
            core.READ_WAIT_TIME = old_wait
            service.reset_all()
            core.reset_all()

    asyncio.run(scenario())


if __name__ == "__main__":
    tests = [
        test_menu_and_status_use_real_utf16_entities,
        test_category_aliases_and_server_filters,
        test_media_command_and_pending_choice_are_high_priority,
        test_pipeline_pages_history_with_own_boundaries_and_batch_queue,
        test_link_purge_walks_history_and_deletes_every_match,
        test_scan_resumes_after_transient_read_error,
        test_persistent_read_failure_reports_error,
        test_pages_without_matches_advance_and_later_pages_still_delete,
        test_delete_waits_out_flood_and_finishes,
        test_client_side_matcher_covers_each_category,
        test_unauthorized_command_is_denied_before_menu_or_scan,
        test_progress_is_edited_during_slow_deletes,
        test_one_undeletable_id_does_not_stop_the_filtered_batch,
        test_groups_have_separate_media_queues_and_same_group_is_guarded,
        test_fifth_menu_option_starts_link_purge_and_finishes_in_same_message,
        test_command_flow_sends_menu_then_edits_one_status_message,
    ]
    for test in tests:
        test()
    print(f"{len(tests)} media-purge tests passed")
