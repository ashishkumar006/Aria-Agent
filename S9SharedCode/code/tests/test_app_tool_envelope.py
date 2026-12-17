"""Every app tool answers with ONE envelope.

`app_list`, `app_get`, `app_build` and `app_action` used to return four
different shapes, so a caller (the model, or a prompt written around one of
them) had to branch on which tool it had called just to read a result - and a
failure from one tool looked nothing like a failure from another. The envelope

    {"ok": bool, "app": {...}|None, "surface": {...}|None, "error": str|None}

is now the contract for all four, success and failure alike. Legacy fields
(`apps`, `app_id`, `surface_components`, ...) stay alongside it because
existing prompts already read them.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import a2ui_catalog as C  # noqa: E402
import local_tools as L  # noqa: E402

SURFACE = {
    "surfaceId": "app-demo",
    "catalogId": C.CATALOG_ID,
    "rootComponent": "root",
    "components": [
        {"id": "root", "component": "Column", "children": ["t"]},
        {"id": "t", "component": "Text", "text": "hello"},
    ],
}

ROW = {"id": "demo", "name": "Demo", "kind": "a2ui", "schedule": "manual",
       "description": "a demo", "count": 2, "refreshed_at": 1.0,
       "error": None}


def call(name: str, args: dict | None = None) -> dict:
    return json.loads(asyncio.run(L.dispatch(name, args or {})))


def assert_envelope(out: dict) -> None:
    """The four keys, always, with the documented types."""
    assert {"ok", "app", "surface", "error"} <= set(out), out
    assert isinstance(out["ok"], bool), out
    assert out["app"] is None or isinstance(out["app"], dict), out
    assert out["surface"] is None or isinstance(out["surface"], dict), out
    assert out["error"] is None or isinstance(out["error"], str), out
    # ok and error cannot disagree.
    assert out["ok"] is (out["error"] is None), out


def assert_surface_envelope(surface: dict) -> None:
    assert {"surfaceId", "catalogId", "version", "components", "data",
            "text"} <= set(surface), surface
    assert surface["catalogId"] == C.CATALOG_ID
    assert surface["version"] == C.PROTOCOL_VERSION
    assert isinstance(surface["components"], list)
    assert isinstance(surface["text"], str)


# ── app_list ────────────────────────────────────────────────────────────────

def test_app_list_has_the_envelope_and_keeps_its_rows(monkeypatch):
    import apps
    monkeypatch.setattr(apps, "list_apps", lambda: [ROW])
    out = call("app_list", {"limit": 5})
    assert_envelope(out)
    assert out["ok"] is True and out["app"] is None and out["surface"] is None
    # The rows are the same rows the old shape carried, under their old key.
    assert out["apps"][0]["id"] == "demo"
    assert out["apps"][0]["kind"] == "a2ui"


# ── app_get ────────────────────────────────────────────────────────────────

def test_app_get_has_the_envelope_with_the_app_and_its_surface(monkeypatch):
    import apps
    monkeypatch.setattr(L, "_resolve_app", lambda ref: dict(ROW))
    monkeypatch.setattr(apps, "get_app", lambda app_id: {
        **ROW, "spec": {"description": "a demo", "refresh_prompt": "again",
                        "surface": SURFACE},
        "surface": SURFACE})
    out = call("app_get", {"app": "demo"})
    assert_envelope(out)
    assert out["ok"] is True
    assert out["app"]["id"] == "demo"
    # The brief always carries the identity fields, including a version.
    for key in ("id", "name", "kind", "version", "schedule"):
        assert key in out["app"], out["app"]
    assert out["app"]["version"] == C.PROTOCOL_VERSION
    assert_surface_envelope(out["surface"])
    # Legacy fields are still there.
    assert out["surface_id"] == "app-demo"
    assert out["surface_components"] == 2


# ── app_build ──────────────────────────────────────────────────────────────

def test_app_build_has_the_envelope(monkeypatch):
    import agent_server
    import apps
    created = {"id": "new-app", "name": "New", "kind": "a2ui",
               "schedule": "manual", "description": "built",
               "surface": SURFACE}

    async def _build(description, *, existing=None, event=None, mode="build"):
        return {"name": "New", "kind": "a2ui", "surface": SURFACE}

    monkeypatch.setattr(agent_server, "_app_builder_generate", _build)
    monkeypatch.setattr(apps, "create_app", lambda spec: dict(created))
    out = call("app_build", {"description": "a tiny app"})
    assert_envelope(out)
    assert out["ok"] is True
    assert out["app"]["id"] == "new-app"
    assert_surface_envelope(out["surface"])
    assert out["app_id"] == "new-app"          # legacy
    assert out["surface_components"] == 2     # legacy


# ── app_action ────────────────────────────────────────────────────────────

def test_app_action_has_the_envelope(monkeypatch):
    import agent_server
    import apps
    saved = {**ROW, "surface": SURFACE}
    monkeypatch.setattr(L, "_resolve_app", lambda ref: dict(ROW))
    monkeypatch.setattr(apps, "get_spec", lambda app_id: {
        "id": "demo", "kind": "a2ui", "description": "a demo",
        "surface": SURFACE})

    async def _build(description, *, existing=None, event=None, mode="build"):
        return {"surface": SURFACE, "state": {}}

    monkeypatch.setattr(agent_server, "_app_builder_generate", _build)
    monkeypatch.setattr(apps, "save_a2ui_surface",
                        lambda app_id, surface, state=None, event=None: saved)
    out = call("app_action", {"app": "demo", "action": "submit",
                              "input": {"x": "1"}})
    assert_envelope(out)
    assert out["ok"] is True
    assert out["app"]["id"] == "demo"
    assert_surface_envelope(out["surface"])
    assert out["action"] == "submit"           # legacy


# ── failure keeps the shape ────────────────────────────────────────────────

def test_a_failed_app_tool_still_answers_with_the_envelope(monkeypatch):
    def _boom(ref):
        raise ValueError(f"no app matches {ref!r}")
    monkeypatch.setattr(L, "_resolve_app", _boom)
    out = call("app_get", {"app": "nope"})
    assert_envelope(out)
    assert out["ok"] is False
    assert out["app"] is None and out["surface"] is None
    assert "no app matches" in out["error"]


def test_a_bad_limit_does_not_escape_the_envelope(monkeypatch):
    import apps
    monkeypatch.setattr(apps, "list_apps", lambda: [])
    out = call("app_list", {"limit": "not-a-number"})
    assert_envelope(out)
    assert out["ok"] is False and out["error"]


# ── the descriptions tell the model what it will get ───────────────────────

def test_every_app_tool_description_describes_the_envelope():
    for name in L.APP_TOOL_NAMES:
        desc = L.SCHEMAS[name]["description"]
        for key in ("ok", "app", "surface", "error"):
            assert key in desc, f"{name} does not describe {key!r}: {desc}"
