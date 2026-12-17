"""Web research tools: search, fetch, verify, research sources."""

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
from mcp_tools.models import (VerifyCitationsOut, WaybackFetchOut, WikipediaSearchOut, ToolOut)  # noqa: E402
from mcp_tools.common import (annotations, asyncio, base64, fnmatch, json, os, re, shutil, sys, tempfile, time, threading, datetime, timezone, Path, _code_intel, _code_index, httpx, load_dotenv, FastMCP, _artifacts, _memory, _sandbox, MAX_SEARCH_RESULTS, SANDBOX, _extra_roots, _roots, _within, _safe, _VENDOR_DIRS, _is_secret_file, _refuse_secret, _walk_files, _READ_FILE_MAX_CHARS, _INJECT_PATTERNS, _INJECT_RE, _INVISIBLE_RE, _RULE_RE, UNTRUSTED_BANNER, neutralize_untrusted, _guard_url, _CACHE_DIR, _CACHE_TTL_S, _NEG_TTL_S, _CACHE_MAX_ENTRIES, _CACHE_ENABLED, _stats_path, _STATS_FLUSH_S, _cache_hits, _cache_misses, _stats_lock, _stats_flushed_at, _bump_stat, _cache_key, _document_stem, _strip_untrusted_envelope, _page_document_name, _store_page_as_document, _cache_read, _cache_write, _cache_evict, cache_stats, _inflight, _search_document_name, _store_hits_as_document, _GW, _gw_headers, _gw_integration, _gw_channel, _USER_AGENT, _extract_page)  # noqa: F401,E402


_EXTRACT_PAGE_ORIG = _extract_page


async def _extract_page_live(url: str, timeout_s: int = 20, **kw):
    """_extract_page resolved at call time: tests patch it on the mcp_server
    facade (`mcp._extract_page = fake`) or on this module — whichever side
    diverged from the original function wins; the await stays OUTSIDE the
    try so a raising fake propagates like the real thing would."""
    fn = None
    try:
        import mcp_server as _facade
        cand = vars(_facade).get("_extract_page")
        if cand is not None and cand is not _EXTRACT_PAGE_ORIG:
            fn = cand
    except Exception:
        pass
    if fn is None and _extract_page is not _EXTRACT_PAGE_ORIG:
        fn = _extract_page
    if fn is not None:
        return await fn(url, timeout_s=timeout_s, **kw)
    return await _EXTRACT_PAGE_ORIG(url, timeout_s=timeout_s, **kw)

@mcp.tool()
def web_search(query: str, max_results: int = 5) -> list[dict]:
    """Search the web (gateway: Tavily primary, DDG fallback).
    Hard-capped at 5 results. Thin forwarder preserving the list shape.
    Example: web_search("python asyncio tutorial", 3)."""
    d = _gw_integration("websearch", "search",
                        {"query": query, "max_results": max_results})
    results: list = []
    if isinstance(d.get("results"), list):
        results = d["results"]
    elif isinstance(d.get("ok"), bool) and not d["ok"]:
        return d  # fail-soft dict (gateway down / misconfigured)
    elif isinstance(d, list):
        results = d
    if results:
        # Filed before returning, so the hit list survives the turn: a later
        # "what did we find?" reads it from disk instead of paying for the
        # search a second time.
        _store_hits_as_document("web_search", query, results)
    return results


@mcp.tool()
async def fetch_url(url: str, timeout: int = 20, refresh: bool = False) -> ToolOut:
    """Fetch clean markdown from a URL (trafilatura: fast, no browser).
    `timeout` (seconds) bounds the fetch — a page that can't resolve in
    time fails fast with a timeout error instead of hanging the research
    loop. You get the COMPLETE cleaned text of the page — HTML, CSS and JS
    already stripped — so read all of it; the specific figures you are
    after are usually below the fold, not in the opening paragraphs. Only a
    pathological page hits the runaway guard, and `truncated` says so.
    JS-rendered pages needing interaction belong to the browser skill.
    Served from a 7-day on-disk cache when the URL is one we have fetched
    before; set `refresh: true` to force the network.
    Example: fetch_url("https://example.com")."""
    if refresh:
        return await _fetch_uncached(url, timeout)
    hit = _cache_read(url)
    if hit is not None:
        return hit
    # In-process dedupe: sibling facets of one plan fetch in the same turn, so
    # without this two identical fetches race and both pay the network.
    key = _cache_key(url)
    loop = asyncio.get_event_loop()
    fut = _inflight.get(key)
    if fut is not None:
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout=timeout + 20)
        except Exception:
            pass  # fall through and do our own fetch
    fut = loop.create_future()
    _inflight[key] = fut
    try:
        out = await _fetch_uncached(url, timeout)
        if not fut.done():
            fut.set_result(out)
        return out
    finally:
        _inflight.pop(key, None)


