"""Browser-skill fixes verified by a Nemotron VL review pass.

Each test pins a confirmed risk:
- Layer-1 extract never captured <title>, so a title goal could return body
  text with success=True (a confident wrong answer).
- "navigate" was treated as an interactive verb while "open" was not.
- _resolve_url fell back to a non-URL input and navigated to a sentence.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

skill = pytest.importorskip("browser.skill")
schemas = pytest.importorskip("schemas")


def test_page_title_unescapes_and_collapses():
    assert skill._page_title(
        "<html><head><title>  A &amp; B\n  C </title></head></html>"
    ) == "A & B C"
    assert skill._page_title("<html>no title</html>") == ""


def test_extract_includes_the_title():
    html = (f"<html><head><title>Example Domain</title></head><body>"
            f"<p>{'word ' * 100}</p></body></html>")
    out = skill._extract(html)
    assert out.startswith("Title: Example Domain")


def test_extract_title_only_page_still_returns_the_title():
    out = skill._extract("<html><head><title>Solo</title></head><body></body></html>")
    assert "Solo" in out


def test_navigate_stays_interactive_but_plain_reads_do_not():
    # "navigate" is deliberately interactive (an existing contract): a
    # navigation goal may need real interaction to reach the content.
    long = "x" * 500
    assert skill._is_useful_extract(long, "navigate to example.com") is False
    assert skill._is_useful_extract(long, "open example.com and report") is True
    assert skill._is_useful_extract("short", "read it") is False


def test_resolve_url_rejects_a_bare_sentence():
    n = schemas.NodeSpec(skill="browser", inputs=["tell me about the weather"],
                         metadata={})
    assert skill._resolve_url(n) == ""
    n2 = schemas.NodeSpec(skill="browser", inputs=["https://example.com"],
                          metadata={})
    assert skill._resolve_url(n2) == "https://example.com"
