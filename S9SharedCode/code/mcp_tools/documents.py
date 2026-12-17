"""Document tools: PDF/images/tables, indexing, rendering."""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import json
import os
import re
import shutil
import sys
import tempfile
import time

# The MCP transport is JSON-RPC over stdio, and tool results routinely
# contain non-ASCII (arrows, CJK, emoji — any fetched page). If this process
# inherits the Windows cp1252 locale, the FIRST such character crashes the
# tool call with "UnicodeEncodeError: 'charmap' codec can't encode...".
# The spawner also sets PYTHONUTF8=1 (see mcp_runner.py); this reconfigure
# covers direct invocation (`python mcp_server.py`) all the same.
for _s in (getattr(sys, "stdout", None), getattr(sys, "stderr", None)):
    try:
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
del _s
import threading
from datetime import datetime, timezone
from pathlib import Path

import code_intel as _code_intel
import code_index as _code_index
import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

# Same-directory imports for the Memory and Artifact services so that the
# new index_document / search_knowledge tools can delegate into them.
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import artifacts as _artifacts  # noqa: E402
import memory as _memory  # noqa: E402
import sandbox as _sandbox  # noqa: E402

from mcp_tools._server import mcp
from mcp_tools.models import (ExtractTablesOut, FetchPdfOut, IndexDocumentOut, ReadDocumentOut, RenderDocumentOut, SaveAsDocumentOut, SearchImagesOut, ToolOut)  # noqa: E402
from mcp_tools.common import (annotations, asyncio, base64, fnmatch, json, os, re, shutil, sys, tempfile, time, threading, datetime, timezone, Path, _code_intel, _code_index, httpx, load_dotenv, FastMCP, _artifacts, _memory, _sandbox, MAX_SEARCH_RESULTS, SANDBOX, _extra_roots, _roots, _within, _safe, _VENDOR_DIRS, _is_secret_file, _refuse_secret, _walk_files, _READ_FILE_MAX_CHARS, _INJECT_PATTERNS, _INJECT_RE, _INVISIBLE_RE, _RULE_RE, UNTRUSTED_BANNER, neutralize_untrusted, _guard_url, _CACHE_DIR, _CACHE_TTL_S, _NEG_TTL_S, _CACHE_MAX_ENTRIES, _CACHE_ENABLED, _stats_path, _STATS_FLUSH_S, _cache_hits, _cache_misses, _stats_lock, _stats_flushed_at, _bump_stat, _cache_key, _document_stem, _strip_untrusted_envelope, _page_document_name, _store_page_as_document, _cache_read, _cache_write, _cache_evict, cache_stats, _inflight, _search_document_name, _store_hits_as_document, _GW, _gw_headers, _gw_channel, _run_session, _USER_AGENT, _gw_integration, _extract_page)  # noqa: F401,E402

# ── Batch 2: documents ──────────────────────────────────────────────────
# Evidence lives in PDFs (papers, reports, specs) and in HTML tables
# (benchmark numbers, stats). Both are fail-soft and capped.
@mcp.tool()
async def fetch_pdf(url: str, timeout: int = 30) -> FetchPdfOut:
    """Fetch a PDF (paper, report, spec) and return its text as markdown.
    Downloads the file (25MB cap) and extracts text with pypdf (a browser
    engine cannot extract PDF text — verified: it returns ~1 byte). Text
    capped at ~30k chars. Refuses non-PDF content before downloading.
    Example: fetch_pdf("https://arxiv.org/pdf/1706.03762")."""
    import asyncio as _aio
    import io as _io

    _refused = _guard_url(url)
    if _refused:
        return {"ok": False, "error": f"refused: {_refused}"}

    def _extract(data: bytes, max_chars: int = 30000) -> dict:
        try:
            from pypdf import PdfReader
        except ImportError:
            return {"ok": False, "error": "pypdf not installed"}
        try:
            reader = PdfReader(_io.BytesIO(data))
            if reader.is_encrypted:
                try:
                    reader.decrypt("")
                except Exception:
                    return {"ok": False,
                            "error": "PDF is encrypted and cannot be read"}
            pages = []
            for i, page in enumerate(reader.pages[:25]):
                try:
                    pages.append(page.extract_text() or "")
                except Exception:
                    pages.append("")
                if sum(map(len, pages)) >= max_chars:
                    break
        except Exception as e:
            return {"ok": False,
                    "error": f"PDF parse failed: {type(e).__name__}: {e}"}
        text = "\n\n".join(pages).strip()
        if not text:
            return {"ok": False,
                    "error": "no extractable text (scanned images need OCR)"}
        truncated = len(text) > max_chars
        if truncated:
            text = text[:max_chars] + (
                f"\n\n…[truncated at {max_chars} chars]")
        meta = getattr(reader, "metadata", None)
        # A PDF is as attacker-controllable as a web page — same envelope.
        safe = neutralize_untrusted(text, url)
        return {
            "status": 200,
            "content_type": "application/pdf",
            "pages": len(reader.pages),
            "pages_read": min(len(pages), 25),
            "title": str((meta.title if meta else "") or "")[:200],
            "length_bytes": len(text.encode("utf-8")),
            "truncated": truncated,
            "text": safe["text"],
            "untrusted": True,
            "injection_flags": safe["flags"],
        }

    def _download() -> bytes:
        with httpx.Client(timeout=timeout, headers=_USER_AGENT,
                          follow_redirects=True) as c:
            head = c.head(url)
            ctype = (head.headers.get("content-type") or "").lower()
            size = int(head.headers.get("content-length") or 0)
            if size > 25_000_000:
                raise ValueError(f"pdf too large ({size} bytes, cap 25MB)")
            if ctype and "pdf" not in ctype and "octet-stream" not in ctype:
                if "html" in ctype:
                    raise ValueError(
                        f"not a PDF (content-type: {ctype}); "
                        f"fetch the PDF link with fetch_url first")
            r = c.get(url)
            r.raise_for_status()
            if len(r.content) > 25_000_000:
                raise ValueError("pdf too large (>25MB)")
            return r.content

    try:
        data = await _aio.to_thread(_download)
        return await _aio.to_thread(_extract, data)
    except Exception as e:
        return {"ok": False,
                "error": f"fetch_pdf failed: {type(e).__name__}: {e}"}


