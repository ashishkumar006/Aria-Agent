"""General-assistant tools: comms, calendar, integrations, dispatchers."""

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
from mcp_tools.models import (DiscordMessageOut, RecordObservationOut, RememberPreferenceOut, SendTelegramOut, SlackMessageOut, ToolOut)  # noqa: E402
from mcp_tools.common import (annotations, asyncio, base64, fnmatch, json, os, re, shutil, sys, tempfile, time, threading, datetime, timezone, Path, _code_intel, _code_index, httpx, load_dotenv, FastMCP, _artifacts, _memory, _sandbox, MAX_SEARCH_RESULTS, SANDBOX, _extra_roots, _roots, _within, _safe, _VENDOR_DIRS, _is_secret_file, _refuse_secret, _walk_files, _READ_FILE_MAX_CHARS, _INJECT_PATTERNS, _INJECT_RE, _INVISIBLE_RE, _RULE_RE, UNTRUSTED_BANNER, neutralize_untrusted, _guard_url, _CACHE_DIR, _CACHE_TTL_S, _NEG_TTL_S, _CACHE_MAX_ENTRIES, _CACHE_ENABLED, _stats_path, _STATS_FLUSH_S, _cache_hits, _cache_misses, _stats_lock, _stats_flushed_at, _bump_stat, _cache_key, _document_stem, _strip_untrusted_envelope, _page_document_name, _store_page_as_document, _cache_read, _cache_write, _cache_evict, cache_stats, _inflight, _extract_page, _search_document_name, _store_hits_as_document, _GW, _gw_headers, _gw_channel, _gw_integration)  # noqa: F401,E402
from mcp_tools.documents import _document_blob  # noqa: E402

# ── Batch 3: assistant gaps ─────────────────────────────────────────────
# calendar_query closes the read gap (create existed; "what's on today?"
# was unanswerable). delete_file/search_files complete sandbox CRUD: the
# coder skill could write but not grep or remove.

@mcp.tool()
def calendar_query(time_min: str = "", time_max: str = "",
                   max_results: int = 10) -> ToolOut:
    """List Google Calendar events (read-only, gateway-owned OAuth).
    Defaults to now → +7 days. `time_min`/`time_max` are RFC3339 datetimes.
    Example: calendar_query("2026-09-29T00:00:00+05:30", "2026-09-30T00:00:00+05:30")."""
    return _gw_integration("calendar", "list",
                           {"time_min": time_min, "time_max": time_max,
                            "max_results": max_results})



# ── Batch 4: comms read + archive ───────────────────────────────────────
# slack_history closes the read gap (send existed; "what did I miss?" was
# unanswerable). wayback_fetch recovers dead links and historical page
# versions — both free, both fail-soft.

@mcp.tool()
def slack_history(channel: str, limit: int = 20) -> ToolOut:
    """Read recent messages from a Slack channel (read-only, gateway-owned
    bot token). `channel` is a channel ID (C…); the bot must be a member.
    Example: slack_history("C0123456789", 10)."""
    return _gw_integration("slack", "history",
                           {"channel": channel, "limit": limit})


# ── integration tools (Session 9: general assistant) ────────────────────────
#
# These give the agent real-world "do something" capabilities. Every tool is
# fail-soft: if the relevant credentials are missing it returns a clear
# "not configured" dict instead of raising, so the agent can tell the user
# what to set up rather than crashing the run. Credentials come from env
# vars (see .env.example additions at the bottom of this file's docstring).


