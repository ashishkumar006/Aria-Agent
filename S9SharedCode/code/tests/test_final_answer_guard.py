"""The formatter's answer must be an ANSWER.

Two live failures: the formatter wrote its planning as the final answer
("Here, I need to produce the opening orientation..."), and it produced
nothing at all, ending a run with several successful upstream nodes and an
empty reply. `_answer_defect` classifies both; `_digest_upstream` gives a
truthful fallback so a run never ends silent.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import skills  # noqa: E402


def test_empty_is_a_defect():
    assert skills._answer_defect("") == "empty"
    assert skills._answer_defect("   \n ") == "empty"


def test_a_real_answer_is_fine():
    assert skills._answer_defect("You're free tomorrow - no meeting before 10am.") is None


def test_reasoning_is_a_defect():
    # The exact live shape, judged by the reasoning detector.
    leak = ("Here, I need to produce the opening orientation for a report "
            "answering the user's query about checking Google Calendar.")
    assert skills._answer_defect(leak, lambda t: t.startswith("Here, I need")) \
        == "reads as reasoning, not an answer"


def test_digest_lists_completed_steps():
    resolved = [
        {"output": {"final_answer": "Calendar: no events today."}},
        {"output": {"findings": "RAG is retrieval + generation.\nmore"}},
        {"output": {"tool_used": "send_email"}},
    ]
    d = skills._digest_upstream(resolved)
    assert "Calendar: no events today." in d
    assert "RAG is retrieval + generation." in d
    assert "send_email" in d


def test_digest_fallback_is_never_empty():
    d = skills._digest_upstream([])
    assert d.strip()
    assert "could not compose" in d.lower()


def test_an_a2ui_surface_is_not_an_empty_answer():
    # final_answer is legitimately null beside a surface; replacing it with the
    # raw envelope dropped the surface before flow.py could fence it.
    import asyncio

    class _S:
        name = "formatter"
        max_tokens = 100

    out = {"final_answer": None,
           "a2ui": {"surfaceId": "x", "components": []}}
    got = asyncio.run(skills._final_answer_guard(_S(), out, "p", "s", []))
    assert got == out
