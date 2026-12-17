#!/usr/bin/env python3
"""Read-only Foxora-only probe. Stop this bot first; never send your .env/session.

python3 tools/diagnose_foxora_connection.py --live --listen 60 --reconnect
No code request, sign-in, send, delete, session.save-to-file or env write occurs.
Without --live this only checks local presence/parseability, not authorization.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def emit(stage, status, **safe_fields):
    print(json.dumps({"stage": stage, "status": status, **safe_fields}, ensure_ascii=False), flush=True)


def load_settings(root=None):
    from dotenv import dotenv_values
    root = root or ROOT
    values = dict(dotenv_values(root / ".env"))
    # Match the main launcher, without exporting or evaluating any shell code.
    for key in tuple(values):
        if key in os.environ:
            values[key] = os.environ[key]
    for key in ("SOROUSH_SESSION_STRING_FOXORA", "API_ID", "API_HASH"):
        if key in os.environ:
            values[key] = os.environ[key]
    return values


@contextmanager
def probe_lock():
    """Same stable PID inode, no truncation, PID change, unlink or signalling."""
    import fcntl
    from modules.runtime_paths import CONFIG_DIR
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with (CONFIG_DIR / "bot.pid").open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("FOXORA_ALREADY_RUNNING") from None
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


async def run_probe(client_factory, *, listen=60.0, reconnect=False):
    from modules.soroush_health import connect_identified, FatalAuthError, safe_error
    from splusthon import events
    future = None
    async def receive(event):
        # No text, sender, chat ID, phone number or session is logged.
        if future is not None and not future.done():
            future.set_result(True)
    rounds = 2 if reconnect else 1
    for phase in range(1, rounds + 1):
        client = client_factory()
        client.add_event_handler(receive, events.NewMessage(incoming=True))
        try:
            emit("connect", "testing", phase=phase)
            await connect_identified(client)
            emit("get_me", "verified", phase=phase)
            # Explicitly enable new updates, rather than mistaking get_me for
            # evidence that a message actually traversed the dispatcher.
            if hasattr(client, "set_receive_updates"):
                await asyncio.wait_for(client.set_receive_updates(True), timeout=15.0)
            if listen <= 0:
                emit("receive", "not_tested", phase=phase)
                continue
            future = asyncio.get_running_loop().create_future()
            emit("receive", "waiting_send_a_new_message_from_another_account", phase=phase)
            try:
                await asyncio.wait_for(future, timeout=listen)
            except asyncio.TimeoutError:
                emit("receive", "not_observed_within_deadline", phase=phase)
                return 4
            emit("receive", "verified_handler_called", phase=phase)
        except FatalAuthError as error:
            emit("authorization", "explicit_rejection_do_not_auto_replace_session", error=safe_error(error), detail=str(error))
            return 43
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # str(IdentityUnavailable) is constructed from class/code only.
            from modules.soroush_health import IdentityUnavailable
            fields = {"error": safe_error(error)}
            if isinstance(error, IdentityUnavailable):
                fields["detail"] = str(error)
            emit("connection", "unconfirmed_not_a_login_diagnosis", **fields)
            return 3
        finally:
            future = None
            try:
                await asyncio.wait_for(client.disconnect(), timeout=10.0)
            except Exception:
                emit("disconnect", "deadline_or_error")
        if phase < rounds:
            emit("reconnect", "creating_fresh_client_same_unchanged_session")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--listen", type=float, default=60.0)
    parser.add_argument("--reconnect", action="store_true")
    args = parser.parse_args(argv)
    if not 0 <= args.listen <= 600:
        parser.error("--listen must be between 0 and 600 seconds")
    os.environ["BOT_INSTANCE"] = "foxora"
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
        values = load_settings()
        session_value = values.get("SOROUSH_SESSION_STRING_FOXORA")
        if not session_value:
            emit("local_session", "dedicated_session_missing_no_generic_fallback")
            return 2
        from splusthon.sessions import StringSession
        try:
            StringSession(session_value)
        except Exception as error:
            emit("local_session", "malformed", error=type(error).__name__)
            return 2
        emit("local_session", "parseable_authorization_not_yet_tested")
        if not args.live:
            emit("connection", "not_tested_use_live_only_while_this_bot_is_stopped")
            return 0
        from splusthon import SoroushClient
        from modules import connection_guard
        def factory():
            from modules.direct_ip_ws import DirectIPWebSocket

            kwargs = {"flood_sleep_threshold": 0,
                      "connection": DirectIPWebSocket}
            session = StringSession(session_value)
            if values.get("API_ID") and values.get("API_HASH"):
                client = SoroushClient(session, int(values["API_ID"]), values["API_HASH"], **kwargs)
            else:
                client = SoroushClient(session, **kwargs)
            connection_guard.install(client, logger=None)
            return client
        # Suppress third-party request reprs in this shareable report.
        logging.getLogger("splusthon").setLevel(logging.CRITICAL)
        with probe_lock():
            return asyncio.run(run_probe(factory, listen=args.listen, reconnect=args.reconnect))
    except KeyboardInterrupt:
        emit("probe", "cancelled")
        return 130
    except Exception as error:
        # Do not print arbitrary exception text, config values or tracebacks.
        if isinstance(error, RuntimeError) and str(error) == "FOXORA_ALREADY_RUNNING":
            emit("probe", "refused_stop_only_foxora_first")
        else:
            emit("probe", "local_error", error=type(error).__name__)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
