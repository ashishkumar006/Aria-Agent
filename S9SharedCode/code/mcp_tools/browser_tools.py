"""Browser tools over the per-session browser."""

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
from mcp_tools.models import (BrowserStatusOut, BrowserVerifyOut, ToolOut)  # noqa: E402
from mcp_tools.common import (annotations, asyncio, base64, fnmatch, json, os, re, shutil, sys, tempfile, time, threading, datetime, timezone, Path, _code_intel, _code_index, httpx, load_dotenv, FastMCP, _artifacts, _memory, _sandbox, MAX_SEARCH_RESULTS, SANDBOX, _extra_roots, _roots, _within, _safe, _VENDOR_DIRS, _is_secret_file, _refuse_secret, _walk_files, _READ_FILE_MAX_CHARS, _INJECT_PATTERNS, _INJECT_RE, _INVISIBLE_RE, _RULE_RE, UNTRUSTED_BANNER, neutralize_untrusted, _guard_url, _CACHE_DIR, _CACHE_TTL_S, _NEG_TTL_S, _CACHE_MAX_ENTRIES, _CACHE_ENABLED, _stats_path, _STATS_FLUSH_S, _cache_hits, _cache_misses, _stats_lock, _stats_flushed_at, _bump_stat, _cache_key, _document_stem, _strip_untrusted_envelope, _page_document_name, _store_page_as_document, _cache_read, _cache_write, _cache_evict, cache_stats, _inflight, _extract_page, _search_document_name, _store_hits_as_document, _GW, _gw_headers, _gw_integration, _gw_channel)  # noqa: F401,E402

# ── the browser, as tools ─────────────────────────────────────────────
# Aria has had a browser for a long time — as a DAG node. It has never had a
# browser as something an agent can *use*: zero `@mcp.tool()` verbs, no
# catalog entry, so no interactive surface could reach one, and the dev loop
# the studio exists for was impossible on principle. These are those tools,
# over the session-scoped context in `browser_session.py`.
#
# Three properties they must keep, because they are the widest door in the
# product:
#
#   * **One browser per studio session, not per run.** A login that dies with
#     the run is not a session. `ARIA_BROWSER_SID` carries the session id;
#     `ARIA_SESSION` is per-run so that one run's cost reads correctly.
#   * **It can see the machine's own services.** Reaching
#     `http://localhost:5173` is the point, not an oversight, so there is no
#     SSRF block here — which is exactly why these tools are granted per
#     surface and listed in the transcript rather than assumed.
#   * **Every claim about a page is evidence.** Each action returns the URL
#     and title it actually saw, snapshots carry an epoch so a stale mark is
#     refused instead of clicking whatever moved into its place, and
#     `browser_verify` answers with console errors, failed requests and a
#     screenshot rather than with the model's memory of what it typed.
def _browser_sid() -> str:
    sid = (os.environ.get("ARIA_BROWSER_SID") or "").strip()
    if sid:
        return sid
    # A CLI or skill-path call has no studio session. `ARIA_SESSION` is then
    # the only identity there is, and a browser keyed on it is per-run —
    # correct for a one-shot call, and `browser_status` says which it got.
    return (os.environ.get("ARIA_SESSION") or "default").strip()[:80] or "default"


def _brow():
    import browser_session as B
    return B, _browser_sid()


def _berr(e: Exception) -> dict:
    return {"ok": False, "error": f"{type(e).__name__}: {e}"[:600]}


