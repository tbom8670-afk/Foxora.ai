import asyncio
from types import SimpleNamespace

import modules.group_actions as ga


class Rights:
    def __init__(self, until_date=None, **values):
        self.until_date = until_date
        for flag in ga.BANNED_RIGHT_FLAGS:
            setattr(self, flag, bool(values.get(flag, False)))


class EditRequest:
    def __init__(self, *, peer, banned_rights):
        self.peer = peer
        self.banned_rights = banned_rights


class Client:
    def __init__(self, rights):
        self.rights = rights
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        self.rights = request.banned_rights
        return object()


class Logger:
    def __init__(self):
        self.errors = []

    def log_error(self, text):
        self.errors.append(text)


def make_actions(monkeypatch, banned):
    monkeypatch.setattr(ga.types, "ChatBannedRights", Rights, raising=False)
    monkeypatch.setattr(
        ga.functions,
        "messages",
        SimpleNamespace(EditChatDefaultBannedRightsRequest=EditRequest),
        raising=False,
    )
    start = Rights(until_date=None, **banned)
    client = Client(start)
    actions = ga.GroupActions(client, Logger())

    async def group_peer(self, _chat_id):
        return "peer"

    async def fetch(self, _chat_id, _peer):
        return client.rights, "test-fake"

    actions._group_peer = group_peer.__get__(actions, ga.GroupActions)
    actions._fetch_default_banned_rights = fetch.__get__(actions, ga.GroupActions)
    return actions, client


def _banned(**values):
    return {flag: values.get(flag, False) for flag in ga.BANNED_RIGHT_FLAGS}


def test_setting_one_permission_preserves_all_unrelated_rights(monkeypatch):
    initial = _banned(send_photos=True, send_polls=True, invite_users=True)
    actions, client = make_actions(monkeypatch, initial)
    asyncio.run(actions.set_group_settings(12, ("send_photos",), True))
    sent = client.requests[-1].banned_rights
    assert sent.send_photos is False
    assert sent.send_polls is True
    assert sent.invite_users is True
    assert sent.send_docs is False
    assert len(client.requests) == 1


def test_text_setting_updates_legacy_and_granular_flags_together(monkeypatch):
    actions, client = make_actions(monkeypatch, _banned(send_photos=True))
    asyncio.run(actions.set_group_settings(12, ("send_plain",), False))
    sent = client.requests[-1].banned_rights
    assert sent.send_messages is True
    assert sent.send_plain is True
    assert sent.send_photos is True


def test_unknown_permission_is_rejected_without_rpc(monkeypatch):
    actions, client = make_actions(monkeypatch, _banned())
    try:
        asyncio.run(actions.set_group_settings(12, ("not_a_right",), False))
    except ValueError as exc:
        assert "ناشناخته" in str(exc)
    else:
        raise AssertionError("unknown right should fail closed")
    assert not client.requests


def test_server_readback_mismatch_is_reported(monkeypatch):
    actions, client = make_actions(monkeypatch, _banned())

    async def reject_update(request):
        client.requests.append(request)
        # Simulate a server accepting the RPC envelope but not changing the flag.
        return object()

    client.__call__ = reject_update
    # Special methods resolve on the class, so use an explicit subclass patch.
    class RejectingClient(Client):
        async def __call__(self, request):
            self.requests.append(request)
            return object()

    rejecting = RejectingClient(_banned())
    actions.client = rejecting
    try:
        asyncio.run(actions.set_group_settings(12, ("change_info",), False))
    except ValueError as exc:
        assert "تأیید نکرد" in str(exc)
    else:
        raise AssertionError("failed server verification should be surfaced")