IMAGE_MAX_BYTES = 12 * 1024 * 1024
# Same ceiling docgen imposes when it lifts a figure out of a stored document,
# so a fetch that succeeds cannot then be silently dropped at render time.
IMAGE_HOPS_MAX = 3
# Sent on every image download. Hosts that police bots answer 403 to the
# default `python-httpx`, which reads as "this picture is unfetchable" rather
# than "you didn't say who you are". Overridable so an operator can put a real
# contact address in it; an image search with no way to reach the requester is
# the kind of traffic that gets an whole host blocklisted.
IMAGE_USER_AGENT = (
    os.getenv("ARIA_IMAGE_USER_AGENT")
    or "Aria/1.0 (local document assistant; +http://127.0.0.1:8500)")


@mcp.tool()
def search_images(query: str, max_results: int = 8,
                  commercial_only: bool = False) -> SearchImagesOut:
    """Find CC-licensed pictures for a document, with the licence attached.

    Returns candidates only — nothing is stored until `fetch_image`. Each result
    carries `image_url`, `page_url`, `creator`, `license`, `license_url`,
    `width`/`height` and `source`, because a figure in a document the user might
    publish needs attribution, and an unattributed one is worse than none.
    Openverse specifically, not a general image engine, for that reason.

    `commercial_only=True` narrows to licences that allow commercial use.

    Example: search_images("Roman aqueduct Pont du Gard", 5)
    """
    from flags import is_enabled as _flag_on
    if not _flag_on("documents.image_search", True):
        return {"ok": False, "status": "disabled",
                "message": "image search is switched off "
                           "(`documents.image_search`); nothing will be "
                           "fetched. Use figures the user already uploaded."}
    d = _gw_integration("websearch", "search_images",
                        {"query": str(query or ""),
                         "max_results": int(max_results or 8),
                         "commercial_only": bool(commercial_only)})
    if not d.get("ok", True) and d.get("error"):
        return {"ok": False, "error": str(d["error"])[:300]}
    results = d.get("results")
    if not isinstance(results, list):
        results = d if isinstance(d, list) else []
    # Filed like web_search files its hits, so "what images did you find?" later
    # reads the list from disk instead of paying for the search again.
    if results:
        _store_hits_as_document("search_images", query, results)
    return {"ok": True, "results": results, "count": len(results),
            "note": "Pick one and call fetch_image(image_url, credit=...) to "
                    "store it and get a document id you can use in an `image` "
                    "block. A non-square image usually wants width_mm."}