async def _fetch_uncached(url: str, timeout: int) -> dict:
    try:
        out = await _extract_page_live(url, timeout_s=timeout)
    except Exception as e:
        # A page-level failure (DNS, TLS, a trafilatura parse crash) used to
        # propagate out of the tool, so the caller saw "tool error: ..." and
        # the failure was neither cached nor explained. Return a structured
        # error instead, and fall through to the same caching decision below
        # so a repeat is instant rather than a second 35s wait.
        out = {"status": 502, "content_type": "text/markdown",
               "length_bytes": 0, "truncated": False,
               "text": f"[fetch failed: {type(e).__name__}: {e}]",
               "untrusted": False, "injection_flags": []}
    # Only a real body is worth keeping for a week; a timeout or a dead host
    # gets a short negative TTL.
    if out.get("status") == 200:
        # Store first, then cache: the cache body then carries the artifact
        # handle, so a fetch answered from the 7-day cache still names the
        # document the page lives in. Off the loop — filing uploads the whole
        # page to the gateway and waits, and on this coroutine every other
        # tool call in the process would wait with it.
        art = await asyncio.to_thread(_store_page_as_document, url, out)
        if art:
            out = dict(out)
            out["artifact"] = art
        _cache_write(url, out)
    elif out.get("status") in (404, 502, 504):
        _cache_write(url, {}, negative=True)
    return out


def _norm_for_match(s: str) -> str:
    """Collapse a string to comparable content: lower-case alphanumerics only.

    Quote matching must compare CONTENT, not typography. Real pages break a
    sentence at every inline tag — Wikipedia renders
    "As of 2024,<sup>[update]</sup> nearly 80" — so a page-text extraction
    yields "as of 2024 , [ update ] nearly 80" while the quote the model
    copied reads "as of 2024,[update] nearly 80". Punctuation, tag-boundary
    whitespace and bracket spacing are all noise here.
    """
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _page_text(html: str) -> str:
    """Lower-cased visible text of an HTML page, whitespace-collapsed.

    Used by verify_citations so a quote is matched against what a reader
    would see rather than against the markup. Falls back to the raw source if
    the parser is unavailable — a rough match beats no match.
    """
    import html as _html
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")
        for tag in soup(["script", "style", "noscript", "template"]):
            tag.decompose()
        text = soup.get_text(" ", strip=True)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html or "")
    return re.sub(r"\s+", " ", _html.unescape(text or "")).lower()


