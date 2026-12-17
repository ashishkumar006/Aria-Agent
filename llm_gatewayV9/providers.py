"""Provider adapters for llm_gatewayV9.

Each provider implements:
  async chat(messages, *, max_tokens, temperature, model, tools, tool_choice,
             reasoning, response_format, system_blocks) -> dict

The returned dict is normalised:
  {
    "text": str,
    "tool_calls": [ {"id","name","arguments"} ],
    "input_tokens": int, "output_tokens": int,
    "cache_creation_input_tokens": int, "cache_read_input_tokens": int,
    "stop_reason": "tool_use"|"end_turn"|"max_tokens",
    "model": str,
    "tool_call_dialect": "native"|"prompted_fallback"|"none",
    "reasoning_applied": bool,
  }

`messages` may include role="tool" entries with `tool_call_id` and `content`;
each adapter translates them to its native shape.
"""
from __future__ import annotations
import os, json, uuid, hashlib, re, base64, weakref
from typing import AsyncIterator, Optional, Any
import httpx


# Upstream timeout for hosted chat calls. This used to be a flat 180s total,
# which turned ONE hanging provider key into a three-minute stall before
# failover — the entire explanation for 300s+ researcher nodes (each LLM hop
# can hit a hanging key; the ledger shows healthy calls finish in 2-6s).
# Per-phase timeouts fix it without touching slow-but-alive streams: the
# read timeout resets on every received byte, so a key that sends NOTHING
# fails over after 60s while a legitimately slow large answer keeps
# streaming. Connect gets 10s (a TCP+TLS handshake slower than that is
# never going to be the fast path).
_UPSTREAM_TIMEOUT = httpx.Timeout(60.0, connect=10.0)

# Gemini measures the explicit-cache minimum in TOKENS, not characters, and it
# rejects the mint outright below it: the live answer for a 4k-character system
# block was "Cached content is too small. total_token_count=851,
# min_total_token_count=1024". The gate used to be `len(...) > 1000` CHARACTERS
# (~250 tokens), so almost every chat call asked for a cache it was certain to
# be refused, and the refusal was swallowed. 4 chars/token is the same estimate
# the ledger uses; requiring 1.5x the floor keeps token-dense text (numbers,
# identifiers, JSON) from sliding under it.
_EXPLICIT_CACHE_MIN_CHARS = 1024 * 6

# ── one pooled client per event loop, instead of one per call ───────────────
# Constructing an httpx client is not free here: measured on the deployment
# host, `httpx.AsyncClient(timeout=...)` costs 230-590 ms and `httpx.Client`
# 230-590 ms, because it builds a fresh SSL context and connection pool every
# time. It used to happen on EVERY upstream LLM call, so every single gateway
# request paid roughly half a second of pure local overhead before it had sent
# a byte - and the same on the agent's side, twice, for a proxied call. That
# local tax is the reason almost every `/v1/*` latency reads as "over a
# thousand ms" even when the model answers in 200 ms.
#
# A client is safe to share, so share one. The cache is keyed by the *running
# loop* as well as the timeout because an httpx client is bound to the loop it
# was created on; the test suite runs several lifespans in one process, and a
# client reused across loops raises "Event loop is closed".
#
# The key is the loop OBJECT, held weakly — never `id(loop)`. An id is a memory
# address and CPython gives a finished loop's address to the next one, so an
# `(id(loop), timeout)` key collided and a client bound to a dead loop could be
# handed to a live loop. The agent side of this pool hit that as a real failure
# (`test_async_pool_is_scoped_to_the_running_loop`); this is the same shape.
# Weak keys also mean a loop that goes away drops its clients instead of
# leaking them.
_CLIENTS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _timeout_key(timeout) -> str:
    # `httpx.Timeout` has connect/read/write/pool and NO `.timeout` attribute,
    # so it must not be introspected - repr() distinguishes a float from any
    # Timeout shape, which is all a cache key needs.
    return repr(timeout)


def upstream_client(timeout=_UPSTREAM_TIMEOUT) -> httpx.AsyncClient:
    """A shared `httpx.AsyncClient` for upstream calls on this event loop.

    Callers must NOT close it. Semantics are unchanged from the old
    `async with httpx.AsyncClient(timeout=...)`: no default headers, and
    redirects are not followed (that was never enabled here, and silently
    turning it on would change provider error behaviour).
    """
    import asyncio
    loop = asyncio.get_running_loop()
    by_timeout = _CLIENTS.setdefault(loop, {})
    key = _timeout_key(timeout)
    c = by_timeout.get(key)
    # getattr: a duck-typed stand-in that does not implement `is_closed` is
    # treated as usable, so pooling cannot raise an AttributeError on the hot path.
    if c is None or getattr(c, "is_closed", False):
        c = httpx.AsyncClient(timeout=timeout)
        by_timeout[key] = c
    return c


def close_upstream_clients() -> None:
    """Drop the pooled clients (used by shutdown and by tests that swap loops)."""
    for key in list(_CLIENTS):
        c = _CLIENTS.pop(key, None)
        if c is not None:
            try:
                import asyncio as _aio
                _aio.get_running_loop().create_task(c.aclose())
            except RuntimeError:
                pass


def reset_upstream_pool() -> None:
    """Forget the pooled clients without closing them. For tests only.

    A pool entry outlives the monkeypatch that produced it, so a later test
    would assert against a client built under an earlier test's stubs.
    """
    _CLIENTS.clear()


from contextlib import asynccontextmanager as _asynccontextmanager


@_asynccontextmanager
async def upstream_session(timeout=_UPSTREAM_TIMEOUT):
    """`async with upstream_session() as c` over a pooled client.

    Shaped as a context manager so the call sites keep their exact structure,
    including `async with c.stream(...)`. Unlike `httpx.AsyncClient`, exiting
    this does NOT close the client - that is the whole point.
    """
    yield upstream_client(timeout)


# ────────────────────────────────────────────────────────────────────────────
# V9 multimodal helpers
# ────────────────────────────────────────────────────────────────────────────
# Canonical input form for image content (matches OpenAI/LangChain shape):
#   {"role": "user", "content": [
#       {"type": "text", "text": "..."},
#       {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}
#   ]}
# By the time content reaches a provider, http(s) URLs have been pre-resolved
# to data: URLs by main._resolve_image_urls — so providers only see data: URLs.

VISION_MODEL_HINTS = (
    "gpt-4o", "gpt-4.1", "gpt-5", "gpt-4-turbo",
    "claude-3", "claude-4", "claude-opus", "claude-sonnet", "claude-haiku",
    "gemini",
    "llava", "qwen2-vl", "qwen2.5-vl", "qwen3-vl",
    "llama-3.2-11b-vision", "llama-3.2-90b-vision",
    "minicpm-v", "molmo", "pixtral", "internvl",
    "gemma3", "phi-4-multimodal",
    "-vl", "vision", "vlm",
)


def _model_supports_vision(provider: str, model: str) -> bool:
    m = (model or "").lower()
    if provider == "gemini":
        return True  # all current gemini chat models are multimodal
    if provider in ("cerebras",):
        return False  # text-only catalogue
    return any(h in m for h in VISION_MODEL_HINTS)


def _content_has_image(content: Any) -> bool:
    if not isinstance(content, list):
        return False
    for b in content:
        if isinstance(b, dict) and b.get("type") in ("image_url", "image", "input_image"):
            return True
    return False


def _iter_image_blocks(content: Any):
    """Yield (media_type, base64_data) for each image block in content.
    Assumes URLs have already been resolved to data: form."""
    if not isinstance(content, list):
        return
    for b in content:
        if not isinstance(b, dict):
            continue
        btype = b.get("type")
        url = None
        if btype == "image_url":
            iu = b.get("image_url")
            url = iu.get("url") if isinstance(iu, dict) else iu
        elif btype in ("image", "input_image"):
            # Anthropic-style {"source": {"type":"base64","media_type":..,"data":..}}
            src = b.get("source") or {}
            if src.get("type") == "base64":
                yield src.get("media_type", "image/png"), src.get("data", "")
                continue
            url = b.get("url") or src.get("url")
        if not url:
            continue
        if url.startswith("data:"):
            head, _, b64 = url.partition(",")
            mt = head[5:].split(";")[0] or "image/png"
            yield mt, b64
        # Non-data URLs should not reach here; they're pre-resolved upstream.


