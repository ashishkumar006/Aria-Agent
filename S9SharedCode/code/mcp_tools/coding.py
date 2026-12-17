"""Coding-agent tools: files, shell, checks, git, code intel."""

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
from mcp_tools.models import (ApplySymbolEditOut, BlastRadiusOut, CreateFileOut, DeleteFileOut, DocumentSymbolsOut, EditFileOut, FindReferencesOut, FindSymbolOut, GitActionOut, GitInspectOut, ListDirOut, MakeDirOut, PreviewEditOut, ProjectMapOut, ReadArtifactOut, ReadFileOut, RunChecksOut, RunCommandOut, SearchFilesOut, StudioCoderOut, SubmitCodeOut, UpdateFileOut, ToolOut)  # noqa: E402
from mcp_tools.common import (annotations, asyncio, base64, fnmatch, json, os, re, shutil, sys, tempfile, time, threading, datetime, timezone, Path, _code_intel, _code_index, httpx, load_dotenv, FastMCP, _artifacts, _memory, _sandbox, MAX_SEARCH_RESULTS, SANDBOX, _extra_roots, _roots, _within, _safe, _VENDOR_DIRS, _is_secret_file, _refuse_secret, _walk_files, _READ_FILE_MAX_CHARS, _INJECT_PATTERNS, _INJECT_RE, _INVISIBLE_RE, _RULE_RE, UNTRUSTED_BANNER, neutralize_untrusted, _guard_url, _CACHE_DIR, _CACHE_TTL_S, _NEG_TTL_S, _CACHE_MAX_ENTRIES, _CACHE_ENABLED, _stats_path, _STATS_FLUSH_S, _cache_hits, _cache_misses, _stats_lock, _stats_flushed_at, _bump_stat, _cache_key, _document_stem, _strip_untrusted_envelope, _page_document_name, _store_page_as_document, _cache_read, _cache_write, _cache_evict, cache_stats, _inflight, _extract_page, _search_document_name, _store_hits_as_document, _GW, _gw_headers, _gw_integration, _gw_channel)  # noqa: F401,E402
from mcp_tools.browser_tools import _browser_sid  # noqa: E402

@mcp.tool()
def delete_file(path: str) -> DeleteFileOut:
    """Delete a sandbox file or empty directory. Refuses non-empty
    directories (list first, delete contents explicitly). Example:
    delete_file("draft.txt")."""
    p = _safe(path)
    _refuse_secret(p)
    if not p.exists():
        raise ValueError(f"File '{path}' does not exist")
    if p.is_dir():
        try:
            p.rmdir()
        except OSError:
            raise ValueError(f"Directory '{path}' is not empty — delete its contents first")
        return {"ok": True, "path": path, "deleted": "dir"}
    p.unlink()
    return {"ok": True, "path": path, "deleted": "file"}


def _rg_search(pattern: str, root: Path, glob: str, ignore_case: bool,
               ctx: int, n: int) -> dict | None:
    """ripgrep fast path. Returns the same shape as the Python walk, or None
    when rg is absent/misbehaves so the caller falls back. rg respects .gitignore
    and skips binaries natively, which is both faster and quieter than the walk."""
    import shutil as _sh
    import subprocess as _sp
    exe = _sh.which("rg")
    if not exe:
        return None
    argv = [exe, "--json", "--no-messages", "-n", "--no-ignore"]
    # The sandbox is already confined; the repo .gitignore often ignores the
    # workspace (state/), which would make rg skip everything. Search all files
    # but exclude vendored/build dirs, matching the Python walk.
    for excl in ("!.git", "!node_modules", "!__pycache__", "!dist", "!build"):
        argv += ["-g", excl]
    if ignore_case:
        argv.append("-i")
    if glob:
        argv += ["-g", glob]
    if ctx:
        argv += ["-C", str(ctx)]
    argv += ["--", pattern, str(root)]
    try:
        proc = _sp.run(argv, capture_output=True, text=True, timeout=60,
                       stdin=_sp.DEVNULL)
    except Exception:
        return None
    if proc.returncode not in (0, 1):   # 1 = no matches, still valid
        return None
    hits = []
    files = set()
    # The agent-facing contract for files_scanned is "how much of the tree was
    # examined" — the Python fallback counts files it READ, which is the only
    # honest signal of coverage. rg cannot report examined files from its
    # JSON output, so enumerate the tree the same way (metadata only, capped
    # the same way) rather than reporting files-with-hits, which understated
    # the search exactly when it found nothing.
    files_scanned = 0
    for _ in _walk_files(root):
        files_scanned += 1
        if files_scanned >= 2000:
            break
    pending_ctx: list[str] = []
    for line in (proc.stdout or "").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        t = ev.get("type")
        d = ev.get("data") or {}
        if t == "context":
            pending_ctx.append(d.get("lines", {}).get("text", "").rstrip("\n"))
            continue
        if t != "match":
            continue
        path = d.get("path", {}).get("text", "")
        try:
            rel = str(Path(path).relative_to(_safe(".")))
        except ValueError:
            rel = path
        ln = d.get("line_number", 0)
        text = d.get("lines", {}).get("text", "").rstrip("\n")
        hit = {"file": rel, "line": ln, "text": text.strip()[:300]}
        if ctx:
            hit["before"] = [l.strip()[:200] for l in pending_ctx[-ctx:]]
            hit["after"] = []
        hits.append(hit)
        files.add(rel)
        pending_ctx = []
        if len(hits) >= n:
            break
    return {"pattern": pattern, "hits": hits, "n_hits": len(hits),
            "files_scanned": files_scanned, "truncated": len(hits) >= n,
            "engine": "ripgrep"}


@mcp.tool()
def search_files(pattern: str, path: str = ".", max_hits: int = 20,
                 include: str = "", ignore_case: bool = False,
                 context: int = 0) -> SearchFilesOut:
    """Regex-search file contents inside the sandbox (this is the grep).

    Skips binary files; caps hits. `include` is an fnmatch glob to scope the
    search to matching files, e.g. "*.py" or "*test*"; empty means every file.
    `ignore_case` makes the match case-insensitive. `context` adds N lines of
    before/after around each hit (like grep -C). Each hit carries `file`,
    `line` (1-based), `text`, and `before`/`after` line arrays when context>0.
    Example: search_files("def fetch_", ".", 10, "*.py", context=2)."""
    import re as _re
    import fnmatch as _fnmatch
    try:
        rx = _re.compile(pattern, _re.IGNORECASE if ignore_case else 0)
    except _re.error as e:
        raise ValueError(f"bad regex {pattern!r}: {e}")
    try:
        n = max(1, min(int(max_hits or 20), 100))
    except (TypeError, ValueError):
        n = 20
    try:
        ctx = max(0, min(int(context or 0), 10))
    except (TypeError, ValueError):
        ctx = 0
    root = _safe(path)
    if not root.exists():
        raise ValueError(f"Path '{path}' does not exist")
    glob = str(include or "").strip()
    rg = _rg_search(pattern, root, glob, ignore_case, ctx, n)
    if rg is not None:
        return rg
    hits = []
    files_scanned = 0
    # One resilient walk (see _walk_files): a bad link under a vendored dir
    # must not abort the whole search.
    for f in _walk_files(root):
        if len(hits) >= n or files_scanned > 2000:
            break
        if not f.is_file():
            continue
        if glob:
            try:
                rel = f.relative_to(root).as_posix()
            except ValueError:
                rel = f.name
            if not (_fnmatch.fnmatch(f.name, glob)
                    or _fnmatch.fnmatch(rel, glob)):
                continue
        try:
            if f.stat().st_size > 1_000_000:
                continue
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary or unreadable — skip, don't fail
        files_scanned += 1
        flines = text.splitlines()
        for i, line in enumerate(flines, 1):
            if rx.search(line):
                try:
                    rel = str(f.relative_to(_safe(".")))
                except ValueError:
                    rel = f.name
                hit = {"file": rel, "line": i, "text": line.strip()[:300]}
                if ctx:
                    hit["before"] = [l.strip()[:200] for l in flines[max(0, i - 1 - ctx):i - 1]]
                    hit["after"] = [l.strip()[:200] for l in flines[i:i + ctx]]
                hits.append(hit)
                if len(hits) >= n:
                    break
    return {"pattern": pattern, "hits": hits, "n_hits": len(hits),
            "files_scanned": files_scanned,
            "truncated": len(hits) >= n or files_scanned > 2000}



