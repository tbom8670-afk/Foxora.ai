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
