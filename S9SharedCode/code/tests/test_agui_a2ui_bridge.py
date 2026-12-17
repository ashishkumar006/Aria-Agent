"""A2UI can ride an AG-UI stream.

AG-UI's CUSTOM event is the spec's extension point, and A2UI is exactly the
payload it exists for: a surface is not a text delta, a tool call or a state
snapshot, so inventing a parallel event type would make Aria's stream
unreadable to a conforming client. `a2ui_surface_event` wraps a surface as
`{"type": "CUSTOM", "name": "a2ui.surface", "value": <surface>}` - and it
validates first, because AG-UI is a transport, not a second validator.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import a2ui_catalog as C  # noqa: E402
import agui  # noqa: E402

SURFACE = C.make_surface([
    {"id": "root", "component": "Column", "children": ["t"]},
    {"id": "t", "component": "Text", "text": "hello"},
], {}, surface_id="agui-bridge-1")


def test_custom_event_shape():
    e = agui.custom("my.extension", {"a": 1})
    assert e["type"] == "CUSTOM"
    assert e["name"] == "my.extension"
    assert e["value"] == {"a": 1}
    assert isinstance(e["timestamp"], int)


def test_the_a2ui_surface_event_shape():
    e = agui.a2ui_surface_event(SURFACE)
    assert e["type"] == "CUSTOM"
    assert e["name"] == "a2ui.surface"
    assert set(e) >= {"type", "timestamp", "name", "value"}


def test_the_surface_is_carried_verbatim():
    e = agui.a2ui_surface_event(SURFACE)
    assert e["value"] == SURFACE
    # Not a re-wrapped envelope and not a summary: the surface itself.
    assert e["value"]["components"] == SURFACE["components"]
    assert e["value"]["text"] == SURFACE["text"]


def test_an_invalid_surface_never_reaches_the_stream():
    with pytest.raises(C.CatalogError) as err:
        agui.a2ui_surface_event({
            "surfaceId": "bad", "components": [
                {"id": "root", "component": "Script"}]})
    detail = err.value.detail()
    assert set(detail) == {"path", "component", "reason"}
    assert detail["component"] == "root"
    assert "unknown component" in detail["reason"]


def test_a_surface_with_a_dangling_binding_is_refused_here_too():
    """The bridge runs the SAME validator as the other boundaries, so a
    binding that the catalog rejects cannot slip through just because it is
    travelling over AG-UI."""
    with pytest.raises(C.CatalogError) as err:
        agui.a2ui_surface_event({
            "surfaceId": "bad-bind", "data": {"runs": 1},
            "components": [
                {"id": "root", "component": "Column", "children": ["t"]},
                {"id": "t", "component": "Text",
                 "text": {"path": "/missing"}}]})
    assert "/missing" in err.value.detail()["reason"]
