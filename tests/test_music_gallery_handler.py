"""Offline music gallery pilot: no media download/upload and no repeats."""
import asyncio
import tempfile
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from handlers import music_gallery_handler as music
from modules import runtime_db
from modules.group_dispatch import classify_priority, LANE_COMMAND


def song(mid=9, voice=False):
    attribute = type('DocumentAttributeAudio', (), {'voice': voice})()
    document = SimpleNamespace(attributes=[attribute])
    media = SimpleNamespace(document=document)
    return SimpleNamespace(id=mid, document=document, media=media)


class Event:
    is_private = False
    def __init__(self, group, uid, text, replied=None, mid=20):
        self.chat_id, self.sender_id = group, uid
        self.message = SimpleNamespace(id=mid, reply_to_msg_id=replied.id if replied else None,
                                       edit_date=None)
        self.replied = replied
        self.replies = []
    async def get_reply_message(self):
        return self.replied
    async def reply(self, text, **kwargs):
        self.replies.append(text)


class Client:
    def __init__(self):
        self.messages = {}
        self.sent = []
        self.fail = False
        self.archive_fail = False
    async def send_file(self, target, media, **kwargs):
        if target == 'me':
            if self.archive_fail:
                raise RuntimeError('archive unavailable')
            mid = 80 + len(self.messages)
            self.messages[('me', mid)] = SimpleNamespace(
                id=mid, document=media.document, media=media)
            return SimpleNamespace(id=mid)
        if self.fail:
            error = RuntimeError('send rejected')
            error.code = 422
            raise error
        self.sent.append((target, media, kwargs))
        return SimpleNamespace(id=100)
    async def get_messages(self, chat, ids):
        return self.messages.get((chat, ids))