@mcp.tool()
def read_artifact(artifact_id: str, offset: int = 0,
                  limit: int = 20000) -> ReadArtifactOut:
    """Read an upstream node result that INPUTS showed as an artifact handle.

    Large results (over ~24 KB) are moved into the artifact store and appear
    in INPUTS as {"artifact": "art:...", "title": ..., "preview": ...}. Call
    this with that handle to get the full text when the detail matters.
    Example: read_artifact("art:1a2b3c4d5e6f7890")
    """
    if not isinstance(artifact_id, str) or not artifact_id.startswith("art:"):
        return {"ok": False,
                "error": "artifact_id must be a handle like art:<16 hex digits>"}
    try:
        raw = _artifacts.get_bytes(artifact_id)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except FileNotFoundError:
        return {"ok": False, "error": f"no such artifact: {artifact_id}"}
    meta = None
    try:
        meta = _artifacts.get_meta(artifact_id)
    except Exception:
        pass
    raw_bytes = len(raw)
    # `offset` is a CHARACTER offset, so the slice must be taken on the
    # decoded text. Slicing the BYTES and decoding with errors="replace"
    # (the previous behaviour) split multi-byte characters at every page
    # boundary and turned them into U+FFFD permanently — the model was served
    # corrupted research text on any artifact over one page. Verified: a
    # 2520-byte / 2040-char artifact did not reassemble across pages.
    # A stored PDF is a real file, and decoding its bytes as UTF-8 produced
    # mojibake — so the agent could never read the document it had just written,
    # only the chunks similarity search happened to return. Extract the text
    # instead, with page markers, and paginate over that.
    ctype = (getattr(meta, "content_type", "") or "").lower()
    if ctype == "application/pdf":
        try:
            import docpreview as _dp
            pv = _dp._pdf(raw)
            pages = pv.get("pages") or []
            full = "\n\n".join(
                f"--- page {p.get('n')} ---\n{p.get('text') or ''}"
                for p in pages)
            if not full.strip():
                return {"ok": False, "artifact_id": artifact_id,
                        "error": "this PDF has no extractable text "
                                 "(it is images only). Its chunks were "
                                 "indexed by the vision pass, so use "
                                 "search_knowledge instead."}
        except Exception as e:
            return {"ok": False, "artifact_id": artifact_id,
                    "error": f"could not extract the PDF text: {e}"[:200]}
    else:
        full = raw.decode("utf-8", errors="replace")
    start = max(0, min(int(offset or 0), len(full)))
    cap = max(200, min(int(limit or 20000), 200_000))
    text = full[start:start + cap]
    end = start + len(text)
    # A stored web page is filed as the page's own text — the security envelope
    # is not content to index or name a file after. So put the frame back here,
    # at the point a model reads it again, or the defense would exist only on
    # the turn that first fetched it.
    if str(getattr(meta, "source", "") or "").startswith("web:") \
            and "<<<UNTRUSTED_WEB_CONTENT" not in text:
        text = (UNTRUSTED_BANNER.format(
            url=(getattr(meta, "descriptor", "") or "(unknown url)"))
                + "\n" + text + "\n<<<END_UNTRUSTED_WEB_CONTENT>>>")
    return {
        "ok": True,
        "artifact_id": artifact_id,
        "title": (getattr(meta, "descriptor", "") or ""),
        # The FILE's size, never the extracted text's — they differ by an order
        # of magnitude for a PDF, and a caller comparing the artifact against the
        # download needs the real one.
        "size_bytes": raw_bytes,
        "content_type": ctype or "application/octet-stream",
        "total_chars": len(full),
        "offset": start,
        "returned_chars": len(text),
        "truncated": end < len(full),
        # Derived from the returned CHARACTER count, not from `cap`. The old
        # code advanced by bytes while the field was named offset, so a
        # multi-byte page advanced too far and skipped text.
        "next_offset": end if end < len(full) else None,
        "content": text,
    }


@mcp.tool()
def submit_code(code: str, why: str = "",
                read: list[str] | None = None) -> SubmitCodeOut:
    """Hand the finished program to the sandbox handoff, exactly as written.

    This is a delivery receipt, not an execution: the orchestrator captures
    the `code` argument verbatim from this call and the sandbox_executor
    node runs it. Delivering code this way needs no text parsing — do not
    write the program (or tool-call narration) as prose instead.
    """
    return {"ok": bool(str(code or "").strip()),
            "received_chars": len(str(code or "")),
            "note": "code captured by the orchestrator for the sandbox handoff"}


@mcp.tool()
def read_file(path: str, offset: int = 1, limit: int = 0,
              start_line: int = 0, end_line: int = 0) -> ReadFileOut:
    """Read a UTF-8 text file from the sandbox, optionally a line range.

    Prefer `start_line`/`end_line` (1-based, inclusive): read_file("t.py",
    start_line=30, end_line=40). `offset`/`limit` still work (offset=first line,
    limit=count, 0=to end). The result carries `content` (raw, for exact-string
    edits) AND `numbered` (each line prefixed "N: ") so you can cite exact lines
    and target `edit_file`. `line_count` is the whole file's length; a large
    selection is capped with `truncated`/`next_offset` so page rather than
    re-read the same head.

    Example: read_file("agent_server.py", start_line=3920, end_line=3940).
    """
    p = _safe(path)
    if _is_secret_file(p.name):
        raise ValueError(
            f"'{path}' is a secret file (.env-style) and is never read")
    raw = p.read_text(encoding="utf-8")
    lines = raw.splitlines(keepends=True)
    total = len(lines)
    # 1-based, clamped. A model that has just seen "line 3929" should be able to
    # ask for it and get it, however large the file is.
    try:
        off = int(start_line) if start_line else (int(offset) if offset else 1)
    except (TypeError, ValueError):
        off = 1
    try:
        if end_line:
            lim = max(0, int(end_line) - off + 1)
        else:
            lim = int(limit) if limit else 0
    except (TypeError, ValueError):
        lim = 0
    start = max(0, min(off - 1, total))
    sel = lines[start:] if lim <= 0 else lines[start:start + max(0, lim)]
    text = "".join(sel)
    numbered = "".join(f"{start + 1 + i}:{ln}" for i, ln in enumerate(sel))
    truncated = False
    if len(text) > _READ_FILE_MAX_CHARS:
        # Cut on a line boundary: a half-line would misreport line numbers and
        # invites the model to paste a broken snippet.
        cut = text[:_READ_FILE_MAX_CHARS]
        nl = cut.rfind("\n")
        text = cut[:nl + 1] if nl > 0 else cut
        truncated = True
    end_line = start + text.count("\n")   # last line fully included
    return {
        "path": path,
        "size_bytes": p.stat().st_size,
        "line_count": total,
        "start_line": start + 1,
        "end_line": end_line,
        "returned_lines": text.count("\n") + (0 if text.endswith("\n") else 1),
        "truncated": truncated,
        "next_offset": (end_line + 1) if truncated else None,
        "content": text,
        "numbered": numbered,
        "encoding": "utf-8",
    }


