"""One producer, one catalog document, one error vocabulary, one binding rule.

Four boundaries that used to each do their own thing:

  * `make_surface` is the single surface producer - the model-generated path
    and the deterministic Apps board must be indistinguishable to a client.
  * `catalog_document()` describes exactly the catalog the validator enforces,
    under the same catalog id and protocol version.
  * Every place a surface is produced or accepted reports a rejection as
    {path, component, reason}, not as four different prose styles.
  * Every JSON-Pointer binding in a component's props either resolves against
    the surface data or names the pointer that did not.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import a2ui_catalog as C  # noqa: E402
import a2ui_surfaces as S  # noqa: E402
import apps_a2ui as A2  # noqa: E402

FIELDS = {"path", "component", "reason"}

COMPONENTS = [
    {"id": "root", "component": "Column", "children": ["t"]},
    {"id": "t", "component": "Text", "text": "hello"},
]


# ── make_surface: the one producer ─────────────────────────────────────────

def test_make_surface_builds_the_full_envelope():
    s = C.make_surface(COMPONENTS, {"total": 42}, surface_id="parity-1")
    assert s["surfaceId"] == "parity-1"
    assert s["catalogId"] == C.CATALOG_ID
    assert s["version"] == C.PROTOCOL_VERSION
    assert s["rootComponent"] == "root"
    assert s["data"] == {"total": 42}
    assert [c["id"] for c in s["components"]] == ["root", "t"]
    assert "hello" in s["text"]


def test_make_surface_renders_text_only_when_none_is_given():
    rendered = C.make_surface(COMPONENTS, {}, surface_id="parity-2")
    assert rendered["text"]
    given = C.make_surface(COMPONENTS, {}, surface_id="parity-2",
                           text="my own summary")
    assert given["text"] == "my own summary"


def test_make_surface_rejects_what_the_catalog_rejects():
    with pytest.raises(C.CatalogError) as e:
        C.make_surface([{"id": "root", "component": "Script"}], {},
                       surface_id="parity-3")
    assert e.value.detail().keys() == FIELDS
    assert e.value.component == "root"


def test_generated_and_deterministic_surfaces_have_the_same_envelope():
    """The whole point: a client cannot tell which path produced a surface."""
    app = {"id": "demo", "spec": {"title": "Demo", "fields": ["id"]},
           "items": [{"id": "1"}], "added_items": [], "removed_ids": [],
           "history": [], "error": None}
    board = A2.validated_surface(app)["surface"]
    generated = C.make_surface(COMPONENTS, {}, surface_id="gen")
    assert set(board) == set(generated), (set(board) ^ set(generated))


def test_the_model_generation_path_uses_the_same_producer():
    async def model(system, user, max_tokens):
        return json.dumps({"surfaceId": "gen-1", "components": COMPONENTS})

    out = asyncio.run(S.generate_surface("x", call_model=model))
    expected = C.make_surface(COMPONENTS, {}, surface_id="gen-1")
    assert set(out["surface"]) == set(expected), (
        set(out["surface"]) ^ set(expected))
    assert out["surface"]["version"] == C.PROTOCOL_VERSION
    assert out["surface"]["catalogId"] == C.CATALOG_ID


# ── the catalog document matches the validator ────────────────────────────

def test_catalog_document_matches_the_validator_constants():
    doc = C.catalog_document()
    assert doc["catalogId"] == C.CATALOG_ID
    assert doc["protocolVersion"] == C.PROTOCOL_VERSION
    # `version` is kept for existing clients; it is the same constant.
    assert doc["version"] == C.PROTOCOL_VERSION
    assert set(doc["components"]) == set(C.CATALOG)
    for name, entry in doc["components"].items():
        assert entry["properties"] == C.CATALOG[name]["props"], name
        assert entry["ariaWidget"] == C.CATALOG[name]["aria_widget"], name
        assert entry["description"] == C.CATALOG[name]["doc"], name


def test_only_the_declared_catalog_id_is_accepted():
    def surface(**over):
        base = {"surfaceId": "s", "components": COMPONENTS}
        base.update(over)
        return base

    C.validate_surface(surface(catalogId=C.CATALOG_ID))
    C.validate_surface(surface())                     # omitted = ours
    for foreign in ("google/basic", "aria", "default", "aria/catalog/v2"):
        with pytest.raises(C.CatalogError) as e:
            C.validate_surface(surface(catalogId=foreign))
        # The rejection says which catalog AND version is expected.
        msg = str(e.value)
        assert C.CATALOG_ID in msg and C.PROTOCOL_VERSION in msg, msg
        assert e.value.path == "catalogId"


# ── validation parity: one vocabulary at every boundary ───────────────────

def _bad_surface() -> dict:
    return {"surfaceId": "bad-1", "components": [
        {"id": "root", "component": "Script", "source": "x"}]}


def _assert_fields(error) -> dict:
    detail = error.detail() if hasattr(error, "detail") else error
    assert set(detail) == FIELDS, detail
    assert detail["reason"], detail
    return detail


def test_parity_at_make_surface():
    with pytest.raises(C.CatalogError) as e:
        C.make_surface(_bad_surface()["components"], {},
                       surface_id="bad-1")
    d = _assert_fields(e.value)
    assert d["component"] == "root"


def test_parity_at_generate_surface():
    async def model(system, user, max_tokens):
        return json.dumps(_bad_surface())

    with pytest.raises(S.GenerationRejected) as e:
        asyncio.run(S.generate_surface("x", call_model=model))
    assert set(e.value.fields) == FIELDS, e.value.fields
    assert "unknown component" in e.value.fields["reason"]
    # The prose detail is still there for existing callers.
    assert "unknown component" in (e.value.detail or "")


def test_parity_at_the_validate_route():
    from fastapi.testclient import TestClient
    import agent_server

    r = TestClient(agent_server.app).post("/api/a2ui/validate",
                                          json=_bad_surface())
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["ok"] is False
    assert set(body["fields"]) == FIELDS, body
    assert body["path"] == body["fields"]["path"]
    assert body["component"] == "root"
    assert "unknown component" in body["reason"]


def test_parity_at_apps_a2ui(monkeypatch):
    """A stored surface that no longer validates is replaced, and the note
    says where - not just 'it failed'."""
    app = {
        "id": "broken-app", "kind": "a2ui",
        "spec": {"title": "Broken", "fields": ["id"]},
        "surface": {**_bad_surface(), "catalogId": C.CATALOG_ID,
                    "rootComponent": "root"},
        "items": [], "added_items": [], "removed_ids": [], "history": [],
        "error": None,
    }
    out = A2.validated_surface(app)
    assert out["surface"]["surfaceId"] == "app:broken-app"
    notes = " ".join(out["notes"])
    assert "no longer validates" in notes
    assert "root" in notes, notes


def test_parity_at_the_apps_a2ui_route(monkeypatch):
    """The route keeps a builder bug from 500ing the board, and still ships
    the structured fields."""
    import agent_server
    import apps
    import apps_a2ui as a2

    monkeypatch.setattr(apps, "get_app", lambda app_id: {"id": app_id})

    def _boom(app):
        raise C.CatalogError("t: unknown component 'Script'",
                             path="components[1].component", component="t")

    monkeypatch.setattr(a2, "validated_surface", _boom)
    resp = asyncio.run(agent_server.apps_a2ui("x"))
    body = json.loads(resp.body)
    assert resp.status_code == 502
    assert body["path"] == "components[1].component"
    assert body["component"] == "t"
    assert body["reason"]


# ── data binding ──────────────────────────────────────────────────────────

def _bound(pointer: str, data: dict) -> dict:
    return {"surfaceId": "bind-1", "data": data, "components": [
        {"id": "root", "component": "Column", "children": ["t"]},
        {"id": "t", "component": "Text", "text": {"path": pointer}},
    ]}


def test_a_good_pointer_resolves():
    out = C.validate_surface(_bound("/stats/runs", {"stats": {"runs": 7}}))
    text = next(c for c in out["components"] if c["id"] == "t")
    assert text["props"]["text"] == 7
    assert "7" in out["text"]


def test_a_dangling_pointer_is_rejected_and_named():
    with pytest.raises(C.CatalogError) as e:
        C.validate_surface(_bound("/stats/missing", {"stats": {"runs": 7}}))
    d = _assert_fields(e.value.detail())
    assert d["path"] == "t.text"
    assert d["component"] == "t"
    assert "/stats/missing" in d["reason"]


def test_a_pointer_into_a_list_index_resolves():
    out = C.validate_surface(_bound("/runs/1", {"runs": [10, 20]}))
    text = next(c for c in out["components"] if c["id"] == "t")
    assert text["props"]["text"] == 20


def test_an_object_prop_path_is_not_a_pointer_binding():
    """Action.args is an object: {"path": ...} there is a file argument."""
    out = C.validate_surface({"surfaceId": "args-1", "components": [
        {"id": "root", "component": "Action", "label": "Open",
         "action": "read", "args": {"path": "/home/u/report.txt"}}]})
    assert out["components"][0]["props"]["args"] == {
        "path": "/home/u/report.txt"}


def test_a_binding_to_a_non_scalar_is_rejected_with_the_pointer():
    with pytest.raises(C.CatalogError) as e:
        C.validate_surface(_bound("/stats", {"stats": {"runs": 7}}))
    d = _assert_fields(e.value.detail())
    assert d["path"] == "t.text"
    assert "/stats" in d["reason"]