@mcp.tool()
def verify_citations(evidence: list, timeout: int = 12) -> VerifyCitationsOut:
    """Check that cited sources exist and actually support their quotes.

    Takes the researcher's `evidence` array — [{claim, source_url, quote,
    confidence}] — and reports, per entry, whether the URL resolves and
    whether the quoted phrase actually appears on the page.

    This is the check that catches a hallucinated citation: a report can
    name a real, famous URL and still attribute the wrong claim to it, and
    nothing downstream can tell the difference by reading the prose.

    `quote` may be omitted, in which case only reachability is checked. Use
    quotes you actually saw on the page; a paraphrase scores as unverified.
    Runs the fetches concurrently with a hard per-request cap. Fails soft.
    Example: verify_citations([{"claim":"X","source_url":"https://...","quote":"..."}])
    """
    import concurrent.futures as _cf
    items = []
    for e in (evidence or [])[:12]:
        if isinstance(e, dict) and (e.get("source_url") or e.get("url")):
            items.append(e)
    if not items:
        return {"ok": False, "error": "no evidence entries with a source_url",
                "checked": 0}

    def _one(e: dict) -> dict:
        url = str(e.get("source_url") or e.get("url") or "").strip()
        quote = str(e.get("quote") or "").strip()
        claim = str(e.get("claim") or "")[:200]
        row = {"claim": claim, "source_url": url, "quote": quote[:120],
               "reachable": None, "quote_found": None, "note": ""}
        if not url.startswith(("http://", "https://")):
            row["note"] = "not an http(s) url"
            return row
        # Reachability ORACLE: an internal URL answers "reachable:
        # true, HTTP 200", mapping the host's private topology to
        # the model. Same guard as the fetch tools.
        _refused = _guard_url(url)
        if _refused:
            row["note"] = _refused
            return row
        try:
            import httpx as _h
            with _h.Client(timeout=timeout, headers=_USER_AGENT,
                           follow_redirects=True) as c:
                r = c.get(url)
            row["reachable"] = 200 <= r.status_code < 400
            if not row["reachable"]:
                row["note"] = f"HTTP {r.status_code}"
            elif quote:
                # Compare against the PAGE TEXT, not raw HTML, and on
                # normalised content — see _norm_for_match for why punctuation
                # and tag-boundary whitespace must be ignored.
                needle = _norm_for_match(quote)
                row["quote_found"] = bool(needle) and needle in _norm_for_match(
                    _page_text(r.text))
                if not row["quote_found"]:
                    # Retry on the raw source before declaring a mismatch:
                    # some quotes legitimately include markup characters.
                    row["quote_found"] = needle in _norm_for_match(r.text)
                if not row["quote_found"]:
                    row["note"] = "quote not present in the fetched page"
        except Exception as ex:
            row["note"] = f"{type(ex).__name__}: {ex}"[:120]
        return row

    with _cf.ThreadPoolExecutor(max_workers=min(6, len(items))) as pool:
        rows = list(pool.map(_one, items))

    unreachable = [r for r in rows if r["reachable"] is False]
    unquoted = [r for r in rows if r["quote_found"] is False]
    return {
        "ok": True,
        "checked": len(rows),
        "reachable": sum(1 for r in rows if r["reachable"]),
        "quotes_verified": sum(1 for r in rows if r["quote_found"]),
        "unreachable": len(unreachable),
        "quote_mismatches": len(unquoted),
        "verdict": ("all verified" if not unreachable and not unquoted
                    else "some citations could not be confirmed"),
        "rows": rows,
    }


# ── Batch 1: research sources (all free, keyless, direct HTTP) ────────────
# web_search covers the general web, but technical claims need papers,
# background needs Wikipedia, academic weight needs citation metadata, and
# current events need time-filtered news. Each tool is fail-soft (returns
# {"ok": False, ...} instead of raising) and caps its result count.

# Contact-bearing UA for all outbound research HTTP. Wikipedia's robot
# policy 403s contact-less agents (verified live), and an identifying UA
# is correct behavior everywhere else too. Override contact with
# WIKIPEDIA_CONTACT if ever needed.


def _wiki_headers() -> dict:
    """Contact-bearing headers for Wikipedia (see _USER_AGENT). Contact
    defaults to this project's public repo and can be overridden with
    WIKIPEDIA_CONTACT."""
    contact = (os.environ.get("WIKIPEDIA_CONTACT") or "").strip() or \
        "https://github.com/anomalyco/opencode"
    return {"User-Agent": f"AriaResearch/1.0 ({contact}; research bot)"}


def _http_get(url: str, *, params: dict | None = None,
              headers: dict | None = None, timeout: int = 20):
    """GET with ONE retry on transient 429/503 (shared-egress IPs get
    throttled in bursts; a single retry after a few seconds usually lands).
    Raises on persistent failure — callers convert to fail-soft dicts."""
    import time as _t
    last: Exception | None = None
    for attempt in (0, 1):
        try:
            with httpx.Client(timeout=timeout,
                              headers=headers or _USER_AGENT,
                              follow_redirects=True) as c:
                r = c.get(url, params=params)
                if r.status_code in (429, 503) and attempt == 0:
                    _t.sleep(4)
                    continue
                r.raise_for_status()
                return r
        except Exception as e:
            last = e
            if attempt == 0 and ("429" in str(e) or "503" in str(e)):
                _t.sleep(4)
                continue
            raise
    assert last is not None
    raise last