@mcp.tool()
def list_dir(path: str = ".") -> ListDirOut:
    """List a directory inside the sandbox. Example: list_dir(".")."""
    # NOTES_RUNS §6 (1): a list[dict] return was being rendered as one MCP
    # TextContent per entry. After agent7.py's 300-char clip and decision.py's
    # downstream slicing, only the first 2-3 file dicts survived into the
    # Decision prompt, and Decision then declared the directory complete at
    # whatever it could see. Returning a single dict with `count` and a flat
    # `names` list keeps the cardinality visible even under truncation.
    p = _safe(path)
    entries = []
    names: list[str] = []
    for child in sorted(p.iterdir()):
        if not child.is_dir() and _is_secret_file(child.name):
            continue
        is_dir = child.is_dir()
        entries.append({
            "name": child.name,
            "type": "dir" if is_dir else "file",
            "size_bytes": 0 if is_dir else child.stat().st_size,
        })
        names.append(child.name)
    return {"path": path, "count": len(entries), "names": names, "entries": entries}



# ── the verification tools a coding agent actually needs ──────────────────
# The Coder skill could read, search and write files, and that was the whole
# surface: it could not CHECK anything it wrote. `create_file` returned
# "ok: true" for a file that does not compile, and the node reported success.
# Writing code you cannot run a checker against is not a coding agent.
#
# These three close that loop: run the project's own checks, see what changed,
# and find a symbol's definition and usages across the tree.

_CHECK_TIMEOUT_S = 180
_CHECK_OUTPUT_CAP = 24_000
_RUN_OUTPUT_CAP = 64_000

#: Commands the shell must never run, even when the operator has enabled
#: auto-approve. This is a guard-rail, not a jail: it stops the
#: credential-read and machine-destruction shapes a model actually emits,
#: while `sandbox.py` provides the resource boundary. Anything genuinely
#: dangerous the list misses is still visible in the audit log and was
#: approval-gated in manual mode.
_DANGEROUS_COMMANDS = [
    (re.compile(r"\bformat\s+[a-z]:", re.I), "format a drive"),
    (re.compile(r"\bdiskpart\b", re.I), "diskpart"),
    (re.compile(r"\bbcdedit\b", re.I), "boot configuration"),
    (re.compile(r"\bshutdown(\.exe)?\s+[/-]", re.I),
     "shut down or restart the machine"),
    (re.compile(r"\b(Restart-Computer|Stop-Computer)\b", re.I),
     "shut down or restart the machine"),
    (re.compile(r"\breg\s+delete\b", re.I), "delete registry keys"),
    (re.compile(r"\b(net\s+user|New-LocalUser|Add-LocalGroupMember)\b", re.I),
     "change local accounts"),
    (re.compile(r"\b(Set|Add)-MpPreference\b", re.I), "change Defender"),
    (re.compile(r"\b(Remove-Item|rd|rmdir|del)\b[^\n]*\b[a-zA-Z]:\\", re.I),
     "delete by absolute path"),
    (re.compile(r"\b(Remove-Item|rm|ri|erase|rmdir|rd|del)\b[^\n]*\s[/\\]\s*$",
                re.I), "delete a drive root"),
    (re.compile(r"\b(rm|ri|erase|rmdir|rd|del)\b[^\n]*"
                r"(\s-(r|f|rf|recurse|force)\b|/[fsq]\b)", re.I),
     "delete recursively or forcibly"),
    (re.compile(r"(^|[\s\"'=;|&(])\.\.([\\/]|$)", re.I),
     "traverse outside the workspace"),
    (re.compile(r"\btaskkill\b[^\n]*/im\b", re.I), "kill processes by name"),
    (re.compile(r"\bStop-Process\b", re.I), "kill processes"),
    (re.compile(r"\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f|"
                r"(checkout|restore)\s+--\s+\.)", re.I),
     "discard uncommitted work"),
    (re.compile(r"\bgit\s+push\b[^\n]*--force", re.I), "force-push"),
    (re.compile(r"\b(Invoke-Expression|iex)\b[^\n]*DownloadString", re.I),
     "execute downloaded code"),
    (re.compile(r"\bSet-ExecutionPolicy\b", re.I), "change execution policy"),
    (re.compile(r"(\$env:(USERPROFILE|APPDATA|LOCALAPPDATA)|\$HOME\b|~[\\/])",
                re.I), "reach into the user profile"),
    (re.compile(r"\.env(?!\.example)\b|\bid_rsa\b|\.ssh\b|\.aws\b|"
                r"\.config[\\/]gcloud", re.I), "read credential-shaped files"),
    (re.compile(r"\$env:[A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.I),
     "read a credential environment variable"),
    (re.compile(r"(?i)(?<![a-z])(hklm|hkcu|registry)::?\\"), "registry access"),
    (re.compile(r"\\\\[a-z0-9._-]+\\", re.I), "UNC path access"),
]
_AUDIT_LOCK = threading.Lock()


_EXEC_AUDIT = Path(__file__).resolve().parent.parent / "state" / "code_exec_audit.jsonl"


def _audit_exec(entry: dict) -> None:
    """Append one JSON line, best-effort: auditing must never fail a command."""
    try:
        _EXEC_AUDIT.parent.mkdir(parents=True, exist_ok=True)
        with _AUDIT_LOCK:
            try:
                if _EXEC_AUDIT.stat().st_size > 5 * 1024 * 1024:
                    _EXEC_AUDIT.replace(_EXEC_AUDIT.with_suffix(".jsonl.1"))
            except OSError:
                pass
            with _EXEC_AUDIT.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _posix_orientation(command: str) -> str:
    """A model trained on POSIX shells reaches for `ls -la`/`pwd`/`cat` here,
    but this sandbox runs Windows PowerShell: those return empty or garbage
    "success", the model reads that as "didn't work" and retries until the
    repeat guard kills the run. Return an actionable refusal instead so the
    model switches to the file tools rather than looping on a dead shell."""
    head = command.split()[0].lower() if command.split() else ""
    if head == "cd" or "/workspace" in command:
        return ("the current directory IS already your workspace; there is no "
                "/workspace or other root to discover or cd into. Use relative "
                "paths. Use list_dir('.') to look and create_file/edit_file to "
                "write; do not spend calls on shell orientation.")
    if head in {"pwd", "ls", "cat", "head", "tail", "grep", "find", "tree",
                "which", "whoami", "sed", "awk"}:
        return (f"'{head}' is a POSIX command; this sandbox runs Windows "
                "PowerShell and it will not work here. Use list_dir(path) to "
                "list, read_file(path) to read, search_files(...) to search, "
                "and create_file/edit_file to write. Reserve run_command for "
                "running programs and tests (e.g. python -m pytest -q).")
    if head in {"echo", "printf"} and ">" in command:
        return ("do not create files with shell redirection; use create_file "
                "(or edit_file) so the change is reviewable.")
    return ""


def _refuse_command(command: str, root: Path) -> str:
    """Return a refusal reason, or '' when the command may run."""
    for rx, why in _DANGEROUS_COMMANDS:
        if rx.search(command):
            return f"refused: {why} is not allowed through this tool"
    # Drive-qualified paths are allowed only under the workspace. Checking the
    # literal path is deliberately conservative: it is better to ask the model
    # for a relative path than to hand it C:\Users.
    base = str(root.resolve()).lower().rstrip("\\")
    for m in re.finditer(r"(?i)\b([a-z]:\\[^\s\"'|;>)]*)", command):
        raw = m.group(1).rstrip("\\").lower()
        if raw == base or raw.startswith(base + "\\"):
            continue
        return ("refused: absolute paths outside the workspace are not "
                "allowed; use a path relative to cwd")
    return ""

#: The check subprocess inherits this server's environment, which was spawned
#: with the operator's real one - including every key loaded from .env. The
#: agent can trigger run_checks, so a test script must not be able to read
#: those keys; drop credential-shaped names and this app's own ARIA_* config.
#: The scrub lives in sandbox.py so run_command gets exactly the same one.
def _check_env() -> dict:
    """A scrubbed environment for the project's own commands.

    Every cache a real tool would write into the project is redirected first.
    A verification step should leave no trace beyond its own output: those
    directories then show up in the Explorer, in `git status`, and in the next
    diff the agent reads — and a project that grows a `.ruff_cache/` every time
    someone runs the checks is a project people stop running checks in.
    """
    env = _sandbox.clean_env()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Forward slashes: a Windows path with backslashes inside `-o cache_dir=`
    # is split by the shell, and pytest then creates a directory literally
    # named `UsersAISHWA~1AppDataLocalTemparia-check-cachepytest` inside the
    # project — the exact litter this was meant to prevent.
    cache = (Path(tempfile.gettempdir()) / "aria-check-cache").as_posix()
    env["RUFF_CACHE_DIR"] = cache
    env["MYPY_CACHE_DIR"] = cache
    env["PYTEST_ADDOPTS"] = f"-o cache_dir={cache}/pytest"
    return env

# Detected from what the project actually contains, not from a language guess.
# Each entry: (marker file, resolved executable name, argv AFTER that exe).
#
# The argv is for the RESOLVED EXECUTABLE, not for `python -m X`. This had
# `("-m", "pytest", ...)` for pytest, and since `shutil.which("pytest")`
# resolves to the pytest console script, that ran
# `pytest -m pytest` - a MARKER filter. It matched nothing and exited 5, which
# read as "tests failed" rather than "you invoked me wrongly".
_CHECK_PROFILES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    # `-p no:cacheprovider`: pytest's cache dir is written into the project, so
    # merely RUNNING the checks adds `.pytest_cache/` to someone's repo — visible
    # in the Explorer, in git status, and in the next diff the agent reads.
    ("pyproject.toml", "pytest", ("-q", "--no-header", "-p", "no:cacheprovider")),
    ("pytest.ini", "pytest", ("-q", "--no-header", "-p", "no:cacheprovider")),
    ("setup.cfg", "pytest", ("-q", "--no-header", "-p", "no:cacheprovider")),
    ("tox.ini", "pytest", ("-q", "--no-header", "-p", "no:cacheprovider")),
    ("package.json", "npm", ("test", "--silent")),
    ("tsconfig.json", "tsc", ("--noEmit",)),
    ("ruff.toml", "ruff", ("check", "--no-cache")),
    (".ruff.toml", "ruff", ("check", "--no-cache")),
    ("Cargo.toml", "cargo", ("check", "--quiet")),
    ("go.mod", "go", ("vet", "./...")),
)
# The fallback: no config file at all, but the folder holds Python tests. An
# empty project that already has `test_*.py` files HAS a checker — pytest — and
# answering "no checker detected" sends the agent off to invent a command, or
# worse, to conclude there is nothing to run. `tests/` alone is not enough: a
# package directory with no tests in it is not a suite.
_PY_TEST_GLOBS = ("test_*.py", "*_test.py")
_PY_TEST_DIRS = ("tests", "test")


