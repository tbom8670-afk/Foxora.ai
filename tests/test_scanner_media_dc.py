"""Offline tests: authenticated file DC, bounded size, no main-sender fallback."""
import asyncio
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from modules import scanner_media_dc as media_dc


class Constructor:
    def __init__(self, **kwargs):
        self.values = kwargs


class Client:
    def __init__(self, payload=b'picture'):
        self.payload = payload
        self._sender = object()
        self.media_sender = object()
        self.requests = []

    async def _call(self, sender, request):
        assert sender is self.media_sender and sender is not self._sender
        self.requests.append(request)
        return SimpleNamespace(bytes=self.payload)


def fake_modules(client, media_dc_exists=True):
    root = types.ModuleType('splusthon')
    root.types = SimpleNamespace(InputDocumentFileLocation=Constructor,
                                 InputPhotoFileLocation=Constructor,
                                 InputPeerPhotoFileLocation=Constructor)
    root.utils = SimpleNamespace(get_input_peer=lambda entity, check_hash: 'peer')
    tl = types.ModuleType('splusthon.tl')
    tl.functions = SimpleNamespace(upload=SimpleNamespace(GetFileRequest=Constructor))
    fix = types.ModuleType('modules.splusthon_upload_fix')
    async def ensure(client): return True
    async def sender(client): return client.media_sender
    fix._ensure_config = ensure
    fix._find_media_dc = lambda client: SimpleNamespace(media_only=True) if media_dc_exists else None
    fix._get_media_sender = sender
    return {'splusthon': root, 'splusthon.tl': tl, 'modules.splusthon_upload_fix': fix}


def test_download_doc_on_media_only_sender(tmp_path):
    client = Client()
    doc = SimpleNamespace(id=11, access_hash=22, file_reference=b'ref',
                          size=7, mime_type='image/gif')
    msg = SimpleNamespace(document=None, photo=None,
                          media=SimpleNamespace(document=doc))
    with patch.dict(sys.modules, fake_modules(client)):
        result = asyncio.run(media_dc.download(client, tmp_path/'sample', message=msg))
    assert Path(result).read_bytes() == b'picture'
    assert client.requests[0].values['offset'] == 0
    assert client.requests[0].values['cdn_supported'] is False
    assert client.requests[0].values['location'].values['thumb_size'] == ''


def test_refuse_main_connection_when_no_media_dc(tmp_path):
    client = Client()
    doc = SimpleNamespace(id=11, access_hash=22, file_reference=b'ref', size=7)
    msg = SimpleNamespace(document=doc)
    with patch.dict(sys.modules, fake_modules(client, media_dc_exists=False)):
        with pytest.raises(media_dc.MediaDcUnavailable):
            asyncio.run(media_dc.download(client, tmp_path/'sample', message=msg))
    assert not client.requests
    assert not (tmp_path/'sample').exists()


def test_profile_file_location_uses_authenticated_peer():
    entity = SimpleNamespace(photo=SimpleNamespace(photo_id=55))
    with patch.dict(sys.modules, fake_modules(Client())):
        location, expected = media_dc._file_location(entity=entity)
    assert expected is None
    assert location.values == {'peer': 'peer', 'photo_id': 55, 'big': True}


def test_reject_oversize_metadata_before_rpc(tmp_path):
    client = Client()
    doc = SimpleNamespace(size=media_dc.LIMIT+1)
    msg = SimpleNamespace(document=doc)
    with patch.dict(sys.modules, fake_modules(client)):
        with pytest.raises(ValueError, match='outside pilot'):
            asyncio.run(media_dc.download(client, tmp_path/'sample', message=msg))
    assert not client.requests


def test_ws_upgrade_400_tries_separate_tcp_file_sender_and_closes(tmp_path):
    client = Client()
    client._media_sender_last_failure = ('connect', 'OtherError', 400)
    doc = SimpleNamespace(id=11, access_hash=22, file_reference=b'ref', size=7)
    msg = SimpleNamespace(document=doc)
    closed = []

    class TcpSender:
        async def disconnect(self):
            closed.append(True)

    tcp = TcpSender()
    async def connect(client_arg):
        assert client_arg is client
        client.media_sender = tcp
        return tcp
    fake = fake_modules(client)
    async def no_ws(client_arg): return None
    fake['modules.splusthon_upload_fix']._get_media_sender = no_ws
    with patch.dict(sys.modules, fake), patch.object(
            __import__('modules.scanner_file_tcp', fromlist=['connect']), 'connect', connect):
        result = asyncio.run(media_dc.download(client, tmp_path/'sample', message=msg))
    assert Path(result).read_bytes() == b'picture'
    assert client._scanner_media_transport == 'tcp_file_dc'
    assert closed == [True]
    assert client.requests and client._sender is not tcp