def _extract_text_blocks(content: Any) -> str:
    """Concatenate the text portions of a multimodal content list."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for b in content:
        if isinstance(b, str):
            parts.append(b)
        elif isinstance(b, dict):
            if b.get("type") == "text" and "text" in b:
                parts.append(b["text"])
            elif "text" in b and b.get("type") not in ("image_url", "image", "input_image"):
                parts.append(b["text"])
    return "\n".join(parts)


class ProviderError(Exception):
    def __init__(self, msg, status=None, retryable=True):
        super().__init__(msg)
        self.status = status
        self.retryable = retryable


# ────────────────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────────────────

def _flatten_system(system_blocks) -> tuple[str, list[dict], bool]:
    """Returns (joined_text, raw_blocks, has_cache_marker)."""
    if system_blocks is None:
        return "", [], False
    if isinstance(system_blocks, str):
        return system_blocks, [{"text": system_blocks, "cache": False}], False
    blocks = []
    has_cache = False
    parts = []
    for b in system_blocks:
        if isinstance(b, dict):
            t = b.get("text", "")
            c = bool(b.get("cache", False))
        else:
            t = getattr(b, "text", "")
            c = bool(getattr(b, "cache", False))
        blocks.append({"text": t, "cache": c})
        parts.append(t)
        if c:
            has_cache = True
    return "\n".join(parts), blocks, has_cache


def _inline_system_turns(messages) -> list[str]:
    """System turns carried inline in `messages`, in order, empties dropped.

    A request may deliver its instructions two ways: inside `messages` as
    `role: "system"` turns, or in the top-level `system` field (which becomes
    `system_blocks`). They are not interchangeable, and a caller is entitled to
    use both. Every provider adapter must therefore preserve the inline ones —
    `GeminiProvider` cannot put them in `contents` at all, so it re-attaches
    them to `systemInstruction`, and the OpenAI-compatible and Ollama adapters
    merge them into their system message.

    Dropping them is the worst kind of bug here: nothing errors, the request is
    still billed and still counted, and the model simply answers as if the
    instruction had never been sent.
    """
    out: list[str] = []
    for m in messages or []:
        if not isinstance(m, dict) or m.get("role") != "system":
            continue
        c = m.get("content")
        if isinstance(c, list):
            c = _extract_text_blocks(c)
        if not isinstance(c, str):
            c = "" if c is None else json.dumps(c)
        c = c.strip()
        if c:
            out.append(c)
    return out


def drop_empty_turns(messages) -> list[dict]:
    """Remove conversational turns that carry nothing at all.

    A transcript can contain an assistant row with `content: ""` (Aria stores
    a surface-only answer that way). Strict OpenAI-compatible backends reject
    the WHOLE request when that row is replayed - kilo/Cohere: "invalid
    message provided at index N: must have non-empty content or tool calls" -
    and `/v1/chat` reported the provider's 400 as a 502, so every later turn
    of the thread failed identically. Such a row says nothing, so dropping it
    keeps the conversation valid and loses no information.

    `system`/`developer`/`tool` turns are never dropped: instructions must
    reach the model, and tool results are paired with their `tool_call` (the
    adapters already replace an empty result with "(no output)").
    """
    out = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = (m.get("role") or "").lower()
        if role in ("system", "developer", "tool"):
            out.append(m)
            continue
        content = m.get("content")
        if isinstance(content, list):
            has_content = any(
                isinstance(b, dict) and (
                    str(b.get("text") or "").strip()
                    or b.get("image_url") or b.get("inline_data"))
                for b in content)
        else:
            has_content = bool(str(content or "").strip())
        if not has_content and not (m.get("tool_calls") or []):
            continue
        out.append(m)
    return out


def _empty_result(model: str) -> dict:
    return {
        "text": "", "tool_calls": [],
        "input_tokens": 0, "output_tokens": 0,
        "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
        "stop_reason": "end_turn", "model": model,
        "tool_call_dialect": "none", "reasoning_applied": False,
    }


# ────────────────────────────────────────────────────────────────────────────
# Base
# ────────────────────────────────────────────────────────────────────────────

class BaseProvider:
    name: str = ""

    def __init__(self, api_key: str, model: str, base_url: str = ""):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url

    async def chat(self, messages, *, max_tokens=2048, temperature=0.7, model=None,
                   tools=None, tool_choice=None, reasoning=None, response_format=None,
                   system_blocks=None, cache_system=False) -> dict:
        raise NotImplementedError

    async def stream(self, messages, *, max_tokens=2048, temperature=0.7, model=None,
                     tools=None, tool_choice=None, reasoning=None, response_format=None,
                     system_blocks=None, cache_system=False) -> AsyncIterator[str]:
        # Default fallback: do non-streaming and yield once.
        result = await self.chat(messages, max_tokens=max_tokens, temperature=temperature,
                                 model=model, tools=tools, tool_choice=tool_choice,
                                 reasoning=reasoning, response_format=response_format,
                                 system_blocks=system_blocks, cache_system=cache_system)
        if result["text"]:
            yield result["text"]


# ────────────────────────────────────────────────────────────────────────────
# OpenAI-compatible providers
# ────────────────────────────────────────────────────────────────────────────

REASONING_MODEL_HINTS = ("gpt-oss", "qwen3-think", "deepseek-r1", "deepseek-r2",
                        "qwen3", "o1", "o3", "o4", "gpt-5")


def _model_supports_reasoning(model: str) -> bool:
    m = (model or "").lower()
    return any(h in m for h in REASONING_MODEL_HINTS)


class OpenAICompatProvider(BaseProvider):
    capabilities = {
        "tools": True, "caching": True, "reasoning": False,
        "structured": True, "parallel_tools": True, "vision": False,
    }

    def _headers(self):
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def _translate_tools(self, tools):
        out = []
        for t in tools or []:
            d = t if isinstance(t, dict) else t.model_dump()
            out.append({
                "type": "function",
                "function": {
                    "name": d["name"],
                    "description": d.get("description", ""),
                    "parameters": d.get("input_schema") or {"type": "object", "properties": {}},
                },
            })
        return out

    def _translate_messages(self, messages, system_text):
        """Translate canonical messages (incl role=tool) to OpenAI shape.

        Multimodal content lists (text + image_url blocks) are passed through
        as-is on user messages — the OpenAI Chat API natively accepts them.
        Tool/assistant messages are forced to plain strings.
        """
        out = []
        # Inline `role:"system"` turns must ALWAYS reach the model. They used to
        # be discarded whenever `system_blocks` was also present, which is the
        # same defect just fixed in GeminiProvider: Aria's persona and its
        # retrieved-document block arrive as inline system turns, so a request
        # carrying both `system=` and `messages=[{"role":"system",...}]` was
        # logged, billed and counted in prompt_chars, then answered as if the
        # document had never been sent. Merge them into the prepended system
        # message instead of dropping them.
        inline = _inline_system_turns(messages)
        if system_text:
            merged = "\n\n".join([system_text] + inline)
            out.append({"role": "system", "content": merged})
        elif inline:
            out.append({"role": "system", "content": "\n\n".join(inline)})
        for m in messages:
            r = m.get("role")
            if r == "system":
                continue          # already merged above, in order
            if r == "tool":
                tc_content = (m.get("content", "")
                              if isinstance(m.get("content"), str)
                              else json.dumps(m.get("content")))
                # Kilo's Cohere-backed ids 400 the WHOLE request when a tool
                # result is empty: "all elements in tool_results must have the
                # 'outputs' property specified". Measured live: the identical
                # turn with `content: ""` is a 502 while `content: "{}"` is a
                # 200, so a researcher that called a tool returning nothing
                # killed the node. `(no output)` says the same thing to the
                # model and keeps the turn valid.
                out.append({
                    "role": "tool",
                    "tool_call_id": m.get("tool_call_id") or m.get("id") or "",
                    "content": tc_content if tc_content.strip() else "(no output)",
                })
                continue
            if r == "assistant" and m.get("tool_calls"):
                # Carry assistant tool_calls back through.
                tcs = []
                for tc in m["tool_calls"]:
                    tcs.append({
                        "id": tc.get("id") or f"call_{uuid.uuid4().hex[:8]}",
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc.get("arguments") or {}),
                        },
                    })
                # assistant content must be a string for OpenAI
                content = m.get("content") or ""
                if isinstance(content, list):
                    content = _extract_text_blocks(content)
                out.append({"role": "assistant", "content": content, "tool_calls": tcs})
                continue
            content = m.get("content", "")
            if isinstance(content, list):
                # User multimodal: pass list of blocks through unchanged for OpenAI.
                out.append({"role": r, "content": content})
            else:
                out.append({"role": r, "content": content})
        return out

    def _apply_response_format(self, body, response_format):
        if not response_format:
            return
        rf = response_format if isinstance(response_format, dict) else response_format.model_dump(by_alias=True)
        if rf.get("type") == "json_schema" and rf.get("schema"):
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": rf.get("name", "out"),
                    "schema": rf["schema"],
                    "strict": bool(rf.get("strict", True)),
                },
            }
        elif rf.get("type") == "json_object":
            body["response_format"] = {"type": "json_object"}

    def _apply_reasoning(self, body, reasoning, model):
        if not reasoning or reasoning == "off":
            return False
        if not _model_supports_reasoning(model):
            return False
        body["reasoning_effort"] = reasoning
        return True

    async def _post_with_fallbacks(self, client, body):
        """POST with sequential simplification retries (gateway-owns-quirks):
        strip reasoning_effort, then downgrade strict json_schema, then hint
        json_object in prose — one attempt each, in that order. Returns the
        final response (success or failure; the caller raises)."""
        r = await client.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=body)
        if r.status_code == 200:
            return r
        txt = r.text
        if "reasoning_effort" in body and "reasoning_effort" in txt:
            body.pop("reasoning_effort", None)
            r = await client.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=body)
            if r.status_code == 200:
                return r
            txt = r.text
        # A model that declared neither effort shape rejects the object
        # form the same way: strip it and retry once before degrading
        # response_format (order matters — reasoning is the likelier culprit).
        if "reasoning" in body and "reasoning" in txt:
            body.pop("reasoning", None)
            r = await client.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=body)
            if r.status_code == 200:
                return r
            txt = r.text
        if (body.get("response_format") or {}).get("type") == "json_schema":
            body["response_format"] = {"type": "json_object"}
            r = await client.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=body)
            if r.status_code == 200:
                return r
            txt = r.text
        # V9: github / azure-openai-flavoured surfaces refuse
        # response_format=json_object unless the literal word "json"
        # appears in `messages`. Inject a one-line hint into the
        # system message and retry. (Gateway-owns-quirks rule.)
        if r.status_code == 400 and "json" in txt.lower() and (
            body.get("response_format") or {}
        ).get("type") == "json_object":
            _msgs = body.get("messages") or []
            if _msgs and _msgs[0].get("role") == "system":
                _msgs[0]["content"] = (
                    (_msgs[0].get("content") or "")
                    + "\n\nReturn your reply as a single JSON object."
                )
            else:
                _msgs.insert(0, {
                    "role": "system",
                    "content": "Return your reply as a single JSON object.",
                })
            body["messages"] = _msgs
            r = await client.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=body)
        return r

    async def chat(self, messages, *, max_tokens=2048, temperature=0.7, model=None,
                   tools=None, tool_choice=None, reasoning=None, response_format=None,
                   system_blocks=None, cache_system=False):
        m = model or self.model
        system_text, _, _ = _flatten_system(system_blocks)
        body = {
            "model": m,
            "messages": self._translate_messages(messages, system_text),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if tools:
            body["tools"] = self._translate_tools(tools)
            if tool_choice is not None:
                body["tool_choice"] = tool_choice if isinstance(tool_choice, (str, dict)) else "auto"
        self._apply_response_format(body, response_format)
        self._apply_reasoning(body, reasoning, m)

        async with upstream_session(_UPSTREAM_TIMEOUT) as c:
            r = await self._post_with_fallbacks(c, body)
            if r.status_code != 200:
                raise ProviderError(
                    f"{self.name} HTTP {r.status_code}: {r.text[:300]}",
                    status=r.status_code,
                    retryable=(r.status_code not in (400, 401)),
                )
            d = r.json()
            choice = (d.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            text = msg.get("content") or ""
            # Reasoning is its own channel, NOT a fallback for the answer.
            # Some free models served via Kilo (cohere/north-mini-code:free,
            # measured) return content=null, a few hundred chars of monologue
            # in `reasoning`, AND tool_calls. This code used to copy
            # `reasoning` into `text` so the text was not "lost" - which meant
            # the model thinking out loud was served to the user as the
            # answer. Keep both: `reasoning` is surfaced, `text` stays the
            # answer, and the fallback only applies when the model produced no
            # tool calls either (a tool-less caller still deserves a reply).
            reasoning_text = msg.get("reasoning")
            if not isinstance(reasoning_text, str):
                reasoning_text = ""
            tool_calls_out = []
            for tc in (msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                args_str = fn.get("arguments") or "{}"
                try:
                    args = json.loads(args_str) if isinstance(args_str, str) else args_str
                except Exception:
                    args = {"_raw": args_str}
                tool_calls_out.append({
                    "id": tc.get("id") or f"call_{uuid.uuid4().hex[:8]}",
                    "name": fn.get("name", ""),
                    "arguments": args,
                })
            usage = d.get("usage") or {}
            # Cache hits arrive nested under prompt_tokens_details (OpenAI
            # shape) OR at usage.cached_tokens (Cohere's shape, which the
            # OpenAI-compat proxy vends for north-mini-code). Read both;
            # a zero on one side cannot erase a positive on the other.
            details = usage.get("prompt_tokens_details") or {}
            cache_read = max(int(details.get("cached_tokens") or 0),
                             int(usage.get("cached_tokens") or 0))
            stop = choice.get("finish_reason") or "stop"
            stop_norm = "tool_use" if tool_calls_out else (
                "max_tokens" if stop == "length" else "end_turn"
            )
            if not text and reasoning_text and not tool_calls_out:
                text = reasoning_text
            return {
                "text": text or "",
                "reasoning": reasoning_text,
                "tool_calls": tool_calls_out,
                "input_tokens": usage.get("prompt_tokens", 0) or 0,
                "output_tokens": usage.get("completion_tokens", 0) or 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": cache_read,
                "stop_reason": stop_norm,
                "model": m,
                "tool_call_dialect": "native",
                # Read off the final body: a stripped reasoning_effort
                # reports False, matching the old flag-threading behavior.
                "reasoning_applied": "reasoning_effort" in body,
            }

    async def stream(self, messages, *, max_tokens=2048, temperature=0.7, model=None,
                     tools=None, tool_choice=None, reasoning=None, response_format=None,
                     system_blocks=None, cache_system=False):
        m = model or self.model
        system_text, _, _ = _flatten_system(system_blocks)
        body = {
            "model": m,
            "messages": self._translate_messages(messages, system_text),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            # OpenAI-compatible streams do not carry usage unless this is set;
            # without it the gateway logs char-count ESTIMATES as token usage,
            # which is what made every kilo/north-mini-code row look like the
            # model never cached anything (it did, silently, on kilo's side).
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = self._translate_tools(tools)
            if tool_choice is not None:
                body["tool_choice"] = tool_choice if isinstance(tool_choice, (str, dict)) else "auto"
        self._apply_response_format(body, response_format)
        self._apply_reasoning(body, reasoning, m)
        async with upstream_session(_UPSTREAM_TIMEOUT) as c:
            async with c.stream("POST", f"{self.base_url}/chat/completions",
                                headers=self._headers(), json=body) as r:
                if r.status_code != 200:
                    text = (await r.aread()).decode("utf-8", "ignore")[:300]
                    raise ProviderError(f"{self.name} HTTP {r.status_code}: {text}", status=r.status_code)
                async for line in r.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    payload = line[6:]
                    if payload.strip() == "[DONE]":
                        return
                    try:
                        d = json.loads(payload)
                        delta = d["choices"][0].get("delta", {})
                        if delta.get("content"):
                            yield delta["content"]
                        # Reasoning models (DeepSeek/Qwen/Kimi and others) stream
                        # their chain of thought on a SEPARATE field. It is not
                        # the answer, so it goes out on its own sentinel and the
                        # gateway forwards it as a `reasoning_delta` frame for the
                        # UI to show collapsed.
                        _rc = delta.get("reasoning_content")
                        if _rc is None:
                            _rt = delta.get("reasoning")
                            _rc = _rt if isinstance(_rt, str) else None
                        if _rc:
                            yield "[[REASONING_DELTA]] " + json.dumps(_rc)
                        if delta.get("tool_calls"):
                            yield "[[TOOL_CALL_DELTA]] " + json.dumps(delta["tool_calls"])
                        usage = d.get("usage")
                        if usage:
                            # Final usage frame (choices may be empty) — the
                            # only place a streaming provider reports tokens.
                            yield "[[USAGE]] " + json.dumps(usage)
                    except Exception:
                        continue


class GroqProvider(OpenAICompatProvider):
    name = "groq"
    capabilities = {**OpenAICompatProvider.capabilities, "reasoning": True}
    def __init__(self, api_key, model):
        super().__init__(api_key, model, "https://api.groq.com/openai/v1")


class CerebrasProvider(OpenAICompatProvider):
    name = "cerebras"
    capabilities = {**OpenAICompatProvider.capabilities, "reasoning": True}
    def __init__(self, api_key, model):
        super().__init__(api_key, model, "https://api.cerebras.ai/v1")


class NvidiaProvider(OpenAICompatProvider):
    name = "nvidia"
    capabilities = {**OpenAICompatProvider.capabilities, "reasoning": True}
    def __init__(self, api_key, model):
        super().__init__(api_key, model, "https://integrate.api.nvidia.com/v1")


class OpenRouterProvider(OpenAICompatProvider):
    name = "openrouter"
    capabilities = {**OpenAICompatProvider.capabilities, "reasoning": True}
    def __init__(self, api_key, model):
        super().__init__(api_key, model, "https://openrouter.ai/api/v1")

    def _headers(self):
        h = super()._headers()
        h["HTTP-Referer"] = "http://localhost"
        h["X-Title"] = "LLM Gateway V9"
        return h


class GitHubProvider(OpenAICompatProvider):
    name = "github"
    capabilities = {**OpenAICompatProvider.capabilities, "reasoning": True}
    def __init__(self, api_key, model):
        super().__init__(api_key, model, "https://models.github.ai/inference")


class KiloProvider(OpenAICompatProvider):
    name = "kilo"
    capabilities = {**OpenAICompatProvider.capabilities, "reasoning": True}

    def __init__(self, api_key, model, base_url="https://api.kilo.ai/api/gateway"):
        super().__init__(api_key, model, base_url)

    def _apply_reasoning(self, body, reasoning, model):
        if not reasoning or reasoning == "off":
            return False
        # Upstream declares per model WHICH effort parameter it accepts:
        # most take the scalar `reasoning_effort`, but a large minority
        # (gpt-5-codex, kilo-auto/*, beam…) declare only the `reasoning`
        # object — for those the scalar was stripped by the fallback retry
        # and the caller's chosen effort silently did nothing. Send the
        # object there; unknown models keep the scalar (the historical
        # behaviour, and the fallback still strips it if rejected).
        via = ""
        try:
            import kilo_models as _km
            via = _km.reasoning_via(model)
        except Exception:
            via = ""
        if via == "object":
            body["reasoning"] = {"effort": reasoning}
        else:
            body["reasoning_effort"] = reasoning
        return True


# ────────────────────────────────────────────────────────────────────────────
# Gemini
# ────────────────────────────────────────────────────────────────────────────

class GeminiProvider(BaseProvider):
    name = "gemini"
    capabilities = {
        "tools": True, "caching": True, "reasoning": True,
        "structured": True, "parallel_tools": True, "vision": True,
    }

    def __init__(self, api_key, model, cache_store):
        super().__init__(api_key, model, "https://generativelanguage.googleapis.com/v1beta")
        self.cache_store = cache_store  # cache.GeminiCache

    def _translate_tools(self, tools):
        if not tools:
            return None
        decls = []
        for t in tools:
            d = t if isinstance(t, dict) else t.model_dump()
            decls.append({
                "name": d["name"],
                "description": d.get("description", ""),
                "parameters": d.get("input_schema") or {"type": "object", "properties": {}},
            })
        return [{"function_declarations": decls}]

    def _inline_system(self, messages) -> list[str]:
        """System turns carried inline in `messages`, in order, empties dropped.

        Gemini's `contents` only accepts user/model roles, so
        `_translate_messages` has to drop system turns rather than emit an
        invalid role - which is correct for the *conversation* and catastrophic
        for the *instruction*: every inline system message then vanishes with
        no error anywhere. Only `system_blocks` reaches `systemInstruction`.

        Aria puts its persona AND the retrieved-document block in inline system
        turns, so on this provider both were being discarded. The request was
        logged, billed and counted (`prompt_chars` included the retrieved text),
        then the model answered as if it had never been sent: it replied "I
        don't have access to your menu" to a question whose answer was sitting
        in the same prompt. Collecting them here and folding them into
        `systemInstruction` is the only place they can survive.
        """
        return _inline_system_turns(messages)

    def _translate_messages(self, messages):
        contents = []
        # Thought signatures already seen in this conversation, oldest first.
        # Gemini 3 returns a signature on the functionCall parts it emits, and
        # REQUIRES one on every functionCall part it is handed back. Measured
        # live against gemini-3.1/3.5-flash-lite: a parallel batch of six calls
        # came back with a signature on the first part only, and sometimes with
        # none at all; replaying such a turn later 400s with "Function call is
        # missing a thought_signature in functionCall parts ... position N",
        # which the router reports as a 502 and the node dies. The signatures
        # themselves are opaque and not bound to the individual call: sending a
        # prior signature for the unsigned parts was accepted (200) where the
        # same request as received was a 400, so fill the gaps with the newest
        # one available rather than losing the whole run.
        seen_signatures: list[str] = []
        # Calls with no signature anywhere to borrow (the very first tool batch
        # of a conversation, when the model returned none at all) cannot be
        # replayed as functionCall parts: Gemini 400s on any unsigned part. They
        # are rendered as prose instead, and their results as prose replies, so
        # the content still reaches the model without an invalid turn.
        texted_ids: set[str] = set()
        # `functionResponse.name` must match the `functionCall` it answers.
        # The canonical tool message carries only `tool_call_id` + `content`
        # (that is what the module docstring documents and what
        # `mcp_runner.py` actually sends), so the name has to be recovered from
        # the assistant turn that made the call. Falling straight through to the
        # literal "tool" sent `name: "tool"` beside a `functionCall` for
        # `web_search`, which Gemini rejects - so every Gemini-backed tool skill
        # 400s on the second hop and surfaces as a 502, while the identical
        # conversation worked on every OpenAI-compatible provider.
        names_by_id: dict[str, str] = {}
        for prev in messages:
            for tc in (prev.get("tool_calls") or []) if isinstance(prev, dict) else []:
                if tc.get("id") and tc.get("name"):
                    names_by_id[str(tc["id"])] = tc["name"]
        for m in messages:
            r = m.get("role")
            if r == "system":
                continue
            if r == "tool":
                tcid = str(m.get("tool_call_id") or m.get("id") or "")
                if tcid in texted_ids:
                    contents.append({
                        "role": "user",
                        "parts": [{"text": "[tool result] "
                                   + str(m.get("content") or "")}],
                    })
                    continue
                name = (m.get("tool_name") or m.get("name")
                        or names_by_id.get(tcid) or "tool")
                contents.append({
                    "role": "user",
                    "parts": [{
                        "function_response": {
                            "name": name,
                            "response": _coerce_obj(m.get("content")),
                        }
                    }],
                })
                continue
            if r == "assistant":
                parts = []
                if m.get("content"):
                    parts.append({"text": m["content"]})
                tool_calls = m.get("tool_calls") or []
                this_turn: list[str] = []
                for tc in tool_calls:
                    meta = tc.get("provider_meta") or {}
                    sig = meta.get("thoughtSignature")
                    if sig:
                        this_turn.append(sig)
                # Prefer this turn's own signature (the first part that has
                # one); otherwise the newest signature from an earlier turn.
                fallback_sig = (this_turn[0] if this_turn
                                else (seen_signatures[-1]
                                      if seen_signatures else None))
                for tc in tool_calls:
                    part = {
                        "functionCall": {
                            "name": tc["name"],
                            "args": tc.get("arguments") or {},
                        }
                    }
                    meta = tc.get("provider_meta") or {}
                    sig = meta.get("thoughtSignature") or fallback_sig
                    if not sig:
                        texted_ids.add(str(tc.get("id") or ""))
                        parts.append({"text": (
                            f"[tool call] {tc['name']}("
                            f"{json.dumps(tc.get('arguments') or {}, ensure_ascii=False)})"
                        )})
                        continue
                    part["thoughtSignature"] = sig
                    parts.append(part)
                if this_turn:
                    seen_signatures.extend(this_turn)
                if not parts:
                    parts = [{"text": ""}]
                contents.append({"role": "model", "parts": parts})
                continue
            content = m.get("content", "")
            parts = []
            if isinstance(content, str):
                if content:
                    parts.append({"text": content})
            elif isinstance(content, list):
                # Multimodal: emit text parts and inline_data parts for images.
                text = _extract_text_blocks(content)
                if text:
                    parts.append({"text": text})
                for mt, b64 in _iter_image_blocks(content):
                    parts.append({"inline_data": {"mime_type": mt, "data": b64}})
            else:
                parts.append({"text": json.dumps(content)})
            if not parts:
                parts = [{"text": ""}]
            contents.append({"role": "user", "parts": parts})
        return contents

    async def _post_with_fallbacks(self, client, url, body, system_text,
                                    reasoning_applied: bool, instr_parts=None):
        """POST with one simplification retry on 400: strip thinkingConfig
        and/or cachedContent, then re-POST once. Returns
        (response, reasoning_applied, cache_kept).

        `instr_parts` is the assembled system instruction. It must be threaded
        through because the retry rebuilds `systemInstruction` from it - see the
        comment at the strip site for what happens if it doesn't."""
        r = await client.post(url, json=body)
        if r.status_code == 200:
            return r, reasoning_applied, True
        if r.status_code == 400:
            if reasoning_applied:
                body["generationConfig"].pop("thinkingConfig", None)
                reasoning_applied = False
            cache_kept = True
            if "cachedContent" in body and "cache" in r.text.lower():
                body.pop("cachedContent", None)
                # The instruction must be rebuilt from the SAME parts used on
                # the first attempt. Re-deriving it from `system_text` alone
                # dropped the inline system turns again — so the very first
                # provider that 400s on a cache silently restored the original
                # bug (persona and retrieved document gone, still billed, still
                # counted in prompt_chars) and the retry still returned 200.
                if instr_parts:
                    body["systemInstruction"] = {"parts": instr_parts}
                else:
                    body.pop("systemInstruction", None)
                cache_kept = False
            r = await client.post(url, json=body)
            return r, reasoning_applied, cache_kept
        return r, reasoning_applied, True

    async def _build_request(self, messages, *, max_tokens=2048, temperature=0.7,
                             model=None, tools=None, tool_choice=None,
                             reasoning=None, response_format=None,
                             system_blocks=None, cache_system=False) -> dict:
        """Everything the batched call and the streamed call BOTH need.

        Extracted from `chat` rather than duplicated, because a stream that
        builds its own request drifts from it: it would drop the inline-system
        fold and the explicit cache, and those two were each won against a live
        failure (a persona and a retrieved document silently discarded; a
        second billing for a prompt already cached). Answering differently
        because the client asked for tokens as they arrive is the worst kind of
        difference to discover.
        """
        m = model or self.model
        system_text, blocks, has_cache_marker = _flatten_system(system_blocks)
        cacheable_text = None
        if cache_system or has_cache_marker:
            # Concatenate the cacheable portion (or the entire system_text if cache_system bool).
            if has_cache_marker:
                cacheable_text = "\n".join(b["text"] for b in blocks if b["cache"])
            else:
                cacheable_text = system_text
        cache_name = None
        cache_create_tokens = 0
        cache_read_tokens = 0
        if cacheable_text and len(cacheable_text) >= _EXPLICIT_CACHE_MIN_CHARS:
            cache_name, cache_create_tokens = await self.cache_store.get_or_create(
                self.api_key, m, cacheable_text, self.base_url
            )
            if cache_name and cache_create_tokens == 0:
                # Reused an existing cache entry — count its tokens as cache_read.
                cache_read_tokens = len(cacheable_text) // 4

        body: dict[str, Any] = {
            "contents": self._translate_messages(messages),
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": temperature},
        }
        # Inline system turns are dropped from `contents` (see `_inline_system`),
        # so they MUST be re-attached to the instruction or they are lost.
        # system_blocks first, then inline turns, preserving request order.
        inline_sys = self._inline_system(messages)
        # Always bound, so the cache-strip retry can rebuild the instruction
        # from the same parts rather than re-deriving it and losing them.
        instr_parts: list[dict] = []
        if cache_name:
            body["cachedContent"] = cache_name
            # Strip cached part from system instruction to avoid double-billing.
            remaining_sys = "\n".join(b["text"] for b in blocks if not b["cache"]) if has_cache_marker else ""
            instr_parts = ([{"text": remaining_sys}] if remaining_sys else [])
            instr_parts.extend({"text": t} for t in inline_sys)
            if instr_parts:
                body["systemInstruction"] = {"parts": instr_parts}
        else:
            combined = "\n\n".join(([system_text] if system_text else []) + inline_sys)
            if combined:
                instr_parts = [{"text": combined}]
                body["systemInstruction"] = {"parts": instr_parts}

        if tools:
            body["tools"] = self._translate_tools(tools)
            mode = "AUTO"
            if tool_choice == "none":
                mode = "NONE"
            elif isinstance(tool_choice, dict):
                mode = "ANY"
            body["toolConfig"] = {"function_calling_config": {"mode": mode}}

        if response_format:
            rf = response_format if isinstance(response_format, dict) else response_format.model_dump(by_alias=True)
            if rf.get("schema"):
                body["generationConfig"]["responseMimeType"] = "application/json"
                body["generationConfig"]["responseSchema"] = _gemini_clean_schema(rf["schema"])
            elif rf.get("type") == "json_object":
                body["generationConfig"]["responseMimeType"] = "application/json"

        reasoning_applied = False
        # The old guard was `if reasoning and reasoning != "off"`, which made
        # "off" a no-op: asking to stop thinking sent nothing, and Google's
        # default then ran the call anyway. Gemini 3 cannot switch thinking
        # fully off, so `minimal` is the honest floor rather than a promise.
        cfg = _gemini_thinking_config(m, reasoning)
        if cfg:
            body["generationConfig"]["thinkingConfig"] = cfg
            reasoning_applied = True

        return {"model": m, "body": body, "system_text": system_text,
                "instr_parts": instr_parts or None,
                "reasoning_applied": reasoning_applied,
                "cache_name": cache_name,
                "cache_create_tokens": cache_create_tokens,
                "cache_read_tokens": cache_read_tokens}

    async def chat(self, messages, *, max_tokens=2048, temperature=0.7, model=None,
                   tools=None, tool_choice=None, reasoning=None, response_format=None,
                   system_blocks=None, cache_system=False):
        req = await self._build_request(
            messages, max_tokens=max_tokens, temperature=temperature,
            model=model, tools=tools, tool_choice=tool_choice,
            reasoning=reasoning, response_format=response_format,
            system_blocks=system_blocks, cache_system=cache_system)
        m = req["model"]
        body = req["body"]
        system_text = req["system_text"]
        cache_name = req["cache_name"]
        cache_create_tokens = req["cache_create_tokens"]
        cache_read_tokens = req["cache_read_tokens"]

        url = f"{self.base_url}/models/{m}:generateContent?key={self.api_key}"
        async with upstream_session(_UPSTREAM_TIMEOUT) as c:
            r, reasoning_applied, cache_kept = await self._post_with_fallbacks(
                c, url, body, system_text,
                reasoning_applied=req["reasoning_applied"],
                instr_parts=req["instr_parts"])
            if not cache_kept:
                cache_name = None
                cache_read_tokens = 0
            if r.status_code != 200:
                raise ProviderError(
                    f"gemini HTTP {r.status_code}: {r.text[:400]}",
                    status=r.status_code,
                    retryable=(r.status_code not in (400, 401)),
                )
            d = r.json()
            cands = d.get("candidates") or []
            if not cands:
                raise ProviderError(f"gemini no candidates: {json.dumps(d)[:200]}", status=200, retryable=True)
            parts = cands[0].get("content", {}).get("parts", []) or []
            text = "".join(p.get("text", "") for p in parts if "text" in p)
            tool_calls_out = []
            for p in parts:
                fc = p.get("functionCall") or p.get("function_call")
                if fc:
                    tc = {
                        "id": f"call_{uuid.uuid4().hex[:8]}",
                        "name": fc.get("name", ""),
                        "arguments": fc.get("args") or fc.get("arguments") or {},
                    }
                    sig = p.get("thoughtSignature") or p.get("thought_signature")
                    if sig:
                        tc["provider_meta"] = {"thoughtSignature": sig}
                    tool_calls_out.append(tc)
            usage = d.get("usageMetadata") or {}
            in_tok = usage.get("promptTokenCount", 0) or 0
            out_tok = usage.get("candidatesTokenCount", 0) or 0
            cached_tok = usage.get("cachedContentTokenCount", 0) or 0
            # `candidatesTokenCount` deliberately EXCLUDES thinking. Reading
            # only it is why a call that spent 80 s thinking and emitted one
            # token looks like 0.01 tok/s and why no one could tell thinking
            # from a stall: the number that would prove it was in the response
            # and was dropped. Keep it, and keep the total, so latency can be
            # divided by the tokens the model actually generated.
            think_tok = usage.get("thoughtsTokenCount", 0) or 0
            total_tok = usage.get("totalTokenCount", 0) or 0
            if cached_tok and not cache_read_tokens:
                cache_read_tokens = cached_tok
            stop = (cands[0].get("finishReason") or "STOP").upper()
            stop_norm = "tool_use" if tool_calls_out else (
                "max_tokens" if stop == "MAX_TOKENS" else "end_turn"
            )
            return {
                "text": text,
                "tool_calls": tool_calls_out,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "thinking_tokens": think_tok,
                "total_tokens": total_tok,
                "cache_creation_input_tokens": cache_create_tokens,
                "cache_read_input_tokens": cache_read_tokens,
                "stop_reason": stop_norm,
                "model": m,
                "tool_call_dialect": "native",
                "reasoning_applied": reasoning_applied,
            }

    async def stream(self, messages, *, max_tokens=2048, temperature=0.7,
                     model=None, tools=None, tool_choice=None, reasoning=None,
                     response_format=None, system_blocks=None,
                     cache_system=False) -> AsyncIterator[str]:
        """Real token streaming, via `streamGenerateContent?alt=sse`.

        This class used to inherit `BaseProvider.stream`, which is a buffered
        fallback: it runs the whole batched call and yields the answer ONCE.
        Every streamed turn therefore went dark until the model had finished —
        measured at 11.8 s for a one-sentence question and 24.2 s for a
        two-hop one, with exactly one `delta` frame at the end. That is the
        whole of the "Discuss isn't streaming smoothly" complaint, and it is
        why a slow turn looks like a stuck one: the OpenAI-compatible providers
        already stream properly, so only the Gemini-backed surface felt dead.

        The contract is the route's existing one: a bare string is answer text,
        `[[REASONING_DELTA]] <json>` is chain of thought, and
        `[[TOOL_CALL_DELTA]] <json>` is an OpenAI-shaped fragment.

        Tool calls are BUFFERED and emitted after the text, whole. Gemini sends
        a `functionCall` as a complete part rather than as argument fragments
        like OpenAI does, and the thought signature that rides with it is
        mandatory on the next hop — emitting a half-built call, or one without
        its signature, 400s the following turn and loses the run. What must not
        wait for that is the answer text, which is what the reader is watching.
        """
        if not _gemini_stream_enabled():
            # The kill switch: fall back to exactly the inherited behaviour.
            async for chunk in BaseProvider.stream(
                    self, messages, max_tokens=max_tokens,
                    temperature=temperature, model=model, tools=tools,
                    tool_choice=tool_choice, reasoning=reasoning,
                    response_format=response_format,
                    system_blocks=system_blocks, cache_system=cache_system):
                yield chunk
            return

        req = await self._build_request(
            messages, max_tokens=max_tokens, temperature=temperature,
            model=model, tools=tools, tool_choice=tool_choice,
            reasoning=reasoning, response_format=response_format,
            system_blocks=system_blocks, cache_system=cache_system)
        m = req["model"]
        body = req["body"]
        url = (f"{self.base_url}/models/{m}:streamGenerateContent"
               f"?alt=sse&key={self.api_key}")
        calls: list[dict] = []
        got_any = False

        async with upstream_session(_UPSTREAM_TIMEOUT) as c:
            retried = False
            cm = None
            r = None
            try:
                while True:
                    cm = c.stream("POST", url, json=body)
                    r = await cm.__aenter__()
                    if r.status_code == 200:
                        break
                    await r.aread()
                    await cm.__aexit__(None, None, None)
                    cm = None
                    # The same two one-shot simplifications the batched call
                    # makes, for the same reasons: a model that rejects the
                    # thinking config, and a cache name it will not accept.
                    if (not retried and r.status_code == 400):
                        retried = True
                        if req["reasoning_applied"]:
                            body["generationConfig"].pop("thinkingConfig", None)
                        if "cachedContent" in body and "cache" in r.text.lower():
                            body.pop("cachedContent", None)
                            if req["instr_parts"]:
                                body["systemInstruction"] = {
                                    "parts": req["instr_parts"]}
                            else:
                                body.pop("systemInstruction", None)
                        continue
                    raise ProviderError(
                        f"gemini HTTP {r.status_code}: {r.text[:400]}",
                        status=r.status_code,
                        retryable=(r.status_code not in (400, 401)))

                async for line in r.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    try:
                        d = json.loads(line[6:])
                    except Exception:
                        continue
                    for cand in (d.get("candidates") or []):
                        content = cand.get("content") or {}
                        for p in (content.get("parts") or []):
                            if not isinstance(p, dict):
                                continue
                            sig = (p.get("thoughtSignature")
                                   or p.get("thought_signature"))
                            fc = p.get("functionCall") or p.get("function_call")
                            if fc:
                                tc = {
                                    "id": f"call_{uuid.uuid4().hex[:8]}",
                                    "name": fc.get("name", ""),
                                    "arguments": fc.get("args")
                                    or fc.get("arguments") or {},
                                }
                                if sig:
                                    tc["thought_signature"] = sig
                                calls.append(tc)
                                continue
                            txt = p.get("text")
                            if not txt:
                                continue
                            got_any = True
                            # Thinking text is not the answer. Left on the
                            # answer channel it would be spoken, quoted and
                            # counted as the reply.
                            if p.get("thought"):
                                yield ("[[REASONING_DELTA]] "
                                       + json.dumps(txt))
                            else:
                                yield txt
            finally:
                if cm is not None:
                    await cm.__aexit__(None, None, None)
                elif r is not None:
                    await r.aclose()

        if not got_any and not calls:
            # An empty stream is not a completed one. The route retries this
            # once and then fails over, which is the only path that knows how
            # to change provider.
            raise ProviderError("gemini returned an empty stream",
                                status=200, retryable=True)

        for i, tc in enumerate(calls):
            frag = {"index": i, "id": tc["id"], "type": "function",
                    "function": {"name": tc["name"],
                                 "arguments": json.dumps(tc["arguments"])}}
            if tc.get("thought_signature"):
                # The one field with nowhere to go in OpenAI's fragment shape,
                # and the one Gemini 3 demands back on the next turn. It rides
                # as a sibling key; the client puts it under `provider_meta`,
                # which is where `_translate_messages` already looks for it.
                frag["thought_signature"] = tc["thought_signature"]
            yield ("[[TOOL_CALL_DELTA]] " + json.dumps([frag]))