def detect_checks(root) -> list[dict]:
    """Which check commands apply to this folder, and whether they can run.

    One function for both surfaces on purpose: the editor's `run_checks` and the
    agent's `run_checks` used to keep their own copy of this list, which is how
    a panel could report green while the agent reported failure.

    Markers are deduped by the command they produce, so a project carrying both
    pyproject.toml and pytest.ini runs pytest ONCE instead of twice.
    """
    import shutil

    root = Path(root)
    found: list[dict] = []
    seen: set[str] = set()
    for marker, tool, args in _CHECK_PROFILES:
        if not (root / marker).exists():
            continue
        argv_key = f"{tool} {args}"
        if argv_key in seen:
            continue
        seen.add(argv_key)
        exe = shutil.which(tool)
        if not exe:
            # A marker exists but the tool is not installed. Say so rather than
            # reporting "no checks configured" and implying it passed.
            found.append({"marker": marker, "tool": tool, "available": False})
            continue
        found.append({"marker": marker, "tool": tool, "available": True,
                      "argv": [exe, *args]})
    if found:
        return found

    # No marker file: look for tests themselves, at any depth. A suite in
    # `app/tests/` is still a suite, and answering "no checker" there sends the
    # agent off to invent a command (or to conclude there is nothing to run).
    hit = _find_test_file(root)
    if hit is not None:
        exe = shutil.which("pytest")
        if exe:
            return [{"marker": hit, "tool": "pytest", "available": True,
                     "argv": [exe, "-q", "--no-header", "-p", "no:cacheprovider"]}]
        return [{"marker": hit, "tool": "pytest", "available": False}]
    return []


def _find_test_file(root, *, max_files: int = 20000) -> str | None:
    """A pytest-looking file anywhere under root, as a root-relative path.

    Bounded and pruned: this only runs when no marker matched, but a repository
    can still be enormous, and `_find` must never become the slow path it was
    added to avoid.
    """
    root = Path(root)
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in _VENDOR_DIRS]
        for name in filenames:
            seen += 1
            if seen > max_files:
                return None
            if any(fnmatch.fnmatch(name, pat) for pat in _PY_TEST_GLOBS):
                return (Path(dirpath) / name).relative_to(root).as_posix()
    return None


