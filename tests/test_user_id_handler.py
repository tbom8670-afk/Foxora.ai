import asyncio
from types import SimpleNamespace
from unittest import TestCase

from handlers.user_id_handler import handle


class UserIdHandlerTests(TestCase):
    def run_event(self, text, sender_id=123456, *, outgoing=False, bot_id=999, sender=None):
        replies = []
        class Event:
            message = SimpleNamespace(message=text)
            out = outgoing
            async def reply(self, text):
                replies.append(text)
            async def get_sender(self):
                return sender
        event = Event()
        event.sender_id = sender_id
        result = asyncio.run(handle(event, bot_id))
        return result, replies

    def test_public_and_whitespace(self):
        for text in ("شناسه ربات", "  شناسه   ربات  "):
            handled, replies = self.run_event(text)
            self.assertTrue(handled)
            self.assertEqual(replies, ["شناسه عددی شما: 123456"])

    def test_other_messages_are_not_consumed(self):
        self.assertEqual(self.run_event("شناسه ربات چیست"), (False, []))

    def test_self_and_outgoing_are_ignored(self):
        self.assertEqual(self.run_event("شناسه ربات", outgoing=True), (True, []))
        self.assertEqual(self.run_event("شناسه ربات", sender_id=999), (True, []))

    def test_fallback_and_unknown(self):
        self.assertEqual(self.run_event("شناسه ربات", sender_id=None, sender=SimpleNamespace(id=42)),
                         (True, ["شناسه عددی شما: 42"]))
        for identity in (None, -123, "unknown", True):
            handled, replies = self.run_event("شناسه ربات", sender_id=identity)
            self.assertTrue(handled)
            self.assertEqual(replies, ["❌ شناسه عددی شما قابل دریافت نیست."])
