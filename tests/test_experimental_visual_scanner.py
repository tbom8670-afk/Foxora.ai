"""Offline safety tests: visual scanner runs on Foxora.ai only."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from modules import experimental_visual_scanner as scanner


class Event:
    is_private = False
    is_edit = False
    sender_id = 3
    sender = SimpleNamespace(id=3, username='alice', bot=False,
                             photo=SimpleNamespace(photo_id=50))

    def __init__(self, media=None):
        self.replies = []
        self.message = media or SimpleNamespace(id=5, photo=None, document=None,
                                                 file=None, gif=None, edit_date=None)

    async def reply(self, text):
        self.replies.append(text)


class Client:
    def __init__(self):
        self.sent = []

    async def download_profile_photo(self, entity, file):
        Path(file).write_bytes(b'image')
        return file

    async def send_message(self, group, text):
        self.sent.append((group, text))


async def _drain():
    await asyncio.gather(*tuple(scanner._TASKS))


def setup_function():
    scanner._ENABLED.clear()
    scanner._RECENT.clear()
    scanner._NOTICE.clear()
    scanner._TASKS.clear()
    scanner._PENDING.clear()
    scanner._STATS.clear()
    scanner._HISTORY.clear()
    scanner._LOG_SENT.clear()


def test_opt_in_per_group_and_authorization_persistence():
    stored = {}
    def get(namespace, key): return stored.get(str(key))
    def set_(namespace, key, value): stored[str(key)] = value
    async def run():
        b = SimpleNamespace(client=Client())
        denied = Event()
        await scanner.command(b, denied, 77, 9, scanner.ON)
        assert 'فقط مالک یا ادمین ثبت‌شده' in denied.replies[0]
        assert not stored
        own = Event()
        with (patch.object(scanner, '_requirements', return_value=[]),
              patch.object(scanner, '_detector', return_value=object())):
            await scanner.command(b, own, 77, 3, scanner.ON)
        assert scanner.enabled(77) and not scanner.enabled(88)
        assert stored['77'] == {'on': True}
        await scanner.command(b, own, 77, 3, scanner.OFF)
        assert not scanner.enabled(77)
        scanner._ENABLED.clear()
        assert not scanner.enabled(77)  # loads persisted state after restart
    with (patch.object(scanner, 'is_global_owner', return_value=False),
          patch.object(scanner, 'get_group_owner', side_effect=lambda g: 3 if str(g) == '77' else None),
          patch.object(scanner.admin_storage, 'is_admin', return_value=False),
          patch.object(scanner.runtime_db, 'kv_get', side_effect=get),
          patch.object(scanner.runtime_db, 'kv_set', side_effect=set_)):
        asyncio.run(run())


def test_missing_dependencies_fail_closed():
    async def run():
        ev = Event()
        await scanner.command(SimpleNamespace(client=Client()), ev, 77, 3, scanner.ON)
        assert 'پیش‌نیازها' in ev.replies[0]
        assert not scanner.enabled(77)
    with (patch.object(scanner, '_authorized', return_value=True),
          patch.object(scanner, '_requirements', return_value=['onnxruntime']),
          patch.object(scanner.runtime_db, 'kv_get', return_value=None)):
        asyncio.run(run())


def test_schedule_returns_immediately_and_drops_when_busy():
    async def run():
        gate = asyncio.Event()
        calls = []
        async def slow(bot, event, group, uid, profile, kind):
            calls.append((group, uid, profile, kind))
            await gate.wait()
        with (patch.object(scanner, '_scan', side_effect=slow),
              patch.object(scanner, 'MAX_TASKS', 1)):
            scanner.schedule(None, Event(), 77, 3)
            assert len(scanner._TASKS) == 1
            scanner.schedule(None, Event(), 88, 4)
            assert len(scanner._TASKS) == 1  # never queues unbounded jobs
            gate.set()
            await _drain()
            assert calls == [(77, '3', True, None)]
    scanner._ENABLED.update({'77': True, '88': True})
    asyncio.run(run())


def test_profile_warning_is_advisory_and_limited(tmp_path):
    async def run():
        client = Client()
        b = SimpleNamespace(client=client,
                            logger=SimpleNamespace(log_error=lambda msg: None))
        with patch.object(scanner, '_analyze', return_value=[('تصویر مشکوک به برهنگی', .92)]):
            await scanner._scan(b, Event(), '77', '3', True, None)
            await scanner._scan(b, Event(), '77', '3', True, None)
        assert len(client.sent) == 1
        group, notice = client.sent[0]
        assert group == '77' and 'منبع: عکس پروفایل' in notice
        assert '92%' in notice and 'هیچ اخطار یا مجازاتی ثبت نشد' in notice
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_small_gif_and_mp4_metadata_and_size_bound():
    gif = SimpleNamespace(id=10, photo=None, gif=object(), document=SimpleNamespace(
        mime_type='image/gif', size=999), file=None)
    video = SimpleNamespace(id=11, photo=None, gif=None, document=SimpleNamespace(
        mime_type='video/mp4', size=1234), file=None)
    huge = SimpleNamespace(id=12, photo=None, gif=object(), document=SimpleNamespace(
        mime_type='image/gif', size=scanner.MAX_MEDIA_BYTES + 1), file=None)
    assert scanner._media_kind(gif) == 'image'  # Pillow samples GIF frames
    assert scanner._media_kind(video) == 'video'  # FFmpeg samples MP4 frames
    assert scanner._media_kind(huge) is None


def test_nudenet_and_persian_ocr_evidence_are_both_reportable(tmp_path):
    from PIL import Image
    image = tmp_path / 'test.png'
    Image.new('RGB', (64, 64), 'white').save(image)
    detector = SimpleNamespace(detect=lambda path: [
        {'class': 'BELLY_EXPOSED', 'score': .99},  # not explicit
        {'class': 'FEMALE_BREAST_EXPOSED', 'score': .83}])
    result = SimpleNamespace(stdout='این متن پورن است', returncode=0)
    with (patch.object(scanner, '_detector', return_value=detector),
          patch.object(scanner.subprocess, 'run', return_value=result)):
        findings = scanner._analyze(str(image), 'image')
    assert ('تصویر مشکوک به برهنگی', .83) in findings
    assert ('عبارت مشکوک در تصویر: پورن', 0) in findings


def test_animated_gif_samples_only_five_frames(tmp_path):
    from PIL import Image
    gif = tmp_path / 'tiny.gif'
    frames = [Image.new('RGB', (24, 24), (i*30, 0, 0)) for i in range(8)]
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=50, loop=0)
    paths = scanner._frames(str(gif), 'image', str(tmp_path))
    assert len(paths) == 5
    assert all(Path(path).exists() for path in paths)


def test_pilot_message_media_warns_without_modifying_message(tmp_path):
    async def run():
        client = Client()
        b = SimpleNamespace(client=client,
                            logger=SimpleNamespace(log_error=lambda msg: None))
        media = SimpleNamespace(id=7, photo=object(), document=None, file=None,
                                gif=None, edit_date=None)
        ev = Event(media)
        async def fake_download_media(file):
            Path(file).write_bytes(b'fake image')
            return file
        ev.download_media = fake_download_media
        with patch.object(scanner, '_analyze', return_value=[('عبارت مشکوک در تصویر: پورن', 0)]):
            await scanner._scan(b, ev, 77, '3', False, 'image')
        assert len(client.sent) == 1
        assert client.sent[0][0] == 77
        assert 'منبع: رسانهٔ پیام' in client.sent[0][1]
        assert 'عبارت مشکوک' in client.sent[0][1]
        assert ev.replies == []
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_soroush_nested_document_and_photo_are_recognized():
    doc = SimpleNamespace(mime_type='video/mp4', size=7000, attributes=[])
    message = SimpleNamespace(id=9, document=None, photo=None, gif=None,
                              file=None, media=SimpleNamespace(document=doc))
    assert scanner._media_kind(message) == 'video'
    photo = SimpleNamespace(id=10, document=None, photo=None, gif=None,
                            file=None, media=SimpleNamespace(photo=object()))
    assert scanner._media_kind(photo) == 'image'
    huge = SimpleNamespace(id=11, document=None, photo=None, gif=None,
                           file=None, media=SimpleNamespace(document=SimpleNamespace(
                               mime_type='image/gif', size=scanner.MAX_MEDIA_BYTES + 1)))
    assert scanner._media_details(huge) == (None, 'media_oversize')


def test_bounded_queue_keeps_two_burst_media_events():
    async def run():
        gate = asyncio.Event()
        done = []
        async def slow(bot, event, group, uid, profile, kind):
            done.append(event.message.id)
            if len(done) == 1:
                await gate.wait()
        media = lambda id: SimpleNamespace(id=id, photo=object(), document=None,
                                           file=None, gif=None, edit_date=None)
        with patch.object(scanner, '_scan', side_effect=slow):
            scanner.schedule(None, Event(media(1)), 77, 3)
            scanner.schedule(None, Event(media(2)), 77, 3)
            scanner.schedule(None, Event(media(3)), 77, 3)
            scanner.schedule(None, Event(media(4)), 77, 3)
            assert len(scanner._PENDING) == 2
            assert scanner._STATS['77']['busy_drop'] == 2
            gate.set()
            await _drain()
            assert done == [1, 2]
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_log_command_sends_only_to_global_owner_private_chat():
    async def run():
        client = Client()
        b = SimpleNamespace(client=client,
                            logger=SimpleNamespace(log_error=lambda msg: None))
        scanner._ENABLED['77'] = True
        scanner._trace(77, 'media_seen', 123)
        scanner._trace(77, 'download_error', 123)
        event = Event()
        with (patch.object(scanner, '_authorized', return_value=True),
              patch.object(scanner, 'get_owner', return_value={'user_id': 999})):
            assert await scanner.command(b, event, 77, 3, scanner.LOG)
        assert event.replies == ['✅ لاگ همین گروه به پیوی مالک سراسری فرستاده شد.']
        assert len(client.sent) == 1
        target, report = client.sent[0]
        assert target == 999
        assert 'گروه 77' in report and 'download_error' in report
        assert 'تصویر' not in report and 'پورن' not in report
    asyncio.run(run())


def test_failed_media_download_appears_in_private_log():
    async def run():
        client = Client()
        b = SimpleNamespace(client=client,
                            logger=SimpleNamespace(log_error=lambda msg: None))
        media = SimpleNamespace(id=22, photo=object(), document=None,
                                file=None, gif=None, edit_date=None)
        event = Event(media)
        async def broken(*args, **kwargs):
            raise RuntimeError('failure')
        event.download_media = broken
        await scanner._scan(b, event, 77, '3', False, 'image')
        assert scanner._STATS['77']['download_error'] == 1
        assert 'download_error' in scanner._report(77)
        assert not client.sent
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_client_download_fallback_for_nested_soroush_document():
    async def run():
        class FallbackClient(Client):
            async def download_media(self, message, file):
                assert message.media.document.mime_type == 'image/gif'
                Path(file).write_bytes(b'GIF89a')
                return file
        client = FallbackClient()
        b = SimpleNamespace(client=client,
                            logger=SimpleNamespace(log_error=lambda msg: None))
        doc = SimpleNamespace(mime_type='image/gif', size=6, attributes=[])
        message = SimpleNamespace(id=123, photo=None, document=None, file=None,
                                  gif=None, media=SimpleNamespace(document=doc))
        event = Event(message)
        with patch.object(scanner, '_analyze', return_value=[('عبارت مشکوک در تصویر: پورن', 0)]):
            await scanner._scan(b, event, 77, '3', False, scanner._media_kind(message))
        assert scanner._STATS['77']['media_downloaded'] == 1
        assert scanner._STATS['77']['notice_sent'] == 1
        assert client.sent[0][0] == 77
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_private_log_delivery_failure_is_visible_in_group():
    async def run():
        class FailingClient(Client):
            async def send_message(self, group, text):
                raise RuntimeError('owner not reachable')
        b = SimpleNamespace(client=FailingClient(),
                            logger=SimpleNamespace(log_error=lambda msg: None))
        event = Event()
        with (patch.object(scanner, '_authorized', return_value=True),
              patch.object(scanner, 'get_owner', return_value={'user_id': 999})):
            assert await scanner.command(b, event, 77, 3, scanner.LOG)
        assert 'ارسال لاگ به پیوی مالک سراسری انجام نشد' in event.replies[0]
    asyncio.run(run())


def test_failed_frame_decode_is_reported_as_no_frames():
    async def run():
        b = SimpleNamespace(client=Client(),
                            logger=SimpleNamespace(log_error=lambda msg: None))
        with patch.object(scanner, '_analyze', side_effect=scanner.NoFramesError):
            await scanner._analyze_and_notify(b, 77, '3', '@alice', 1,
                                              'رسانهٔ پیام', 'unused', 'image')
        assert scanner._STATS['77']['no_frames'] == 1
        assert 'no_frames' in scanner._report(77)
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_raw_soroush_media_download_preferred_over_message():
    async def run():
        class RawClient(Client):
            def __init__(self):
                super().__init__()
                self.calls = []
            async def download_media(self, media, file):
                self.calls.append(media)
                Path(file).write_bytes(b'GIF89a')
                return file
        client = RawClient()
        b = SimpleNamespace(client=client,
                            logger=SimpleNamespace(log_error=lambda msg: None))
        raw = SimpleNamespace(document=SimpleNamespace(mime_type='image/gif', size=6))
        msg = SimpleNamespace(id=77, media=raw)
        event = Event(msg)
        with patch.object(scanner, '_analyze', return_value=[]):
            await scanner._scan(b, event, 77, '3', False, 'image')
        assert client.calls == [raw]
        assert scanner._STATS['77']['media_downloaded'] == 1
        assert scanner._STATS['77']['analyzed'] == 1
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_log_keeps_error_class_not_sensitive_exception_text():
    async def run():
        class PrivateError(Exception):
            code = 422
        class FailedClient(Client):
            async def download_media(self, media, file):
                raise PrivateError('secret-session-value')
        b = SimpleNamespace(client=FailedClient(),
                            logger=SimpleNamespace(log_error=lambda msg: None))
        msg = SimpleNamespace(id=78, media=SimpleNamespace(photo=object()))
        await scanner._scan(b, Event(msg), 77, '3', False, 'image')
        report = scanner._report(77)
        assert 'PrivateError RPC:422' in report
        assert 'secret-session-value' not in report
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_rpc422_tries_dedicated_media_dc_and_then_analyzes(tmp_path):
    async def run():
        class Server422(Exception):
            code = 422
        class Client422(Client):
            def __init__(self):
                super().__init__()
                self.calls = 0
            async def download_media(self, media, file):
                self.calls += 1
                raise Server422('file request on connection server')
        client = Client422()
        b = SimpleNamespace(client=client,
                            logger=SimpleNamespace(log_error=lambda msg: None))
        raw = SimpleNamespace(document=SimpleNamespace(mime_type='image/gif', size=8))
        event = Event(SimpleNamespace(id=99, media=raw))
        async def dc_download(client, destination, *, message=None, entity=None):
            assert message is event.message
            Path(destination).write_bytes(b'GIF89a!!')
            return destination
        with (patch('modules.scanner_media_dc.download', side_effect=dc_download),
              patch.object(scanner, '_analyze', return_value=[('تصویر مشکوک به برهنگی', .9)])):
            await scanner._scan(b, event, 77, '3', False, 'image')
        assert client.calls == 1  # don't repeat the same 422 on the main connection
        assert scanner._STATS['77']['media_downloaded'] == 1
        assert scanner._STATS['77']['analyzed'] == 1
        assert scanner._STATS['77']['notice_sent'] == 1
        assert 'media_only_dc' in scanner._report(77)
    scanner._ENABLED['77'] = True
    asyncio.run(run())


def test_media_dc_error_diagnostic_uses_only_whitelisted_reason():
    from modules.scanner_media_dc import MediaDcUnavailable
    assert scanner._error_code(MediaDcUnavailable('server exposes no media-only DC')) == (
        'MediaDcUnavailable:no_advertised_media_dc')
    assert scanner._error_code(MediaDcUnavailable('secret-private-path')) == (
        'MediaDcUnavailable:unknown')


def test_media_dc_stage_diagnostic_only_accepts_safe_identifiers():
    from modules.scanner_media_dc import MediaDcUnavailable
    assert scanner._error_code(MediaDcUnavailable(
        'media sender is not connected:export_auth_RPCError_RPC400')) == (
        'MediaDcUnavailable:media_connection_unavailable:export_auth_RPCError_RPC400')
    assert scanner._error_code(MediaDcUnavailable(
        'media sender is not connected:connect_ConnectionError_private-token')) == (
        'MediaDcUnavailable:unknown')


def test_tcp_failure_log_cannot_echo_arbitrary_exception_text():
    from modules.scanner_media_dc import MediaDcUnavailable
    assert scanner._error_code(MediaDcUnavailable('tcp_file_dc:TimeoutError')) == (
        'MediaDcUnavailable:tcp_file_dc:TimeoutError')
    assert scanner._error_code(MediaDcUnavailable('tcp_file_dc:private/path')) == (
        'MediaDcUnavailable:unknown')