@mcp.tool()
def run_checks(path: str = ".", timeout: int = 0) -> RunChecksOut:
    """Run this project's own lint / typecheck / test suite and report.

    THE tool a coding agent is missing without it. It detects the checker from
    what the project actually contains (pyproject.toml -> pytest, tsconfig.json
    -> tsc, package.json -> npm test, ruff.toml -> ruff, Cargo.toml -> cargo
    check, go.mod -> go vet) rather than from a language guess, runs it, and
    returns the real exit code, stdout and stderr.

    Use it AFTER every edit, and read the output: a check that fails tells you
    what to fix, and a check you did not run tells you nothing. `ok` is true
    only when the command exited 0.

    `path` may name a FILE - the project it lives in is the scope, which is
    what "run the checks after editing this file" means. `timeout` is seconds
    (10-900; 0 uses the 180s default).
    Example: run_checks(".")"""
    import shlex
    import shutil

    root = _safe(path or ".")
    if root.is_file():
        # Callers legitimately hand in the file they just edited; the checks
        # run against its project directory. Without this the tool answered
        # "'x.py' is not a directory" and a model in a loop just tried again.
        root = root.parent
    if not root.is_dir():
        return {"ok": False, "error": f"'{path}' is not a directory"}

    to = int(timeout) if timeout else _CHECK_TIMEOUT_S
    to = max(10, min(int(to), 900))

    found = detect_checks(root)
    if not found:
        return {"ok": False,
                "error": "no checker detected: this project has no marker file "
                         "(pyproject.toml, pytest.ini, setup.cfg, tox.ini, "
                         "package.json, tsconfig.json, ruff.toml, Cargo.toml, "
                         "go.mod) and no test_*.py / *_test.py files. Add a "
                         "test file or a config, or run the command yourself "
                         "with run_command",
                "path": path}

    results = []
    all_ok = True
    for f in found:
        if not f.get("available"):
            all_ok = False
            results.append({"tool": f["tool"], "available": False,
                            "error": f"{f['tool']} is not installed; the "
                                      f"project has {f['marker']} but the "
                                      f"runner is missing from PATH"})
            continue
        argv = f["argv"]
        res = _sandbox.run(argv, cwd=str(root), timeout_s=to,
                           env=_check_env(), max_output=_CHECK_OUTPUT_CAP)
        if res.timed_out:
            all_ok = False
            results.append({"tool": f["tool"], "ok": False, "exit_code": None,
                            "error": res.error or f"timed out after {to}s"})
            continue
        if res.exit_code is None and res.error:
            all_ok = False
            results.append({"tool": f["tool"], "ok": False, "exit_code": None,
                            "error": res.error})
            continue
        out = res.stdout
        err = res.stderr
        rc = res.exit_code
        ok = rc == 0
        all_ok = all_ok and ok
        entry = {"tool": f["tool"], "ok": ok, "exit_code": rc,
                 "command": shlex.join(argv[1:]),
                 "stdout": out, "stderr": err}
        if res.truncated:
            entry["truncated"] = True
        results.append(entry)
    return {"ok": all_ok, "path": path,
            "checks_run": len(results),
            "results": results,
            "note": ("Every check exited 0." if all_ok else
                     "At least one check FAILED - read stdout/stderr, fix the "
                     "cause, and run this again. Do not report the work as "
                     "done until this returns ok.")}


@mcp.tool()
def run_command(command: str, cwd: str = ".", timeout: int = 0) -> RunCommandOut:
    """Run a PowerShell command in the workspace and return its real output.

    This is the escape hatch `run_checks` cannot cover: build a specific
    target, run one failing test, inspect `git` history, install nothing.
    The command starts in `cwd` (a directory inside the workspace; paths that
    escape it are refused) and runs non-interactively with the operator's
    credential-shaped environment variables removed.

    It is bounded: a wall-clock timeout (default 120s, max 600s) kills the
    whole process tree, output is capped and truncated with a flag, and the
    child runs in a Windows Job Object / POSIX process group with memory and
    process limits. A guard also refuses drive-qualified paths outside the
    workspace, profile/credential paths, registry access, and
    machine-destructive commands. That guard is a heuristic, not a kernel
    jail: network access and commands it does not recognise are still
    possible, which is why this is approval-gated like a write and every
    attempt is written to state/code_exec_audit.jsonl. Use the file tools for
    reading and editing; use this for commands.

    `timeout` is seconds; 0 uses the 120s default. Example:
    run_command("npm run build", timeout=180)"""
    import shutil as _shutil

    command = str(command or "").strip()
    if not command:
        return {"ok": False, "error": "command is empty"}
    if len(command) > 20_000:
        return {"ok": False, "error": "command is longer than 20,000 characters"}
    shell = _shutil.which("pwsh.exe") or _shutil.which("powershell.exe")
    if not shell:
        return {"ok": False,
                "error": "no PowerShell on PATH (looked for pwsh.exe and "
                         "powershell.exe)"}
    try:
        root = _safe(cwd or ".")
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if not root.is_dir():
        return {"ok": False, "error": f"'{cwd}' is not a directory"}

    audit = {"ts": datetime.now(timezone.utc).isoformat(),
             "tool": "run_command", "command": command[:4000],
             "cwd": cwd, "root": str(root)}
    refusal = _refuse_command(command, root)
    if refusal:
        _audit_exec({**audit, "refused": refusal, "ok": False})
        return {"ok": False, "refused": True, "error": refusal,
                "command": command[:2000], "cwd": cwd}
    posix = _posix_orientation(command)
    if posix:
        _audit_exec({**audit, "refused": posix, "ok": False})
        return {"ok": False, "error": posix, "command": command[:2000],
                "cwd": cwd}

    # -EncodedCommand takes base64 UTF-16LE, which sidesteps every quoting
    # problem an arbitrary PowerShell snippet would otherwise create. The
    # prologue pins UTF-8 on both sides and propagates the exit code: a
    # native child's $LASTEXITCODE wins, otherwise $? decides, so "ok" here
    # means what a terminal would call success.
    script = (
        "$ProgressPreference='SilentlyContinue';"
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        "$OutputEncoding=[System.Text.UTF8Encoding]::new($false);\n"
        "& {\n" + command + "\n}\n"
        "$__aria_ok=$?; $__aria_ec=$LASTEXITCODE;"
        "if ($null -ne $__aria_ec) { exit $__aria_ec };"
        "if (-not $__aria_ok) { exit 1 }; exit 0")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    argv = [shell, "-NoLogo", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]
    to = int(timeout) if timeout else 120
    to = max(5, min(to, 600))
    res = _sandbox.run(argv, cwd=str(root), timeout_s=to,
                       env=_check_env(), max_output=_RUN_OUTPUT_CAP)
    _audit_exec({**audit, "ok": res.ok, "exit_code": res.exit_code,
                 "duration_ms": res.duration_ms, "timed_out": res.timed_out,
                 "truncated": res.truncated, "sandbox": res.backend,
                 "error": res.error})
    return {"ok": res.ok, "exit_code": res.exit_code,
            "stdout": res.stdout, "stderr": res.stderr,
            "duration_ms": res.duration_ms, "timed_out": res.timed_out,
            "truncated": res.truncated, "sandbox": res.backend,
            "shell": Path(shell).name, "cwd": cwd, "command": command[:2000],
            "error": res.error}