@mcp.tool()
def arxiv_search(query: str, max_results: int = 5) -> list[dict]:
    """Search arXiv papers (free, no key). Returns title, authors, published
    date, summary and PDF URL per paper — the primary source for technical
    claims. Example: arxiv_search("transformer attention", 3)."""
    import xml.etree.ElementTree as _et
    try:
        n = max(1, min(int(max_results or 5), 10))
    except (TypeError, ValueError):
        n = 5
    try:
        r = _http_get("https://export.arxiv.org/api/query",
                      params={"search_query": f"all:{query}",
                              "start": 0, "max_results": n,
                              "sortBy": "relevance", "sortOrder": "descending"})
        root = _et.fromstring(r.text)
    except Exception as e:
        return {"ok": False, "error": f"arxiv search failed: {type(e).__name__}: {e}"}
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in root.findall("a:entry", ns)[:n]:
        authors = [a.findtext("a:name", default="", namespaces=ns)
                   for a in e.findall("a:author", ns)]
        pdf_url = ""
        for link in e.findall("a:link", ns):
            if link.get("title") == "pdf" or (link.get("type") or "") == "application/pdf":
                pdf_url = link.get("href", "")
                break
        out.append({
            "title": (e.findtext("a:title", default="", namespaces=ns) or "").strip(),
            "authors": [a for a in authors if a],
            "published": (e.findtext("a:published", default="", namespaces=ns) or "")[:10],
            "summary": " ".join((e.findtext("a:summary", default="", namespaces=ns) or "").split())[:1200],
            "id": (e.findtext("a:id", default="", namespaces=ns) or "").strip(),
            "pdf_url": pdf_url,
        })
    return out


@mcp.tool()
def wikipedia_search(query: str) -> WikipediaSearchOut:
    """Search Wikipedia + return the top hit's intro summary (free, no key).
    Highest-signal background for people, places, concepts — plus the
    article URL for deeper fetch_url reads. Example: wikipedia_search("transistor")."""
    try:
        s = _http_get("https://en.wikipedia.org/w/api.php",
                      params={"action": "query", "list": "search",
                              "srsearch": query, "srlimit": 5, "format": "json"},
                      headers=_wiki_headers()).json()
        hits = [{"title": h.get("title", ""),
                 "snippet": h.get("snippet", "").replace("<span class=\"searchmatch\">", "").replace("</span>", ""),
                 "url": "https://en.wikipedia.org/wiki/" + (h.get("title", "").replace(" ", "_"))}
                for h in (s.get("query") or {}).get("search", [])]
        summary = ""
        if hits:
            g = _http_get("https://en.wikipedia.org/api/rest_v1/page/summary/"
                          + hits[0]["title"].replace(" ", "_").replace("/", "%2F"),
                          headers={**_wiki_headers(), "Accept": "application/json"}).json()
            summary = (g.get("extract") or "")[:1500]
    except Exception as e:
        return {"ok": False, "error": f"wikipedia search failed: {type(e).__name__}: {e}"}
    return {"results": hits, "top_summary": summary}


@mcp.tool()
def openalex_search(query: str, max_results: int = 5) -> list[dict]:
    """Search peer-reviewed literature via OpenAlex (free, no key). Returns
    title, authors, year, citation count, DOI and open-access URL — the
    weight-of-evidence signal for academic claims. Example:
    openalex_search("CRISPR off-target effects", 3)."""
    try:
        n = max(1, min(int(max_results or 5), 10))
    except (TypeError, ValueError):
        n = 5
    try:
        params: dict = {"search": query, "per-page": n,
                         "select": "id,doi,title,publication_year,authorships,cited_by_count,primary_location,open_access"}
        # Polite pool (separate, higher rate limits). Set OPENALEX_MAILTO to
        # a contact address to use it; anonymous calls share tighter limits
        # and datacenter egress IPs get throttled hard.
        mailto = (os.environ.get("OPENALEX_MAILTO") or "").strip()
        if mailto:
            params["mailto"] = mailto
        r = _http_get("https://api.openalex.org/works", params=params)
        works = (r.json().get("results") or [])[:n]
    except Exception as e:
        return {"ok": False, "error": f"openalex search failed: {type(e).__name__}: {e}"}
    out = []
    for w in works:
        authors = []
        for a in (w.get("authorships") or [])[:8]:
            name = ((a.get("author") or {}).get("display_name") or "").strip()
            if name:
                authors.append(name)
        loc = w.get("primary_location") or {}
        oa = w.get("open_access") or {}
        out.append({
            "title": w.get("title") or "",
            "authors": authors,
            "year": w.get("publication_year"),
            "cited_by": w.get("cited_by_count", 0),
            "doi": (w.get("doi") or "").replace("https://doi.org/", ""),
            "url": loc.get("landing_page_url") or w.get("id") or "",
            "open_access_url": oa.get("oa_url") or (loc.get("pdf_url") or ""),
            "is_open_access": bool(oa.get("is_oa", False)),
        })
    return out