def _gemini_stream_enabled() -> bool:
    """One switch for the whole streamed path; off restores the buffered call.

    Read per call rather than at import so a test can flip it, and so an
    operator can disable streaming with an env var on the next start without
    the answer for a streamed turn ever differing from a batched one by
    accident.
    """
    return (os.getenv("GATEWAY_GEMINI_STREAM", "1") or "1").strip().lower() \
        not in ("0", "false", "off", "no")


def _gemini_supports_thinking(model: str) -> bool:
    return _gemini_thinking_knob(model) is not None


def _gemini_thinking_config(model: str,
                             reasoning: str | None) -> Optional[dict]:
    """The `thinkingConfig` to put on the wire, or None to send nothing.

    Pulled out of `chat` so it can be asserted. Nothing in this repository
    ever checked what Gemini was actually sent, which is how the two live
    models came to be excluded from `_gemini_thinking_knob`, so no config was
    built, so Google's own default ran every call and the gateway could
    neither ask for less thinking nor tell whether it had thought at all.
    """
    knob = _gemini_thinking_knob(model)
    if knob is None:
        return None
    if reasoning == "off":
        # 2.5-flash has a budget knob and can spend zero. Gemini 3 replaced it
        # with `thinkingLevel` and has no off switch, so `minimal` is the floor
        # — stated as the floor rather than a promise, because a caller that
        # asks for "off" on a 3.x model still gets some thinking.
        return {"thinkingBudget": 0} if knob == "budget" else {"thinkingLevel": "minimal"}
    if reasoning:
        if knob == "level":
            # Google's enum is minimal/low/medium/high; models routed here
            # via Kilo may offer xhigh/max, which clamp to high (and an
            # explicit "none" floors at minimal, like "off" above).
            lv = reasoning if reasoning in ("minimal", "low", "medium", "high") \
                else "minimal" if reasoning in ("none", "off") else "high"
            return {"thinkingLevel": lv}
        return {"thinkingBudget": _GEMINI_BUDGETS.get(reasoning, 8192)}
    return None