class MusicTests(unittest.TestCase):
    def setUp(self):
        class MessageEntityBold:
            def __init__(self, offset, length):
                self.offset, self.length = offset, length
        fake_types = types.ModuleType('splusthon.tl.types')
        fake_types.MessageEntityBold = MessageEntityBold
        self.splusthon_patch = patch.dict(sys.modules, {
            'splusthon': types.ModuleType('splusthon'),
            'splusthon.tl': types.ModuleType('splusthon.tl'),
            'splusthon.tl.types': fake_types})
        self.splusthon_patch.start()
        self.temp = tempfile.TemporaryDirectory()
        self.old_db, self.old_conn = runtime_db.DB_FILE, runtime_db._CONN
        runtime_db.DB_FILE = Path(self.temp.name) / 'pilot.sqlite3'
        runtime_db._CONN = None
        music._pending.clear()
        music._locks.clear()
        music._catalog_lock = None
        self.owner = patch.object(music, 'is_global_owner', side_effect=lambda uid: uid == 7)
        self.owner.start()
        self.bot = SimpleNamespace(client=Client())

    def tearDown(self):
        self.owner.stop()
        self.splusthon_patch.stop()
        music._pending.clear()
        music._locks.clear()
        music._catalog_lock = None
        if runtime_db._CONN is not None:
            runtime_db._CONN.close()
        runtime_db.DB_FILE, runtime_db._CONN = self.old_db, self.old_conn
        self.temp.cleanup()

    async def run_event(self, e):
        return await music.handle(self.bot, e, e.chat_id, e.sender_id, e.text)

    def event(self, group, uid, text, replied=None, mid=20):
        e = Event(group, uid, text, replied, mid)
        e.text = text
        return e

    def test_registration_selection_and_global_no_repeat(self):
        async def go():
            track = song()
            reg = self.event(11, 7, 'عربی ۱', track)
            self.assertTrue(await self.run_event(reg))
            self.assertIn('ثبت شد', reg.replies[0])
            self.assertEqual(runtime_db.kv_get(music.CATALOG, 'عربی:1')['source']['chat_id'], 'me')
            self.assertTrue(await self.run_event(self.event(11, 7, 'عربی 1', track)))
            self.assertEqual(len(self.bot.client.messages), 1)
            choose = self.event(11, 42, 'ارسال موسیقی')
            await self.run_event(choose)
            self.assertEqual(len(music.STYLES), 7)
            self.assertIn('عربی', choose.replies[0])
            await self.run_event(self.event(11, 42, 'عربی'))
            self.assertEqual(len(self.bot.client.sent), 1)
            sent_kwargs = self.bot.client.sent[0][2]
            self.assertEqual(sent_kwargs['caption'], music.MUSIC_CAPTION)
            entities = sent_kwargs['formatting_entities']
            self.assertEqual(len(entities), 1)
            self.assertEqual(type(entities[0]).__name__, 'MessageEntityBold')
            self.assertEqual(entities[0].offset, 0)
            self.assertEqual(entities[0].length,
                             len(music.MUSIC_CAPTION.encode('utf-16-le')) // 2)
            self.assertNotIn('**', sent_kwargs['caption'])
            again = self.event(22, 42, 'ارسال موسیقی')
            await self.run_event(again)
            ended = self.event(22, 42, 'عربی')
            await self.run_event(ended)
            self.assertIn('تموم شدن', ended.replies[0])
            self.assertEqual(len(self.bot.client.sent), 1)
            self.assertEqual(runtime_db.kv_get(music.SEEN, '42'), ['عربی:1'])
            other = self.event(22, 43, 'ارسال موسیقی')
            await self.run_event(other)
            await self.run_event(self.event(22, 43, 'عربی'))
            self.assertEqual(len(self.bot.client.sent), 2)
        asyncio.run(go())

    def test_reject_nonowner_voice_and_missing_reply(self):
        async def go():
            self.assertFalse(await self.run_event(self.event(11, 42, 'ترکی 1', song())))
            voice = self.event(11, 7, 'ترکی 1', song(voice=True))
            self.assertTrue(await self.run_event(voice))
            self.assertIn('نه ویس', voice.replies[0])
            self.assertIsNone(runtime_db.kv_get(music.CATALOG, 'ترکی:1'))
            self.assertFalse(await self.run_event(self.event(11, 7, 'ترکی 1')))
        asyncio.run(go())

    def test_send_failure_does_not_consume_and_archive_fallback(self):
        async def go():
            self.bot.client.archive_fail = True
            original = song(9)
            self.bot.client.messages[(11, 9)] = original
            reg = self.event(11, 7, 'رپ 1', original)
            await self.run_event(reg)
            self.assertIn('حذف نکنید', reg.replies[0])
            self.bot.client.fail = True
            await self.run_event(self.event(11, 42, 'ارسال موسیقی'))
            fail = self.event(11, 42, 'رپ')
            await self.run_event(fail)
            self.assertIn('رد کرد', fail.replies[0])
            self.assertEqual(runtime_db.kv_get(music.SEEN, '42', []), [])
            self.bot.client.fail = False
            await self.run_event(self.event(11, 42, 'ارسال موسیقی'))
            await self.run_event(self.event(11, 42, 'رپ'))
            self.assertEqual(len(self.bot.client.sent), 1)
        asyncio.run(go())

    def test_ambiguous_send_keeps_claim_so_never_repeats(self):
        async def go():
            await self.run_event(self.event(11, 7, 'عربی 1', song()))
            await self.run_event(self.event(11, 42, 'ارسال موسیقی'))
            original = self.bot.client.send_file
            async def ambiguous(target, media, **kwargs):
                if target != 'me':
                    raise TimeoutError('delivery status unknown')
                return await original(target, media, **kwargs)
            self.bot.client.send_file = ambiguous
            reply = self.event(11, 42, 'عربی')
            await self.run_event(reply)
            self.assertIn('دوباره ارسال نمی‌شود', reply.replies[0])
            self.assertEqual(runtime_db.kv_get(music.SEEN, '42'), ['عربی:1'])
        asyncio.run(go())

    def test_concurrent_selections_and_priority(self):
        async def go():
            await self.run_event(self.event(11, 7, 'کردی 1', song()))
            await self.run_event(self.event(11, 42, 'ارسال موسیقی'))
            await asyncio.gather(self.run_event(self.event(11, 42, 'کردی')),
                                 self.run_event(self.event(11, 42, 'کردی')))
            self.assertEqual(len(self.bot.client.sent), 1)
        asyncio.run(go())
        self.assertEqual(classify_priority('ارسال موسیقی', None)[1], LANE_COMMAND)


if __name__ == '__main__':
    unittest.main()


def test_style_prompt_uses_real_quote_entities_with_utf16_offsets(monkeypatch):
    import sys
    import types
    class MessageEntityBlockquote:
        def __init__(self, offset, length):
            self.offset, self.length = offset, length
    fake_spl = types.ModuleType('splusthon')
    fake_tl = types.ModuleType('splusthon.tl')
    fake_types = types.ModuleType('splusthon.tl.types')
    fake_types.MessageEntityBlockquote = MessageEntityBlockquote
    monkeypatch.setitem(sys.modules, 'splusthon', fake_spl)
    monkeypatch.setitem(sys.modules, 'splusthon.tl', fake_tl)
    monkeypatch.setitem(sys.modules, 'splusthon.tl.types', fake_types)
    event = Event(11, 42, 'ارسال موسیقی')
    seen = {}
    async def reply(text, **kwargs):
        seen['text'], seen['entities'] = text, kwargs['formatting_entities']
    event.reply = reply
    asyncio.run(music.handle(SimpleNamespace(), event, 11, 42, 'ارسال موسیقی'))
    assert len(seen['entities']) == len(music.STYLES)
    for style, entity in zip(music.STYLES, seen['entities']):
        encoded = seen['text'].encode('utf-16-le')
        assert encoded[entity.offset*2:(entity.offset+entity.length)*2].decode('utf-16-le') == style
