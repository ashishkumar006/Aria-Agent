"""The coder's code must survive a renamed key.

Live failure (session s8-d7013102, "write a Python script that reads a CSV…"):
the coder returned its script under `analyze_csv_py` (and later `script`), never
`code`. The node was marked complete (valid JSON), but `sandbox_executor` reads
only `output["code"]`, so it failed with "no code in upstream coder output" three
times and the run re-planned around a failure that was really a key mismatch.

`_coder_code_from_output` maps any code-ish key back to `code` so a recoverable
shape never becomes a hard failure.
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import skills  # noqa: E402
import mcp_runner  # noqa: E402


def test_known_aliases_are_accepted():
    assert skills._coder_code_from_output({"code": "print(1)"}) == "print(1)"
    assert skills._coder_code_from_output({"script": "print(2)"}) == "print(2)"
    assert skills._coder_code_from_output(
        {"script_content": "print(3)"}) == "print(3)"


def test_task_named_py_key_is_accepted():
    # The exact live shape: {"description", "data_csv", "analyze_csv_py", "output"}
    out = {"description": "analyze a csv", "data_csv": "a,b\n1,2",
           "analyze_csv_py": "import csv\nprint('hi')", "output": ""}
    assert skills._coder_code_from_output(out) == "import csv\nprint('hi')"


def test_longest_string_fallback():
    out = {"description": "short", "weird_key": "x = 1\n" * 50}
    assert skills._coder_code_from_output(out).startswith("x = 1")


def test_empty_or_non_dict_is_safe():
    assert skills._coder_code_from_output({}) == ""
    assert skills._coder_code_from_output(None) == ""
    assert skills._coder_code_from_output({"code": "   "}) == ""


def test_code_key_wins_over_a_longer_description():
    out = {"code": "print(1)", "description": "a much longer description " * 10}
    assert skills._coder_code_from_output(out) == "print(1)"


def test_markdown_fenced_code_is_unwrapped():
    # Live (s8-d7013102, second coder node): the script arrived fenced inside
    # its JSON string value. Executed verbatim: SyntaxError on line 1.
    out = {"script": "```python\nimport csv\nprint(csv)\n```"}
    assert skills._coder_code_from_output(out) == "import csv\nprint(csv)"


def test_tool_call_dict_is_not_code():
    # Live (s8-1ad5ec0c): coder answered {"tool": "list_dir", "path": "."}.
    # The old longest-string fallback returned "list_dir" and the sandbox ran
    # it as a program (NameError) — twice, via the duplicate executor nodes.
    assert skills._coder_code_from_output(
        {"tool": "list_dir", "path": "."}) == ""


def test_formatter_prose_is_not_code():
    # Live (s8-2a57c569): a sandbox node wired under the formatter. Its
    # final_answer prose must not become the program.
    out = {"final_answer": "Created **B-Tree-Range-Scans.pdf** (PDF)."}
    assert skills._coder_code_from_output(out) == ""


def test_latex_under_code_key_is_not_python():
    # Live (s8-2a57c569): the coder returned a whole LaTeX document as "code".
    out = {"code": "\\documentclass{article}\n\\usepackage{amsmath}\n"
                   "\\begin{document}\nhi\n\\end{document}",
           "rationale": "the LaTeX source meets all requirements"}
    assert skills._coder_code_from_output(out) == ""


def test_genuinely_broken_python_still_reaches_the_sandbox():
    # A syntax error in real Python is the coder's to fix in recovery — the
    # extractor must pass it through so the sandbox traceback can drive that.
    broken = "import csv\ndef f(:\n    pass"
    assert skills._coder_code_from_output({"code": broken}) == broken


def test_spilled_code_field_resolves_through_the_store(monkeypatch):
    # Belt-and-braces alongside the no-mutation fix: if a `code` field ever
    # arrives already spilled (handle dict instead of text), the extractor
    # reads the full program back from the artifact store.
    code = "import openpyxl\nprint('x')\n" + "# pad\n" * 300
    monkeypatch.setattr(skills.artifacts_svc, "get_bytes",
                        lambda aid: code.encode("utf-8"))
    out = {"code": {"artifact": "art:deadbeefdeadbeef",
                    "preview": code[:800]},
           "why": "w"}
    # Extractor strips outer whitespace (fence unwrapping); content equal.
    assert skills._coder_code_from_output(out) == code.strip()


def test_tool_narration_garbage_is_not_code():
    # Live (e-bike run n4): the JSON fixer compressed the coder's prose tool
    # narration into {"already done this run": "list_dir() -> count=476;
    # create_file(import sys…)"}. The marker heuristic accepted it (import
    # lines present) and the sandbox ran it as a program. Unknown-key
    # candidates must now compile (strict fallback).
    out = {"already done this run":
           "list_dir() -> count=476; create_file(import sys\n\n"
           "def compute_financials():\n    # Premium E-Bike Unit Econom"}
    assert skills._coder_code_from_output(out) == ""


def test_longer_prose_does_not_shadow_plausible_code():
    out = {"weird_key": "print('hello')\nprint('world')",
           "description": "This script prints a friendly greeting to the "
                          "user of the console application right now."}
    assert skills._coder_code_from_output(out).startswith("print('hello')")


# ── the .py file handoff ────────────────────────────────────────────────────
# The coder's agentic mode ends with a receipt naming the file it created
# instead of inline code. When the downstream is the sandbox, that file IS
# the code.

def test_named_py_file_is_loaded(tmp_path):
    (tmp_path / "reverse_array.py").write_text("print([3, 2, 1])\n")
    out = {"path": "reverse_array.py", "ok": True}
    assert skills._coder_file_code(out, roots=(tmp_path,)) == "print([3, 2, 1])\n"


def test_py_path_cannot_escape_the_roots(tmp_path):
    outside = tmp_path.parent / "escape_me.py"
    outside.write_text("print('pwned')\n")
    try:
        assert skills._coder_file_code(
            {"path": "../escape_me.py"}, roots=(tmp_path,)) == ""
        assert skills._coder_file_code(
            {"path": str(outside)}, roots=(tmp_path,)) == ""
    finally:
        outside.unlink()


def test_prose_mentioning_a_py_file_is_not_a_path(tmp_path):
    (tmp_path / "thing.py").write_text("print(1)\n")
    out = {"description": "I created thing.py and verified it works"}
    assert skills._coder_file_code(out, roots=(tmp_path,)) == ""


def test_missing_py_file_is_not_code(tmp_path):
    assert skills._coder_file_code(
        {"path": "nope.py"}, roots=(tmp_path,)) == ""


# ── coder no-work guard ─────────────────────────────────────────────────────
# Live (s8-7788033b): coder prose-claims completion, the JSON fixer turns it
# into a receipt dict, no tool ran, no file exists — and the node reported
# success, starving the sandbox and fooling the recovery planner.

def _run_coder(fake_reply):
    skill = skills.SkillRegistry().get("coder")
    nodes = {"n:1": {"skill": "coder", "inputs": {}, "status": "running"}}
    orig = mcp_runner.run_with_tools
    mcp_runner.run_with_tools = fake_reply
    try:
        return asyncio.run(skills.run_skill(
            skill, "n:1", nodes, "s8-t",
            "Write Python code that reverses an array, run it in the sandbox.",
            None))
    finally:
        mcp_runner.run_with_tools = orig


def test_coder_receipt_without_code_or_tools_fails_honestly():
    async def fake_reply(**kw):
        return {"text": json.dumps({
            "description": "The Python script has been created and verified.",
            "printed_output": [3, 2, 1]}),
            "provider": "t", "tool_calls": []}

    result, _ = _run_coder(fake_reply)
    assert result.success is False
    assert "ran no tools" in (result.error or "")


def test_coder_snippet_without_tools_is_accepted():
    async def fake_reply(**kw):
        return {"text": json.dumps({"code": "print([3, 2, 1])",
                                    "rationale": "reversed"}),
                "provider": "t", "tool_calls": []}

    result, _ = _run_coder(fake_reply)
    assert result.success is True, result.error


def test_coder_output_carries_why_and_read_through():
    """The contract carries why/read alongside code, and they must survive
    dispatch untouched — downstream nodes decide from them."""
    async def fake_reply(**kw):
        return {"text": json.dumps({
            "code": "print([3, 2, 1])",
            "why": "reverse the input list and print it",
            "read": ["upstream findings (n:1)"],
            "rationale": "reversed"}),
            "provider": "t", "tool_calls": []}

    result, _ = _run_coder(fake_reply)
    assert result.success is True, result.error
    assert result.output["why"] == "reverse the input list and print it"
    assert result.output["read"] == ["upstream findings (n:1)"]


def test_submit_code_payload_wins_over_reply_text():
    """submit_code delivers code as structured args — captured verbatim and
    preferred over whatever the reply text claims."""
    async def fake_reply(**kw):
        on_outcome = kw.get("on_outcome")
        if on_outcome:
            on_outcome("submit_code",
                       {"code": "print([3, 2, 1])", "why": "reversed it",
                        "read": ["upstream:n:1"]},
                       True, json.dumps({"ok": True}), 0.0)
        return {"text": json.dumps({"description": "done, see submit_code"}),
                "provider": "t", "tool_calls": []}

    result, _ = _run_coder(fake_reply)
    assert result.success is True, result.error
    assert result.output["code"] == "print([3, 2, 1])"
    assert result.output["why"] == "reversed it"
    assert result.output["read"] == ["upstream:n:1"]
    # And the sandbox handoff extractor reads it straight back out.
    assert skills._coder_code_from_output(result.output) == "print([3, 2, 1])"


def test_coder_receipt_after_real_tools_is_accepted():
    async def fake_reply(**kw):
        on_outcome = kw.get("on_outcome")
        if on_outcome:
            on_outcome("create_file", {},
                       True, json.dumps({"ok": True}), 0.0)
        return {"text": json.dumps({
            "description": "Created reverse_array.py and ran the checks.",
            "printed_output": [3, 2, 1]}),
            "provider": "t", "tool_calls": []}

    result, _ = _run_coder(fake_reply)
    assert result.success is True, result.error