def _gemini_thinking_knob(model: str) -> Optional[str]:
    """Returns 'level' for thinkingLevel-capable models (2.5-pro, 3.x non-lite),
    'budget' for thinkingBudget-only models (2.5-flash), or None for non-thinking.

    The `flash-lite` exclusion was wrong and it is why nobody could answer the
    question "is thinking on": both live models are flash-lite, so this
    returned None, so a thinkingConfig was never built, so Google's own default
    ran the call — and the gateway had no way to ask, and no way to tell.
    Gemini 3 flash-lite accepts thinkingLevel (down to `minimal`), so it is a
    'level' model like the rest of the 3.x family.
    """
    m = (model or "").lower()
    if "gemini" not in m:
        return None
    if "3-flash-lite" in m or "3.1-flash-lite" in m or "3.5-flash-lite" in m:
        return "level"      # the models actually configured here
    if "flash-lite" in m:
        return None         # 1.x / 2.x flash-lite genuinely has no knob
    if "2.5-pro" in m or "3-pro" in m or "3.1-pro" in m:
        return "level"
    if "3-flash" in m or "3.1-flash" in m:
        return "level"  # 3.x flash (non-lite) supports thinkingLevel
    if "2.5-flash" in m:
        return "budget"
    return None


_GEMINI_BUDGETS = {"none": 0, "minimal": 512, "low": 2048, "medium": 8192,
                 "high": 24576, "xhigh": 24576, "max": 24576}


