"""پشتیبانی (شناسهٔ ثابت SUPPORT_USER_ID) حالا هم‌مالکِ دوم است و همهٔ
دستورها مثل مالک اصلی برایش باز است؛ اینجا رفتارِ اطلاع‌رسانی/تبلیغات و
جداییِ نشست آن از نشست مالک اصلی چک می‌شود.
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from handlers import broadcast_handler as bh
from handlers import private_ads_handler as ads
from modules import broadcast_state
from modules.support_access import SUPPORT_USER_ID
from modules.support_operator import (
    broadcast_state_key,
    is_owner_or_support_operator,
    is_support_operator,
)

OWNER_ID = 68074059


class FakeLogger:
    def __init__(self):
        self.lines = []

    def log_info(self, message):
        self.lines.append(("INFO", str(message)))

    def log_error(self, message):
        self.lines.append(("ERROR", str(message)))


class FakeClient:
    def __init__(self, dialogs=()):
        self._dialogs = list(dialogs)
        self.sent = []

    async def iter_dialogs(self):
        for dialog in self._dialogs:
            yield dialog

    async def send_message(self, target, text, formatting_entities=None):
        self.sent.append((getattr(target, "id", target), text))
        return SimpleNamespace(id=7000 + len(self.sent))

    async def send_file(self, target, photo, caption=None, formatting_entities=None):
        self.sent.append((getattr(target, "id", target), caption))
        return SimpleNamespace(id=7000 + len(self.sent))


def _dialog(user_id):
    entity = SimpleNamespace(id=user_id, bot=False, deleted=False, username=f"u{user_id}")
    return SimpleNamespace(is_user=True, is_group=False, id=user_id, entity=entity)


class FakeEvent:
    def __init__(self, text, user_id):
        self.message = SimpleNamespace(message=text, entities=[], id=100,
                                       photo=None, media=None)
        self.chat_id = user_id
        self.is_private = True
        self.out = False
        self.replies = []

    async def reply(self, text, formatting_entities=None):
        self.replies.append(text)
        return SimpleNamespace(id=900 + len(self.replies))


def _bot(dialogs=()):
    return SimpleNamespace(client=FakeClient(dialogs), logger=FakeLogger(),
                           bot_account_id=999)


def test_permission_matrix():
    assert is_support_operator(SUPPORT_USER_ID) is True
    assert is_owner_or_support_operator(SUPPORT_USER_ID) is True
    assert is_support_operator(12345) is False
    # یوزرنیم هرگز ملاک نیست
    assert is_support_operator(SimpleNamespace(id=12345, username="support_fox")) is False


def test_support_session_key_is_isolated_from_owner():
    assert broadcast_state_key(SUPPORT_USER_ID) == f"support:{SUPPORT_USER_ID}"
    assert broadcast_state_key(SUPPORT_USER_ID) != broadcast_state_key(OWNER_ID)


def test_support_can_run_broadcast_workflow():
    bot = _bot()
    event = FakeEvent("اطلاع رسانی", SUPPORT_USER_ID)
    assert asyncio.run(
        bh.handle_private_broadcast(bot, event, SUPPORT_USER_ID, "اطلاع رسانی")
    ) is True
    assert event.replies[-1] == bh.PROMPT
    assert broadcast_state.get(f"support:{SUPPORT_USER_ID}") is not None
    assert broadcast_state.get(SUPPORT_USER_ID) is None
    broadcast_state.clear(f"support:{SUPPORT_USER_ID}")


def test_support_can_run_ads_workflow_and_is_not_a_recipient():
    bot = _bot([_dialog(11), _dialog(SUPPORT_USER_ID)])
    event = FakeEvent("ارسال تبلیغات", SUPPORT_USER_ID)
    assert asyncio.run(
        ads.handle_private_ads(bot, event, SUPPORT_USER_ID, "ارسال تبلیغات")
    ) is True
    assert event.replies[-1] == ads.PROMPT
    body = FakeEvent("تخفیف ویژه", SUPPORT_USER_ID)
    assert asyncio.run(
        ads.handle_private_ads(bot, body, SUPPORT_USER_ID, "تخفیف ویژه")
    ) is True
    assert "مخاطبان پیوی: 1" in body.replies[-1]
    broadcast_state.clear(ads._state_key(SUPPORT_USER_ID))


def test_ordinary_user_still_gets_nothing():
    # مسیر پیوی: هندلر تبلیغات خودش گیت دارد؛ مسیر گروهی هم گیت دارد.
    bot = _bot([_dialog(11)])
    event = FakeEvent("ارسال تبلیغات", 12345)
    assert asyncio.run(ads.handle_private_ads(bot, event, 12345, "ارسال تبلیغات")) is False
    assert event.replies == []
    assert asyncio.run(
        ads.handle_group_ads(bot, event, 12345, "ارسال تبلیغات")
    ) is False
    assert event.replies == []
    # گیت اصلی مسیر پیوی/گروهی اطلاع‌رسانی در core است و فقط این دو شناسه را می‌پذیرد.
    assert is_owner_or_support_operator(12345, owner_check=lambda u: u == OWNER_ID) is False
    assert is_owner_or_support_operator(SUPPORT_USER_ID, owner_check=lambda u: u == OWNER_ID) is True
