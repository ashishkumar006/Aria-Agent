"""App tool schemas have ONE source.

`local_tools.SCHEMAS` is the definition the model is shown (through
`skills.tool_payload`, which falls back to it for names `_TOOL_CATALOG` does
not own). The app tools must not also be declared a second time in
`_TOOL_CATALOG`, because two copies of a schema drift the moment one is edited
- and the drift is invisible: the model is shown whichever copy the lookup
reaches first, while the dispatcher still answers the other.

The MCP boundary stays intact: `_TOOL_CATALOG` means "reachable over MCP", and
the app tools are dispatched in-process by `local_tools.dispatch`, so they
belong outside it. If one is ever added there, this test insists it is
byte-identical to the local definition rather than a paraphrase.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import local_tools as L  # noqa: E402
import skills  # noqa: E402

APP_TOOLS = sorted(L.APP_TOOL_NAMES)


def test_the_four_app_tools_all_have_a_local_schema():
    assert APP_TOOLS == ["app_action", "app_build", "app_get", "app_list"]
    for name in APP_TOOLS:
        schema = L.SCHEMAS.get(name)
        assert isinstance(schema, dict), name
        assert schema["name"] == name
        assert schema.get("description"), name
        assert isinstance(schema.get("input_schema"), dict), name


@pytest.mark.parametrize("name", APP_TOOLS)
def test_tool_catalog_does_not_drift_from_local_tools(name):
    """A second declaration, if one ever appears, must be the SAME object."""
    shared = skills._TOOL_CATALOG.get(name)
    if shared is None:
        # The correct state: local_tools owns it and the MCP catalog does not
        # advertise an in-process tool.
        assert name in L.LOCAL_TOOL_NAMES
        return
    assert shared == L.SCHEMAS[name], (
        f"{name} is declared twice and the copies differ:\n"
        f"  _TOOL_CATALOG: {shared}\n  local_tools:   {L.SCHEMAS[name]}")


@pytest.mark.parametrize("name", APP_TOOLS)
def test_tool_payload_resolves_the_app_tool_to_the_local_schema(name):
    """The end-to-end path the model actually reads."""
    payload = skills.tool_payload([name]) or []
    by_name = {t.get("name"): t for t in payload if isinstance(t, dict)}
    assert by_name.get(name) == L.SCHEMAS[name], by_name.get(name)


def test_no_app_tool_is_mistaken_for_an_mcp_tool():
    """`_TOOL_CATALOG` entries must be real mcp_server tools
    (tests/test_mcp_tool_reachability.py). The app tools are not, so they stay
    out of it - the single source is local_tools, not a copy in each place.
    """
    assert not (L.LOCAL_TOOL_NAMES & set(skills._TOOL_CATALOG))
