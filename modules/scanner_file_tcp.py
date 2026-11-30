"""Experimental Soroush file edge transport; never used for message traffic.

FNC-Splus's independently tested file routing uses im-server-1/-2/-3 on
TCP-full and the current DC auth key, not WebSocket /apiws or export/import.
Only attempt this after a WebSocket upgrade 400 and only for the *same* DC.
Never send a file RPC to the primary connection sender.
"""
import asyncio


class FileTcpUnavailable(RuntimeError):
    pass


def _file_host(dc_id):
    if type(dc_id) is not int or dc_id not in (1, 2, 3, 4, 5, 6, 8):
        raise FileTcpUnavailable("unsupported_dc")
    return f"im-server-{1 if dc_id <= 5 else 2 if dc_id == 6 else 3}.splus.ir"


async def connect(client, dc):
    from splusthon.crypto import AuthKey
    from splusthon.network import ConnectionTcpFull, MTProtoSender

    session = getattr(client, "session", None)
    dc_id = getattr(session, "dc_id", None)
    if dc_id != getattr(dc, "id", None):
        raise FileTcpUnavailable("different_dc")
    host = _file_host(dc_id)
    raw_key = getattr(getattr(session, "auth_key", None), "key", None)
    if not isinstance(raw_key, bytes) or len(raw_key) != 256:
        raise FileTcpUnavailable("no_authorized_key")
    # A separate sender, but authenticated as the existing bot session. Do not
    # import auth on the file edge (it accepts file RPCs, not ordinary RPCs).
    sender = MTProtoSender(AuthKey(raw_key), loggers=client._log,
                           retries=0, auto_reconnect=False, connect_timeout=8)
    try:
        await asyncio.wait_for(sender.connect(ConnectionTcpFull(
            host, 443, dc_id, loggers=client._log,
            proxy=getattr(client, "_proxy", None),
            local_addr=getattr(client, "_local_addr", None))), timeout=8)
        if sender is getattr(client, "_sender", None):
            raise FileTcpUnavailable("primary_sender")
        return sender
    except BaseException:
        await sender.disconnect()
        raise