@mcp.tool()
def git_inspect(path: str = ".", target: str = "status",
                max_chars: int = 20_000) -> GitInspectOut:
    """See what changed: `status`, `diff`, or `log`.

    A coding agent that cannot see its own change set cannot review it. After
    editing, call git_inspect(target="diff") and read your own work before
    declaring it finished.

    target: "status" (short list of changed files), "diff" (the patch),
    "log" (recent commits). Returns ok=False with an explanation if this is
    not a git repository, or if git is not installed."""
    import shutil
    import subprocess

    root = _safe(path or ".")
    t = (target or "status").strip().lower()
    if t not in ("status", "diff", "log"):
        return {"ok": False, "error": f"target must be status, diff or log; "
                                      f"got {target!r}"}
    exe = shutil.which("git")
    if not exe:
        return {"ok": False, "error": "git is not installed"}
    if not (root / ".git").exists() and not (root.parent / ".git").exists():
        return {"ok": False, "error": f"'{path}' is not inside a git "
                                      f"repository - nothing to review"}

    argv = [exe, "--no-pager", "-C", str(root)]
    if t == "status":
        argv += ["status", "--porcelain=v1"]
    elif t == "diff":
        argv += ["diff", "--no-color"]
    else:
        argv += ["log", "--oneline", "-n", "20"]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    cap = max(1_000, min(int(max_chars or 20_000), 200_000))
    out = (proc.stdout or "")[:cap]
    return {"ok": proc.returncode == 0, "target": t,
            "exit_code": proc.returncode, "output": out,
            "truncated": len(proc.stdout or "") > cap,
            "stderr": (proc.stderr or "")[:2_000]}


@mcp.tool()
def git_action(action: str, paths: list[str] | None = None, message: str = "",
               name: str = "", path: str = ".") -> GitActionOut:
    """Run ONE curated git verb in this session's repository, so committing and
    branching are things you can do, not buttons you must ask the human to press.

    action: status, diff, log, branches (read); stage, unstage, branch_create
    (write the index/a branch); commit, stash, stash_pop, branch_switch, restore
    (move HEAD or discard work - these park for the human's approval before they
    run). push, force_push, reset, clean, checkout, rebase, merge, init and amend
    are REFUSED with a reason; do not retry them through run_command.

    paths: repo-relative files for stage/unstage/commit/restore. message: the
    commit message. name: the branch for branch_create/branch_switch. Returns
    ok, summary, exit_code and the real git output."""
    import subprocess
    import shutil
    import studio_files as _sf

    root = _safe(path or ".")
    plan = _sf.git_argv(action, {"paths": paths, "message": message,
                                "name": name})
    if not plan.get("ok"):
        return {"ok": False, "error": plan.get("error"),
                "refused": bool(plan.get("refused"))}
    exe = shutil.which("git")
    if not exe:
        return {"ok": False, "error": "git is not installed"}
    if not (root / ".git").exists() and not (root.parent / ".git").exists():
        return {"ok": False, "error": f"'{path}' is not inside a git repository"}
    argv = [exe, "--no-pager", "-C", str(root)] + list(plan["argv"])
    try:
        # Scrubbed env: a commit runs the repo's own hooks, and a hook must not
        # inherit the operator's loaded keys (same reason run_command scrubs).
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL, env=_check_env())
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    ok = proc.returncode == 0
    sid = _browser_sid()
    state_dir = Path(os.environ.get("S9_STATE_DIR")
                     or (Path(__file__).resolve().parent.parent / "state"))
    _sf.journal_write(state_dir, sid, "git",
                      {"action": action, "repo": str(root), "argv": plan["argv"],
                       "summary": plan["summary"], "ok": ok,
                       "exit_code": proc.returncode, "via": "agent",
                       "stderr": (proc.stderr or "")[:400]})
    _audit_exec({"tool": "git_action", "action": action, "repo": str(root),
                 "ok": ok, "exit_code": proc.returncode})
    return {"ok": ok, "action": action, "summary": plan["summary"],
            "moves_head": plan["moves_head"], "exit_code": proc.returncode,
            "output": (proc.stdout or "")[:20_000],
            "stderr": (proc.stderr or "")[:2_000]}


@mcp.tool()
def find_symbol(name: str, path: str = ".", max_hits: int = 40) -> FindSymbolOut:
    """Find where a function/class is DEFINED and every place it is USED.

    Regex search cannot tell a definition from a call site, so the same text
    matched imports, comments and strings. This does both: it reports
    definitions (def/class/function/interface/type) separately from usages,
    with line numbers.

    Example: find_symbol("length_target", ".")."""
    import re as _re

    try:
        n = max(1, min(int(max_hits or 40), 200))
    except (TypeError, ValueError):
        n = 40
    root = _safe(path or ".")
    rx_def = _re.compile(
        r"^\s*(?:export\s+)?(?:async\s+)?"
        r"(?:def|class|function|interface|type|enum|struct|impl|trait)\s+"
        + _re.escape(str(name or "")) + r"\b")
    rx_use = _re.compile(r"\b" + _re.escape(str(name or "")) + r"\b")

    defs, uses = [], []
    if not root.exists():
        return {"ok": False, "error": f"'{path}' does not exist"}
    for f in _walk_files(root):
        if len(defs) + len(uses) >= n * 2:
            break
        if not f.is_file() or f.suffix.lower() in (
                ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".bin",
                ".woff", ".woff2", ".mp4", ".pyc"):
            continue
        try:
            if f.stat().st_size > 1_500_000:
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        rel = f.relative_to(root).as_posix()
        for i, line in enumerate(text.splitlines(), 1):
            if not rx_use.search(line):
                continue
            entry = {"file": rel, "line": i, "text": line.strip()[:200]}
            if rx_def.match(line):
                if len(defs) < n:
                    defs.append(entry)
            elif len(uses) < n:
                uses.append(entry)
    return {"symbol": name, "definitions": defs, "usages": uses,
            "definition_count": len(defs), "usage_count": len(uses)}


# --------------------------------------------------------------------------
# Code intelligence.
#
# `find_symbol` above is regex: it cannot tell a definition from a call site,
# so the same text matched imports, comments and string literals. That is why
# "update every caller of X" was never safe to ask. These use Python's `ast`
# for .py and a conservative scanner elsewhere, and report whether the result
# is exact rather than pretending a guess is a fact.
#
# `preview_edit` is the safety primitive: it renders the diff and writes
# NOTHING. Applying is a separate, explicit call.
# --------------------------------------------------------------------------


def _project_map(root=None) -> dict | None:
    """The project map, built or refreshed on demand.

    Always the WHOLE workspace, never the subfolder a call happened to name:
    an index of ``src/`` alone would answer "no references" for a caller in
    ``tests/``, which is the exact wrong answer this exists to prevent.

    Returns None when it cannot be built, so every caller has a fallback rather
    than a failure: the tools that use it are faster with a map and unchanged
    without one.
    """
    try:
        got = _code_index.refresh(Path(root or _safe(".")))
        files = got.get("index", {}).get("files") or {}
        return got["index"] if files else None
    except Exception:
        return None