def test_no_tcp_probe_for_ws_auth_failure(tmp_path):
    client = Client()
    client._media_sender_last_failure = ('export_auth', 'OtherError', 400)
    doc = SimpleNamespace(id=11, access_hash=22, file_reference=b'ref', size=7)
    fake = fake_modules(client)
    async def no_ws(client_arg): return None
    fake['modules.splusthon_upload_fix']._get_media_sender = no_ws
    with patch.dict(sys.modules, fake):
        with pytest.raises(media_dc.MediaDcUnavailable, match='export_auth'):
            asyncio.run(media_dc.download(client, tmp_path/'sample', message=SimpleNamespace(document=doc)))
    assert not client.requests


def test_tcp_host_allowlist():
    from modules.scanner_file_tcp import _file_host, FileTcpUnavailable
    assert _file_host(3) == 'im-server-1.splus.ir'
    assert _file_host(6) == 'im-server-2.splus.ir'
    assert _file_host(8) == 'im-server-3.splus.ir'
    with pytest.raises(FileTcpUnavailable):
        _file_host('3')
    with pytest.raises(FileTcpUnavailable):
        _file_host(9)


def test_tcp_connector_reuses_same_dc_key_and_tcp_full_only():
    from modules.scanner_file_tcp import connect
    seen = []
    key = b'a' * 256
    class AuthKey:
        def __init__(self, value):
            assert value == key
    class Sender:
        def __init__(self, auth, **kwargs):
            assert isinstance(auth, AuthKey)
            self.closed = False
        async def connect(self, connection):
            seen.append(connection)
        async def disconnect(self):
            self.closed = True
    class TcpFull:
        def __init__(self, host, port, dc_id, **kwargs):
            assert (host, port, dc_id) == ('im-server-1.splus.ir', 443, 3)
    root = types.ModuleType('splusthon')
    crypto = types.ModuleType('splusthon.crypto')
    network = types.ModuleType('splusthon.network')
    crypto.AuthKey = AuthKey
    network.ConnectionTcpFull = TcpFull
    network.MTProtoSender = Sender
    client = SimpleNamespace(session=SimpleNamespace(dc_id=3, auth_key=SimpleNamespace(key=key)),
                             _log={}, _sender=object(), _proxy=None, _local_addr=None)
    with patch.dict(sys.modules, {'splusthon': root, 'splusthon.crypto': crypto,
                                  'splusthon.network': network}):
        sender = asyncio.run(connect(client))
    assert seen and isinstance(seen[0], TcpFull) and sender is not client._sender


def test_tcp_fallback_ignores_other_advertised_dc_and_uses_session(tmp_path):
    client = Client()
    client.session = SimpleNamespace(dc_id=3)
    client._media_sender_last_failure = ('connect', 'OtherError', 400)
    doc = SimpleNamespace(id=11, access_hash=22, file_reference=b'ref', size=7)
    tcp = SimpleNamespace(disconnect=None)
    async def disconnect(): pass
    tcp.disconnect = disconnect
    async def connect(account):
        assert account.session.dc_id == 3
        account.media_sender = tcp
        return tcp
    fake = fake_modules(client)
    fake['modules.splusthon_upload_fix']._find_media_dc = lambda account: SimpleNamespace(
        id=8, media_only=True)
    async def no_ws(account): return None
    fake['modules.splusthon_upload_fix']._get_media_sender = no_ws
    with patch.dict(sys.modules, fake), patch.object(
            __import__('modules.scanner_file_tcp', fromlist=['connect']), 'connect', connect):
        result = asyncio.run(media_dc.download(
            client, tmp_path/'different-dc', message=SimpleNamespace(document=doc)))
    assert Path(result).read_bytes() == b'picture'
    assert client._scanner_media_transport == 'tcp_file_dc'
