"""Bounded Soroush file downloads through an authenticated media-only DC.

SPlusthon 1.1.4's normal download path sends upload.GetFile on its *main*
connection when the media DC has the same numeric ID, even if the file
endpoint differs. Soroush can reject that request with 422. This pilot uses
this repo's existing authenticated media sender, never an unauthenticated
HTTP URL and never an invented file endpoint. All requests are capped.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

CHUNK = 64 * 1024
LIMIT = 2 * 1024 * 1024


class MediaDcUnavailable(RuntimeError):
    pass


def _file_location(message=None, entity=None):
    from splusthon import types, utils
    if message is not None:
        media = getattr(message, "media", None)
        document = (getattr(message, "document", None)
                    or getattr(media, "document", None))
        if document is not None:
            size = int(document.size)
            if size <= 0 or size > LIMIT:
                raise ValueError("file outside pilot size limit")
            return (types.InputDocumentFileLocation(
                id=document.id, access_hash=document.access_hash,
                file_reference=document.file_reference, thumb_size=""), size)
        photo = (getattr(message, "photo", None)
                 or getattr(media, "photo", None))
        if photo is not None:
            def size_of(item):
                progressive = getattr(item, "sizes", None) or ()
                return max(progressive) if progressive else getattr(item, "size", 0)
            sizes = [item for item in (getattr(photo, "sizes", None) or ())
                     if getattr(item, "type", None) and size_of(item)]
            if not sizes:
                raise ValueError("photo has no downloadable size")
            chosen = max(sizes, key=size_of)
            size = int(size_of(chosen))
            if size <= 0 or size > LIMIT:
                raise ValueError("photo outside pilot size limit")
            return (types.InputPhotoFileLocation(
                id=photo.id, access_hash=photo.access_hash,
                file_reference=photo.file_reference, thumb_size=chosen.type), size)
        raise ValueError("message has no downloadable photo/document")
    if entity is not None:
        profile = getattr(entity, "photo", None)
        if profile is None or getattr(profile, "photo_id", None) is None:
            raise ValueError("no profile photo")
        return (types.InputPeerPhotoFileLocation(
            peer=utils.get_input_peer(entity, check_hash=False),
            photo_id=profile.photo_id, big=True), None)
    raise ValueError("a message or a user is required")


async def download(client, destination, *, message=None, entity=None):
    """Download at most 2 MiB through a media-only DC; return a local path.

    No fallback to client._sender: 422 may mean file requests were sent to
    the connection server. The media sender uses the SAME authenticated bot
    account/session but a dedicated Soroush endpoint.
    """
    from splusthon.tl import functions
    from modules.splusthon_upload_fix import (
        _ensure_config, _find_media_dc, _get_media_sender)

    location, expected = _file_location(message=message, entity=entity)
    if not await _ensure_config(client):
        raise MediaDcUnavailable("no server config")
    dc = _find_media_dc(client)
    if dc is None or not getattr(dc, "media_only", False):
        raise MediaDcUnavailable("server exposes no media-only DC")
    sender = await _get_media_sender(client)
    tcp_sender = None
    if sender is None or sender is getattr(client, "_sender", None):
        diagnostic = getattr(client, "_media_sender_last_failure", None)
        stage, kind, code = diagnostic if isinstance(diagnostic, tuple) and len(diagnostic) == 3 else (None, None, None)
        # A 400 during WS connect is a refused upgrade, not an auth failure.
        # Independently validated Soroush file traffic uses TCP-full on a
        # dedicated file edge with the existing same-DC session key.
        if stage == "connect" and code == 400:
            try:
                from modules.scanner_file_tcp import connect
                tcp_sender = await connect(client, dc)
                sender = tcp_sender
            except Exception as exc:
                from modules.scanner_file_tcp import FileTcpUnavailable
                if isinstance(exc, FileTcpUnavailable):
                    reason = str(exc)
                    if reason not in {"unsupported_dc", "different_dc", "no_authorized_key", "primary_sender"}:
                        reason = "unknown"
                    raise MediaDcUnavailable("tcp_file_dc:" + reason) from None
                label = type(exc).__name__
                label = label if label in {"TimeoutError", "ConnectionError", "OSError"} else "OtherError"
                raise MediaDcUnavailable("tcp_file_dc:" + label) from None
        else:
            if stage in {"connect", "export_auth", "import_auth", "setup"} and kind in {
                    "TimeoutError", "ConnectionError", "OSError", "RPCError", "AttributeError",
                    "TypeError", "ValueError", "RuntimeError", "OtherError"}:
                detail = f"{stage}_{kind}"
                if type(code) is int and 100 <= code <= 599:
                    detail += f"_RPC{code}"
                raise MediaDcUnavailable("media sender is not connected:" + detail)
            raise MediaDcUnavailable("media sender is not connected")

    client._scanner_media_transport = "tcp_file_dc" if tcp_sender else "media_only_dc"
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    try:
        with path.open("wb") as out:
            while written < LIMIT:
                request = functions.upload.GetFileRequest(
                    location=location, offset=written, limit=CHUNK,
                    cdn_supported=False)
                response = await asyncio.wait_for(client._call(sender, request), timeout=7)
                payload = getattr(response, "bytes", None)
                if not isinstance(payload, bytes):
                    raise RuntimeError("media DC did not return file bytes")
                if not payload:
                    break
                if len(payload) > CHUNK or written + len(payload) > LIMIT:
                    raise ValueError("media DC returned too much data")
                out.write(payload)
                written += len(payload)
                if len(payload) < CHUNK or (expected and written >= expected):
                    break
        if not written:
            raise ValueError("empty file from media DC")
        if expected is not None and written < expected:
            raise ValueError("truncated file from media DC")
        return str(path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    finally:
        if tcp_sender is not None:
            try:
                await asyncio.wait_for(tcp_sender.disconnect(), timeout=3)
            except Exception:
                pass
