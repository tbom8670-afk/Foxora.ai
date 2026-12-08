import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from modules import ping_command
from modules.group_dispatch import classify_priority, PRIORITY_ADMIN
from modules.outgoing_sender import DISPATCH_ACTIVE_VAR


class Event:
    def __init__(self):
        self.replies = []
        self.edits = []
        self.dispatch_state = []

    async def reply(self, text):
        self.dispatch_state.append(DISPATCH_ACTIVE_VAR.get())
        self.replies.append(text)
        await asyncio.sleep(0.01)
        async def edit(text):
            self.edits.append(text)
        return SimpleNamespace(edit=edit)


def test_owner_ping_measures_real_send_and_restores_context():
    async def run():
        event = Event()
        token = DISPATCH_ACTIVE_VAR.set(0)
        try:
            with patch.object(ping_command, 'is_global_owner', return_value=True):
                assert await ping_command.handle_ping(event, 1, 'پینگ')
            assert DISPATCH_ACTIVE_VAR.get() == 0
            assert event.dispatch_state == [False]
            assert len(event.replies) == len(event.edits) == 1
            assert 'میلی‌ثانیه' in event.edits[0]
            assert 'ICMP' in event.edits[0]
            assert int(event.edits[0].split('سروش: ')[1].split()[0]) >= 9
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
    asyncio.run(run())


def test_only_global_owner_and_only_exact_command():
    async def run():
        event = Event()
        with patch.object(ping_command, 'is_global_owner', return_value=False):
            assert await ping_command.handle_ping(event, 2, 'پینگ')
            assert not await ping_command.handle_ping(event, 2, 'پینگ ربات')
        assert event.replies == []
    asyncio.run(run())


def test_ping_admin_priority():
    assert classify_priority('پینگ')[0] == PRIORITY_ADMIN


def test_send_failure_does_not_invent_ping():
    async def run():
        class Broken:
            async def reply(self, text):
                raise RuntimeError('connection failed')
        with patch.object(ping_command, 'is_global_owner', return_value=True):
            assert await ping_command.handle_ping(Broken(), 1, 'پینگ')
    asyncio.run(run())


def test_group_handler_routes_ping_only_for_owner(monkeypatch):
    from tests.test_fast_owner_commands import Event as GroupEvent, User, _bot
    from handlers import message_handler
    async def run():
        owner = GroupEvent('پینگ', User(987654321))
        owner.message.id = 721894
        with patch.object(ping_command, 'is_global_owner', return_value=True):
            await message_handler.handle_new_message(_bot(), owner)
        assert len(owner.replies) == 2
        assert 'زمان ارسال پیام' in owner.replies[1]
        denied = GroupEvent('پینگ', User(987654322))
        denied.message.id = 721895
        with patch.object(ping_command, 'is_global_owner', return_value=False):
            await message_handler.handle_new_message(_bot(), denied)
        assert denied.replies == []
    asyncio.run(run())