@mcp.tool()
def fetch_image(url: str, credit: str = "", filename: str = "") -> dict:
    """Fetch one licensed image and file it so a document can embed it.

    This is the supply half. `render_document`'s `image` block has always worked
    — docgen lifts an embedded raster out of any stored document, and the author
    is shown every `(page, index)` handle — but the only source was a file the
    USER uploaded. So a report researched from the web could not contain a
    picture no matter what the model wanted. This closes that gap: the bytes are
    downloaded, checked, and registered as a document, and the reply is the exact
    block to paste.

    `url` must come from `search_images`. Guarded the way `fetch_pdf` is: only
    http(s), and the host AND every address it resolves to must be publicly
    routable, so a model cannot point the agent at the cloud metadata endpoint or
    at the gateway on :8109. Redirects are followed manually and re-guarded at
    each hop, because the guard on the original URL is worthless if the server
    answers with a 302 to 127.0.0.1. Content type and magic bytes both have to
    say PNG or JPEG, and the download aborts past `IMAGE_MAX_BYTES`.

    `credit` is the attribution line for the caption — usually `"<creator> —
    <license>"`. It is stored with the file, not appended to the image.

    Returns {"ok": true, "document": "...", "page": 1, "index": 0, "block": {...}}
    — copy `block` into `render_document`'s blocks unchanged.
    """
    import io as _io

    from flags import is_enabled as _flag_on
    if not _flag_on("documents.image_search", True):
        return {"ok": False, "status": "disabled",
                "message": "image fetching is switched off "
                           "(`documents.image_search`). Figures already stored "
                           "from the user's own uploads still work; nothing new "
                           "can be fetched. Say so plainly rather than "
                           "describing a picture you did not add."}
    src = str(url or "").strip()
    refused = _guard_url(src)
    if refused:
        return {"ok": False, "error": f"refused: {refused}"}

    def _download() -> tuple[bytes, str]:
        # follow_redirects=False on purpose: httpx would chase a 302 to a
        # private address after the guard had already signed off on the
        # original host. Each hop is re-guarded here instead.
        # A identifying User-Agent is not politeness here: Wikimedia's CDN
        # answers 403 to a request without one, so the default `python-httpx`
        # UA made a perfectly good CC-licensed photograph unfetchable.
        _hdrs = {"Accept": "image/png, image/jpeg",
                 "User-Agent": IMAGE_USER_AGENT}
        current = src
        for _hop in range(IMAGE_HOPS_MAX + 1):
            with httpx.Client(timeout=40, follow_redirects=False) as c:
                with c.stream("GET", current, headers=_hdrs) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location") or ""
                        if not loc:
                            raise ValueError("redirect with no Location")
                        current = httpx.URL(current).join(loc)
                        again = _guard_url(str(current))
                        if again:
                            raise ValueError(f"redirect refused: {again}")
                        continue
                    if r.status_code != 200:
                        raise ValueError(f"HTTP {r.status_code}")
                    ctype = (r.headers.get("content-type") or "").lower()
                    if "image/" not in ctype:
                        raise ValueError(f"not an image: {ctype[:60]!r}")
                    buf = _io.BytesIO()
                    for chunk in r.iter_bytes(65536):
                        buf.write(chunk)
                        if buf.tell() > IMAGE_MAX_BYTES:
                            raise ValueError(
                                f"image larger than {IMAGE_MAX_BYTES} bytes")
                    return buf.getvalue(), ctype
        raise ValueError(f"too many redirects (>{IMAGE_HOPS_MAX})")

    try:
        blob, ctype = _download()
    except Exception as e:
        return {"ok": False, "error": f"fetch failed: {str(e)[:240]}"}
    if not blob:
        return {"ok": False, "error": "downloaded an empty file"}
    # Magic bytes, not just the header: a server that labels a HTML error page
    # `image/png` would otherwise be stored, indexed, and render as nothing.
    is_png = blob[:8] == b"\x89PNG\r\n\x1a\n"
    is_jpeg = blob[:2] == b"\xff\xd8"
    if not (is_png or is_jpeg):
        return {"ok": False,
                "error": "bytes are not a PNG or JPEG despite the content type"}
    ext = "png" if is_png else "jpg"
    name = str(filename or "").strip() or "image"
    if not name.lower().endswith((".png", ".jpg", ".jpeg")):
        name = f"{name.rsplit('.', 1)[0]}.{ext}"
    fields = {"origin": "image_search", "origin_ref": src[:300],
              "folder_name": "Images", "title": name[:200]}
    if credit:
        fields["attribution"] = str(credit)[:400]
    try:
        with httpx.Client(timeout=120, follow_redirects=True,
                          headers=_gw_headers()) as c:
            r = c.post(f"{_GW}/v1/documents",
                       files={"file": (name, blob)}, data=fields)
    except Exception as e:
        return {"ok": False, "error": f"gateway unreachable: {type(e).__name__}"}
    if r.status_code >= 400:
        try:
            detail = (r.json() or {}).get("error") or r.text[:200]
        except Exception:
            detail = r.text[:200]
        return {"ok": False, "status": r.status_code, "error": str(detail)[:300]}
    try:
        doc = (r.json() or {}).get("document") or {}
    except Exception:
        doc = {}
    doc_id = str(doc.get("id") or "")
    if not doc_id:
        return {"ok": False, "error": "stored but no document id came back"}
    block = {"type": "image", "document": doc_id, "page": 1, "index": 0,
             "caption": str(credit or "")[:300]}
    return {"ok": True, "document": doc_id, "page": 1, "index": 0,
            "url": src, "filename": name, "bytes": len(blob), "block": block,
            "note": "Filed in the user's Documents under Images. Use `block` in "
                   "the `image` block of render_document as-is; put the creator "
                   "and licence in the caption. To show the picture in a chat "
                   "answer, pass `url` downstream as a direct image link."}


@mcp.tool()
def extract_tables(url: str, max_tables: int = 5, max_rows: int = 50) -> ExtractTablesOut:
    """Pull HTML tables from a URL as structured rows (no browser — fast).
    For benchmark numbers, stats pages, comparison tables that prose
    extraction mangles. Example: extract_tables("https://en.wikipedia.org/wiki/List_of_cities_in_Japan")."""
    _refused = _guard_url(url)
    if _refused:
        return {"ok": False, "error": f"refused: {_refused}"}
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return {"ok": False, "error": "bs4 not installed"}
    try:
        nt = max(1, min(int(max_tables or 5), 10))
        nr = max(1, min(int(max_rows or 50), 200))
    except (TypeError, ValueError):
        nt, nr = 5, 50
    try:
        with httpx.Client(timeout=20, headers=_USER_AGENT,
                          follow_redirects=True) as c:
            r = c.get(url)
            r.raise_for_status()
            if len(r.content) > 5_000_000:
                return {"ok": False, "error": "page too large (>5MB) for table extraction"}
            soup = BeautifulSoup(r.text, "lxml")
    except Exception as e:
        return {"ok": False, "error": f"extract_tables failed: {type(e).__name__}: {e}"}
    tables = []
    for t in soup.find_all("table")[:nt]:
        headers = []
        thead = t.find("thead")
        if thead:
            headers = [c.get_text(" ", strip=True) for c in thead.find_all(["th", "td"])]
        rows = []
        body = t.find("tbody") or t
        for tr in body.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if not cells:
                continue
            if not headers and tr.find("th"):
                headers = cells
                continue
            rows.append(cells[:20])
            if len(rows) >= nr:
                break
        if headers or rows:
            tables.append({"headers": headers[:20], "rows": rows,
                           "n_rows_total": len(rows)})
    return {"url": url, "n_tables": len(tables), "tables": tables}