def _gemini_inline_refs(schema: dict) -> dict:
    """Resolve `$ref` references to `$defs` / `definitions` inline.

    Pydantic emits refs for nested models. Gemini's responseSchema endpoint
    rejects `$ref`, so we inline before cleaning. This must run BEFORE
    `_gemini_clean_schema` (which strips `$defs`).
    """
    if not isinstance(schema, dict):
        return schema
    defs = dict(schema.get("$defs") or schema.get("definitions") or {})

    def walk(node, seen: frozenset[str] = frozenset()) -> dict | list:
        if isinstance(node, dict):
            if "$ref" in node:
                target = node["$ref"]
                name = None
                if target.startswith("#/$defs/"):
                    name = target.removeprefix("#/$defs/")
                elif target.startswith("#/definitions/"):
                    name = target.removeprefix("#/definitions/")
                if name and name in defs and name not in seen:
                    resolved = walk(defs[name], seen | {name})
                    extras = {k: walk(v, seen) for k, v in node.items() if k != "$ref"}
                    if isinstance(resolved, dict):
                        return {**resolved, **extras}
                    return resolved
                # Unresolvable ref — drop it; Gemini would 400 anyway.
                return {k: walk(v, seen) for k, v in node.items() if k != "$ref"}
            return {k: walk(v, seen) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(x, seen) for x in node]
        return node

    return walk(schema)  # type: ignore[return-value]


