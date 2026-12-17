"""The chunk route exposes the canonical upload chunker over HTTP."""
import asyncio

import pytest

memory_api = pytest.importorskip("memory_api")


class _Req:
    def __init__(self, body):
        self._b = body

    async def json(self):
        return self._b


def test_chunks_with_the_canonical_chunker():
    out = asyncio.run(memory_api.documents_chunk(_Req({
        "text": "First sentence. Second sentence here.\n\n# Heading\n\n"
                "Body under the heading, with a few more words to pack.",
        "target_words": 150,
    })))
    assert out["chunks"], out
    assert all("text" in c for c in out["chunks"])
    assert out["target_words"] == 150


def test_empty_text_yields_no_chunks():
    out = asyncio.run(memory_api.documents_chunk(_Req({"text": "   "})))
    assert out["chunks"] == []


def test_bad_target_falls_back_to_default():
    out = asyncio.run(memory_api.documents_chunk(_Req({
        "text": "one two three", "target_words": "not-a-number"})))
    assert out["target_words"] > 0
