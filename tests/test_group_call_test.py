"""No-network owner-only meet/audio tests; no real group call is created."""
import asyncio
import sys
import types
from types import SimpleNamespace
from unittest.mock import patch

from handlers import group_call_test as call


class Logger:
    def __init__(self):
        self.errors = []
    def log_error(self, message):
        self.errors.append(message)


class Request:
    def __init__(self, **kwargs):
        self.params = kwargs


class FakeClient:
    def __init__(self):
        self.rpcs = []
        self.archived = SimpleNamespace(id=84, document=SimpleNamespace(
            mime_type='audio/mpeg', size=100), media=SimpleNamespace(
                document=SimpleNamespace(mime_type='audio/mpeg', size=100)))
    async def __call__(self, request):
        self.rpcs.append(request)
        if isinstance(request, Create):
            return SimpleNamespace(slug='abc-def-ghi')
        if isinstance(request, Resolve):
            return SimpleNamespace(conference=SimpleNamespace(id=31, access_hash=91))
        if isinstance(request, Join):
            return SimpleNamespace(updates=[SimpleNamespace(unrelated=True),
                Connection(url='wss://example.invalid', token='test-token')])
        raise AssertionError('unexpected RPC')
    async def send_file(self, where, media):
        assert where == 'me'
        return SimpleNamespace(id=84)
    async def get_messages(self, where, ids):
        assert (where, ids) == ('me', 84)
        return self.archived
    async def download_media(self, message, file):
        with open(file, 'wb') as out:
            out.write(b'fake-audio-for-offline-test')
        return file


class Create(Request): pass
class Resolve(Request): pass
class Join(Request): pass
class Leave(Request): pass
class InputCall(Request): pass
class Connection:
    def __init__(self, **kwargs): self.__dict__.update(kwargs)


def fake_splusthon():
    root = types.ModuleType('splusthon')
    root.types = SimpleNamespace(InputConferenceCall=InputCall,
                                 UpdateConferenceCallConnection=Connection)
    tl = types.ModuleType('splusthon.tl')
    tl.functions = SimpleNamespace(conference=SimpleNamespace(
        CreateConferenceCallRequest=Create,
        ResolveConferenceCallRequest=Resolve,
        JoinConferenceCallRequest=Join,
        LeaveConferenceCallRequest=Leave))
    return {'splusthon': root, 'splusthon.tl': tl}


class Event:
    def __init__(self, reply_message=None):
        self.replies = []
        self.reply_message = reply_message
        self.is_private = False
        self.message = SimpleNamespace(edit_date=None)
    async def reply(self, text):
        self.replies.append(text)
    async def get_reply_message(self):
        return self.reply_message


def _run(coro):
    stored = {}
    def put(namespace, key, value): stored[(namespace, str(key))] = value
    def get(namespace, key, default=None): return stored.get((namespace, str(key)), default)
    with (patch.dict(sys.modules, fake_splusthon()),
          patch.object(call.runtime_db, 'kv_set', side_effect=put),
          patch.object(call.runtime_db, 'kv_get', side_effect=get),
          patch.object(call, 'is_global_owner', side_effect=lambda uid: uid == 1)):
        return asyncio.run(coro(stored))


def test_create_meet_link_owner_only_and_no_group_rpc():
    async def scenario(stored):
        client = FakeClient()
        bot = SimpleNamespace(client=client, logger=Logger())
        denied = Event()
        assert await call.handle(bot, denied, 77, 2, call.CREATE)
        assert not client.rpcs
        assert 'فقط برای مالک سراسری' in denied.replies[0]
        event = Event()
        assert await call.handle(bot, event, 77, 1, call.CREATE)
        assert event.replies == ['🔊 لینک کال آزمایشی:\nhttps://splus.ir/meet/abc-def-ghi']
        assert client.rpcs[0].params == {'version': '1.0.0', 'name': 'Foxora test call'}
        assert stored[(call.CALLS_NS, '77')] == {'slug': 'abc-def-ghi'}
    _run(scenario)