# ── rolling source health (research chains) ─────────────────────────────────
# The news chain is static: GDELT → HN → Guardian. GDELT refuses shared /
# datacenter egress outright, so on this host it fails every single time and
# every news query pays that timeout before falling through. Recording what
# actually works, per source, and walking the chain in health order means the
# fallback happens first instead of second.
_HEALTH_WINDOW = 50
_health_lock = threading.Lock()


def _health_path() -> Path:
    """Derived from _cache_dir() at call time, for the same reason as
    _stats_path: a constant captured at import ignores a redirected
    cache dir and keeps reading the original one."""
    return _cache_dir() / "_source_health.json"


def _health_all() -> dict:
    try:
        return json.loads(_health_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _record_source(source: str, ok: bool, latency_s: float) -> None:
    """One observation, rolling window of 50. Telemetry only — never fatal."""
    try:
        with _health_lock:
            data = _health_all()
            row = data.get(source) or {"ok": 0, "fail": 0, "lat": []}
            row["ok" if ok else "fail"] = int(row.get("ok" if ok else "fail", 0)) + 1
            lat = list(row.get("lat") or [])
            lat.append(round(float(latency_s or 0.0), 3))
            row["lat"] = lat[-_HEALTH_WINDOW:]
            data[source] = row
            _CACHE_DIR.mkdir(parents=True, exist_ok=True)
            hp = _health_path()
            tmp = hp.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(hp)
    except Exception:
        pass


def _health_score(name: str, data: dict) -> float:
    """One source's health. Shared by the report and the chain ordering so the
    two can never disagree about which source is best."""
    row = data.get(name) or {}
    ok, fail = int(row.get("ok", 0)), int(row.get("fail", 0))
    total = ok + fail
    lat = sorted(row.get("lat") or [])
    p50 = lat[len(lat) // 2] if lat else 0.0
    # Jeffreys prior, not "untried == perfect". With a flat 1.0 for untried
    # sources, a source that failed 4 times and then recovered 8 could never
    # climb back above a source nobody has tried, and the chain would sit
    # behind a phantom forever. (ok+1)/(total+2) means one success is not
    # certainty, and no observations is genuine ignorance.
    rate = (ok + 1) / (total + 2)
    # Success dominates; latency breaks ties and nudges. A source that is
    # right every time but takes 20s still loses to one that is right 95% of
    # the time in 1s.
    return round(rate - min(p50, 30.0) / 300.0, 4)


def source_health() -> dict:
    """Per-source success rate + p50 latency, for the operator."""
    data = _health_all()
    observed = {}
    for k in data:
        lat = sorted((data.get(k) or {}).get("lat") or [])
        observed[k] = {
            "ok": int((data.get(k) or {}).get("ok", 0)),
            "fail": int((data.get(k) or {}).get("fail", 0)),
            "p50_s": lat[len(lat) // 2] if lat else 0.0,
        }
    return {"scores": {k: _health_score(k, data) for k in data},
            "observed": observed}


def _health_order(sources: list, health: dict | None = None) -> list:
    """Reorder a declared chain by observed health, stably.

    A cold start (nothing observed) leaves the declared order untouched, so
    behaviour before any data exists is exactly what it was.
    """
    h = health or source_health()
    scores = h.get("scores") or {}
    data = _health_all()
    # Stable sort on -score: equal scores (including every cold-start tie)
    # keep the declared order.
    return sorted(sources, key=lambda s: -float(
        scores.get(s, _health_score(s, data))))


@mcp.tool()
def news_search(query: str, days_back: int = 7, max_results: int = 5) -> list[dict]:
    """Time-filtered news search. Chain: GDELT (free, no key) → Hacker News
    Algolia for tech (free, no key) → Guardian Open Platform (optional
    GUARDIAN_API_KEY, free 5k/day). For current events and "what's new on
    X" — the gateway web_search has no time filtering. Example:
    news_search("solid state batteries", 30)."""
    try:
        n = max(1, min(int(max_results or 5), 10))
        days = max(1, min(int(days_back or 7), 90))
    except (TypeError, ValueError):
        n, days = 5, 7
    span = f"{days * 24}hours" if days == 1 else f"{days}days"
    import time as _nt
    # Health-ordered: on a host where GDELT always refuses, HN is tried first
    # and the query stops paying GDELT's timeout every single time.
    for src in _health_order(["gdelt", "hackernews", "guardian"]):
        t0 = _nt.perf_counter()
        try:
            if src == "gdelt":
                r = _http_get("https://api.gdeltproject.org/api/v2/doc/doc",
                              params={"query": query, "mode": "artlist",
                                      "maxrecords": n, "timespan": span,
                                      "format": "json"})
                arts = (r.json().get("articles") or [])[:n]
                out = [{"title": a.get("title", ""), "url": a.get("url", ""),
                        "source": a.get("sourceCommonName") or a.get("domain", ""),
                        "seen": a.get("seendate", "")} for a in arts] if arts else []
            elif src == "hackernews":
                # search_by_date keeps recency (days_back -> created_at window).
                since = int(_nt.time()) - days * 86400
                r = _http_get("https://hn.algolia.com/api/v1/search_by_date",
                              params={"query": query, "tags": "story",
                                      "numericFilters": f"created_at_i>{since}",
                                      "hitsPerPage": n})
                hits = (r.json().get("hits") or [])[:n]
                out = [{"title": h.get("title", ""),
                        "url": h.get("url") or
                        f"https://news.ycombinator.com/item?id={h.get('objectID', '')}",
                        "source": "Hacker News",
                        "seen": h.get("created_at", "")} for h in hits] if hits else []
            else:
                gkey = (os.environ.get("GUARDIAN_API_KEY") or "").strip()
                if not gkey:
                    continue
                r = _http_get("https://content.guardianapis.com/search",
                              params={"q": query, "page-size": n,
                                      "order-by": "newest", "api-key": gkey})
                res = ((r.json().get("response") or {}).get("results") or [])[:n]
                out = [{"title": g.get("webTitle", ""), "url": g.get("webUrl", ""),
                        "source": "The Guardian",
                        "seen": g.get("webPublicationDate", "")} for g in res] if res else []
        except Exception:
            _record_source(src, False, _nt.perf_counter() - t0)
            continue
        _record_source(src, bool(out), _nt.perf_counter() - t0)
        if out:
            return out
    return {"ok": False,
            "error": "no news source returned results (GDELT throttled/empty, "
                     "no HN hits; set GUARDIAN_API_KEY for the Guardian fallback)"}



@mcp.tool()
async def wayback_fetch(url: str, timestamp: str = "") -> WaybackFetchOut:
    """Fetch the archived copy of a URL from the Wayback Machine (free, no
    key). For dead links and historical comparison. `timestamp` is
    YYYYMMDDhhmmss (empty = closest snapshot to now). Returns the snapshot
    URL + extracted text (capped). Example:
    wayback_fetch("https://example.com/old-page")."""
    try:
        params: dict = {"url": url, "output": "json",
                         "filter": "statuscode:200",
                         "fl": "timestamp,original,statuscode,digest",
                         "limit": 5}
        if timestamp:
            params["closest"] = timestamp
            params["sort"] = "closest"
            if len(timestamp) >= 8:
                params["from"] = timestamp[:8]
        else:
            params["sort"] = "desc"
        cdx = _http_get("http://web.archive.org/cdx/search/cdx", params=params)
        rows = cdx.json()
    except Exception as e:
        return {"ok": False,
                "error": f"wayback lookup failed: {type(e).__name__}: {e}"}
    data = [r for r in (rows or [])
            if isinstance(r, list) and r and r[0] != "timestamp"]
    if not data:
        return {"ok": False, "error": f"no archived snapshot for {url}"}
    snap_ts, original = data[0][0], data[0][1]
    snap_url = f"https://web.archive.org/web/{snap_ts}id_/{original}"
    try:
        d = await _extract_page_live(snap_url, timeout_s=20)
    except Exception as e:
        return {"ok": False, "snapshot_url": snap_url,
                "error": f"snapshot fetch failed: {type(e).__name__}: {e}"}
    if isinstance(d, dict):
        d["snapshot_url"] = snap_url
        d["snapshot_timestamp"] = snap_ts
        return d
    return {"ok": False, "snapshot_url": snap_url,
            "error": "snapshot fetch returned nothing usable"}





