import asyncio
from types import SimpleNamespace

import modules.group_actions as ga


class Full:
    about = "initial"
    participants_hidden = False
    available_reactions = None
    exported_invite = SimpleNamespace(link="https://splus.ir/joingroup/current", revoked=False)


class SetAbout:
    def __init__(self, *, peer, about):
        self.peer, self.about = peer, about


class HideMembers:
    def __init__(self, *, channel, enabled):
        self.channel, self.enabled = channel, enabled


class SetReactions:
    def __init__(self, *, peer, available_reactions):
        self.peer, self.available_reactions = peer, available_reactions


class ExportInvite:
    def __init__(self, *, peer, legacy_revoke_permanent=None):
        self.peer, self.legacy_revoke_permanent = peer, legacy_revoke_permanent


class ChatReactionsAll:
    pass


class ChatReactionsNone:
    pass


class Client:
    def __init__(self, full):
        self.full = full
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        if isinstance(request, SetAbout):
            self.full.about = request.about
        elif isinstance(request, HideMembers):
            self.full.participants_hidden = request.enabled
        elif isinstance(request, SetReactions):
            self.full.available_reactions = request.available_reactions
        elif isinstance(request, ExportInvite):
            return SimpleNamespace(link="https://splus.ir/joingroup/new")
        return object()


class Logger:
    def log_error(self, text):
        pass


def setup(monkeypatch):
    full = Full()
    client = Client(full)
    actions = ga.GroupActions(client, Logger())
    peer = SimpleNamespace(channel_id=101, access_hash=55)
    channel = object()

    async def get_peer(self, _chat_id):
        return peer

    async def fetch_full(self, _chat_id, _peer=None):
        return peer, channel, SimpleNamespace(id=101), full

    actions._group_peer = get_peer.__get__(actions, ga.GroupActions)
    actions._fetch_group_panel_info = fetch_full.__get__(actions, ga.GroupActions)
    monkeypatch.setattr(ga.functions, "messages", SimpleNamespace(
        EditChatAboutRequest=SetAbout,
        SetChatAvailableReactionsRequest=SetReactions,
        ExportChatInviteRequest=ExportInvite,
    ), raising=False)
    monkeypatch.setattr(ga.functions, "channels", SimpleNamespace(
        ToggleParticipantsHiddenRequest=HideMembers,
    ), raising=False)
    monkeypatch.setattr(ga.types, "ChatReactionsAll", ChatReactionsAll, raising=False)
    monkeypatch.setattr(ga.types, "ChatReactionsNone", ChatReactionsNone, raising=False)
    return actions, client, full


def test_change_description_sends_and_verifies_about(monkeypatch):
    actions, client, full = setup(monkeypatch)
    assert asyncio.run(actions.change_description(123, "New bio"))
    assert full.about == "New bio"
    assert isinstance(client.requests[-1], SetAbout)


def test_participant_visibility_sends_hidden_semantics(monkeypatch):
    actions, client, full = setup(monkeypatch)
    assert asyncio.run(actions.set_participants_hidden(123, True))
    assert full.participants_hidden is True
    assert client.requests[-1].enabled is True
    assert asyncio.run(actions.set_participants_hidden(123, False))
    assert full.participants_hidden is False


def test_reactions_switch_all_and_none(monkeypatch):
    actions, client, full = setup(monkeypatch)
    assert asyncio.run(actions.set_group_reactions(123, True))
    assert isinstance(full.available_reactions, ChatReactionsAll)
    assert asyncio.run(actions.set_group_reactions(123, False))
    assert isinstance(full.available_reactions, ChatReactionsNone)


def test_get_current_invite_is_read_only(monkeypatch):
    actions, client, _full = setup(monkeypatch)
    link = asyncio.run(actions.get_group_invite_link(123))
    assert link == "https://splus.ir/joingroup/current"
    assert client.requests == []


def test_create_new_invite_replaces_old_primary(monkeypatch):
    actions, client, _full = setup(monkeypatch)
    link = asyncio.run(actions.create_or_replace_invite_link(123))
    assert link == "https://splus.ir/joingroup/new"
    request = client.requests[-1]
    assert isinstance(request, ExportInvite)
    assert request.legacy_revoke_permanent is True