def _gemini_clean_schema(schema: dict) -> dict:
    """Strip JSON-Schema keys Gemini rejects, after inlining `$ref` / `$defs`."""
    schema = _gemini_inline_refs(schema)
    if not isinstance(schema, dict):
        return schema
    drop = {"additionalProperties", "$schema", "title", "definitions", "$defs", "examples", "default"}

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k not in drop}
        if isinstance(node, list):
            return [strip(x) for x in node]
        return node

    return strip(schema)


def _coerce_obj(v):
    """Coerce a tool result into a JSON object.

    Gemini's `functionResponse.response` must be a Struct, but a list or a bare
    scalar passed straight through. A tool whose result happens to be a number,
    a boolean or a JSON array — a calculator, a count, a list endpoint — then
    produced an invalid request body and a 502, while the identical result
    worked on every OpenAI-compatible provider, which forwards the string
    as-is. Anything that is not an object gets wrapped rather than trusted.
    """
    if isinstance(v, dict):
        return v
    if isinstance(v, list):
        return {"result": v}
    if isinstance(v, str):
        try:
            out = json.loads(v)
        except Exception:
            return {"text": v}
        return out if isinstance(out, dict) else {"result": out}
    return {"value": v}


# ────────────────────────────────────────────────────────────────────────────
# Ollama
# ────────────────────────────────────────────────────────────────────────────

OLLAMA_TOOL_MODELS = ("llama3.1", "llama3.2", "llama3.3", "qwen2.5", "qwen3",
                     "mistral-nemo", "mistral-small", "command-r", "firefunction")


def _ollama_native_tools(model: str) -> bool:
    m = (model or "").lower()
    return any(h in m for h in OLLAMA_TOOL_MODELS)


