"""Read-only, bounded connection/auth checks; never log request or session data."""
from __future__ import annotations

import asyncio
import time

_AUTH_NAMES = frozenset({
    "AuthKeyUnregisteredError", "AuthKeyInvalidError", "AuthKeyPermEmptyError",
    "UserDeactivatedError", "UserDeactivatedBanError", "SessionRevokedError",
    "SessionExpiredError", "UnauthorizedError", "FatalAuthError",
})


class FatalAuthError(RuntimeError):
    """An explicit authentication rejection; a 404/timeout is never this."""


class IdentityUnavailable(ConnectionError):
    """No verified self identity yet; this does not declare the session revoked."""


def is_permanent_auth_error(error):
    if error is None:
        return False
    names = {cls.__name__ for cls in type(error).__mro__}
    if names.intersection(_AUTH_NAMES):
        return True
    # A missing peer or transport auth-key cache entry is not revocation.
    if getattr(error, "code", None) == 404 or "NotFoundError" in names or "AuthKeyNotFound" in names:
        return False
    text = str(error).lower()
    return any(token in text for token in (
        "auth_key_unregistered", "authkeyunregistered",
        "not registered in the system", "session_revoked", "session_expired",
    ))


def safe_error(error):
    """Only class/code; str/repr may contain requests, credentials or user data."""
    code = getattr(error, "code", None)
    return type(error).__name__ + (f" code={code}" if isinstance(code, int) else "")


def self_id(me):
    value = me.get("id") if isinstance(me, dict) else getattr(me, "id", None)
    if isinstance(value, bool):
        return None
    try:
        return int(value) if int(value) > 0 else None
    except (TypeError, ValueError):
        return None


def loop_problem(client):
    """A live socket is insufficient: update/keepalive tasks must also be alive."""
    for attr, label in (("_updates_handle", "update dispatch loop"),
                        ("_keepalive_handle", "keepalive loop")):
        if not hasattr(client, attr):  # minimal clients used by isolated tests
            continue
        handle = getattr(client, attr, None)
        if handle is None or (callable(getattr(handle, "done", None)) and handle.done()):
            return label + " not running"
    return None


async def identify_self(client, timeout=15.0):
    """get_me must yield an actual identity; None is NOT an authenticated success.

    SPlusthon hides UnauthorizedError in get_me and returns None. Use a raw,
    read-only GetState request to distinguish that from unavailable user data.
    A NOT_FOUND remains identity/peer failure, never an automatic login reset.
    """
    error = None
    try:
        me = await asyncio.wait_for(client.get_me(), timeout=timeout)
        if self_id(me):
            return me
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if is_permanent_auth_error(exc):
            raise FatalAuthError(safe_error(exc)) from None
        error = exc
        if getattr(exc, "code", None) != 404 and type(exc).__name__ != "NotFoundError":
            raise IdentityUnavailable("get_me unavailable: " + safe_error(exc)) from None
    # Only a missing self user / 404 needs an explicit authorization probe.
    try:
        from splusthon.tl.functions.updates import GetStateRequest
        await asyncio.wait_for(client(GetStateRequest()), timeout=timeout)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if is_permanent_auth_error(exc):
            raise FatalAuthError(safe_error(exc)) from None
        raise IdentityUnavailable("self identity unavailable; auth unconfirmed: " + safe_error(exc)) from None
    detail = safe_error(error) if error is not None else "empty get_me response"
    raise IdentityUnavailable("authorization probe accepted; self identity unavailable: " + detail)


async def connect_identified(client, *, connect_timeout=25.0, identity_timeout=15.0,
                             delays=(0.0, 0.5, 1.5), sleep=asyncio.sleep):
    try:
        await asyncio.wait_for(client.connect(), timeout=connect_timeout)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        if is_permanent_auth_error(error):
            raise FatalAuthError(safe_error(error)) from None
        raise IdentityUnavailable("connect failed: " + safe_error(error)) from None
    last = None
    for delay in delays:
        if delay:
            await sleep(delay)
        try:
            me = await identify_self(client, timeout=identity_timeout)
            problem = loop_problem(client)
            if problem:
                raise IdentityUnavailable(problem)
            client._foxora_identity_checked_at = time.monotonic()
            return me
        except IdentityUnavailable as error:
            last = error
    raise last or IdentityUnavailable("no identity attempts configured")


class ReceiveStatus:
    """Metadata-only counters: never retain messages, sender IDs or session data."""
    def __init__(self):
        self.received = 0
        self.last_at = None
    def note(self):
        self.received += 1
        self.last_at = time.monotonic()
        return self.received == 1 or self.received % 100 == 0


def install_dispatch_observer(client, logger=None):
    """Expose exceptions raised before the library reaches user handlers.

    Older SPlusthon versions discard failed _dispatch_update tasks without a
    useful bot-level log (e.g. a self lookup 404). Preserve exception semantics.
    """
    original = getattr(client, "_dispatch_update", None)
    if not callable(original) or getattr(original, "_foxora_observed", False):
        return False
    import functools
    client._foxora_dispatch_failures = 0
    @functools.wraps(original)
    async def observed(update):
        try:
            result = await original(update)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            client._foxora_dispatch_failures += 1
            if is_permanent_auth_error(error):
                client._foxora_dispatch_auth_error = FatalAuthError(safe_error(error))
            count = client._foxora_dispatch_failures
            if logger is not None and (count <= 3 or count % 100 == 0):
                logger.log_error(
                    f"SPLUS DISPATCH FAILED count={count} category={safe_error(error)}")
            raise
        return result
    observed._foxora_observed = True
    client._dispatch_update = observed
    return True