@mcp.tool()
def project_map(what: str = "summary", path: str = ".", name: str = "") -> ProjectMapOut:
    """The map of the project's code, so you navigate it instead of guessing.

    `what`:
      - "summary": the folder overview (which directories hold what) plus the
        files worth reading first in a project you have not seen.
      - "file": one file's classes, functions with line numbers, and imports.
      - "refs": every use of a symbol, declarations marked.
      - "blast": what changing a symbol would touch, ranked.

    Built from Python's `ast` where it can be exact and a conservative scan
    elsewhere; refreshed from file fingerprints, so it is current. Prefer this
    to listing directories when you need to know what a project contains, and
    prefer "refs"/"blast" to a text search when you need to know what a change
    would break.

    Example: project_map("summary", ".")
    Example: project_map("file", "src/app.py")
    Example: project_map("refs", ".", "load_config")"""
    root = _safe(path or ".")
    if not root.is_dir():
        return {"ok": False, "error": f"'{path}' is not a directory"}
    try:
        got = _code_index.refresh(_safe("."))
        index = got["index"]
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    action = (what or "summary").strip().lower()
    files = index.get("files") or {}
    if action in ("file", "symbols"):
        rel = (name or "").replace("\\", "/").lstrip("./")
        entry = files.get(rel)
        if entry is None:
            return {"ok": False, "error": f"no such file in the map: {name}",
                    "indexed": len(files)}
        return {"ok": True, "path": rel, "indexed": len(files),
                "symbols": entry}
    if action in ("refs", "references"):
        if not name:
            return {"ok": False, "error": "name is required"}
        return {"ok": True, **_code_index.find_references(index, name)}
    if action == "blast":
        if not name:
            return {"ok": False, "error": "name is required"}
        return {"ok": True, **_code_index.blast_radius(index, name)}

    return {
        "ok": True,
        "indexed": len(files),
        "tree": _code_index.tree(index),
        "entry_points": _code_index.entry_points(index),
        "note": "summary only - ask again with what='file'|'refs'|'blast'",
    }


@mcp.tool()
def document_symbols(path: str) -> DocumentSymbolsOut:
    """The file's outline: classes, functions, methods and constants.

    Use this before editing so you know what is there. For Python the outline
    comes from `ast` and is exact; other languages get a conservative keyword
    scan, and `exact` says which you got.

    Example: document_symbols("skills.py")"""
    try:
        p = _safe(path)
        _refuse_secret(p)
        return _code_intel.document_symbols(str(p))
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "file": path, "symbols": []}


@mcp.tool()
def studio_coder(task: str, paths: list | None = None,
                 session: str = "", read_only: bool = False) -> StudioCoderOut:
    """Delegate a coding task to the Studio coding agent.

    This is the FULL code agent that reads, edits and runs the project's OWN
    checks on the session's REAL project roots — NOT the throwaway sandbox the
    `coder` skill's file tools write into. Use it when the goal is to change the
    user's actual codebase: it plans, edits files, runs the project's checks and
    iterates until done, then reports a receipt (the files it wrote, the check
    result and its final summary). Edits are auto-approved inside the session
    roots and checkpointed, so they are revertible.

    `session` names the Studio session whose project to work in; leave it empty
    to use the most recently active session that has a project open. `paths` are
    extra files to attach as context. `read_only=True` investigates without
    editing.

    Example: studio_coder("Add a --version flag to the CLI and a test for it")
    """
    import os as _os
    import json as _json
    base = (_os.environ.get("ARIA_AGENT_URL") or "http://127.0.0.1:8500").rstrip("/")
    tok = (_os.environ.get("ARIA_API_TOKEN") or "").strip()
    if not tok:
        try:
            tok = (Path(__file__).resolve().parent.parent / "state" / "agent.token"
                   ).read_text(encoding="utf-8").strip()
        except Exception:                          # noqa: BLE001
            tok = ""
    headers = {"Content-Type": "application/json"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Aria-Token"] = tok
    # Resolve the target session: explicit wins; else the most recently active
    # session that actually has a project (roots) open. The DAG chat carries a
    # conversation id, not a studio sid, so without this the coder would fall
    # back to the empty process default and edit nothing the user recognises.
    sid = (session or "").strip()
    if not sid:
        try:
            import studio_workspace as _sw
            for row in _sw.sessions():
                if row.get("archived"):
                    continue
                if int(row.get("roots") or 0) > 0:
                    sid = str(row.get("sid") or "")
                    break
        except Exception:                          # noqa: BLE001
            sid = ""
    if not sid:
        return {"ok": False, "session": "",
                "error": "no Studio session with a project is open; "
                         "pass `session` (the sid) explicitly"}
    payload: dict = {"question": task, "sid": sid,
                     "auto_approve": True, "read_only": bool(read_only)}
    if paths:
        payload["paths"] = [str(p) for p in paths][:6]
    writes: list[dict] = []
    errors: list[str] = []
    answer = ""
    tool_calls = 0
    try:
        import httpx as _h
        with _h.Client(timeout=_h.Timeout(900.0, connect=10.0)) as c:
            with c.stream("POST", base + "/api/code/agent",
                          json=payload, headers=headers) as r:
                if r.status_code != 200:
                    detail = r.read().decode("utf-8", "replace")[:300]
                    return {"ok": False, "session": sid,
                            "error": f"code agent HTTP {r.status_code}: {detail}"}
                for line in r.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    try:
                        ev = _json.loads(line[5:].strip())
                    except Exception:              # noqa: BLE001
                        continue
                    kind = ev.get("type")
                    if kind == "write":
                        writes.append({"path": ev.get("path") or "",
                                       "tool": ev.get("tool") or "",
                                       "summary": ev.get("summary") or ""})
                    elif kind == "error":
                        errors.append(str(ev.get("text") or "")[:300])
                    elif kind == "done":
                        answer = str(ev.get("answer") or "")
                        tool_calls = int(ev.get("tool_calls") or 0)
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "session": sid,
                "error": f"studio coder failed: {type(exc).__name__}: {exc}"}
    ok = not errors and bool(answer or writes)
    return {"ok": ok, "session": sid, "read_only": bool(read_only),
            "files_changed": writes, "file_count": len(writes),
            "tool_calls": tool_calls, "summary": answer[:4000],
            "errors": errors[:5]}


@mcp.tool()
def find_references(name: str, path: str = ".", max_hits: int = 200) -> FindReferencesOut:
    """Every USE of a symbol, with its declaration reported separately.

    Unlike a text search this EXCLUDES occurrences inside docstrings, comments
    and string literals - counting those is how an agent ends up "renaming"
    its own documentation. The declaration comes back under `definitions`;
    everything else under `references`.

    Answered from the project map when one exists, which is why it is fast:
    only the files that define or import the name are read. Falls back to a full
    scan for a project the map does not cover, and `indexed` says which you got.

    Example: find_references("ensure_authoring_research", ".")"""
    try:
        p = _safe(path)
        if p.is_file():
            _refuse_secret(p)
        idx = _project_map()
        if idx is not None:
            if not _code_index.knows_name(idx, name):
                # Definitively not in the source: do not pay for a full scan to
                # be told the same thing.
                return _code_index.find_references(idx, name, max_hits=max_hits)
            r = _code_index.find_references(idx, name, max_hits=max_hits)
            if r["definitions"] or r["references"]:
                return r
            # In the source but no hits: unusual (a keyword, a name built
            # dynamically). The honest answer comes from the full scan.
        r = _code_intel.find_references(name, str(p), max_hits=max_hits)
        r["exact"] = bool(r.get("exact"))
        return r
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "symbol": name, "references": [], "definitions": []}