class OllamaProvider(BaseProvider):
    name = "ollama"
    capabilities = {
        "tools": True, "caching": False, "reasoning": False,
        "structured": True, "parallel_tools": False, "vision": False,
    }

    def __init__(self, model, base_url="http://localhost:11434"):
        super().__init__("", model, base_url)

    def _translate_messages(self, messages, system_text, prompted_fallback=False):
        out = []
        # Same rule as the OpenAI-compatible adapter: inline system turns are
        # merged, never dropped. See `_inline_system_turns`.
        inline = _inline_system_turns(messages)
        if system_text:
            out.append({"role": "system",
                        "content": "\n\n".join([system_text] + inline)})
        elif inline:
            out.append({"role": "system", "content": "\n\n".join(inline)})
        for m in messages:
            r = m.get("role")
            if r == "system":
                continue
            if r == "tool":
                if prompted_fallback:
                    # Fold tool result into next user message.
                    out.append({
                        "role": "user",
                        "content": f"tool_result {{\"id\":\"{m.get('tool_call_id','')}\",\"output\":{json.dumps(m.get('content',''))}}}",
                    })
                else:
                    out.append({"role": "tool", "content": m.get("content", "") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))})
                continue
            if r == "assistant" and m.get("tool_calls"):
                tcs = []
                for tc in m["tool_calls"]:
                    tcs.append({"function": {"name": tc["name"], "arguments": tc.get("arguments") or {}}})
                content = m.get("content") or ""
                if isinstance(content, list):
                    content = _extract_text_blocks(content)
                out.append({"role": "assistant", "content": content, "tool_calls": tcs})
                continue
            content = m.get("content", "")
            if isinstance(content, list):
                # Ollama vision format: separate `images` field with base64 strings.
                msg = {"role": r, "content": _extract_text_blocks(content)}
                images = [b64 for _, b64 in _iter_image_blocks(content)]
                if images:
                    msg["images"] = images
                out.append(msg)
            else:
                out.append({"role": r, "content": content})
        return out

    async def chat(self, messages, *, max_tokens=2048, temperature=0.7, model=None,
                   tools=None, tool_choice=None, reasoning=None, response_format=None,
                   system_blocks=None, cache_system=False):
        m = model or self.model
        system_text, _, _ = _flatten_system(system_blocks)
        native = _ollama_native_tools(m) and tools
        prompted_fallback = bool(tools) and not native

        if prompted_fallback:
            system_text = (system_text + "\n\n" if system_text else "") + _prompted_tool_system(tools)

        body = {
            "model": m,
            "messages": self._translate_messages(messages, system_text, prompted_fallback=prompted_fallback),
            "options": {"temperature": temperature, "num_predict": max_tokens},
            "stream": False,
        }
        if native:
            body["tools"] = [{
                "type": "function",
                "function": {
                    "name": (t if isinstance(t, dict) else t.model_dump())["name"],
                    "description": (t if isinstance(t, dict) else t.model_dump()).get("description", ""),
                    "parameters": (t if isinstance(t, dict) else t.model_dump()).get("input_schema") or {"type": "object", "properties": {}},
                },
            } for t in tools]

        if response_format:
            rf = response_format if isinstance(response_format, dict) else response_format.model_dump(by_alias=True)
            if rf.get("schema"):
                body["format"] = rf["schema"]
            elif rf.get("type") == "json_object":
                body["format"] = "json"

        # Local model loads can take minutes on first touch (weights paging
        # in); the 600s ceiling here is deliberate, unlike the 180s used
        # for hosted providers.
        async with upstream_session(600.0) as c:
            r = await c.post(f"{self.base_url}/api/chat", json=body)
            if r.status_code != 200:
                raise ProviderError(f"ollama HTTP {r.status_code}: {r.text[:300]}", status=r.status_code)
            d = r.json()
            msg = d.get("message", {}) or {}
            text = msg.get("content", "") or ""
            tool_calls_out = []
            for tc in (msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try: args = json.loads(args)
                    except Exception: args = {"_raw": args}
                tool_calls_out.append({
                    "id": tc.get("id") or f"call_{uuid.uuid4().hex[:8]}",
                    "name": fn.get("name", ""),
                    "arguments": args,
                })

            dialect = "native" if native else ("prompted_fallback" if prompted_fallback else "none")
            if prompted_fallback and not tool_calls_out:
                parsed = _parse_prompted_tool_call(text)
                if parsed:
                    tool_calls_out = [parsed]
                    text = ""

            return {
                "text": text,
                "tool_calls": tool_calls_out,
                "input_tokens": d.get("prompt_eval_count", 0) or 0,
                "output_tokens": d.get("eval_count", 0) or 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "stop_reason": "tool_use" if tool_calls_out else "end_turn",
                "model": m,
                "tool_call_dialect": dialect,
                "reasoning_applied": False,
            }


def _prompted_tool_system(tools):
    descs = []
    for t in tools:
        d = t if isinstance(t, dict) else t.model_dump()
        descs.append(f"- {d['name']}: {d.get('description','')} schema={json.dumps(d.get('input_schema') or {})}")
    return (
        "When you need to call a tool, respond with ONLY a JSON line of the form "
        '{"tool_call":{"name":"<tool>","arguments":{...}}}. '
        "Do not add prose. Tools available:\n" + "\n".join(descs)
    )


def _parse_prompted_tool_call(text: str):
    if not text:
        return None
    m = re.search(r'\{[\s\S]*"tool_call"[\s\S]*\}', text)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        tc = d.get("tool_call") or {}
        return {
            "id": f"call_{uuid.uuid4().hex[:8]}",
            "name": tc.get("name", ""),
            "arguments": tc.get("arguments") or {},
        }
    except Exception:
        return None


# ────────────────────────────────────────────────────────────────────────────
# Per-model capability resolution
# ────────────────────────────────────────────────────────────────────────────

# Allow per-model overrides where defaults differ.
def model_capabilities(provider_name: str, model: str, default_caps: dict) -> dict:
    # Key-pool siblings resolve to their canonical provider (gemini-2 → gemini).
    provider_name = _base_provider(provider_name)
    caps = dict(default_caps)
    m = (model or "").lower()
    if provider_name in ("gemini", "gemini35lite"):
        caps["reasoning"] = _gemini_supports_thinking(model)
    if provider_name == "ollama":
        caps["tools"] = True  # we always have prompted fallback
        caps["reasoning"] = False
    if provider_name in ("groq", "cerebras", "nvidia", "openrouter", "github"):
        caps["reasoning"] = _model_supports_reasoning(model)
    # V9: vision is fully model-dependent. Override per configured model.
    caps["vision"] = _model_supports_vision(provider_name, model)
    return caps


# V9: model-name → provider routing. Populated explicitly by
# register_model_routes() at the end of build_providers() (not as a
# hidden side effect mid-build) so a caller can pass only `model=` and
# the gateway picks the right backend.
MODEL_ROUTES: dict[str, str] = {}

# Model-name routes that apply ONLY to coding-agent requests.
#
# Kilo's ~400 catalogue ids live here rather than in MODEL_ROUTES on purpose.
# MODEL_ROUTES is consulted for every caller, so a Kilo id in it would let the
# document pipeline, chat and the router pool all land on a free coding model
# just because something passed a matching id. The coding agent is the only
# consumer that is meant to reach Kilo by model name, so its routes are gated
# on the caller's agent tag (see CODE_AGENTS).
CODE_MODEL_ROUTES: dict[str, str] = {}

# Request `agent` values allowed to use CODE_MODEL_ROUTES.
CODE_AGENTS = frozenset({"code"})

# Every Kilo model id we have discovered from the upstream roster. Kept
# separate from the route tables because discovery is async and happens after
# build_providers(); register_kilo_model_routes() folds these in.
KILO_MODEL_IDS: set[str] = set()

# Providers this gateway will never route to, whatever the environment says.
# The operator does not want these on the failover ladder at all, and the point
# is that they cannot be reached: leaving their API keys in the environment and
# only editing LLM_ORDER would still let an explicit `provider=` request, a
# shortcut alias, or a stale LLM_ORDER entry construct one. So the list is
# applied at the single point where providers become reachable -
# build_providers()/build_router_providers() - rather than at the call sites
# that would have to remember to filter.
DISABLED_PROVIDERS: frozenset[str] = frozenset({
    "nvidia", "groq", "cerebras", "openrouter", "github",
})


def route_for_model(model: str, agent: str | None = None) -> str | None:
    """Resolve a bare model id to a provider.

    Global routes first, then the coding-agent-only table. Order matters: a
    globally-registered id wins even for a coding request, so scoping can
    never shadow an explicitly configured provider elsewhere.
    """
    if not model:
        return None
    hit = MODEL_ROUTES.get(model)
    if hit:
        return hit
    if agent in CODE_AGENTS:
        return CODE_MODEL_ROUTES.get(model)
    return None


# Ids that route to Kilo even when the roster could not be fetched, so a
#
# These used to include `tencent/hy3:free` and `stepfun/step-3.7-flash:free`.
# Both are dead upstream — Kilo now serves `tencent/hy3` and
# `stepfun/step-3.7-flash` as PAID models, with no `:free` variant — so a
# request routed to them 404'd. Do not add ids here without checking the live
# roster; `kilo_models.pick_default_model` derives the real default from it.
_KILO_FALLBACK_IDS = ("kilo-auto/free",
                      "cohere/north-mini-code:free",
                      "nvidia/nemotron-3-super-120b-a12b:free")

# Used only until discovery runs. Defined here rather than imported from
# kilo_models because build_providers() must not depend on an async module at
# import time; kilo_models.SAFE_DEFAULT_MODEL is the same value and the two are
# asserted equal in the tests.
_KILO_SAFE_DEFAULT = "kilo-auto/free"


def register_kilo_model_routes(model_ids) -> int:
    """Register each discovered Kilo model id for CODING-AGENT requests only.

    Kilo fronts ~400 models behind one endpoint, so without this a caller who
    knows the id they want still has to know which provider serves it. Ids
    with no "/" are rejected: they would shadow same-named models from other
    providers, and every real Kilo id is "vendor/model".
    """
    added = 0
    for mid in model_ids or ():
        mid = str(mid).strip()
        if "/" not in mid:
            continue
        # Track every discovered id even if it is already routed: KILO_MODEL_IDS
        # is the authoritative discovered set, and register_model_routes()
        # rebuilds the tables from it. Skipping here would let a rebuild drop
        # an id that happens to equal the configured default.
        if mid not in KILO_MODEL_IDS:
            KILO_MODEL_IDS.add(mid)
        if CODE_MODEL_ROUTES.get(mid) == "kilo":
            continue
        CODE_MODEL_ROUTES[mid] = "kilo"
        added += 1
    return added


def register_model_routes(providers: dict) -> None:
    """(Re)build the model-name → provider tables from the wired pool."""
    MODEL_ROUTES.clear()
    CODE_MODEL_ROUTES.clear()
    if "kilo" in providers:
        # A single Kilo instance forwards ANY model name passed via `model=`.
        # All of these are coding-agent-only (CODE_MODEL_ROUTES): the Kilo
        # catalogue must never be reachable from the document pipeline or
        # chat just because a matching id was passed.
        kilo_model = getattr(providers["kilo"], "model", "")
        for _m in (*_KILO_FALLBACK_IDS, kilo_model, *sorted(KILO_MODEL_IDS)):
            if _m:
                CODE_MODEL_ROUTES[_m] = "kilo"
    if "gemini35lite" in providers:
        # Caller passes model="gemini-3.5-flash-lite" with no provider and
        # it lands on the gemini35lite instance.
        MODEL_ROUTES["gemini-3.5-flash-lite"] = "gemini35lite"


def _key_list(single: str, plural: str) -> list[str]:
    """All API keys for one provider: SINGULAR first, then the PLURAL var
    split on commas/whitespace. Dedupes preserving order.

    Values are never logged — report only len() of the result.
    """
    keys: list[str] = []
    if v := (os.getenv(single) or "").strip():
        keys.append(v)
    if p := os.getenv(plural):
        for part in re.split(r"[,\s]+", p):
            part = part.strip().strip('"').strip("'")
            if part:
                keys.append(part)
    seen: set[str] = set()
    out: list[str] = []
    for k in keys:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _keys_for(keys: dict[str, list[str]] | None, name: str,
              single: str, plural: str) -> list[str]:
    """Provider keys from an explicit per-user pool, else from the operator env.

    `keys is not None` is the multi-user signal: an empty list means this user
    has no key for the provider, and the provider must NOT be constructed from
    the operator's environment. Falling back on an empty list would silently
    spend the operator's quota for a user who never configured anything.
    """
    if keys is None:
        return _key_list(single, plural)
    out: list[str] = []
    seen: set[str] = set()
    for raw in (keys.get(name) or []):
        v = str(raw).strip()
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _base_provider(name: str) -> str:
    """Pool-member name → canonical provider (`gemini-2` → `gemini`).
    Only strips a trailing -N suffix; plain names pass through."""
    m = re.fullmatch(r"(.+)-(\d+)", name or "")
    return m.group(1) if m else (name or "")


# Providers allowed in Gemini-only mode (GATEWAY_GEMINI_ONLY=true):
# the gemini worker pair plus any of their key-pool siblings.
GEMINI_FAMILY = ("gemini", "gemini35lite")


def keep_gemini_only(pool: dict) -> dict:
    """Drop every pool member outside the Gemini family (canonical +
    siblings). Router pools are emptied entirely — tier classification
    then uses the deterministic token-count fallback (no non-Gemini
    key is ever touched)."""
    return {n: p for n, p in pool.items()
            if _base_provider(n) in GEMINI_FAMILY}


def _fan_out(out: dict, base: str, keys: list[str], make) -> None:
    """Register one pool member per key: `base` for the first key,
    `base-2`, `base-3`, … after. The first key keeps the canonical name so
    existing pins, shortcuts and agent_routing.yaml keep working; siblings
    join the same failover ladders via expand_order() in router.py."""
    for i, k in enumerate(keys, 1):
        out[base if i == 1 else f"{base}-{i}"] = make(k)


def build_providers(cache_store, keys: dict[str, list[str]] | None = None):
    """Worker pool — the LLMs that do real work for the agent.

    `keys` is a per-user pool (canonical provider → keys). None keeps the
    single-operator behaviour and reads the environment.

    V3 changes vs V2:
    - groq worker default: openai/gpt-oss-120b (was llama-3.3-70b-versatile,
      now moved to router pool)
    (2026-09-08: the old cerebras default zai-glm-4.7 is archived upstream;
    current default gpt-oss-120b — see note at the cerebras entry below.)
    """
    out = {}
    _gemini_keys = _keys_for(keys, "gemini", "GEMINI_API_KEY", "GEMINI_API_KEYS")
    if _gemini_keys:
        # Each Gemini key yields a gemini + gemini35lite pair sharing the
        # same suffix, so key rotation covers both models together.
        for i, k in enumerate(_gemini_keys, 1):
            suf = "" if i == 1 else f"-{i}"
            out["gemini" + suf] = GeminiProvider(k, os.getenv("GEMINI_MODEL", "gemini-2.5-flash"), cache_store)
            # V9: Gemini 3.5 Flash-Lite — fastest, most cost-effective 3.5 model for
            # high-throughput execution. Registered as a separate provider instance
            # so it coexists with the default gemini and is selectable by model
            # name or the `gemini35lite` shortcut.
            out["gemini35lite" + suf] = GeminiProvider(k, os.getenv("GEMINI_35_LITE_MODEL", "gemini-3.5-flash-lite"), cache_store)
    _fan_out(out, "nvidia",
             _keys_for(keys, "nvidia", "NVIDIA_API_KEY", "NVIDIA_API_KEYS"),
             lambda k: NvidiaProvider(k, os.getenv("NVIDIA_MODEL", "deepseek-ai/deepseek-v3.2")))
    _fan_out(out, "groq",
             _keys_for(keys, "groq", "GROQ_API_KEY", "GROQ_API_KEYS"),
             lambda k: GroqProvider(k, os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")))
    # 2026-09-08: zai-glm-4.7 is ARCHIVED (verified 404). gpt-oss-120b
    # is a valid catalogue id, but THIS account currently 402s on every
    # Cerebras model (billing/quota) — picks back off for 5 min via
    # _backoff_for(402) and failover covers. Fix billing (or the pin)
    # and this entry works with no code change. CEREBRAS_MODEL override
    # still wins when set.
    _fan_out(out, "cerebras",
             _keys_for(keys, "cerebras", "CEREBRAS_API_KEY", "CEREBRAS_API_KEYS"),
             lambda k: CerebrasProvider(k, os.getenv("CEREBRAS_MODEL", "gpt-oss-120b")))
    _fan_out(out, "openrouter",
             _keys_for(keys, "openrouter", "OPEN_ROUTER_API_KEY", "OPEN_ROUTER_API_KEYS"),
             lambda k: OpenRouterProvider(k, os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3-super-120b-a12b:free")))
    _fan_out(out, "github",
             _keys_for(keys, "github", "GITHUB_ACCESS_TOKEN", "GITHUB_ACCESS_TOKENS"),
             lambda k: GitHubProvider(k, os.getenv("GITHUB_MODEL", "openai/gpt-4.1-mini")))
    if om := os.getenv("OLLAMA_MODEL"):
        # V9: Ollama is still used for embeddings (see embedders.py), but it is
        # disabled as an LLM *worker* by default — set ENABLE_OLLAMA_LLM=true to
        # re-enable it as a chat/answer provider. This keeps the LLM router on the
        # hosted providers (gemini/nvidia/groq/cerebras/openrouter/github/kilo).
        # Ollama is keyless (local daemon) so it never fans out.
        if os.getenv("ENABLE_OLLAMA_LLM", "false").lower() in ("1", "true", "yes"):
            out["ollama"] = OllamaProvider(om, os.getenv("OLLAMA_URL", "http://localhost:11434"))
    # V9: Kilo Code Gateway — OpenAI-compatible, ~400 models, 15 of them free.
    # A single Kilo provider instance forwards ANY model name passed via
    # `model=`, and the ids reachable that way are registered for coding
    # agents only (see CODE_MODEL_ROUTES).
    #
    # The default is NOT the right place to hardcode a model: build_providers()
    # runs before discovery, so whatever goes here is a guess. Kilo renames and
    # retires models continuously — the previous guess, `tencent/hy3:free`, is
    # no longer served at all. SAFE_DEFAULT_MODEL is the fallback for when the
    # roster cannot be read, and kilo_models.pick_default_model replaces it
    # with the live best free tool-calling model moments after startup.
    _kilo_base = os.getenv("KILO_BASE_URL", "https://api.kilo.ai/api/gateway")
    _kilo_model = os.getenv("KILO_MODEL", "") or _KILO_SAFE_DEFAULT
    _fan_out(out, "kilo",
             _keys_for(keys, "kilo", "KILO_API_KEY", "KILO_API_KEYS"),
             lambda k: KiloProvider(k, _kilo_model, _kilo_base))
    # V9: bake per-model capability overrides (vision/reasoning) into each
    # instance, so Router.pick() — which reads provider.capabilities directly —
    # sees the resolved truth instead of the class-level default.
    # Sibling members (gemini-2, …) resolve to their canonical provider.
    for name, p in out.items():
        p.capabilities = model_capabilities(_base_provider(name), p.model, getattr(p, "capabilities", {}))
    register_model_routes(out)
    # Drop the disabled providers LAST, so a removed one cannot be reachable
    # even if it was constructed above or fanned out over several API keys.
    for _dead in DISABLED_PROVIDERS:
        out.pop(_dead, None)
    return out


# V3 router pool — small/fast LLMs used only for routing decisions.
# Separate from the worker pool: separate quotas, separate dashboard section,
# separate per-call markers. Routers receive a bounded envelope (token_count +
# 800-char sample) and emit a single word (TINY/LARGE/HUGE).
ROUTER_DEFAULTS = {
    # 2026-09-08: llama3.1-8b is GONE from this account's catalogue
    # (pre-May deprecation note came true). qwen-3.8-27b is the smallest
    # live model id — though this account currently 402s on ALL Cerebras
    # models, so the router pool fails over to groq/nvidia in practice
    # (router exceptions now back the dead entry off for 5 min).
    "cerebras": "qwen-3.8-27b",
    "groq": "llama-3.3-70b-versatile",
    "nvidia": "nvidia/llama-3.1-nemotron-nano-8b-v1",
    "github": "microsoft/Phi-4-mini-instruct",
}


def build_router_providers(keys: dict[str, list[str]] | None = None):
    """Router pool - same provider classes as workers, but separate instances
    with router-specific (smaller/faster) model defaults. Uses the same API keys
    as workers; per-provider rate budgets are independent because the providers
    we picked (Cerebras, Groq, NVIDIA, GitHub) all meter per-model, not per-key.

    Only providers named in ROUTER_ORDER are constructed. Previously every
    router provider was built unconditionally and ROUTER_ORDER merely chose
    the failover order, so "disable the router pool" left live instances
    sitting in app.state - visible in /v1/routers and still holding API keys in
    memory. Filtering here makes the setting mean what it says.
    """
    allowed = {p.strip() for p in
               (os.getenv("ROUTER_ORDER", "").split(",")) if p.strip()}
    if not allowed:
        # No override: fall back to the shipped default rather than silently
        # building nothing.
        from router import DEFAULT_ROUTER_ORDER
        allowed = set(DEFAULT_ROUTER_ORDER)
    # Same rule as the worker pool: a disabled provider is not constructed here
    # either, so the router pool cannot route or auto-classify through one.
    allowed -= set(DISABLED_PROVIDERS)
    out = {}
    if "cerebras" in allowed:
        _fan_out(out, "cerebras",
                 _keys_for(keys, "cerebras", "CEREBRAS_API_KEY", "CEREBRAS_API_KEYS"),
                 lambda k: CerebrasProvider(k, os.getenv("ROUTER_CEREBRAS_MODEL", ROUTER_DEFAULTS["cerebras"])))
    if "groq" in allowed:
        _fan_out(out, "groq",
                 _keys_for(keys, "groq", "GROQ_API_KEY", "GROQ_API_KEYS"),
                 lambda k: GroqProvider(k, os.getenv("ROUTER_GROQ_MODEL", ROUTER_DEFAULTS["groq"])))
    if "nvidia" in allowed:
        _fan_out(out, "nvidia",
                 _keys_for(keys, "nvidia", "NVIDIA_API_KEY", "NVIDIA_API_KEYS"),
                 lambda k: NvidiaProvider(k, os.getenv("ROUTER_NVIDIA_MODEL", ROUTER_DEFAULTS["nvidia"])))
    if "github" in allowed:
        _fan_out(out, "github",
                 _keys_for(keys, "github", "GITHUB_ACCESS_TOKEN", "GITHUB_ACCESS_TOKENS"),
                 lambda k: GitHubProvider(k, os.getenv("ROUTER_GITHUB_MODEL", ROUTER_DEFAULTS["github"])))
    # Kilo joins the router pool so it is a visible, managed member rather than
    # something only reachable by knowing the provider name. Its model default
    # is the free tool-calling model read from the live catalogue at startup
    # (see kilo_models.pick_default_model) - NOT a literal, because Kilo
    # retires ids and a baked-in name rots into a 404.
    if "kilo" in allowed:
        _fan_out(out, "kilo",
                 _keys_for(keys, "kilo", "KILO_API_KEY", "KILO_API_KEYS"),
                 lambda k: KiloProvider(
                     k, os.getenv("ROUTER_KILO_MODEL",
                                  os.getenv("KILO_MODEL", "")) or _KILO_SAFE_DEFAULT,
                     os.getenv("KILO_BASE_URL", "https://api.kilo.ai/api/gateway")))
    return out