def test_music_requires_reply_audio_and_archives_with_bot_account():
    async def scenario(stored):
        client = FakeClient()
        bot = SimpleNamespace(client=client, logger=Logger())
        bad = Event(SimpleNamespace(document=SimpleNamespace(mime_type='image/png', size=1)))
        assert await call.handle(bot, bad, 77, 1, call.SET_MUSIC)
        assert 'روی فایل صوتی' in bad.replies[0]
        reply = client.archived
        good = Event(reply)
        assert await call.handle(bot, good, 77, 1, call.SET_MUSIC)
        assert good.replies == ['✅ موسیقی کال ثبت شد.']
        assert stored[(call.MUSIC_NS, call.MUSIC_KEY)] == {'chat_id': 'me', 'message_id': 84}
    _run(scenario)


def test_play_requires_dependencies_and_does_not_claim_success():
    async def scenario(stored):
        client = FakeClient()
        bot = SimpleNamespace(client=client, logger=Logger())
        stored[(call.CALLS_NS, '77')] = {'slug': 'abc-def-ghi'}
        stored[(call.MUSIC_NS, call.MUSIC_KEY)] = {'chat_id': 'me', 'message_id': 84}
        event = Event()
        with patch.object(call.shutil, 'which', return_value=None):
            assert await call.handle(bot, event, 77, 1, call.PLAY)
        assert event.replies == ['❌ پخش انجام نشد؛ ffmpeg روی دستگاه ربات نصب نیست.']
        assert not client.rpcs
    _run(scenario)


def test_join_extracts_livekit_update_from_separate_updates():
    async def scenario(stored):
        bot = SimpleNamespace(client=FakeClient())
        conference, url, token = await call._join(bot, 'abc-def-ghi')
        assert conference.params == {'id': 31, 'access_hash': 91}
        assert (url, token) == ('wss://example.invalid', 'test-token')
        assert bot.client.rpcs[1].params['version'] == '1.0.0'
    _run(scenario)


def test_play_starts_only_after_audio_track_and_keeps_song_out_of_git(tmp_path):
    class Session:
        def __init__(self): self._play_task = None
        async def connect(self, url, token):
            assert url.startswith('wss://') and token == 'test-token'
        async def play(self, file):
            self._play_task = asyncio.create_task(asyncio.sleep(60))
        async def disconnect(self):
            if self._play_task:
                self._play_task.cancel()
                try: await self._play_task
                except asyncio.CancelledError: pass
    async def scenario(stored):
        stored[(call.CALLS_NS, '77')] = {'slug': 'abc-def-ghi'}
        stored[(call.MUSIC_NS, call.MUSIC_KEY)] = {'chat_id': 'me', 'message_id': 84}
        bot = SimpleNamespace(client=FakeClient(), logger=Logger())
        event = Event()
        root = types.ModuleType('spluslib')
        audio = types.ModuleType('spluslib.call_audio')
        audio.CallAudioSession = Session
        with (patch.dict(sys.modules, {'spluslib': root, 'spluslib.call_audio': audio}),
              patch.object(call.shutil, 'which', return_value='/bin/ffmpeg'),
              patch.object(call, 'runtime_config_file', return_value=tmp_path / 'call_audio.tmp')):
            assert await call.handle(bot, event, 77, 1, call.PLAY)
        assert event.replies == ['▶️ پخش موسیقی داخل کال آغاز شد.']
        assert call._session is not None
        await call._session.disconnect()
        call._session = None
        call._session_group = None
    _run(scenario)


def test_dispatch_and_source_integration_order():
    import inspect
    from modules.group_dispatch import classify_priority, PRIORITY_ADMIN
    from handlers import message_handler
    for cmd in call.COMMANDS:
        assert classify_priority(cmd)[0] == PRIORITY_ADMIN
    src = inspect.getsource(message_handler.handle_new_message)
    assert src.index('command_photo_token = bind_overlay(overlay)') < src.index('group_call_test.handle(')
