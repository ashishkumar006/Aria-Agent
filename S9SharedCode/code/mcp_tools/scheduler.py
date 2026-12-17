"""Scheduler CRUD tools."""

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
from mcp_tools.models import (CancelScheduledOut, ListScheduledOut, ScheduleTaskOut, ScheduleWakeOut, ToolOut)  # noqa: E402
from mcp_tools.common import (annotations, asyncio, base64, fnmatch, json, os, re, shutil, sys, tempfile, time, threading, datetime, timezone, Path, _code_intel, _code_index, httpx, load_dotenv, FastMCP, _artifacts, _memory, _sandbox, MAX_SEARCH_RESULTS, SANDBOX, _extra_roots, _roots, _within, _safe, _VENDOR_DIRS, _is_secret_file, _refuse_secret, _walk_files, _READ_FILE_MAX_CHARS, _INJECT_PATTERNS, _INJECT_RE, _INVISIBLE_RE, _RULE_RE, UNTRUSTED_BANNER, neutralize_untrusted, _guard_url, _CACHE_DIR, _CACHE_TTL_S, _NEG_TTL_S, _CACHE_MAX_ENTRIES, _CACHE_ENABLED, _stats_path, _STATS_FLUSH_S, _cache_hits, _cache_misses, _stats_lock, _stats_flushed_at, _bump_stat, _cache_key, _document_stem, _strip_untrusted_envelope, _page_document_name, _store_page_as_document, _cache_read, _cache_write, _cache_evict, cache_stats, _inflight, _extract_page, _search_document_name, _store_hits_as_document, _GW, _gw_headers, _gw_integration, _gw_channel)  # noqa: F401,E402

# ── F4 FIX: scheduler CRUD tools ─────────────────────────────────────────────
# The audit found scheduler.py existed but was unreachable from the agent —
# no MCP tools exposed it. These three close that gap.