@mcp.tool()
def browser_open(url: str, headed: bool = False) -> ToolOut:
    """Open a URL in THIS SESSION's browser, reusing the one already running.

    A login, a form state and an open dev server survive to the next call —
    which is the difference between a browser an agent uses and a screenshot
    service. `headed=True` asks for a visible window; it does not restart a
    running invisible one, because that would throw away the page in front of
    the person, so `browser_status` reports `need_restart` instead.

    Reaches anything this machine can, including `http://localhost:*` — that
    is the point, and the reason the capability is granted per surface."""
    B, sid = _brow()
    try:
        out = B.open_url(sid, url, headed=headed if headed else None)
        out["session"] = sid
        return out
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_status() -> BrowserStatusOut:
    """Is a browser running for this session, and what is in it."""
    B, sid = _brow()
    try:
        return {"ok": True, **B.status(sid), "session": sid}
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_snapshot(max_elements: int = 120) -> ToolOut:
    """The interactive elements of the current page, as addressable marks.

    `[3]<button role="submit">Save</button>` — and `mark: 3` is what
    `browser_click` takes. The marks belong to the snapshot's `epoch`: a click
    addressed to an old epoch is refused rather than aimed at whatever has
    since moved into those pixels."""
    B, sid = _brow()
    try:
        out = B.snapshot(sid, max_elements=max_elements)
        if out.get("ok"):
            out["tab_url_note"] = "marks are valid until the page changes"
        return out
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_read(kind: str = "text", limit: int = 6000) -> ToolOut:
    """Read the page: `text` (what a person sees), `html`, or `links`.

    `truncated` and `chars` come back with it, so a long page is known to be
    long rather than looked at as if it were complete."""
    B, sid = _brow()
    try:
        return B.read(sid, kind=kind, limit=limit)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_screenshot(full_page: bool = False) -> ToolOut:
    """A picture of the page, filed as a session artifact with a served URL."""
    B, sid = _brow()
    try:
        return B.screenshot(sid, full=full_page)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_click(mark: int = 0, selector: str = "", epoch: int = -1,
                  double: bool = False) -> ToolOut:
    """Click a snapshot mark or a CSS selector, then report the page after.

    The result is the URL and title the click ACTUALLY produced plus any
    console error it raised, because "I clicked Save" and "the record saved"
    are different claims and only the second one is worth acting on."""
    B, sid = _brow()
    try:
        return B.act(sid, "double" if double else "click", mark=mark,
                     selector=selector, epoch=epoch)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_fill(text: str, mark: int = 0, selector: str = "", epoch: int = -1,
                 clear_first: bool = False) -> ToolOut:
    """Type into a field (mark or selector). `clear_first` uses fill();
    otherwise the keys are typed into whatever the click focused."""
    B, sid = _brow()
    try:
        return B.act(sid, "fill" if clear_first else "type", mark=mark,
                     selector=selector, text=text, epoch=epoch)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_press(key: str = "Enter") -> ToolOut:
    """One keystroke to the focused element (Enter, Tab, Escape, …)."""
    B, sid = _brow()
    try:
        return B.act(sid, "press", key=key or "Enter")
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_scroll(dx: int = 0, dy: int = 600) -> ToolOut:
    """Scroll the page by a pixel amount, in the main frame."""
    B, sid = _brow()
    try:
        return B.act(sid, "scroll", x=dx, y=dy)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_history(back: bool = True) -> ToolOut:
    """Go back or forward in this tab's own history."""
    B, sid = _brow()
    try:
        return B.act(sid, "back" if back else "forward")
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_wait(selector: str = "", state: str = "visible", ms: int = 5000) -> ToolOut:
    """Wait for a real condition instead of sleeping.

    `selector` empty means "wait for the network to go idle". The skill's
    browser could only `asyncio.sleep`, so a slow page looked like a broken one
    and a fast page was still waited on. Says which condition, and for how
    long, when it does not happen."""
    B, sid = _brow()
    try:
        return B.wait(sid, selector=selector, state=state, ms=ms)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_console(errors_only: bool = True) -> ToolOut:
    """What the page's JavaScript said — console output and uncaught errors.

    This listener did not exist anywhere in Aria before, which is the single
    reason a coding agent could not verify its own front-end change: the page
    throws, the agent sees nothing, and edits the file again on a guess.
    `dropped` says how many the ring overflowed, so an overflowing app is not
    silently read as a quiet one."""
    B, sid = _brow()
    try:
        return B.events(sid, "console", errors_only=errors_only)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_network(errors_only: bool = False) -> ToolOut:
    """Every request this page made and the status it got back."""
    B, sid = _brow()
    try:
        return B.events(sid, "network", errors_only=errors_only)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_tab(action: str = "list", url: str = "", index: int = 0) -> ToolOut:
    """Tabs: `list`, `new`, `select`, `close`. Up to 8 per session.

    The last tab is not closable — close the browser for that — so a session
    cannot end up with a context holding no page that every later call then
    has to re-create."""
    B, sid = _brow()
    try:
        a = (action or "list").strip().lower()
        if a == "list":
            return B.tabs(sid)
        if a == "new":
            return B.tab_new(sid, url)
        if a == "select":
            return B.tab_select(sid, index)
        if a == "close":
            return B.tab_close(sid, index)
        return {"ok": False, "error": f"unknown tab action {a!r}"}
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_evaluate(script: str) -> ToolOut:
    """Run JavaScript in the page and return the value. Capped, and the cap
    is stated.

    An escape hatch with a purpose: read a computed style, check whether the
    app's store really updated. It is also the one browser tool that can loop
    forever, which is why it is bounded and why a page that will not answer is
    reported rather than retried."""
    B, sid = _brow()
    try:
        return B.evaluate(sid, script)
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_verify(url: str = "", expect_text: str = "", expect_selector: str = "",
                   wait_ms: int = 6000, screenshot: bool = True) -> BrowserVerifyOut:
    """Did the page actually work? One call, with the evidence.

    This is the dev loop's answer question: navigate, wait for a real
    condition, assert the text or element the change was supposed to produce,
    then collect the console errors, the failed requests and a screenshot.

    The verdict is built from what the page said, not from what the caller
    hoped: `passed` is only true when every assertion held AND no page error
    appeared after the navigation. An empty run is reported as
    `nothing_checked` rather than a pass, because a verification that asserts
    nothing is how a broken page gets signed off."""
    B, sid = _brow()
    try:
        before = B.events(sid, "console", errors_only=True)
        nav = {}
        if url:
            nav = B.open_url(sid, url)
            if not nav.get("ok"):
                return {**nav, "passed": False,
                        "reason": "the navigation itself failed"}
        page = ""
        if expect_selector:
            page = B.wait(sid, selector=expect_selector, state="visible",
                          ms=wait_ms)
            if not page.get("ok"):
                return {"ok": True, "passed": False, "url": nav.get("url", ""),
                        "reason": page.get("error"),
                        "assertions": [{"kind": "selector",
                                         "expect": expect_selector, "ok": False}]}
        read = B.read(sid, "text", 20_000)
        errors = B.events(sid, "console", errors_only=True)
        net = B.events(sid, "network", errors_only=True)
        checks: list = []
        if expect_selector:
            checks.append({"kind": "selector", "expect": expect_selector,
                           "ok": bool(page.get("ok"))})
        if expect_text:
            checks.append({"kind": "text", "expect": expect_text[:120],
                           "ok": expect_text in (read.get("text") or "")})
        shot = B.screenshot(sid) if screenshot else {}
        new_errors = len(errors.get("events") or []) - len(before.get("events") or [])
        verdict = {
            "ok": True,
            "passed": bool(checks) and all(c["ok"] for c in checks)
            and new_errors <= 0,
            "nothing_checked": not checks,
            "url": (nav.get("url") or errors.get("url") or ""),
            "title": nav.get("title") or "",
            "assertions": checks,
            "console_errors": [e.get("text") for e in (errors.get("events") or [])
                               if e.get("level") == "error"][-10:],
            "new_console_errors": max(0, new_errors),
            "failed_requests": [f"{r.get('status')} {r.get('url')}"
                                for r in (net.get("events") or [])
                                if (r.get("status") or 0) >= 400][-10:],
            "screenshot": shot.get("url") or "",
            "text_excerpt": (read.get("text") or "")[:1200],
        }
        if verdict["nothing_checked"]:
            verdict["reason"] = ("no assertion was given, so nothing was "
                                 "checked — this is not a pass")
        return verdict
    except Exception as e:
        return _berr(e)


@mcp.tool()
def browser_close() -> ToolOut:
    """Close this session's browser. Frees the Chromium process."""
    B, sid = _brow()
    try:
        return B.close(sid)
    except Exception as e:
        return _berr(e)



