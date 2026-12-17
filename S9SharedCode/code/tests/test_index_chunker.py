"""index_document must use the SAME chunker as document uploads.

Uploads go through `documents.chunker` (sentence/heading/table aware); the
agent tool used its own sliding-window counter, so the same file indexed two
ways was cut differently. `_canonical_chunks` calls the gateway's chunker and
falls back to the old counter only when the gateway is unreachable.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

mcp = pytest.importorskip("mcp_server")


class _Resp:
    def __init__(self, status=200, chunks=None):
        self.status_code = status
        self._chunks = chunks or []

    def json(self):
        return {"chunks": self._chunks}


class _Client:
    posted = None

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, json=None):
        _Client.posted = (url, json)
        return _Resp(200, [{"text": "alpha beta"}, {"text": "gamma delta"}])


def test_uses_the_gateway_chunker(monkeypatch):
    monkeypatch.setattr(mcp.httpx, "Client", _Client)
    assert mcp._canonical_chunks("some long text", 150, 30) == \
        ["alpha beta", "gamma delta"]
    url, body = _Client.posted
    assert url.endswith("/v1/documents/chunk")
    assert body["target_words"] == 150


def test_falls_back_to_the_local_counter_when_the_gateway_is_down(monkeypatch):
    class _Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("gateway down")

    monkeypatch.setattr(mcp.httpx, "Client", _Boom)
    # size 2, overlap 0 over five words -> the old sliding window
    assert mcp._canonical_chunks("one two three four five", 2, 0) == \
        ["one two", "three four", "five"]


def test_empty_gateway_reply_falls_back(monkeypatch):
    class _Empty(_Client):
        def post(self, url, json=None):
            return _Resp(200, [])

    monkeypatch.setattr(mcp.httpx, "Client", _Empty)
    assert mcp._canonical_chunks("one two three four five", 2, 0) == \
        ["one two", "three four", "five"]