# get_time and currency_convert used to live here. Both were removed: the
# model's own clock and arithmetic make them redundant, and each was a way for
# a trivial question ("what time is it?") to cost an extra round trip -- or,
# worse, to be answered from model memory with no tool call at all, because
# neither was reachable from the research DAG.



def _document_blob(src: str) -> tuple[bytes, str, str]:
    """Bytes + filename for a document id, `art:` handle or sandbox path.

    A DAG action node is handed a document id (from search_knowledge /
    list of Documents) far more often than a filesystem path, and the
    file lives on the GATEWAY, not in the sandbox. Before this existed
    the only sendable thing was text, so "send me that report on
    Telegram" had no path to the bytes at all.
    """
    s = (src or "").strip()
    if not s:
        return b"", "", "no document given"
    if s.startswith("art:") or os.path.sep in s or "/" in s:
        return _read_blob(s)
    try:
        with httpx.Client(timeout=120, follow_redirects=True,
                          headers=_gw_headers()) as client:
            r = client.get(f"{_GW}/v1/documents/{s}/source")
            if r.status_code == 404:
                return b"", "", f"no document with id {s!r}"
            r.raise_for_status()
            blob = r.content
            name = ""
            try:
                meta = client.get(f"{_GW}/v1/documents/{s}").json() or {}
                name = str((meta.get("document") or meta).get("filename")
                           or (meta.get("document") or meta).get("title")
                           or "")
            except Exception:
                pass
            return blob, name, ""
    except Exception as e:
        return b"", "", f"gateway unreachable: {type(e).__name__}: {e}"



def _doc_allowlist():
    """Which uploaded documents this run may read.

    The agent sets ARIA_DOC_IDS when it spawns this server (one per skill
    invocation), so a conversation that turned documents off gets none, and a
    disabled document is excluded. Unset means "no document filtering".

    Fails CLOSED: if the variable is set but unreadable, return an empty set
    rather than every document.
    """
    raw = os.environ.get("ARIA_DOC_IDS")
    if raw is None:
        return None
    raw = raw.strip()
    if not raw or raw == "*":
        return None if raw == "*" else set()
    try:
        return {p for p in raw.split(",") if p}
    except Exception:
        return set()




@mcp.tool()
def read_document(doc_id: str, start_chunk: int = 0, count: int = 24) -> ReadDocumentOut:
    """Read an indexed document in order, from the chunk you name.

    `search_knowledge` ranks chunks by similarity to a phrase, which answers
    "what does it say about X" and cannot answer "read this document": on a
    51-chunk source it returns the handful of chunks that resemble the wording,
    and the rest is never seen. Use this for anything that treats the document
    as the subject — summarising it, walking its sections, checking whether an
    early claim survives to the end, or answering "what is in section 4".

    Returns the chunks' FULL text in document order with page and heading
    context, and `next_start` to continue from. Nothing is truncated inside a
    chunk. Call it again with `next_start` until it comes back without one.

    Only documents the conversation is allowed to read are returned: one that
    is switched off, or still indexing, is refused rather than answered from
    memory. Example: read_document("doc-1a2b3c4d5e")."""
    allowed = _doc_allowlist()
    if allowed is not None and doc_id not in allowed:
        return {"ok": False,
                "error": ("this document is not available to this conversation "
                          "— it is switched off for search, or documents are "
                          "off for this thread. Say so rather than guessing "
                          "what it contains."),
                "doc_id": doc_id}
    data = _memory._get(f"/v1/documents/{doc_id}/text",
                        {"start": max(0, int(start_chunk or 0)),
                         "count": max(1, min(int(count or 24), 200))}) or {}
    if data.get("error") or not data.get("chunks") and not data.get("total_chunks"):
        return {"ok": False, "doc_id": doc_id,
                "error": str(data.get("error")
                             or "the document could not be read (it may not "
                                "exist or its bytes are gone)")[:200]}
    chunks = data.get("chunks") or []
    body = "\n\n".join(
        "### chunk {} · {} · page {}{}".format(
            c.get("index"), c.get("kind"), c.get("page") or "?",
            (" · " + " > ".join(str(h) for h in (c.get("heading_path") or [])
                               if h)) if c.get("heading_path") else "")
        + "\n" + str(c.get("text") or "")
        for c in chunks)
    return {"ok": True, "doc_id": data.get("document_id") or doc_id,
            "filename": data.get("filename") or "",
            "status": data.get("status") or "",
            "total_chunks": data.get("total_chunks") or 0,
            "start": data.get("start") or 0,
            "returned_chunks": len(chunks),
            "next_start": data.get("next_start"),
            "text": body}