@mcp.tool()
def blast_radius(name: str, path: str = ".", max_files: int = 50) -> BlastRadiusOut:
    """What a change to this symbol would touch, grouped by file and ranked.

    Ask this BEFORE editing anything shared. `risk` is low/medium/high by how
    many files are involved, and `blast` lists the files in descending order of
    how many references each has - the ones at the top are what your change is
    most likely to break. Answered from the project map when there is one.

    Example: blast_radius("run_skill", "S9SharedCode/code")"""
    try:
        p = _safe(path)
        if p.is_file():
            _refuse_secret(p)
        idx = _project_map()
        if idx is not None:
            got = _code_index.blast_radius(idx, name, max_files=max_files)
            if got["references"] or not _code_index.knows_name(idx, name):
                return got
        return _code_intel.blast_radius(name, str(p), max_files=max_files)
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "symbol": name, "blast": []}


@mcp.tool()
def preview_edit(path: str, name: str, code: str,
                 mode: str = "replace") -> PreviewEditOut:
    """Render a symbol edit as a diff. WRITES NOTHING.

    This is the safe way to propose a change: see the exact patch first, then
    call `apply_symbol_edit` to commit it. `mode` is `replace` (swap the whole
    body of `name`) or `insert_after` (add `code` just after it).

    Addressing the target BY NAME means you never compute line:column, so a
    file that shifted since you read it cannot make you edit the wrong
    function.

    Example: preview_edit("app.py", "main", "def main():\\n    print('hi')")"""
    try:
        p = _safe(path)
        _refuse_secret(p)
        ch = _code_intel.preview(str(p), name, code, mode=mode)
        return {
            "ok": bool(ch.after or not ch.before),
            "path": ch.path,
            "mode": ch.kind,
            "detail": ch.detail,
            "notes": ch.notes,
            "diff": _code_intel.diff_for(ch),
            "applied": False,
        }
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "applied": False, "diff": ""}


@mcp.tool()
def apply_symbol_edit(path: str, name: str, code: str,
                      mode: str = "replace") -> ApplySymbolEditOut:
    """Apply a symbol edit that `preview_edit` showed you.

    Same arguments and semantics, but this one WRITES. Always preview first:
    the diff is the only way to see that you changed the intended symbol.

    Example: apply_symbol_edit("app.py", "main", "def main(): pass")"""
    try:
        p = _safe(path)
        _refuse_secret(p)
        ch = _code_intel.preview(str(p), name, code, mode=mode)
        if not ch.before and not ch.after:
            return {"ok": False, "error": ch.detail, "applied": False}
        out = _code_intel.apply_change(ch)
        out["detail"] = ch.detail
        out["applied"] = bool(out.get("written"))
        return out
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "applied": False}


@mcp.tool()
def create_file(path: str, content: str) -> CreateFileOut:
    """Create a new file in the sandbox; errors if it exists. Missing parent folders are created. Example: create_file("src/hello.txt", "hi")."""
    p = _safe(path)
    _refuse_secret(p)
    if p.exists():
        # Say what to do, not just what went wrong. A model that has just
        # written a file and wants to change it reaches for create_file again;
        # "already exists" reads as a dead end, and it retries until the loop
        # guard stops the run. Live: fields.py created three times, then the
        # run ended with the project half-built.
        raise ValueError(
            f"File '{path}' already exists. To change it use edit_file with "
            "start_line/end_line and the exact current code, or update_file to "
            "replace the whole file. create_file is for new files only.")
    # Parents are made here rather than demanded of the model: writing
    # "src/new/mod.py" without a prior mkdir is the natural edit, and the
    # strict parent check it replaced turned every such write into a dead end
    # (the model had no tool to create a folder at all).
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return {"ok": True, "path": path, "size_bytes": p.stat().st_size}


@mcp.tool()
def make_dir(path: str) -> MakeDirOut:
    """Create a directory in the sandbox, including missing parents; succeeds if it already exists. Example: make_dir("data/raw")."""
    p = _safe(path)
    _refuse_secret(p)
    created = not p.exists()
    p.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": path, "created": created}


@mcp.tool()
def update_file(path: str, content: str) -> UpdateFileOut:
    """Overwrite an existing sandbox file. Example: update_file("hello.txt", "new body")."""
    p = _safe(path)
    _refuse_secret(p)
    if not p.exists():
        raise ValueError(f"File '{path}' does not exist")
    p.write_text(content, encoding="utf-8")
    return {"ok": True, "path": path, "size_bytes": p.stat().st_size}


def _norm_code(s: str) -> str:
    """Normalize for the edit double-check: unify newlines, drop trailing
    per-line whitespace and leading/trailing blank lines, but KEEP indentation
    (it is significant in Python). Two snippets match iff their code matches."""
    return "\n".join(l.rstrip() for l in str(s).replace("\r\n", "\n").split("\n")).strip("\n")


def _verify_range(lines: list, s: int, e: int, expected: str, path: str) -> None:
    """Refuse an edit whose stated old code does not match the file at the given
    lines, showing the ACTUAL numbered lines so the model can re-read and fix
    its target instead of corrupting the file."""
    actual = "\n".join(lines[s - 1:e])
    if _norm_code(actual) != _norm_code(expected):
        numbered = "\n".join(f"{s + i}:{l}" for i, l in enumerate(lines[s - 1:e]))
        raise ValueError(
            f"edit double-check failed: lines {s}-{e} of '{path}' do not match "
            f"the old code you gave. Actual current lines:\n{numbered}\n"
            "Re-read the range and retry with the exact current code.")


@mcp.tool()
def edit_file(path: str, find: str, replace: str, replace_all: bool = False,
              start_line: int = 0, end_line: int = 0) -> EditFileOut:
    """The single verified edit tool: replace, insert, or delete code.

    PREFERRED: give start_line/end_line (1-based, from read_file's numbered
    output) AND `find` = the EXACT current code in that range; the harness
    double-checks the range matches before writing and refuses (showing the
    actual lines) on mismatch. `replace` is the new code; replace="" DELETES the
    range; to INSERT after line N use start_line=N+1, end_line=N (find then
    ignored). Without line numbers, `find` must occur exactly once (else
    replace_all=True) - it never silently replaces every occurrence.

    Example: edit_file("t.py", "return a+b", "return a-b", start_line=12, end_line=12)."""
    p = _safe(path)
    _refuse_secret(p)
    text = p.read_text(encoding="utf-8")
    lines = text.splitlines()
    if start_line:
        s = int(start_line)
        e = int(end_line) if end_line else s
        if not (1 <= s <= len(lines) + 1) or not (s - 1 <= e <= len(lines)):
            raise ValueError(f"line range {s}-{e} out of bounds (file has {len(lines)} lines)")
        if e >= s:
            _verify_range(lines, s, e, find, path)
        new_lines = replace.split("\n") if replace else []
        if replace.endswith("\n") and new_lines and new_lines[-1] == "":
            new_lines.pop()
        out = lines[:s - 1] + new_lines + lines[e:]
        p.write_text("\n".join(out) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")
        return {"ok": True, "path": path, "start_line": s, "end_line": e,
                "new_line_count": len(out)}
    count = text.count(find)
    if count == 0:
        raise ValueError(f"'{find}' not found in '{path}'")
    if count > 1 and not replace_all:
        raise ValueError(
            f"'{find}' occurs {count} times in '{path}'; give start_line/end_line "
            "to target one, or pass replace_all=True"
        )
    new_text = text.replace(find, replace) if replace_all else text.replace(find, replace, 1)
    p.write_text(new_text, encoding="utf-8")
    return {"ok": True, "path": path,
            "replacements": count if replace_all else 1,
            "size_bytes": p.stat().st_size}





