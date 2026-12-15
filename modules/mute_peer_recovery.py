"""Recover genuine mute-target peers when numeric GetUsers lookup returns 404.

Only the current channel's restricted list is read, at most once per cleanup.
No all-members/Recent scan, raw access-hash guesses or session replacement.
The filtered snapshot is finished BEFORE any mutation that depends on it:
releasing users while paging the same restricted list would shift offsets.
"""
from __future__ import annotations

import asyncio

from splusthon import utils
from splusthon.tl import functions, types

PAGE_SIZE = 200
MAX_PAGES = 60
PAGE_TIMEOUT = 6
RECOVERY_TIMEOUT = 18


class RestrictedPeerRecoveryError(ValueError):
    pass


class MutedUserPeerUnavailable(ValueError):
    pass


def validated(peer, uid):
    if not isinstance(peer, (types.InputPeerUser, types.InputUser)):
        raise ValueError('release target is not an input user')
    if type(peer.user_id) is not int or peer.user_id != uid:
        raise ValueError('release target identity mismatch')
    return peer


def not_found(error):
    # Recover only the observed missing-entity case, not permissions, timeout,
    # authentication or FloodWait. Never turn an auth failure into a retry loop.
    return (getattr(error, 'code', None) == 404
            or type(error).__name__ == 'NotFoundError')


def row_user_id(row):
    uid = getattr(row, 'user_id', None)
    if uid is None:
        peer = getattr(row, 'peer', None)
        if isinstance(peer, types.PeerUser):
            uid = peer.user_id
    if type(uid) is not int or uid <= 0:
        raise RestrictedPeerRecoveryError('invalid restricted participant identity')
    return uid


async def restricted_snapshot(client, channel, wanted):
    """Return only wanted IDs with matching row + full server User evidence."""
    channel = utils.get_input_channel(channel)
    peers = {}
    seen = set()
    offset = 0
    for _ in range(MAX_PAGES):
        response = await asyncio.wait_for(client(functions.channels.GetParticipantsRequest(
            channel=channel, filter=types.ChannelParticipantsBanned(''),
            offset=offset, limit=PAGE_SIZE, hash=0)), PAGE_TIMEOUT)
        rows = getattr(response, 'participants', None)
        users = getattr(response, 'users', None)
        count = getattr(response, 'count', None)
        if (not isinstance(rows, (list, tuple)) or len(rows) > PAGE_SIZE
                or not isinstance(users, (list, tuple)) or type(count) is not int
                or count < offset + len(rows)):
            raise RestrictedPeerRecoveryError('invalid restricted snapshot page')
        if not rows:
            if offset < count:
                raise RestrictedPeerRecoveryError('empty restricted page before end')
            return peers
        by_id = {}
        for user in users:
            if isinstance(user, types.User) and type(user.id) is int:
                # Duplicate/conflicting user objects are not identity evidence.
                if user.id in by_id:
                    raise RestrictedPeerRecoveryError('duplicate user entity')
                by_id[user.id] = user
        for row in rows:
            uid = row_user_id(row)
            if uid in seen:
                raise RestrictedPeerRecoveryError('repeated restricted page/participant')
            seen.add(uid)
            user = by_id.get(uid)
            if uid not in wanted or user is None:
                continue
            try:
                # check_hash=True is the default: no hash=0 guess and no
                # general-purpose use of a min User's profile-photo hash.
                peers[uid] = validated(utils.get_input_peer(user, allow_self=False), uid)
            except (ValueError, TypeError):
                continue
        offset += len(rows)
        if wanted.issubset(peers) or offset >= count:
            return peers
        # A short page is not an end marker if server count says more exist.
    raise RestrictedPeerRecoveryError('restricted snapshot page bound exceeded')


class Resolver:
    def __init__(self, client, channel, wanted, on_recovery_error=None):
        self.client, self.channel = client, channel
        self.wanted = set(wanted)
        self.peers = {}
        self.numeric_unavailable = False
        self.attempted = False
        self.on_recovery_error = on_recovery_error

    @property
    def extra_timeout(self):
        return 0 if self.attempted else RECOVERY_TIMEOUT

    async def cached(self, uid):
        # After the first 404, do not repeat GetUsers for hundreds of targets.
        # These two APIs are cache-only and cannot perform a server user read.
        cache = getattr(self.client, '_mb_entity_cache', None)
        if cache is not None:
            try:
                entry = cache.get(uid)
                return validated(entry._as_input_peer(), uid)
            except (ValueError, TypeError, AttributeError, KeyError):
                pass
        session = getattr(self.client, 'session', None)
        getter = getattr(session, 'get_input_entity', None)
        if callable(getter):
            try:
                peer = await utils.maybe_async(getter(types.PeerUser(uid)))
                return validated(peer, uid)
            except (ValueError, TypeError, AttributeError, KeyError):
                pass
        return None

    async def resolve(self, uid):
        if uid in self.peers:
            return validated(self.peers[uid], uid)
        if self.numeric_unavailable:
            cached = await self.cached(uid)
            if cached is not None:
                return cached
            raise MutedUserPeerUnavailable('not present in current restricted snapshot/cache')
        try:
            return validated(await self.client.get_input_entity(types.PeerUser(uid)), uid)
        except Exception as error:
            if not not_found(error):
                raise
            self.numeric_unavailable = True
            self.attempted = True
            try:
                # One narrowly scoped recovery, with an independent overall
                # deadline. Discard partial snapshots after failure/cancellation.
                recovered = await asyncio.wait_for(restricted_snapshot(
                    self.client, self.channel, self.wanted), RECOVERY_TIMEOUT)
                self.peers = recovered
            except Exception as recovery_error:
                if self.on_recovery_error is not None:
                    self.on_recovery_error('recover_restricted', recovery_error)
                if ('flood' in type(recovery_error).__name__.lower()
                        or hasattr(recovery_error, 'seconds')):
                    raise recovery_error
                raise error
            if uid not in self.peers:
                raise MutedUserPeerUnavailable('target absent or lacks usable server user entity') from None
            return validated(self.peers[uid], uid)

    def completed(self, uid):
        self.wanted.discard(uid)
        self.peers.pop(uid, None)
