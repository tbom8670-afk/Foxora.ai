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


def test_animated_gif_samples_only_three_frames(tmp_path):
    from PIL import Image
    gif = tmp_path / 'tiny.gif'
    frames = [Image.new('RGB', (24, 24), (i*30, 0, 0)) for i in range(8)]
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=50, loop=0)
    paths = scanner._frames(str(gif), 'image', str(tmp_path))
    assert len(paths) == 3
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