@mcp.tool()
def search_knowledge(query: str, k: int = 5) -> list[dict]:
    """Vector search over indexed `fact` chunks. Returns up to k ranked chunks with provenance. Call this rather than re-fetching URLs or re-reading source files whenever Memory already contains indexed chunks for the topic — that is the whole point of having indexed the corpus. Example: search_knowledge("authentication flow", 5)."""
    items = _memory.read(query, kinds=["fact"], top_k=k, doc_ids=_doc_allowlist())
    return [
        {
            "id": item.id,
            "descriptor": item.descriptor,
            "source": item.source,
            "chunk": item.value.get("chunk") or "",
            "metadata": {k_: v for k_, v in item.value.items() if k_ != "chunk"},
        }
        for item in items
    ]



# ── document indexing (Session 7) ───────────────────────────────────────────

def _read_for_index(path: str) -> tuple[str, str]:
    """Return (content, source_label) for an indexable file or artifact."""
    if path.startswith("art:"):
        return _artifacts.get_bytes(path).decode("utf-8", errors="replace"), path
    p = _safe(path)
    return p.read_text(encoding="utf-8"), f"sandbox:{path}"


def _chunk_text(text: str, size: int = 400, overlap: int = 80) -> list[str]:
    """Sliding-window chunking by word count. FALLBACK ONLY now: the canonical
    chunker is `documents.chunker` (reached via `_canonical_chunks`), which keeps
    sentences, headings and table headers intact. This runs only when the
    gateway is unreachable, so indexing still works offline."""
    words = text.split()
    if not words:
        return []
    chunks: list[str] = []
    stride = max(1, size - overlap)
    i = 0
    while i < len(words):
        chunks.append(" ".join(words[i:i + size]))
        if i + size >= len(words):
            break
        i += stride
    return chunks


def _canonical_chunks(text: str, chunk_size: int, overlap: int) -> list[str]:
    """Chunk with the SAME chunker uploads use (`documents.chunker`).

    The local `_chunk_text` is the old sliding window that cut mid-sentence;
    it is only a fallback for when the gateway is unreachable, so indexing
    still works offline. Overlap follows the canonical sentence-based
    fraction (the endpoint takes only the target size).
    """
    try:
        with httpx.Client(timeout=30, follow_redirects=True,
                          headers=_gw_headers()) as client:
            r = client.post(f"{_GW}/v1/documents/chunk",
                            json={"text": text, "target_words": chunk_size})
            if r.status_code == 200:
                got = [str(c.get("text") or "")
                       for c in (r.json().get("chunks") or [])]
                got = [c for c in got if c.strip()]
                if got:
                    return got
    except Exception:  # noqa: BLE001 - never break the MCP stream
        pass
    return _chunk_text(text, size=chunk_size, overlap=overlap)


@mcp.tool()
def index_document(path: str, chunk_size: int = 150, overlap: int = 30,
                   doc_version: str = "1") -> IndexDocumentOut:
    """Chunk a sandbox file or artifact and write each chunk into the memory document drawer as a sourced span (doc id + version + chunk index — Phase 5 drawers). Use this when the content must remain retrievable across later turns or runs (an indexing step before later vector queries). Re-index with a bumped `doc_version` when the file changes: the new version becomes current and older chunks hide from recall (reviewable, never deleted). For one-shot inspection of a known file's contents in this turn, prefer `read_file` instead. Example: index_document("notes/spec.md")."""
    text, source = _read_for_index(path)
    if not text.strip():
        return {"path": path, "source": source, "chunks_indexed": 0, "warning": "empty content"}
    chunks = _canonical_chunks(text, chunk_size, overlap)
    run_id = f"index-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    doc_id = source  # stable address: sandbox path or artifact id
    indexed = 0
    for i, chunk in enumerate(chunks):
        preview = chunk[:120].replace("\n", " ")
        descriptor = f"[{source} v{doc_version} chunk {i+1}/{len(chunks)}] {preview}"
        _memory.add_fact(
            descriptor=descriptor,
            value={
                "chunk": chunk,
                "chunk_index": i,
                "total_chunks": len(chunks),
                "source": source,
                "doc_id": doc_id,
                "doc_version": doc_version,
            },
            doc={"doc_id": doc_id, "version": doc_version,
                 "chunk_index": i, "total_chunks": len(chunks)},
            source=source,
            run_id=run_id,
        )
        indexed += 1
    return {
        "path": path,
        "source": source,
        "doc_id": doc_id,
        "doc_version": doc_version,
        "chunks_indexed": indexed,
        "chunk_size": chunk_size,
        "overlap": overlap,
    }




# NOT an MCP tool. This is a helper `render_document` calls to tell the model
# what it actually delivered, and it used to carry `@mcp.tool()`, which put a
# private helper in the advertised catalogue and on the Skills page as
# `_doc_stats`. A model could call it directly and get a word count instead of
# rendering a document. The underscore said "internal"; the decorator said the
# opposite.
def _doc_stats(spec: dict, fmt: str) -> dict:
    """What the document actually contains, so the model can check itself.

    The delivered word count is the missing feedback signal: without it the
    model wrote whatever felt long enough and could not tell a 2,000-word
    report from a 200-word stub. Counting from the spec is exact enough and
    costs nothing - no re-parse of the binary."""
    words = 0
    sections = 0

    def _count(v) -> int:
        if v is None:
            return 0
        if isinstance(v, (list, tuple)):
            return sum(_count(x) for x in v)
        if isinstance(v, dict):
            return sum(_count(x) for x in v.values())
        return len(str(v).split())

    for b in (spec.get("blocks") or []):
        if not isinstance(b, dict):
            continue
        t = str(b.get("type") or "").lower()
        if t == "heading" and int(b.get("level") or 1) == 1:
            sections += 1
        words += _count(b.get("text")) + _count(b.get("items"))
        words += _count(b.get("header")) + _count(b.get("rows"))
        if t == "chart":
            words += _count(b.get("categories")) + _count(b.get("series"))
        if t == "cover":
            sections = 0  # a cover title is not a section
    for s in (spec.get("sheets") or []):
        if isinstance(s, dict):
            words += _count(s.get("header")) + _count(s.get("rows"))
    words += _count(spec.get("title")) + _count(spec.get("subtitle"))
    return {"words": words, "sections": sections, "format": fmt}