@mcp.tool()
def send_telegram(chat_id: str, message: str, document: str = "",
                  filename: str = "") -> SendTelegramOut:
    """Send a text message to a Telegram chat, optionally WITH A FILE.

    Credential lives on the gateway (TELEGRAM_BOT_TOKEN).
    `chat_id` is the numeric id (or @channel). `document` accepts a
    document id from the user's Documents (doc-...), an `art:` artifact
    handle, or a sandbox path - the file is uploaded as a Telegram
    document and `message` becomes its caption (max 1024 chars). Leave
    `document` empty to send plain text.

    Example: send_telegram("123456789", "Standup in 5 min")
    Example: send_telegram("123456789", "Here is the report",
                           document="doc-1a2b3c")
    """
    media = None
    if (document or "").strip():
        blob, name, err = _document_blob(document)
        if err:
            return {"ok": False, "error": f"could not attach {document!r}: {err}"}
        if not blob:
            return {"ok": False, "error": f"{document!r} has no bytes to send"}
        import base64 as _b64
        media = [{"filename": (filename or "").strip() or name
                  or f"{document.strip()}.pdf",
                  "data_b64": _b64.b64encode(blob).decode("ascii"),
                  "caption": message[:1024]}]
    d = _gw_channel("telegram", chat_id, message[:4096], media=media)
    if d.get("ok"):
        return {"ok": True, "result": {"message_id": d.get("msg_id")},
                "sent_file": bool(media)}
    return d


@mcp.tool()
def send_email(to: str, subject: str, body: str, document: str = "",
               filename: str = "", documents: list | None = None) -> ToolOut:
    """Send an email via Gmail (OAuth, no SMTP/app password). Credential
    lives on the gateway; thin forwarder preserving the legacy shape.

    `document` (or `documents`, a list) ATTACHES FILE(S) — each a document id
    (doc-...), an `art:` artifact handle, or a sandbox path. Use it for "email
    me that report" / "email the package": attach the files, do not just
    describe them. Leave empty for a plain email.

    Example: send_email("friend@example.com", "Hello", "Sent by Aria")
    Example: send_email("me@x.com", "Report", "See attached.", document="doc-1a2b3c")
    Example: send_email("me@x.com", "Package", "See attached.",
                        documents=["doc-pdf", "doc-pptx"])
    """
    args: dict = {"to": to, "subject": subject, "body": body}
    docs = [str(d) for d in (documents or []) if str(d or "").strip()]
    if (document or "").strip():
        docs = [document] + docs
    if docs:
        import base64 as _b64
        atts = []
        for d in docs[:8]:
            blob, name, err = _document_blob(d)
            if err or not blob:
                continue
            atts.append({
                "name": ((filename or "").strip() if len(docs) == 1 else "")
                        or name or "attachment",
                "data_b64": _b64.b64encode(blob).decode("ascii")})
        if atts:
            args["attachments"] = atts
    return _gw_integration("gmail", "send", args)


@mcp.tool()
def create_calendar_event(summary: str, start: str, end: str, description: str = "",
                         location: str = "", timezone: str = "UTC") -> ToolOut:
    """Create a Google Calendar event via the gateway (gateway-owned OAuth).
    `start`/`end` are ISO-8601 datetimes. Example:
    create_calendar_event("Dentist", "2026-09-01T10:00:00", "2026-09-01T11:00:00").
    Credential lives on the gateway; thin forwarder."""
    return _gw_integration("calendar", "create",
                           {"summary": summary, "start": start, "end": end,
                            "description": description, "location": location,
                            "timezone": timezone})


@mcp.tool()
def calendar_refresh_token(write_env: bool = True) -> ToolOut:
    """Exchange the Google Calendar OAuth2 refresh triple for a fresh access
    token. Credentials live on the gateway; when write_env=True the gateway
    writes the new token back to ITS .env so create_calendar_event keeps
    working past the ~1-hour expiry. Thin forwarder.
    Example: calendar_refresh_token()"""
    return _gw_integration("calendar", "refresh", {"write_env": write_env})


@mcp.tool()
def computer_action(action: str, params: dict) -> ToolOut:
    """Request a gated computer-use action on the user's machine.

    High-level actions (routed through the layered engine + safety gates):
      - drive_app   : run a natural-language GOAL against a desktop app.
                     params: {"goal": str, "app": str|null}
      - run_command : params: {"command": str}
      - read_file   : params: {"path": str}
      - write_file  : params: {"path": str, "content": str}
      - open_app    : params: {"app": str}

    Low-level daemon primitives (thin wrappers over cua-driver; require the
    daemon to be running): launch_app, get_accessibility_tree, get_window_state,
    click, type_text, press_key, hotkey, scroll, get_desktop_state, bring_to_front,
    kill_app, start_recording, stop_recording, replay_trajectory, list_apps.

    Returns a result dict; if `status` is 'pending' the action is waiting for
    the user to approve it in the web UI. 'dry-run' means nothing executed and
    no approval was created. Computer-use is disabled unless the host opted in
    via COMPUTER_USE_ENABLED. Example:
    computer_action("run_command", {"command": "echo hello"})."""
    from computer_use.tool import tool_dispatch
    return tool_dispatch(action, params)


