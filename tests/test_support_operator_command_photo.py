# -*- coding: utf-8 -*-
"""اپراتور پشتیبانی حق ثبت/لغو عکسِ دستور («تنظیم عکس …») را دارد.

مثل تست‌های command_photo_handler کاملاً آفلاین است؛ مالک سراسری واقعی از
``modules.owner_check`` و پشتیبانی از ``modules.support_access`` خوانده
می‌شود، پس هیچ patch برای هویت لازم نیست.
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from handlers import command_photo_handler as photos
from modules import runtime_db
from modules.owner_check import is_global_owner
from modules.support_access import SUPPORT_USER_ID

OWNER = 71881594      # global owner from config/owner.json
SUPPORT = SUPPORT_USER_ID
OTHER = 999999


class Event:
    is_private = False

    def __init__(self, chat, user, text='', photo=False, mid=10):
        self.chat_id, self.sender_id = chat, user
        self.message = SimpleNamespace(id=mid, message=text, caption=text,
                                       photo=object() if photo else None,
                                       media=None, edit_date=None)
        self.replies = []

    async def reply(self, text, **kwargs):
        self.replies.append((text, kwargs))
        return SimpleNamespace(id=len(self.replies))

    async def respond(self, text, **kwargs):
        return await self.reply(text, **kwargs)


class Client:
    def __init__(self):
        self.sent = []
        self.archive = {}

    async def send_file(self, target, media, **kwargs):
        self.sent.append((target, media, kwargs))
        if target == 'me':
            self.archive[101] = SimpleNamespace(id=101, photo=media, media=None)
            return SimpleNamespace(id=101)
        return SimpleNamespace(id=202)

    async def get_messages(self, target, ids):
        return self.archive.get(ids) if target == 'me' else None

    async def send_message(self, target, text, **kwargs):
        self.sent.append((target, None, {"text": text, **kwargs}))
        return SimpleNamespace(id=203)


class SupportCommandPhotoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_file, self.old_conn = runtime_db.DB_FILE, runtime_db._CONN
        runtime_db.DB_FILE = Path(self.tmp.name) / 'runtime.sqlite3'
        runtime_db._CONN = None
        photos._sessions.clear()
        self.bot = SimpleNamespace(
            client=Client(),
            logger=SimpleNamespace(log_error=lambda _: None))
        self.group = -1000000001234

    def tearDown(self):
        photos._sessions.clear()
        if runtime_db._CONN:
            runtime_db._CONN.close()
        runtime_db.DB_FILE, runtime_db._CONN = self.old_file, self.old_conn
        self.tmp.cleanup()

    def _support_setup(self, command='فعال سازی'):
        start = Event(self.group, SUPPORT, f'تنظیم عکس {command}')
        ok = asyncio.run(photos.handle_setup(
            self.bot, start, self.group, SUPPORT, start.message.message))
        return ok, start

    def test_support_operator_can_register_command_photo(self):
        ok, start = self._support_setup()
        self.assertTrue(ok)
        self.assertEqual(len(start.replies), 1)
        self.assertTrue(start.replies[0][0].startswith('🖼'))
        self.assertTrue(photos.is_awaiting(1234, SUPPORT))
        image = Event(self.group, SUPPORT, 'ignored caption', photo=True, mid=55)
        self.assertTrue(asyncio.run(photos.handle_setup(
            self.bot, image, self.group, SUPPORT, image.message.message)))
        self.assertEqual(photos.photo_for('فعال سازی')['source'],
                         {'chat_id': 'me', 'message_id': 101})
        # لغو هم توسط خود اپراتور
        cancel = Event(self.group, SUPPORT, 'لغو عکس فعال سازی')
        self.assertTrue(asyncio.run(photos.handle_setup(
            self.bot, cancel, self.group, SUPPORT, cancel.message.message)))
        self.assertIsNone(photos.photo_for('فعال سازی'))

    def test_support_session_is_separate_from_owner(self):
        self.assertTrue(is_global_owner(OWNER))
        ok, _ = self._support_setup('قوانین')
        self.assertTrue(ok)
        owner_start = Event(self.group, OWNER, 'تنظیم عکس بازی')
        self.assertTrue(asyncio.run(photos.handle_setup(
            self.bot, owner_start, self.group, OWNER,
            owner_start.message.message)))
        # هر دو نشست هم‌زمان در یک گروه فعال‌اند ولی قاطی نمی‌شوند.
        self.assertTrue(photos.is_awaiting(1234, SUPPORT))
        self.assertTrue(photos.is_awaiting(1234, OWNER))
        owner_image = Event(self.group, OWNER, '', photo=True, mid=66)
        self.assertTrue(asyncio.run(photos.handle_setup(
            self.bot, owner_image, self.group, OWNER,
            owner_image.message.message)))
        self.assertEqual(photos.photo_for('بازی')['source'],
                         {'chat_id': 'me', 'message_id': 101})
        self.assertIsNone(photos.photo_for('قوانین'))
        support_image = Event(self.group, SUPPORT, '', photo=True, mid=77)
        self.assertTrue(asyncio.run(photos.handle_setup(
            self.bot, support_image, self.group, SUPPORT,
            support_image.message.message)))
        self.assertEqual(photos.photo_for('قوانین')['source'],
                         {'chat_id': 'me', 'message_id': 101})

    def test_ordinary_user_cannot_register(self):
        start = Event(self.group, OTHER, 'تنظیم عکس فعال سازی')
        self.assertFalse(asyncio.run(photos.handle_setup(
            self.bot, start, self.group, OTHER, start.message.message)))
        self.assertEqual(start.replies, [])
        self.assertFalse(photos.is_awaiting(1234, OTHER))

    def test_support_cancel_word_only_with_pending_session(self):
        # «لغو تنظیم عکس» بدون نشستِ در جریان، برای اپراتور هم مصرف نمی‌شود.
        cancel = Event(self.group, SUPPORT, 'لغو تنظیم عکس')
        self.assertFalse(asyncio.run(photos.handle_setup(
            self.bot, cancel, self.group, SUPPORT, cancel.message.message)))
        ok, _ = self._support_setup()
        self.assertTrue(ok)
        cancel2 = Event(self.group, SUPPORT, 'لغو تنظیم عکس')
        self.assertTrue(asyncio.run(photos.handle_setup(
            self.bot, cancel2, self.group, SUPPORT, cancel2.message.message)))
        self.assertFalse(photos.is_awaiting(1234, SUPPORT))


if __name__ == '__main__':
    unittest.main()