# Registered as a REAL MCP tool. It was a bare function, so it was absent
# from the advertised tool list and every model call for it came back
# "Unknown tool: render_document". A run only ever produced a file when the
# model happened to also write the spec as JSON data for the in-process
# fallback - which is why roughly half of all runs rendered nothing.
@mcp.tool()
def render_document(format: str, title: str, blocks: list = None,
                    sheets: list = None, subtitle: str = "",
                    author_name: str = "", toc: bool = False,
                    running_header: str = "", page_size: str = "",
                    orientation: str = "", margins: str = "",
                    columns: int = 0, style: str = "",
                    citation_style: str = "", references: list = None,
                    slide_size: str = "", typeset: str = "") -> RenderDocumentOut:
    """Render a document and return a downloadable artifact.

    Formats: pdf, pptx, docx, xlsx (layout engines) and md, html, csv, json,
    epub (serialisations of the same block model — no layout engine).

    `blocks` is a list of content blocks, each a dict:
      {"type": "heading",   "level": 1-3, "text": "..."}
      {"type": "paragraph", "text": "... **bold**, `code`, [link](url)"}
      {"type": "bullets" | "numbers", "items": ["...", "..."]}
      {"type": "quote",     "text": "..."}
      {"type": "table",     "header": ["A","B"], "rows": [["1","2"]]}
      {"type": "chart",     "kind": "bar|line|pie", "categories": [...],
                            "series": [{"name": "...", "data": [1,2]}],
                            "title": "..."}
      {"type": "image",     "document": "<uploaded doc id>", "page": 1,
                            "caption": "..."}
      {"type": "cover",     "title": "...", "subtitle": "...",
                            "meta": ["..."]}
      {"type": "pagebreak"}

    `toc=True` numbers the level 1 sections and adds a contents list (pdf).
    `running_header` puts short text in the page header.

    A chart is drawn as vectors in pdf, is a NATIVE editable chart in pptx,
    and degrades to a data table in docx. An `image` reuses a figure from a
    document the user already uploaded - there is no URL fetching.

    PAGE AND TYPE SYSTEM - these are how you get a document that reads as
    designed rather than dumped:
      page_size       "a4" (default), "letter", "legal", "a3", "a5", "b5",
                     "tabloid", "statement", "executive", "royal", "pocket"...
      orientation     "portrait" (default) | "landscape"
      margins         "narrow" | "normal" | "moderate" (default) | "wide" |
                     "generous"
      columns         1-3 text columns
      style           the typographic system - pick by what the document IS:
                       report (default), brief, memo, academic, whitepaper,
                       manual, newsletter (2-column), technical, book, plain
      citation_style  how to set the reference list:
                       apa, mla, chicago, harvard (alphabetical) |
                       ieee, vancouver, ama (numbered, by citation order) |
                       bluebook, oscola
      references      [{"authors": "...", "year": "...", "title": "...",
                       "container": "...", "volume": "...", "issue": "...",
                       "pages": "...", "url": "..."}]
      slide_size      pptx: "16:9" (default), "4:3", "16:10", "a4", "1:1"...

    For xlsx you may instead pass `sheets`: [{"name","header","rows"}].
    xlsx also renders one sheet per `table` block if `sheets` is omitted.

    `typeset` (pdf only): "latex" typesets the whole document with a real
    TeX engine. Use it whenever the document contains MATHEMATICS - write
    inline maths as `$...$` and display maths as `\\[...\\]` and it is SET,
    not printed. It also buys TeX hyphenation, real small caps and proper
    table rules. Leave it empty for prose documents: the default renderer is
    faster and needs no TeX install. Currency is safe on both paths
    (`$5 per seat` stays money).

    Returns {"ok": true, "artifact": "art:...", "filename", "format",
    "bytes", "stats"} on success. The file is stored as an artifact and the
    console offers it as a download; report the filename to the user. Copy
    the artifact handle EXACTLY as returned - an invented one is not a file.

    Example: render_document("pdf", "Q3 Report", blocks=[
      {"type": "heading", "level": 1, "text": "Summary"},
      {"type": "paragraph", "text": "Revenue grew 12%."}])
    """
    fmt = str(format or "").strip().lower()
    _FORMATS = ("pdf", "pptx", "docx", "xlsx", "md", "markdown", "html",
                "csv", "json", "epub", "odt", "ods", "typst")
    if fmt not in _FORMATS:
        return {"ok": False, "error": f"format must be one of {', '.join(_FORMATS)}, "
                                     f"got {format!r}"}
    spec: dict = {"title": str(title or "").strip()[:200]}
    if subtitle:
        spec["subtitle"] = str(subtitle)[:300]
    if author_name:
        spec["author"] = str(author_name)[:120]
    # Front matter, page setup and the type system. Without these parameters
    # the model could not ask for a contents list, a running header or a
    # Letter page: the features existed in the gateway and were unreachable
    # from the only entry point that matters.
    if toc:
        spec["toc"] = True
    if running_header:
        spec["running_header"] = str(running_header)[:120]
    for key, val in (("page_size", page_size), ("orientation", orientation),
                     ("margins", margins), ("style", style),
                     ("citation_style", citation_style),
                     ("slide_size", slide_size)):
        if val:
            spec[key] = str(val)[:40]
    if columns:
        try:
            spec["columns"] = max(1, min(3, int(columns)))
        except (TypeError, ValueError):
            pass
    if isinstance(references, list) and references:
        spec["references"] = [r for r in references[:200]
                              if isinstance(r, (dict, str))]
    if (typeset or "").strip().lower() in ("latex", "tex", "tectonic"):
        # Only pdf has a TeX path; silently asking for it on a deck would
        # look like it worked and change nothing.
        if fmt == "pdf":
            spec["engine"] = "latex"
    if isinstance(blocks, list) and blocks:
        # Clip before the wire: a runaway list is a client bug, and the
        # gateway would 400 on the whole document rather than trimming.
        spec["blocks"] = [b for b in blocks[:400] if isinstance(b, dict)]
        # An image block may name an `art:` handle or a sandbox `path` — e.g. a
        # plot a sandbox/coder node just wrote with matplotlib. The gateway
        # renders in its OWN process and cannot read the agent's artifact store
        # or sandbox, so resolve the bytes HERE and inline them as base64
        # `data`, which the gateway's image normaliser decodes. A `document`
        # (uploaded doc id) is left alone: the gateway resolves that against
        # its own document store.
        import base64 as _b64
        for _b in spec["blocks"]:
            if not isinstance(_b, dict):
                continue
            if str(_b.get("type") or "").strip().lower() != "image":
                continue
            _src = str(_b.get("artifact") or _b.get("path") or "").strip()
            if not _src or _b.get("document"):
                continue
            _blob, _name, _err = _read_blob(_src)
            if _err or not _blob:
                # Leave it for the gateway to reject with a clear reason rather
                # than dropping the block silently.
                continue
            _b["data"] = _b64.b64encode(_blob).decode("ascii")
            _b["ext"] = (_name.rsplit(".", 1)[-1].lower()
                         if "." in _name else "png")
            _b.pop("artifact", None)
            _b.pop("path", None)
    if isinstance(sheets, list) and sheets:
        spec["sheets"] = [s for s in sheets[:20] if isinstance(s, dict)]
    if not spec.get("blocks") and not spec.get("sheets") and not spec["title"]:
        return {"ok": False, "error": "nothing to render: pass a title, blocks "
                                      "or sheets"}

    # A title alone is not a document. This guard used to accept one, so a
    # model that put its whole spec in a "render_document" key instead of
    # calling the tool produced a cover + TOC + blank page + references and
    # called it success - 9 words across 4 pages. The block list it DID pass
    # contained only a `cover`, so counting blocks was not enough; these are
    # the types that carry no body text.
    _chrome = ("cover", "pagebreak", "heading", "toc")
    _body = [b for b in (spec.get("blocks") or [])
             if isinstance(b, dict)
             and str(b.get("type") or "").lower() not in _chrome]
    if not _body and not spec.get("sheets"):
        seen = sorted({str(b.get("type") or "?").lower()
                       for b in (spec.get("blocks") or [])
                       if isinstance(b, dict)}) or ["none"]
        return {"ok": False,
                "error": ("no content blocks: the document would render as a "
                          "blank shell. Pass real content - at least one "
                          'paragraph, bullets, numbers, table, quote, chart or '
                          f"image block (got only: {', '.join(seen)}). Call "
                          "render_document again with the full document.")}
    # Front matter with nothing to index is what produced the literal
    # "0 Placeholder for table of contents" page and the blank page after it.
    if spec.get("toc") and not _body:
        # Unreachable while the guard above is in place, kept so the two never
        # drift: the TOC is what rendered as "0 Placeholder for table of
        # contents" with no headings behind it.
        spec.pop("toc")

    try:
        with httpx.Client(timeout=120, follow_redirects=True,
                          headers=_gw_headers()) as client:
            r = client.post(f"{_GW}/v1/docgen",
                            json={"format": fmt, "spec": spec})
            if r.status_code == 401:
                return {"ok": False, "error": "gateway rejected our token (401)"}
            if r.status_code >= 400:
                try:
                    detail = r.json().get("error") or r.text[:200]
                except Exception:
                    detail = r.text[:200]
                return {"ok": False, "error": str(detail)[:300]}
            blob = r.content
            disp = r.headers.get("content-disposition", "")
    except Exception as e:
        return {"ok": False,
                "error": f"gateway unreachable: {type(e).__name__}: {e}"}

    if not blob:
        return {"ok": False, "error": "the gateway returned an empty file"}
    fname = disp.split("filename=")[-1].strip('"; ') if "filename=" in disp else f"document.{fmt}"
    # Store as an artifact: content-addressed, deduped, and downloadable
    # from the console. The descriptor becomes the download filename, so it
    # is sanitised here — agent-written titles carry parentheses, colons and
    # non-ASCII that produce a Content-Disposition the browser refuses.
    safe_desc = re.sub(r"[^\w .\-]+", " ", spec.get("title") or "document")
    safe_desc = re.sub(r"\s+", " ", safe_desc).strip()[:80] or "document"
    try:
        import artifacts as _arts
        art_id = _arts.put(blob, content_type=r.headers.get("content-type", ""),
                           source=f"author:{fmt}",
                           descriptor=f"{safe_desc} ({fmt})")
    except Exception as e:
        return {"ok": False,
                "error": f"rendered but could not store the artifact: {e}"}
    return {"ok": True, "artifact": art_id, "filename": fname, "format": fmt,
            "bytes": len(blob),
            "blocks": len(spec.get("blocks") or []),
            "stats": _doc_stats(spec, fmt),
            "note": "Report this filename to the user; the console offers it "
                    "as a download. `stats.words` is what you actually "
                    "delivered — if it is far below the length you were asked "
                    "for, expand the content and render again."}


