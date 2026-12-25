# -*- coding: utf-8 -*-
"""پشتیبانی = مالک سراسری دوم: احراز، کلید نشست و مسیرِ گزارش‌ها به پیوی خودش.

کاملاً آفلاین و قطعی: ``get_owner`` و فایلهای نشانیِ peer در طولِ تست
patch می‌شوند تا نتیجه به محیطِ اجرا (فایلهای runtime باقی‌مانده یا
جابجایی موقتِ owner.json توسط تستهای دیگر) وابسته نباشد.
"""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules import admin_tools, owner_check, owner_private, support_operator
from modules.support_access import SUPPORT_USER_ID

OWNER_ID = 71881594
SUPPORT = SUPPORT_USER_ID

# تابعِ واقعیِ admin_tools.is_global_owner را «قبل از» تستهایی که آن را در
# زمانِ import با لامبد جابجا می‌کنند (مثل test_admin_leave) ثبت می‌کنیم تا
# تستِ پاریته مستقل از ترتیبِ اجرا، پیاده‌سازیِ واقعی را بسنجد.
_PRISTINE_ADMIN_IS_GLOBAL_OWNER = admin_tools.is_global_owner
_PRISTINE_ADMIN_GET_GLOBAL_OWNER_ID = admin_tools.get_global_owner_id


class Client:
    def __init__(self):
        self.sent = []

    async def send_message(self, target, text, **kwargs):
        self.sent.append((target, text))
        return SimpleNamespace(id=500 + len(self.sent))


class SupportCoOwnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._originals = (
            owner_private.get_owner, owner_private.PEER_FILE,
            owner_private.SUPPORT_PEER_FILE)
        self._original_oc = owner_check.get_owner
        # اگر تستِ دیگری admin_tools.is_global_owner را جابجا کرده باشد،
        # پیاده‌سازیِ واقعی برای این تست برمی‌گردد.
        self._original_admin_igo = admin_tools.is_global_owner
        self._original_ggo = admin_tools.get_global_owner_id
        admin_tools.is_global_owner = _PRISTINE_ADMIN_IS_GLOBAL_OWNER
        admin_tools.get_global_owner_id = _PRISTINE_ADMIN_GET_GLOBAL_OWNER_ID

        def _fixed_owner():
            return {"user_id": OWNER_ID, "username": None}

        owner_check.get_owner = _fixed_owner
        owner_private.get_owner = _fixed_owner
        owner_private.PEER_FILE = Path(self.tmp.name) / "owner_peer.json"
        owner_private.SUPPORT_PEER_FILE = Path(self.tmp.name) / "support_peer.json"
        owner_private._PEER_CACHE.clear()
        owner_private._SUPPORT_PEER_CACHE.clear()
        owner_private._PERSISTED_ACCESS_HASH.clear()
        owner_private._SUPPORT_PERSISTED_ACCESS_HASH.clear()

    def tearDown(self):
        # پاکسازیِ کاملِ state جهانی تا هیچ نشتی به تستهای بعدی نرسد.
        owner_private._PEER_CACHE.clear()
        owner_private._SUPPORT_PEER_CACHE.clear()
        owner_private._PERSISTED_ACCESS_HASH.clear()
        owner_private._SUPPORT_PERSISTED_ACCESS_HASH.clear()
        owner_private.get_owner, owner_private.PEER_FILE = self._originals[0], self._originals[1]
        owner_private.SUPPORT_PEER_FILE = self._originals[2]
        owner_check.get_owner = self._original_oc
        admin_tools.is_global_owner = self._original_admin_igo
        admin_tools.get_global_owner_id = self._original_ggo
        self.tmp.cleanup()

    # ---------------- احرازِ هم‌مالکی ----------------
    def test_support_is_second_global_owner(self):
        self.assertTrue(owner_check.is_global_owner(SUPPORT))
        self.assertTrue(owner_check.is_global_owner(str(SUPPORT)))
        self.assertTrue(owner_check.is_global_owner(SimpleNamespace(id=SUPPORT)))
        self.assertTrue(admin_tools.is_global_owner(SUPPORT))
        self.assertTrue(owner_check.is_global_owner(OWNER_ID))
        self.assertFalse(owner_check.is_global_owner(123456789))
        self.assertFalse(admin_tools.is_global_owner(123456789))
        self.assertFalse(owner_check.is_global_owner(None))
        ids = owner_check.get_owner_ids()
        self.assertIn(OWNER_ID, ids)
        self.assertIn(SUPPORT, ids)

    def test_owner_parity_helpers_and_session_key(self):
        self.assertTrue(support_operator.is_owner_or_support_operator(SUPPORT))
        self.assertEqual(support_operator.broadcast_state_key(SUPPORT),
                         f"support:{SUPPORT}")
        self.assertEqual(support_operator.broadcast_state_key(OWNER_ID), OWNER_ID)

    # ---------------- نشانیِ خصوصیِ پشتیبانی ----------------
    def test_support_peer_capture_and_report_peers(self):
        sender = SimpleNamespace(id=SUPPORT, access_hash=4242)
        event = SimpleNamespace(input_sender=SimpleNamespace(
            user_id=SUPPORT, access_hash=4242))
        owner_flag = asyncio.run(owner_private.remember_owner_peer(
            None, event=event, sender=sender, logger=None))
        self.assertFalse(owner_flag)  # پرچمِ برگشتی فقط مالک اصلی است
        peer = asyncio.run(owner_private.resolve_private_support_peer(
            Client(), context="TEST"))
        self.assertEqual(getattr(peer, "user_id", None), SUPPORT)

        owner_sender = SimpleNamespace(id=OWNER_ID, access_hash=99)
        owner_event = SimpleNamespace(input_sender=SimpleNamespace(
            user_id=OWNER_ID, access_hash=99))
        self.assertTrue(asyncio.run(owner_private.remember_owner_peer(
            None, event=owner_event, sender=owner_sender, logger=None)))
        peers = asyncio.run(owner_private.resolve_report_peers(
            Client(), context="TEST"))
        self.assertEqual([getattr(item, "user_id", None) for item in peers],
                         [OWNER_ID, SUPPORT])

    def test_report_copy_to_support_is_best_effort(self):
        client = Client()
        # بدون نشانیِ ذخیره‌شده، بهترین‌تلاش False می‌دهد و استثنا نمی‌دهد
        self.assertFalse(asyncio.run(owner_private.send_report_to_support(
            client, "سلام", context="TEST")))
        self.assertEqual(client.sent, [])
        sender = SimpleNamespace(id=SUPPORT, access_hash=7)
        event = SimpleNamespace(input_sender=SimpleNamespace(
            user_id=SUPPORT, access_hash=7))
        asyncio.run(owner_private.remember_owner_peer(
            None, event=event, sender=sender, logger=None))
        self.assertTrue(asyncio.run(owner_private.send_report_to_support(
            client, "گزارش تست", context="TEST")))
        self.assertEqual(len(client.sent), 1)
        self.assertEqual(getattr(client.sent[0][0], "user_id", None), SUPPORT)

    def test_owner_report_peers_raise_for_unresolved_owner(self):
        # مالک اصلی resolve نشود → مثل قبل OwnerPrivateResolveError
        with self.assertRaises(owner_private.OwnerPrivateResolveError):
            asyncio.run(owner_private.resolve_report_peers(
                Client(), context="TEST"))


if __name__ == "__main__":
    unittest.main()