@mcp.tool()
def remember_preference(preference: str, keywords: list | None = None,
                        supersedes: str | None = None) -> RememberPreferenceOut:
    """Record a standing user preference the user has just expressed.

    Call this when the user tells you how they like things to be done, or what
    to assume — units, tone, answer length, formatting, tooling, defaults,
    standing corrections ("always metric", "no emoji", "give me the code
    first"). A preference is a standing instruction, not a fact about the
    world: it will be recalled on later, unrelated tasks.

    Write `preference` as one sentence stating the rule, in the third person,
    carrying the concrete specifics a future run needs — "prefers metric
    units; never convert to imperial", not "prefers metric". Include dates,
    numbers, names and tool names, because that is what later recall keys off.

    `keywords` are retrieval handles (units, typing, reports…). Pass
    `supersedes` with the id of an earlier preference when the user CHANGES
    one, so the old rule is retired instead of contradicting the new one.

    Do NOT use this for facts about the world, for a one-off instruction about
    the current task only, or for anything secret or credential-shaped.
    Example: remember_preference("prefers metric units; never convert to imperial",
    keywords=["units","metric"]).
    """
    try:
        item = _memory.remember_preference(
            preference, keywords=[str(k) for k in (keywords or [])],
            supersedes=supersedes)
        return {"ok": True, "id": item.id, "kind": item.kind,
                "drawer": getattr(item, "drawer", None),
                "descriptor": item.descriptor}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}