@mcp.tool()
def schedule_task(query: str, when: str, conversation_id: str = "",
                  channel: str = "",
                  lead_s: str = "",
                  lead_message: str = "",
                  message: str = "",
                  wait_for_ack: bool = False,
                  snooze_s: str = "",
                  ack_timeout_s: str = "",
                  max_follow_ups: int = 3) -> ScheduleTaskOut:
    """Schedule a task/reminder to run at a future time, optionally notifying
    the user over a chat channel — including BEFORE it runs.

    `when` accepts natural language ('in 1h', 'tomorrow 9am', 'today 14:30',
    '2:30pm', 'daily@09:00') or an ISO datetime.

    When the user names a clock time ('remind me at 9am'), pass exactly that
    time — '9am', or 'today 9am' — NEVER a relative delay you computed
    yourself. If the time has already passed today the tool refuses and says
    so; the right answer then is to schedule 'tomorrow 9am' or ask the user
    which day they meant, not to silently shift the reminder.

    Notification arguments (all optional; without them the task just runs and
    records locally, which is what it always did):

    - `channel`: 'telegram' (default when any notification is asked for),
      or 'slack', 'discord', 'gmail', 'webhook', ... Use list_channels() to
      see what the gateway can actually reach. Anything else is refused with
      the list of valid names.
    - `lead_s`: how long BEFORE the task to warn the user, e.g. '10m', '2h',
      or a number of seconds. Set it when the user would want to prepare, not
      just be told. lead_message is the text sent at that moment; `message` is
      the text sent when the task actually fires. They are independent, so
      write a useful warning for one and a useful summary for the other.
    - `message`: THE NUDGE DISCRIMINATOR, and it is load-bearing. If you supply
      it, this is a NUDGE: the text you wrote is sent verbatim at the fire
      time and NO agent runs - no research DAG, no model cost, no session. Use
      it for "remind me to stretch", "stand up in 5", anything where you are
      only passing your own words along. Leave `message` EMPTY when the task
      must actually produce something (a search, a document, a summary); then
      the agent runs and the text it writes becomes the message. Getting this
      backwards is what made a reminder spawn a pointless research run.
    - `wait_for_ack`: make the warning a conversation instead of an
      announcement. The user is expected to reply; their reply is sent to the
      agent, which decides whether it needs a response and may reply back up
      to `max_follow_ups` times. Use it for reminders the user must not miss.
      Without it the warning is sent once and forgotten.
    - `snooze_s`: how long to wait before nudging again if the user has not
      replied. Requires wait_for_ack and a follow-up budget; 0 disables it.
    - `ack_timeout_s`: give up on the conversation after this long.
      Defaults to 15 minutes.
    - `max_follow_ups`: how many times the agent may re-message (0-10,
      default 3). This is a hard cap, not a suggestion: the agent cannot
      exceed it however insistent it decides to be.

    Example — warn 15 minutes ahead over Telegram and wait to be acknowledged:
        schedule_task("Board briefing", "tomorrow 9am",
                      channel="telegram", lead_s="15m",
                      lead_message="Board briefing in 15 minutes - anything to add?",
                      message="Board briefing starting now.",
                      wait_for_ack=True, max_follow_ups=2, snooze_s="5m")

    Example — plain reminder, no messaging:
        schedule_task("remind me to stretch", "in 30m")
    """
    try:
        import scheduler
        sid = scheduler.schedule(
            query, when,
            conversation_id=conversation_id or None,
            channel=channel or "",
            lead_s=lead_s,
            lead_message=lead_message or "",
            message=message or "",
            wait_for_ack=bool(wait_for_ack),
            snooze_s=snooze_s,
            ack_timeout_s=ack_timeout_s,
            max_follow_ups=max_follow_ups,
        )
        out = {"ok": True, "schedule_id": sid}
        # Tell the caller what will actually happen, so the model can tell the
        # user rather than assuming delivery. A schedule that silently cannot
        # notify is the failure this whole path exists to make visible.
        try:
            with scheduler._SCHED_LOCK:  # noqa: SLF001 - same package
                spec = scheduler._SCHEDULES.get(sid) or {}
            pol = spec.get("notify_policy") or {}
            if pol:
                out["notification"] = {
                    "channel": pol.get("channel") or "",
                    "pre_warning_at": pol.get("lead_fire") or None,
                    "fires_at": spec.get("next_fire"),
                    "waits_for_acknowledgement": bool(pol.get("wait_for_ack")),
                    "max_follow_ups": pol.get("max_follow_ups"),
                }
                if not pol.get("channel"):
                    out["notification"]["warning"] = (
                        "a pre-warning or custom message was requested but no "
                        "channel was named, so nothing will be sent")
                else:
                    import notify as _notify
                    if not _notify.resolve_target(str(pol.get("channel"))):
                        out["notification"]["warning"] = (
                            f"no destination is paired for "
                            f"{pol['channel']}; the task will still run and "
                            f"be recorded, but the message will not arrive")
        except Exception:
            pass
        return out
    except ValueError as e:
        # An unparseable or past date must reach the model as an ordinary tool
        # result it can act on. The accepted forms are listed because the model
        # wrote `2025-10-12T09:00:00` for "tomorrow at 9am" and had no way to
        # know that was a year out — with only the bare error it either gave
        # up or scheduled a second copy.
        return {"ok": False, "error": str(e),
                "accepted_when": ["in 30m", "in 1h", "tomorrow 9am",
                                  "today 14:30", "2:30pm", "daily@09:00",
                                  "every 30m",
                                  "an ISO datetime or epoch seconds in the "
                                  "FUTURE"]}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def schedule_self(goal: str, when: str = "", email_from: str = "",
                  context: str = "", conversation_id: str = "",
                  interim: str = "", every_s: int = 120) -> ToolOut:
    """Continue a goal in a FUTURE turn of yourself — end now, wake later.

    This is how you hand a task to your future self. You set a `goal` (what the
    future you must do) and a trigger, then this turn ends with an interim
    message. When the trigger fires, a fresh you is spun up and told BOTH the
    goal and the `context` (what you already did), so it does not redo work.

    Give EXACTLY ONE trigger:
      - `when`: a time — 'in 1h', 'in 30m', 'tomorrow 9am', '9am', ISO datetime.
        Fires a new turn at that time carrying the goal + context.
      - `email_from`: an email address. Wakes you when a message from that
        person arrives (polled read-only; no cost while nothing matches). Use
        this for "wake me when <person> emails".

    `context` is what you already did this turn (findings, ids, decisions) so the
    future you continues instead of restarting. `interim` is the line shown now
    ("I'll pick this up at 9am" / "I'll continue when <person> writes").

    Use this when the work is best finished LATER — waiting on research, waiting
    on an email, a long task you want to pause and resume. For "remind me to X"
    (a nudge with no work) use schedule_task instead.
    """
    try:
        import sleeps
        cid = (conversation_id or os.environ.get("ARIA_SESSION", "")).strip()
        rec = sleeps.arm(
            goal=goal, conversation_id=cid,
            session_id=os.environ.get("ARIA_SESSION", ""),
            when=when, email_from=email_from, context=context,
            interim=interim, every_s=every_s)
        out = {"ok": rec.get("status") == "armed", "sleep_id": rec["id"],
               "trigger": rec.get("trigger"),
               "goal": rec.get("goal")}
        if rec.get("status") != "armed":
            out["error"] = rec.get("error") or "could not arm the continuation"
            return out
        if rec.get("trigger") == "time":
            out["wakes_at"] = "the time you gave"
            out["schedule_id"] = rec.get("schedule_id")
        else:
            out["watching_for_email_from"] = rec.get("email_from")
            out["poll_seconds"] = rec.get("every_s")
        return out
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def list_channels() -> ToolOut:
    """Chat channels a notification can be delivered on, and what each needs.

    Read from the gateway, so it cannot drift from what actually works. Each
    entry reports whether the gateway holds a credential ('configured'), what
    kind of destination it needs, and - for the ones that can be paired by
    simply messaging the bot - whether anyone is paired yet. A channel that is
    configured with no destination is the one that looks fine and delivers
    nothing.
    Example: list_channels()"""
    try:
        import notify as _notify
        return {"ok": True, **_notify.channel_health()}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def check_channel(channel: str) -> ToolOut:
    """Verify whether a chat channel's credential still works.

    Separate from list_channels on purpose: that reports what is configured,
    this reports whether the credential is still accepted. Use it when a
    scheduled notification has stopped arriving - a revoked bot token leaves
    the channel looking configured while every send fails.

    Never returns the token itself. If re-authentication needs a human it says
    so and names the environment variable.
    Example: check_channel("telegram")"""
    try:
        import notify as _notify
        return _notify.refresh_channel_token(channel)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def load_tool_bundle(bundle_id: str) -> ToolOut:
    """Load a channel's tool schemas into the current run (e.g. 'github',
    'notion', 'telegram', 'slack'). In the DAG action skill this is intercepted
    by the runner, which appends the bundle's schemas so the next step can call
    them. Called outside a tool loop it reports that it needs one."""
    return {"ok": False,
            "error": "load_tool_bundle must run inside a tool-enabled agent turn"}