@mcp.tool()
def save_as_document(path: str, filename: str = "") -> SaveAsDocumentOut:
    """Save a file you already produced into the user's Documents section.

    Use this when the user says "save that to my docs", "keep this for later",
    or "put it in my documents" — about a file that already exists in the
    sandbox. It is the bridge the console needs: `render_document` produces a
    downloadable artifact, and `create_file` writes into the sandbox, but
    neither of those appears in the Documents list, which is a separate store
    on the gateway.

    `path` is a sandbox path, or an `art:<id>` handle from render_document.
    The file is indexed for search afterwards, so say so rather than implying
    it is only filed away.

    Example: save_as_document("art:a1b2c3d4e5f6a7b8")
    Example: save_as_document("out/report.md", filename="report.md")"""
    src = (path or "").strip()
    if not src:
        return {"ok": False, "error": "path is required"}
    blob, name, err = _read_blob(src)
    if err:
        return {"ok": False, "error": err}
    name = (filename or "").strip() or name or "document"
    # Provenance, so a saved file is not indistinguishable from an upload: an
    # `art:` handle already knows which section produced it, and that is the
    # folder it belongs in.
    fields = {"origin": "saved", "origin_ref": src[:300],
              "folder_name": "Saved", "title": name[:200]}
    art_id = src if src.startswith("art:") else ""
    try:
        import artifacts as _arts
        if art_id:
            meta = _arts.get_meta(art_id)
            if getattr(meta, "origin", ""):
                folder, origin = _arts.filing_for(meta.origin)
                fields["origin"], fields["folder_name"] = origin, folder
            if getattr(meta, "document_id", ""):
                # Already indexed. A second copy would carry the same chunks
                # twice into retrieval and give the agent two answers to one
                # source.
                return {"ok": True, "document_id": meta.document_id,
                        "filename": name, "already_indexed": True,
                        "note": "this artifact is already in your Documents "
                                "and searchable"}
    except Exception:
        pass
    try:
        with httpx.Client(timeout=120, follow_redirects=True,
                          headers=_gw_headers()) as client:
            r = client.post(f"{_GW}/v1/documents",
                            files={"file": (name, blob)}, data=fields)
    except Exception as e:
        return {"ok": False,
                "error": f"gateway unreachable: {type(e).__name__}: {e}"}
    if r.status_code >= 400:
        try:
            detail = (r.json() or {}).get("error") or r.text[:200]
        except Exception:
            detail = r.text[:200]
        return {"ok": False, "status": r.status_code, "error": detail}
    try:
        doc = (r.json() or {}).get("document") or {}
    except Exception:
        doc = {}
    if art_id and doc.get("id"):
        try:
            import artifacts as _arts
            _arts.link_document(art_id, str(doc["id"]),
                                origin=fields["origin"])
        except Exception:
            pass
    return {"ok": True, "document_id": doc.get("id", ""), "filename": name,
            "bytes": len(blob),
            "note": "Saved to the user's Documents and indexed for search. "
                    "Tell them the filename, not the document id."}


def _read_blob(src: str) -> tuple[bytes, str, str]:
    """Bytes + filename for a sandbox path or an `art:` handle.

    Returns (b"", "", error) rather than raising, so every caller can report a
    bad path the same way instead of each inventing a message.
    """
    try:
        if src.startswith("art:"):
            import artifacts as _arts
            blob = _arts.get_bytes(src)
            name = ""
            # The descriptor doubles as the download filename, and carries the
            # extension ("Quarterly review (pdfx)"); strip that so the registry
            # detects the type from the name rather than from nothing.
            try:
                desc = (_arts.get_meta(src).descriptor or "").strip()
                m = re.match(r"^(.*?)\s*\(([a-z0-9]+)\)$", desc, re.I)
                name = f"{m.group(1).strip()}.{m.group(2)}" if m else desc
            except Exception:
                name = ""
            return blob, name, ""
        p = _safe(src)
        if not p.exists() or not p.is_file():
            return b"", "", f"no such file: {src}"
        return p.read_bytes(), p.name, ""
    except Exception as e:
        return b"", "", f"{type(e).__name__}: {e}"