@mcp.tool()
def recall_preferences(k: int = 10) -> list[dict]:
    """Every standing user preference on record, newest first.

    Skills already receive preferences as MEMORY HITS in their prompt, so use
    this only when you need the whole list rather than the top matches — for
    example when the user asks "what do you know about how I like things?".
    Example: recall_preferences(10)."""
    try:
        items = _memory.list_recent(limit=max(1, min(int(k or 10), 50)),
                                    kinds=["preference"])
        return [{"id": i.id, "preference": i.descriptor,
                 "keywords": list(i.keywords or [])[:8]}
                for i in items]
    except Exception as e:
        return [{"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}]


@mcp.tool()
def recall_observations(k: int = 10, min_confidence: float = 0.0) -> list[dict]:
    """What you have noticed about how this user works, with the evidence.

    Behavioural only: requests, corrections, how they like answers framed.
    Never a personality type, a motive, or a mental-health observation - the
    store rejects those rather than keeping them.

    Each entry carries the user's own words. Treat an observation as a
    hypothesis, not a fact: if the user does something that contradicts one,
    they win and the observation is stale.

    Example: recall_observations(10)"""
    try:
        return _memory.recall_observations(k=k, min_confidence=min_confidence)
    except Exception as e:
        return [{"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}]


@mcp.tool()
def record_observation(observation: str, evidence: str,
                       keywords: list[str] | None = None,
                       confidence: float = 0.8) -> RecordObservationOut:
    """Note something durable about how the user works, with their own words.

    Use when the user corrects you, states how they want things done, or
    pushes back on something: "always give me the date", "stop with the
    preamble", "shorter". Those are worth keeping; a passing mood is not.

    A background extractor already reads every chat turn, so you will often
    find this unnecessary — if it is, say so and move on rather than calling
    it anyway. Both paths go through one gate, so a correction noted here is
    never stored twice.

    `evidence` MUST be copied verbatim from what the user actually said. The
    store checks the quote against the conversation and discards anything it
    cannot find, so a paraphrase fails and only a real quote survives.

    Refuses personality labels, mental-health observations and inferences
    about motive - write the behaviour instead ("prefers short answers",
    not "impatient" or "anxious").

    Example: record_observation("wants a date on every factual claim",
                               "from now on always give me the date")"""
    try:
        verdict = _memory.submit_observation(
            observation, evidence, keywords=keywords, confidence=confidence)
        if verdict.get("status") == "rejected":
            return {"ok": False, "error": verdict.get("reason", "rejected")}
        if verdict.get("status") == "reinforced":
            return {"ok": True, "status": "reinforced",
                    "observation": verdict.get("observation"),
                    "note": "already on file; counted as another sighting"}
        return {"ok": True, "status": "new", "id": verdict.get("id"),
                "observation": verdict.get("observation")}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}



# ── Tier-1 integrations: GitHub, Slack, Notion, Gmail read ───────────────
# All follow the same convention as the existing tools: read the credential
# from the environment, return {"ok": False, "error": "..."} when unset, and
# never crash the MCP stdio stream on a missing key.

@mcp.tool()
def github_query(api_method: str, owner: str = "", repo: str = "",
                issue_number: int = 0, title: str = "", body: str = "",
                state: str = "open") -> ToolOut:
    """GitHub via REST API. Requires GITHUB_TOKEN. `api_method` is one of:
    list_issues, get_issue, create_issue, list_repos, search_code.
    Examples:
      github_query("list_issues", owner="octocat", repo="Hello-World")
      github_query("create_issue", owner="me", repo="proj", title="Bug", body="x")
      github_query("list_repos"). Credential lives on the gateway;
    thin forwarder."""
    return _gw_integration("github", "query",
                           {"api_method": api_method, "owner": owner, "repo": repo,
                            "issue_number": issue_number, "title": title,
                            "body": body, "state": state})


@mcp.tool()
def slack_message(channel: str, text: str) -> SlackMessageOut:
    """Post a message to a Slack channel. Credential lives on the gateway;
    thin forwarder. `channel` is '#general' or a channel id. Example:
    slack_message("#general", "Deploy finished")."""
    d = _gw_channel("slack", channel, text)
    if d.get("ok"):
        return {"ok": True, "ts": d.get("msg_id"), "channel": channel}
    return d


@mcp.tool()
def discord_message(channel: str, text: str) -> DiscordMessageOut:
    """Post a message to a Discord channel. Credential lives on the gateway;
    thin forwarder. `channel` is a channel id (bot must be invited with
    Send Messages permission). Example:
    discord_message("123456789", "Deploy finished")."""
    d = _gw_channel("discord", channel, text)
    if d.get("ok"):
        return {"ok": True, "ts": d.get("msg_id"), "channel": channel}
    return d


@mcp.tool()
def slack_refresh_token() -> ToolOut:
    """Exchange the Slack OAuth2 refresh triple for a fresh access token.
    Needed only when the Slack app has token rotation ON (12h expiry);
    without rotation the bot token never expires. Credentials live on the
    gateway; the gateway writes the new pair back to ITS .env so
    slack_message keeps working. Thin forwarder.
    Example: slack_refresh_token()"""
    return _gw_integration("slack", "refresh", {})


@mcp.tool()
def notion_query(api_method: str, page_id: str = "", database_id: str = "",
                 title: str = "", body: str = "") -> ToolOut:
    """Notion via REST API. Credential lives on the gateway; thin forwarder.
    `api_method` is one of: list_pages, get_page, create_page,
    query_database, append_text. Examples:
      notion_query("list_pages")
      notion_query("create_page", title="Meeting notes", body="Agenda...")
      notion_query("query_database", database_id="<id>")"""
    return _gw_integration("notion", "query",
                           {"api_method": api_method, "page_id": page_id,
                            "database_id": database_id, "title": title,
                            "body": body})


# ── GitHub (generic dispatcher) ────────────────────────────────────────────
@mcp.tool()
def github_get_user() -> ToolOut:
    """GitHub: the authenticated user (login, id, name, public_repos)."""
    return _gw_integration("github", "call", {"api_method": "get_user"})


@mcp.tool()
def github_list_repos(limit: int = 30) -> ToolOut:
    """GitHub: the authenticated user's repositories (name, full_name, private, url)."""
    return _gw_integration("github", "call", {"api_method": "list_repos", "limit": limit})


@mcp.tool()
def github_get_repo(owner: str, repo: str) -> ToolOut:
    """GitHub: repository metadata (description, default_branch, open_issues)."""
    return _gw_integration("github", "call", {"api_method": "get_repo", "owner": owner, "repo": repo})


@mcp.tool()
def github_read_file(owner: str, repo: str, path: str, ref: str = "") -> ToolOut:
    """GitHub: read a file's text (and blob sha) from a repository."""
    return _gw_integration("github", "call", {"api_method": "read_file", "owner": owner,
                                              "repo": repo, "path": path, "ref": ref})


@mcp.tool()
def github_list_issues(owner: str, repo: str, state: str = "open", limit: int = 30) -> ToolOut:
    """GitHub: list issues (pull requests excluded). state = open|closed|all."""
    return _gw_integration("github", "call", {"api_method": "list_issues", "owner": owner,
                                              "repo": repo, "state": state, "limit": limit})


@mcp.tool()
def github_create_issue(owner: str, repo: str, title: str, body: str = "") -> ToolOut:
    """GitHub: create an issue; returns its number and url."""
    return _gw_integration("github", "call", {"api_method": "create_issue", "owner": owner,
                                              "repo": repo, "title": title, "body": body})


@mcp.tool()
def github_update_issue(owner: str, repo: str, number: int, state: str = "closed",
                        title: str = "", body: str = "") -> ToolOut:
    """GitHub: update an issue (state=open|closed, optional title/body)."""
    return _gw_integration("github", "call", {"api_method": "update_issue", "owner": owner,
                                              "repo": repo, "number": number,
                                              "state": state, "title": title, "body": body})


@mcp.tool()
def github_comment_issue(owner: str, repo: str, number: int, body: str) -> ToolOut:
    """GitHub: comment on an issue or pull request."""
    return _gw_integration("github", "call", {"api_method": "comment_issue", "owner": owner,
                                              "repo": repo, "number": number, "body": body})


@mcp.tool()
def github_list_prs(owner: str, repo: str, state: str = "open", limit: int = 30) -> ToolOut:
    """GitHub: list pull requests (number, title, head, base)."""
    return _gw_integration("github", "call", {"api_method": "list_prs", "owner": owner,
                                              "repo": repo, "state": state, "limit": limit})


@mcp.tool()
def github_create_pr(owner: str, repo: str, title: str, head: str, base: str, body: str = "") -> ToolOut:
    """GitHub: open a pull request from head branch into base branch."""
    return _gw_integration("github", "call", {"api_method": "create_pr", "owner": owner,
                                              "repo": repo, "title": title, "head": head,
                                              "base": base, "body": body})


@mcp.tool()
def github_search_repos(query: str, limit: int = 20) -> ToolOut:
    """GitHub: search repositories by keyword."""
    return _gw_integration("github", "call", {"api_method": "search_repos",
                                              "query": query, "limit": limit})


# ── Notion (generic dispatcher) ────────────────────────────────────────────
@mcp.tool()
def notion_search(query: str = "", page_size: int = 20) -> ToolOut:
    """Notion: search pages/databases by title (query="" returns everything shared)."""
    return _gw_integration("notion", "call", {"api_method": "search", "query": query,
                                              "page_size": page_size})


@mcp.tool()
def notion_get_page(page_id: str) -> ToolOut:
    """Notion: page metadata (id, title, url)."""
    return _gw_integration("notion", "call", {"api_method": "get_page", "page_id": page_id})


@mcp.tool()
def notion_get_page_markdown(page_id: str) -> ToolOut:
    """Notion: page content as markdown."""
    return _gw_integration("notion", "call", {"api_method": "get_page_markdown", "page_id": page_id})


@mcp.tool()
def notion_get_blocks(block_id: str, page_size: int = 100) -> ToolOut:
    """Notion: child blocks of a page/block."""
    return _gw_integration("notion", "call", {"api_method": "get_blocks",
                                              "block_id": block_id, "page_size": page_size})


@mcp.tool()
def notion_append_blocks(block_id: str, text: str = "", children: list | None = None) -> ToolOut:
    """Notion: append a paragraph (text) or raw children blocks to a page/block."""
    return _gw_integration("notion", "call", {"api_method": "append_blocks", "block_id": block_id,
                                              "text": text, "children": children})


@mcp.tool()
def notion_query_database(database_id: str, filter: dict | None = None) -> ToolOut:
    """Notion: query a database (optional filter dict)."""
    return _gw_integration("notion", "call", {"api_method": "query_database",
                                              "database_id": database_id, "filter": filter})


# ── Telegram (Bot API passthrough) ─────────────────────────────────────────
@mcp.tool()
def telegram_get_me() -> ToolOut:
    """Telegram: bot identity (username, id, can_join_groups, privacy mode)."""
    return _gw_integration("telegram", "call", {"method": "getMe", "params": {}})


@mcp.tool()
def telegram_get_updates(offset: int = 0, limit: int = 100) -> ToolOut:
    """Telegram: recent updates (messages). Use this to discover a chat_id."""
    return _gw_integration("telegram", "call", {"method": "getUpdates",
                                                "params": {"offset": offset, "limit": limit}})


@mcp.tool()
def telegram_get_chat(chat_id: str) -> ToolOut:
    """Telegram: chat metadata (title, type, member count)."""
    return _gw_integration("telegram", "call", {"method": "getChat",
                                                "params": {"chat_id": chat_id}})


@mcp.tool()
def telegram_send_message(chat_id: str, text: str) -> ToolOut:
    """Telegram: send a text message to a chat."""
    return _gw_integration("telegram", "call", {"method": "sendMessage",
                                                "params": {"chat_id": chat_id, "text": text}})


@mcp.tool()
def telegram_edit_message(chat_id: str, message_id: int, text: str) -> ToolOut:
    """Telegram: edit a message the bot sent."""
    return _gw_integration("telegram", "call", {"method": "editMessageText",
                                                "params": {"chat_id": chat_id, "message_id": message_id, "text": text}})


@mcp.tool()
def telegram_delete_message(chat_id: str, message_id: int) -> ToolOut:
    """Telegram: delete a message the bot sent."""
    return _gw_integration("telegram", "call", {"method": "deleteMessage",
                                                "params": {"chat_id": chat_id, "message_id": message_id}})


# ── Discord (read + invite helper) ─────────────────────────────────────────
@mcp.tool()
def discord_get_me() -> ToolOut:
    """Discord: the bot's own user (id, username)."""
    return _gw_integration("discord", "call", {"method": "GET", "path": "/users/@me"})


@mcp.tool()
def discord_list_guilds() -> ToolOut:
    """Discord: guilds the bot is in. Empty until the bot is invited to a server
    (use discord_invite_url to get the link)."""
    return _gw_integration("discord", "call", {"method": "GET",
                                               "path": "/users/@me/guilds"})


@mcp.tool()
def discord_list_channels(guild_id: str) -> ToolOut:
    """Discord: channels in a guild (needs the bot to be a member)."""
    return _gw_integration("discord", "call", {"method": "GET",
                                               "path": f"/guilds/{guild_id}/channels"})


@mcp.tool()
def discord_invite_url(permissions: str = "0") -> ToolOut:
    """Discord: OAuth2 URL to invite the bot to a server. `permissions` is a
    bitfield string ('8' = Administrator, '2048' = Send Messages). Returns the
    url; open it in a browser and pick a server."""
    return _gw_integration("discord", "invite_url", {"permissions": permissions})


@mcp.tool()
def gmail_profile() -> ToolOut:
    """Gmail: the signed-in account (email address, message/thread counts).
    Use this to answer "which account is connected?"."""
    return _gw_integration("gmail", "profile", {})


@mcp.tool()
def gmail_query(api_method: str, query: str = "", max_results: int = 5) -> ToolOut:
    """Gmail via Google REST API (credential lives on the gateway; thin
    forwarder). `api_method` is 'list' or 'read'. For 'list', `query` is a
    Gmail search string (e.g. "is:unread from:boss"). For 'read', `query`
    is the message id. Examples:
      gmail_query("list", "is:unread")
      gmail_query("read", "<messageId>")"""
    return _gw_integration("gmail", "query",
                           {"api_method": api_method, "query": query,
                            "max_results": max_results})


@mcp.tool()
def gmail_refresh_token(write_env: bool = True) -> ToolOut:
    """Exchange a Google OAuth2 refresh token for a fresh Gmail access token.
    Credentials live on the gateway; when write_env=True the gateway writes
    the new token back to ITS .env so send_email / gmail_query keep working
    past the ~1-hour expiry. Thin forwarder.
    Example: gmail_refresh_token()"""
    return _gw_integration("gmail", "refresh", {"write_env": write_env})


@mcp.tool()
def zoho_mail_send(to: str, subject: str, body: str, document: str = "",
                   filename: str = "", documents: list | None = None,
                   mail_format: str = "html") -> ToolOut:
    """Send an email via Zoho Mail (OAuth; credential lives on the gateway).

    `document` (or `documents`, a list) ATTACHES FILE(S) — each a document id
    (doc-...), an `art:` artifact handle, or a sandbox path. Any file type is
    supported. Leave empty for a plain email. `mail_format` is 'html' or
    'text'.

    Example: zoho_mail_send("friend@example.com", "Hello", "Sent by Aria")
    Example: zoho_mail_send("me@x.com", "Report", "See attached.",
                            documents=["doc-pdf", "doc-pptx"])
    """
    args: dict = {"to": to, "subject": subject, "body": body,
                  "mail_format": mail_format}
    docs = [str(d) for d in (documents or []) if str(d or "").strip()]
    if (document or "").strip():
        docs = [document] + docs
    if docs:
        import base64 as _b64
        atts = []
        for d in docs[:8]:
            blob, name, err = _document_blob(d)
            if err or not blob:
                continue
            atts.append({
                "name": ((filename or "").strip() if len(docs) == 1 else "")
                        or name or "attachment",
                "data_b64": _b64.b64encode(blob).decode("ascii")})
        if atts:
            args["attachments"] = atts
    return _gw_integration("zoho_mail", "send", args)


@mcp.tool()
def zoho_mail_query(api_method: str, query: str = "", max_results: int = 5) -> ToolOut:
    """Read Zoho Mail via the gateway (OAuth); api_method 'list' returns message
    summaries + ids, 'read' returns one message's content. `query` is a search
    string for 'list' or a message id for 'read'.
      zoho_mail_query("list", "unread")
      zoho_mail_query("read", "<messageId>")"""
    return _gw_integration("zoho_mail", "query",
                           {"api_method": api_method, "query": query,
                            "max_results": max_results})


@mcp.tool()
def zoho_mail_profile() -> ToolOut:
    """Zoho Mail: the connected mailbox (email address, account id, folders).
    Use this to answer "which Zoho account is connected?"."""
    return _gw_integration("zoho_mail", "profile", {})


@mcp.tool()
def zoho_mail_folders() -> ToolOut:
    """List the Zoho Mailbox folders (Inbox, Sent, Drafts, custom)."""
    return _gw_integration("zoho_mail", "folders", {})


@mcp.tool()
def zoho_mail_refresh_token(write_env: bool = True) -> ToolOut:
    """Renew the gateway Zoho Mail OAuth access token (gateway-owned refresh
    triple). Call this if zoho_mail_send / zoho_mail_query returns a
    401/expired error. Thin forwarder. Example: zoho_mail_refresh_token()"""
    return _gw_integration("zoho_mail", "refresh", {"write_env": write_env})


@mcp.tool()
def zoho_mail_reply(message_id: str, body: str, to: str = "", subject: str = "") -> ToolOut:
    """Reply to a Zoho Mail message. If `to`/`subject` are omitted they are read
    from the original (a "Re:" subject is added). Uses messages.CREATE.
    Example: zoho_mail_reply("<messageId>", "Thanks!")"""
    return _gw_integration("zoho_mail", "reply",
                           {"message_id": message_id, "body": body, "to": to, "subject": subject})


@mcp.tool()
def zoho_mail_mark(message_id: str, mode: str = "read") -> ToolOut:
    """Mark a Zoho Mail message read or unread. `mode` = 'read' | 'unread'.
    Example: zoho_mail_mark("<messageId>", "read")"""
    return _gw_integration("zoho_mail", "mark", {"message_id": message_id, "mode": mode})


@mcp.tool()
def zoho_mail_move(message_id: str, dest_folder_id: str) -> ToolOut:
    """Move a Zoho Mail message to a folder (id from zoho_mail_folders).
    Example: zoho_mail_move("<messageId>", "<folderId>")"""
    return _gw_integration("zoho_mail", "move",
                           {"message_id": message_id, "dest_folder_id": dest_folder_id})


@mcp.tool()
def zoho_mail_delete(message_id: str) -> ToolOut:
    """Move a Zoho Mail message to Trash (recoverable).
    Example: zoho_mail_delete("<messageId>")"""
    return _gw_integration("zoho_mail", "delete", {"message_id": message_id})


@mcp.tool()
def ntfy_send(topic: str, message: str, title: str = "") -> ToolOut:
    """Push a notification to an ntfy topic — free phone push (hosted ntfy.sh,
    keyless). `topic` is the topic name; `message` is the body; optional
    `title`. Use for instant alerts or approve/deny prompts. Example:
    ntfy_send("alerts", "Build finished")"""
    return _gw_integration("ntfy", "send",
                           {"topic": topic, "message": message, "title": title})


@mcp.tool()
def ntfy_history(topic: str, since: str = "", max_results: int = 20) -> ToolOut:
    """Read recent messages posted to an ntfy topic (poll). `since` = a message
    id, a duration ('1h', '10m') or a timestamp; empty = latest.
    Example: ntfy_history("alerts")"""
    return _gw_integration("ntfy", "history",
                           {"topic": topic, "since": since, "max_results": max_results})


@mcp.tool()
def zoho_cliq_message(target: str, text: str) -> ToolOut:
    """Post a message to a Zoho Cliq bot/channel (free team chat). `target` is
    the bot/channel unique name. Credential lives on the gateway; thin
    forwarder. Example: zoho_cliq_message("my-bot", "Deploy finished")"""
    return _gw_integration("zoho_cliq", "send", {"to": target, "text": text})


@mcp.tool()
def bluesky_post(text: str) -> ToolOut:
    """Post to Bluesky (AT Protocol) as the configured account. `text` is the
    post body (<=300 chars). Credential lives on the gateway; thin forwarder.
    Example: bluesky_post("Hello from Aria")"""
    return _gw_integration("bluesky", "send", {"text": text})


@mcp.tool()
def mastodon_post(text: str, visibility: str = "public") -> ToolOut:
    """Post a status to the configured Mastodon instance. `visibility` is one
    of public/unlisted/private/direct. Credential lives on the gateway; thin
    forwarder. Example: mastodon_post("Hello from Aria")"""
    return _gw_integration("mastodon", "send",
                           {"text": text, "visibility": visibility})


@mcp.tool()
def google_chat_message(text: str) -> ToolOut:
    """Post a message to the configured Google Chat space (Workspace). The
    credential (space webhook) lives on the gateway; thin forwarder. Example:
    google_chat_message("Deploy finished")"""
    return _gw_integration("google_chat", "send", {"text": text})


@mcp.tool()
def zoho_calendar_list_calendars() -> ToolOut:
    """List the Zoho Calendar calendars (id + name) on the connected account.
    Shares the Zoho Mail OAuth credential. Example: zoho_calendar_list_calendars()"""
    return _gw_integration("zoho_calendar", "list_calendars", {})


@mcp.tool()
def zoho_calendar_list_events(calendar_id: str = "primary",
                              max_results: int = 10) -> ToolOut:
    """List upcoming events from a Zoho Calendar (default 'primary').
    Example: zoho_calendar_list_events("primary", 10)"""
    return _gw_integration("zoho_calendar", "list_events",
                           {"calendar_id": calendar_id, "max_results": max_results})