@mcp.tool()
def enable_scheduled(schedule_id: str, enabled: bool = True) -> ToolOut:
    """Turn a scheduled task back on, or off, without deleting it.

    Use this when the user says a reminder is "disabled", "greyed out" or asks
    you to "enable it". Scheduling the same thing again instead creates a
    DUPLICATE row and leaves the original disabled, which is not what they
    asked for - so enable the existing id first.

    The id comes from list_scheduled. A one-shot whose time has already passed
    cannot be re-armed and will say so; cancel it and schedule a new one with a
    future time.
    Example: enable_scheduled("sch-1d666791")
    Example: enable_scheduled("sch-1d666791", enabled=False)"""
    try:
        import scheduler
        return scheduler.set_enabled(schedule_id, bool(enabled))
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def list_scheduled() -> ListScheduledOut:
    """List all scheduled tasks/reminders with their ids, run times, and status."""
    try:
        import scheduler
        return {"ok": True, "schedules": scheduler.list_schedules()}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def whats_new(since: str = "", surfaces: str = "", conversation_id: str = "",
              limit: int = 25) -> ToolOut:
    """What has changed since a moment ago. Returns a bounded index of changes —
    documents, memory, runs, apps, produced artifacts — as pointers plus a
    one-line description, never contents.

    Use it when the question is about *change* rather than about a fact: "what
    did I add since this morning", "did anything arrive for that task I am
    waiting on", "has that document been re-indexed". Pass `since` from the
    `cursor` the previous answer gave you; with `conversation_id` it uses and
    advances that conversation's own watermark, so repeated calls do not show
    you the same changes again.

    `surfaces` is a comma-separated subset of documents,memory,runs,apps,artifacts
    — narrow it after a broad first look instead of paging through everything.
    An entry's `truncated`/`counts` say how many were left out, so a large change
    set is visible as large rather than quietly short.
    """
    try:
        import delta
        cursor = since or (delta.read_cursor(conversation_id)
                           if conversation_id else 0.0)
        want = [s.strip() for s in surfaces.split(",") if s.strip()] or None
        out = delta.compute(since=cursor, surfaces=want,
                            limit=max(1, min(int(limit or 25), 100)))
        if conversation_id:
            # Only a stored conversation gets a watermark; an ad-hoc `since`
            # must not move one behind the caller's back.
            delta.advance_cursor(conversation_id, out["cursor"])
        return {"ok": True, **out}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def schedule_wake(reason: str, every: str = "1h", surface: str = "",
                  match: str = "", conversation_id: str = "") -> ScheduleWakeOut:
    """Arm your own next wake-up: a cheap repeated look that reports back here
    only when the thing you named has actually changed.

    Use it when the work depends on something that has not happened yet — "watch
    for the reply from reviews@journal.org then tell me what it means", "keep an
    eye on the solar briefing until the numbers land". Each tick asks the change
    index a model-free question; a tick that matches nothing spends nothing and
    quietly re-arms, for up to 24 hours. A tick that matches gets a real turn in
    this conversation.

    `reason` is required and must say both what you are waiting for and what to
    do when it arrives — the user reads that line on the Scheduler page, and a
    wake without a stated reason is refused. `every` is how often to look and is
    clamped to a 10-minute floor, because this is a POLL: the cost of a watch is
    the polling, not the turn. `surface` narrows the search to documents, memory,
    runs, apps or artifacts; `match` is a small set of terms as JSON, e.g.
    {"filename": "solar"} or {"detail": "reviews@journal.org"}, and all of them
    must appear in the same change entry.

    This is behind the operator switch `agent.self_wake`. If it refuses, tell
    the user the switch is off rather than retrying with different wording.
    """
    try:
        import scheduler
        # Checked here as well as in `scheduler.schedule_wake`, which already
        # refuses. Not a security fix — a signal-quality one: going through the
        # scheduler alone surfaces a ValueError as a generic `refused`, which
        # reads to a model like a rejected argument. The operator turned this
        # feature off, and `disabled` plus the plain words below is what stops
        # the action skill narrating a watch it did not arm.
        from flags import is_enabled as _flag_on
        if not _flag_on("agent.self_wake", False):
            return {"ok": False, "status": "disabled",
                    "message": "self-wake is switched off (`agent.self_wake`). "
                               "Tell the user plainly that watching is disabled "
                               "rather than describing a watch you did not arm; "
                               "a one-off reminder via schedule_task still works."}
        if not str(reason or "").strip():
            return {"ok": False, "status": "bad_request",
                    "message": "a wake needs a non-empty reason: what you are "
                               "waiting for, and what to do when it arrives."}
        if not str(conversation_id or "").strip():
            return {"ok": False, "status": "bad_request",
                    "message": "a wake must name the conversation it reports "
                               "back to (conversation_id)."}
        watch: dict = {}
        if str(surface or "").strip():
            watch["surface"] = str(surface).strip().lower()
        text = str(match or "").strip()
        if text:
            try:
                parsed = json.loads(text) if text.startswith("{") else None
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and parsed:
                watch["match"] = {str(k)[:40]: str(v)[:120]
                                  for k, v in parsed.items() if str(v).strip()}
            else:
                # A bare word is the common case and should not be refused.
                watch["match"] = {"detail": text[:120]}
        parent, left = scheduler.wake_chain_budget(conversation_id)
        sid = scheduler.schedule_wake(str(reason).strip(), str(every or "1h"),
                                      conversation_id=str(conversation_id),
                                      watch=watch or None, wakes_left=left,
                                      armed_by="agent", parent=parent)
        return {"ok": True, "status": "armed", "schedule_id": sid,
                "wakes_left": left, "parent": parent,
                "message": "watching; it will report into this conversation "
                           "when the change you named appears."}
    except ValueError as e:
        return {"ok": False, "status": "refused", "message": str(e)[:400]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": "failed",
                "message": f"{type(e).__name__}: {e}"[:300]}


@mcp.tool()
def cancel_scheduled(schedule_id: str) -> CancelScheduledOut:
    """Cancel a previously scheduled task by its id (from list_scheduled).
    Example: cancel_scheduled("sch-1d666791")"""
    try:
        import scheduler
        removed = scheduler.cancel(schedule_id)
        return {"ok": True, "cancelled": bool(removed), "schedule_id": schedule_id}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


