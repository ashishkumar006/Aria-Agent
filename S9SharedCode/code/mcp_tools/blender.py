"""Blender bridge tools."""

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
from mcp_tools.models import (BlenderPartOpOut, ToolOut)  # noqa: E402
from mcp_tools.common import (annotations, asyncio, base64, fnmatch, json, os, re, shutil, sys, tempfile, time, threading, datetime, timezone, Path, _code_intel, _code_index, httpx, load_dotenv, FastMCP, _artifacts, _memory, _sandbox, MAX_SEARCH_RESULTS, SANDBOX, _extra_roots, _roots, _within, _safe, _VENDOR_DIRS, _is_secret_file, _refuse_secret, _walk_files, _READ_FILE_MAX_CHARS, _INJECT_PATTERNS, _INJECT_RE, _INVISIBLE_RE, _RULE_RE, UNTRUSTED_BANNER, neutralize_untrusted, _guard_url, _CACHE_DIR, _CACHE_TTL_S, _NEG_TTL_S, _CACHE_MAX_ENTRIES, _CACHE_ENABLED, _stats_path, _STATS_FLUSH_S, _cache_hits, _cache_misses, _stats_lock, _stats_flushed_at, _bump_stat, _cache_key, _document_stem, _strip_untrusted_envelope, _page_document_name, _store_page_as_document, _cache_read, _cache_write, _cache_evict, cache_stats, _inflight, _extract_page, _search_document_name, _store_hits_as_document, _GW, _gw_headers, _gw_integration, _gw_channel)  # noqa: F401,E402

# ── Blender bridge tools ────────────────────────────────────────────────────
# These call the live Blender addon through blender_service. The agent gets a
# generic capability surface instead of a hand-written wrapper per Blender
# feature: catalog discovers operators/RNA, op invokes one, and part_op saves
# the measured result as a new Parts version.

def _blender():
    import blender_service as _bs
    return _bs


def _resolve_part_ref(ref: str) -> dict:
    import parts_store as store
    text = (ref or "").strip()
    rows = store.list_parts()
    hit = next((p for p in rows if p.get("id") == text), None)
    if hit:
        return hit
    exact = [p for p in rows if str(p.get("name", "")).lower() == text.lower()]
    if len(exact) == 1:
        return exact[0]
    matches = [p for p in rows if text.lower() in str(p.get("name", "")).lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError(f"no saved part matches {ref!r}")
    raise ValueError("part name is ambiguous: " + ", ".join(
        f"{p['name']} ({p['id']})" for p in matches[:6]))


@mcp.tool()
def blender_status() -> ToolOut:
    """Report whether the Blender executable, live GUI session and headless
    worker are available, with their versions and workspace paths."""
    try:
        return {"ok": True, **_blender().status()}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def blender_catalog(query: str = "", limit: int = 30) -> ToolOut:
    """Discover Blender operators and their parameters from Blender's own RNA.

    Call this before guessing an operator or parameter. A query such as
    "boolean", "remesh", "uv" or "sculpt" narrows the result; without a query
    the response returns group counts and a sample.
    """
    try:
        return {"ok": True, **_blender().catalog(query, max(1, min(limit, 100)))}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def blender_part_op(part: str, operator: str, version: str = "",
                    params: dict | None = None) -> BlenderPartOpOut:
    """Run one Blender operator on a saved part version and save the result as
    a new immutable version. `operator` is a bpy.ops id such as
    `object.modifier_add`; `params` are its parameters. Modifier stacks are
    applied before the result is measured. This is the versioned mutation tool;
    use blender_catalog to discover the operator and parameter names."""
    try:
        import parts_store as store
        row = _resolve_part_ref(part)
        out = _blender().run_mesh_op(row["id"], version or None, operator,
                                     params or {})
        p = out.get("part") or {}
        return {"ok": True, "part_id": p.get("id"),
                "version": p.get("current_version"), "faces": p.get("faces"),
                "operator": operator,
                "versions": [v.get("id") for v in p.get("versions", [])],
                "note": "Saved as a new version; the previous version is untouched."}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:800]}


@mcp.tool()
def blender_part_render(part: str, version: str = "", width: int = 1024,
                        height: int = 1024, samples: int = 32) -> ToolOut:
    """Render a saved part version with headless Blender (EEVEE) and return
    the PNG path and size. This does not create a geometry version."""
    try:
        row = _resolve_part_ref(part)
        out = _blender().render(row["id"], version or None,
                                width=max(64, min(width, 4096)),
                                height=max(64, min(height, 4096)),
                                samples=max(1, min(samples, 256)))
        out.pop("image_base64", None)
        return {"ok": True, **out}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:800]}


@mcp.tool()
def blender_rna_get(path: str) -> ToolOut:
    """Read a Blender RNA path, e.g. bpy.data.objects['Cube'].modifiers[0].name
    or bpy.context.scene.render.engine. The live worker must be available."""
    try:
        return {"ok": True, **_blender().WORKER.call("rna_get", {"path": path})}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:800]}


@mcp.tool()
def blender_rna_set(path: str, value: object) -> ToolOut:
    """Set a Blender RNA path on the live worker. This is a direct data edit;
    pair it with a subsequent blender_part_op or export to persist a version."""
    try:
        return {"ok": True, **_blender().WORKER.call(
            "rna_set", {"path": path, "value": value})}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:800]}


@mcp.tool()
def blender_python(code: str) -> ToolOut:
    """Execute Python inside the Blender worker for operations not covered by
    the operator/RNA tools. Disabled unless the agent host starts with
    ARIA_BLENDER_ALLOW_PYTHON=1; this is a powerful, unrestricted escape hatch
    and should only be enabled with explicit user approval."""
    import os
    if os.environ.get("ARIA_BLENDER_ALLOW_PYTHON") != "1":
        return {"ok": False, "error": "Blender Python execution is disabled; "
                                      "set ARIA_BLENDER_ALLOW_PYTHON=1 on the agent host."}
    try:
        return {"ok": True, **_blender().WORKER.call("python", {"code": code},
                                                     timeout=300.0)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:800]}



