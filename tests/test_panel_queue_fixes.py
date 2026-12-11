"""No-network regressions for captionless photos, exact bio and bounded RPCs."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from handlers import group_panel_handler as panel
from modules import group_actions as ga
from modules.admin_actions import AdminActions
from modules.admin_help_builder import build_section_messages
from modules.outgoing_sender import _wrap_call_with_gate, detach_from_dispatch
from modules.rpc_governor import (
    RpcGovernor, RpcAdmission, RpcAdmissionTimeoutError, classify_request,
    interactive_admin, P0_CRITICAL, P2_SEND, P3_HEAVY,
)

CHAT = -1007770001112
OWNER = 4242


class Event:
    is_private = False
    def __init__(self, text="", message=None):
        self.message = message or SimpleNamespace(message=text)
        self.sent = []
    async def reply(self, text, **kwargs):
        self.sent.append((text, kwargs))


def setup(monkeypatch):
    panel._FLOWS.clear()
    panel._BUSY.clear()
    monkeypatch.setattr(panel, "_owner_ok", lambda c, u: u == OWNER)
    actions = SimpleNamespace(change_description=AsyncMock(), change_photo=AsyncMock())
    return SimpleNamespace(group_actions=actions)


async def select(bot, option):
    await panel.handle(bot, Event(), CHAT, OWNER, "پنل گروه")
    await panel.handle(bot, Event(), CHAT, OWNER, str(option))


def test_bio_keeps_every_character_and_line_break(monkeypatch):
    bot = setup(monkeypatch)
    original = "  🦊 گروهِ ما\n\n╭── ★ ──╮\nي ك ۱۲٣\tنیم‌فاصله\n@fox  \n"
    async def run():
        await select(bot, 1)
        await panel.handle(bot, Event(original), CHAT, OWNER, original)
    asyncio.run(run())
    bot.group_actions.change_description.assert_awaited_once_with(CHAT, original)


@pytest.mark.parametrize("as_document", [False, True])
def test_captionless_photo_downloads_changes_and_cleans_temp(monkeypatch, as_document):
    bot = setup(monkeypatch)
    paths = []
    async def download(*, file):
        paths.append(file)
        Path(file).write_bytes(b"image-bytes")
        return file
    if as_document:
        message = SimpleNamespace(media=SimpleNamespace(document=SimpleNamespace(mime_type="image/png")), download_media=download)
    else:
        message = SimpleNamespace(photo=object(), download_media=download)
    async def run():
        await select(bot, 4)
        event = Event(message=message)
        assert await panel.handle(bot, event, CHAT, OWNER, "")
        assert "عکس گروه تغییر کرد" in event.sent[-1][0]
        assert not panel.is_awaiting(CHAT, OWNER)
    asyncio.run(run())
    bot.group_actions.change_photo.assert_awaited_once_with(CHAT, paths[0])
    assert not Path(paths[0]).exists()


def test_photo_failure_never_reports_success_and_removes_temp(monkeypatch):
    bot = setup(monkeypatch)
    bot.group_actions.change_photo.side_effect = RuntimeError("denied")
    paths = []
    async def download(*, file):
        paths.append(file)
        Path(file).write_bytes(b"photo")
        return file
    async def run():
        await select(bot, 4)
        event = Event(message=SimpleNamespace(photo=object(), download_media=download))
        assert await panel.handle(bot, event, CHAT, OWNER, "")
        assert "تعویض عکس گروه انجام نشد" in event.sent[-1][0]
        assert not any("عکس گروه تغییر کرد" in text for text, _ in event.sent)
    asyncio.run(run())
    assert not Path(paths[0]).exists()


def test_photo_timeout_releases_busy_flow_and_temp(monkeypatch):
    bot = setup(monkeypatch)
    monkeypatch.setattr(panel, "PHOTO_TIMEOUT", 0.02)
    paths = []
    async def download(*, file):
        paths.append(file)
        await asyncio.Event().wait()
    async def run():
        await select(bot, 4)
        event = Event(message=SimpleNamespace(photo=object(), download_media=download))
        assert await panel.handle(bot, event, CHAT, OWNER, "")
        assert "مهلت عملیات" in event.sent[-1][0]
        assert not panel.is_awaiting(CHAT, OWNER)
        assert not panel._BUSY
        await panel.handle(bot, Event(), CHAT, OWNER, "پنل گروه")
        assert panel.is_awaiting(CHAT, OWNER)
    asyncio.run(run())
    assert paths and not Path(paths[0]).exists()
    bot.group_actions.change_photo.assert_not_awaited()


def test_actual_handler_routes_captionless_photo_before_media_return(monkeypatch):
    import handlers.message_handler as mh
    from test_admin_menu_sections import RecordingEvent, _RecordingLogger, _StubBot
    bot = setup(monkeypatch)
    logger = _RecordingLogger()
    full_bot = _StubBot(logger)
    full_bot.group_actions = bot.group_actions
    async def download(*, file):
        Path(file).write_bytes(b"photo")
        return file
    event = RecordingEvent("", CHAT, OWNER)
    event.message.photo = object()
    event.message.download_media = download
    async def run():
        await select(full_bot, 4)
        await mh.handle_new_message(full_bot, event)
    asyncio.run(run())
    full_bot.group_actions.change_photo.assert_awaited_once()
    assert any("عکس گروه تغییر کرد" in text for text, _ in event.sent)


def test_actual_handler_keeps_original_bio_before_text_filters(monkeypatch):
    import handlers.message_handler as mh
    from test_admin_menu_sections import RecordingEvent, _RecordingLogger, _StubBot
    setup(monkeypatch)
    bot = _StubBot(_RecordingLogger())
    bot.group_actions = SimpleNamespace(change_description=AsyncMock())
    original = "🌷\n\n  متن  با   فاصله\nنیم‌فاصله ★ ۱۲۳\n"
    async def run():
        await select(bot, 1)
        await mh.handle_new_message(bot, RecordingEvent(original, CHAT, OWNER))
    asyncio.run(run())
    bot.group_actions.change_description.assert_awaited_once_with(CHAT, original)


def test_nonowner_cannot_consume_owner_photo_flow(monkeypatch):
    bot = setup(monkeypatch)
    async def run():
        await select(bot, 4)
        assert not await panel.handle(bot, Event(), CHAT, OWNER + 1, "")
        assert panel.is_awaiting(CHAT, OWNER)
    asyncio.run(run())
    bot.group_actions.change_photo.assert_not_awaited()


def test_panel_help_exact_bold_and_quoted_command():
    title = "⚙: برای باز کردن پنل مدیریت گروه از جمله تغییر اختیارات نام و بیوگرافی بنویسید"
    found = False
    for text, entities in build_section_messages(4):
        if title not in text:
            continue
        found = True
        raw = text.encode("utf-16-le")
        spans = [(type(e).__name__, raw[e.offset*2:(e.offset+e.length)*2].decode("utf-16-le")) for e in entities]
        assert ("MessageEntityBold", title) in spans
        assert ("MessageEntityBold", "پنل گروه") in spans
        assert ("MessageEntityBlockquote", "پنل گروه") in spans
        assert title + "\nپنل گروه" in text
    assert found


@pytest.mark.parametrize("channel", [True, False])
def test_native_photo_api_uses_correct_peer(monkeypatch, channel):
    requests = []
    class Client:
        upload_file = AsyncMock(return_value=SimpleNamespace(id=1, parts=1, name="photo.jpg", md5_checksum=""))
        async def __call__(self, request):
            requests.append(request)
    actions = ga.GroupActions(Client(), SimpleNamespace(log_error=lambda *a: None))
    peer = SimpleNamespace(channel_id=123, access_hash=45) if channel else SimpleNamespace(chat_id=123)
    actions._group_peer = AsyncMock(return_value=peer)
    asyncio.run(actions.change_photo(CHAT, "/unused/photo.jpg"))
    assert type(requests[0]).__name__ == ("EditPhotoRequest" if channel else "EditChatPhotoRequest")
    if channel:
        assert type(requests[0].channel).__name__ == "InputChannel"
    else:
        assert requests[0].chat_id == 123


@pytest.mark.parametrize("modern", [True, False])
def test_edit_permissions_keyword_is_adapted_without_dropping_flags(modern):
    calls = []
    if modern:
        async def edit_permissions(chat, user, *, embed_link_previews=True, send_messages=True):
            calls.append((embed_link_previews, send_messages))
    else:
        async def edit_permissions(chat, user, *, embed_links=True, send_messages=True):
            calls.append((embed_links, send_messages))
    actions = object.__new__(AdminActions)
    actions.client = SimpleNamespace(edit_permissions=edit_permissions)
    asyncio.run(actions._edit_permissions(CHAT, OWNER, embed_links=False, send_messages=False))
    assert calls == [(False, False)]


def request(name):
    return type(name, (), {})()


def admit(priority, bucket):
    return RpcAdmission(priority, bucket, bucket, "group")


def test_only_scoped_panel_reads_use_reserved_capacity():
    assert classify_request(request("GetFullChannelRequest")).priority == P3_HEAVY
    with interactive_admin():
        assert classify_request(request("GetFullChannelRequest")).priority == P0_CRITICAL
        assert classify_request(request("GetParticipantsRequest")).priority == P3_HEAVY
        assert classify_request(request("GetHistoryRequest")).priority == P3_HEAVY
        assert classify_request(request("SendMessageRequest")).bucket == "urgent_send"
        assert classify_request(request("SendMessageRequest"), channel="notice").bucket == "notice"
    assert classify_request(request("GetFullChannelRequest")).priority == P3_HEAVY


def test_background_detach_clears_interactive_context():
    with interactive_admin():
        detach_from_dispatch()
        assert classify_request(request("GetFullChannelRequest")).priority == P3_HEAVY


def test_background_reads_leave_reply_slot_available():
    async def run():
        governor = RpcGovernor(total_limit=3, noncritical_limit=3)
        a = await governor.acquire(admit(P3_HEAVY, "heavy"))
        b = await governor.acquire(admit(P3_HEAVY, "poll"))
        queued = asyncio.create_task(governor.acquire(admit(P3_HEAVY, "resolve")))
        await asyncio.sleep(0)
        assert not queued.done()
        reply = await asyncio.wait_for(governor.acquire(admit(P2_SEND, "send")), .1)
        assert governor.active == 3
        reply.release()
        assert not queued.done()
        a.release()
        c = await queued
        b.release(); c.release()
        assert governor.active == 0
    asyncio.run(run())


def test_admission_timeout_removes_waiter_without_leaking_permit():
    async def run():
        governor = RpcGovernor(total_limit=1, queue_timeout_seconds=.02)
        holder = await governor.acquire(admit(P3_HEAVY, "heavy"))
        with pytest.raises(RpcAdmissionTimeoutError):
            await governor.acquire(admit(P3_HEAVY, "poll"))
        assert governor.snapshot()["waiting"] == 0
        holder.release()
        reply = await governor.acquire(admit(P2_SEND, "send"))
        reply.release()
        assert governor.active == 0
    asyncio.run(run())


def test_cancellation_while_pacing_releases_admitted_permit():
    async def run():
        governor = RpcGovernor(total_limit=1)
        started = asyncio.Event()
        async def pace():
            started.set()
            await asyncio.Event().wait()
        governor._pace_start = pace
        task = asyncio.create_task(governor.acquire(admit(P2_SEND, "send")))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert governor.active == 0
    asyncio.run(run())


def test_read_watchdog_becomes_timeout_not_worker_shutdown():
    class Client:
        async def _call(self, sender, request, **kwargs):
            await asyncio.Event().wait()
    async def run():
        governor = RpcGovernor(total_limit=1, read_watchdog_seconds=.02, watchdog_grace_seconds=.01)
        client = Client()
        _wrap_call_with_gate(client, None, governor)
        async def worker():
            with pytest.raises(asyncio.TimeoutError):
                await client._call(object(), request("GetHistoryRequest"))
            return "worker survived"
        assert await asyncio.create_task(worker()) == "worker survived"
        assert governor.active == 0
    asyncio.run(run())


def test_busy_panel_does_not_run_duplicate_writes(monkeypatch):
    bot = setup(monkeypatch)
    started = asyncio.Event()
    finish = asyncio.Event()
    async def description(*args):
        started.set()
        await finish.wait()
    bot.group_actions.change_description.side_effect = description
    async def run():
        await select(bot, 1)
        task = asyncio.create_task(panel.handle(bot, Event(), CHAT, OWNER, "متن"))
        await started.wait()
        duplicate = Event()
        assert await panel.handle(bot, duplicate, CHAT, OWNER, "پنل گروه")
        assert "درخواست قبلی" in duplicate.sent[-1][0]
        finish.set()
        await task
        assert not panel._BUSY
    asyncio.run(run())
    bot.group_actions.change_description.assert_awaited_once()


def test_cancelled_panel_always_releases_busy_state(monkeypatch):
    bot = setup(monkeypatch)
    started = asyncio.Event()
    async def description(*args):
        started.set()
        await asyncio.Event().wait()
    bot.group_actions.change_description.side_effect = description
    async def run():
        await select(bot, 1)
        task = asyncio.create_task(panel.handle(bot, Event(), CHAT, OWNER, "متن"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not panel._BUSY
    asyncio.run(run())


def test_description_write_checks_exact_server_readback(monkeypatch):
    from test_group_panel_api import setup as api_setup
    actions, client, full = api_setup(monkeypatch)
    original = "  🌷\n\nمتن‌من ★ ۱۲٣\t\n"
    asyncio.run(actions.change_description(CHAT, original))
    assert full.about == original
    assert client.requests[-1].about == original
    async def stale(*args):
        return None, None, None, SimpleNamespace(about="old bio")
    actions._fetch_group_panel_info = stale
    with pytest.raises(ValueError, match="تأیید نکرد"):
        asyncio.run(actions.change_description(CHAT, original))


def test_panel_read_and_upload_can_use_reserved_slot_under_background_load():
    async def run():
        governor = RpcGovernor(total_limit=3, noncritical_limit=3, critical_reserve=1)
        a = await governor.acquire(admit(P3_HEAVY, "heavy"))
        b = await governor.acquire(admit(P3_HEAVY, "poll"))
        c = await governor.acquire(admit(P2_SEND, "send"))
        with interactive_admin():
            for name in ["GetFullChannelRequest", "SaveFilePartRequest"]:
                permit = await asyncio.wait_for(governor.acquire(classify_request(request(name))), .1)
                assert governor.active == 4
                permit.release()
        a.release(); b.release(); c.release()
    asyncio.run(run())


def test_sync_watchdog_error_is_safe_for_library_update_loop():
    from splusthon.errors import TimedOutError
    class Client:
        async def _call(self, sender, request, **kwargs):
            await asyncio.Event().wait()
    async def run():
        governor = RpcGovernor(total_limit=1, watchdog_timeout_seconds=.02, watchdog_grace_seconds=.01)
        client = Client()
        _wrap_call_with_gate(client, None, governor)
        with pytest.raises(TimedOutError):
            await client._call(object(), request("GetDifferenceRequest"))
        assert governor.active == 0
        task = asyncio.current_task()
        if hasattr(task, "cancelling"):
            assert task.cancelling() == 0
    asyncio.run(run())


def test_external_rpc_cancellation_is_not_swallowed():
    started = asyncio.Event()
    class Client:
        async def _call(self, sender, request, **kwargs):
            started.set()
            await asyncio.Event().wait()
    async def run():
        governor = RpcGovernor(total_limit=1)
        client = Client()
        _wrap_call_with_gate(client, None, governor)
        task = asyncio.create_task(client._call(object(), request("GetHistoryRequest")))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert governor.active == 0
    asyncio.run(run())
