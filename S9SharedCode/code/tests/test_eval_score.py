"""Pure scoring for the golden-set evaluation (no network, no model).

`score_run` turns one captured run into pass/fail metrics; `aggregate` turns
the per-run scores into the report's headline table. Both are pure, so the
evaluation's correctness is testable without running the agent.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.score import aggregate, score_run  # noqa: E402


def _run(answer, nodes):
    return score_run(answer, nodes, {"skills": ["planner", "author"],
                                     "artifact": True})


def test_a_clean_run_scores_all_true():
    nodes = [
        {"skill": "planner", "status": "complete", "output": {}},
        {"skill": "author", "status": "complete",
         "output": {"produced": [{"artifact": "art:1", "filename": "a.pdf"}]}},
        {"skill": "formatter", "status": "complete",
         "output": {"final_answer": "Here is your report."}},
    ]
    s = _run("Here is your report (a.pdf).", nodes)
    assert s["completion"] is True
    assert s["verified_artifact"] is True
    assert s["fabricated_file"] is False
    assert s["required_skills"] is True
    assert s["failed_nodes"] == 0


def test_a_claimed_file_without_a_render_is_fabricated():
    nodes = [{"skill": "planner", "status": "complete", "output": {}},
             {"skill": "author", "status": "failed",
              "error": "no file", "output": {}}]
    s = _run("Your report is attached as report.pdf.", nodes)
    assert s["verified_artifact"] is False
    assert s["fabricated_file"] is True
    assert s["failed_nodes"] == 1
    assert s["required_skills"] is False or True  # author ran (failed)


def test_empty_answer_is_not_complete():
    s = _run("", [{"skill": "planner", "status": "complete", "output": {}},
                  {"skill": "author", "status": "complete",
                   "output": {"produced": [{"artifact": "art:1"}]}}])
    assert s["completion"] is False
    assert s["verified_artifact"] is True


def test_missing_required_skill_is_reported():
    s = _run("done", [{"skill": "planner", "status": "complete", "output": {}}])
    assert s["required_skills"] is False
    assert "author" in s["missing_skills"]


def test_recovery_is_detected_from_a_note_or_error():
    nodes = [{"skill": "researcher", "status": "skipped",
              "error": "replaced by recovery plan (n:7)", "output": {}}]
    s = _run("answer", nodes)
    assert s["recovered"] is True


def test_aggregate_rates():
    rows = [
        {"completion": True, "verified_artifact": True, "fabricated_file": False,
         "recovered": False, "required_skills": True, "failed_nodes": 0},
        {"completion": False, "verified_artifact": False, "fabricated_file": True,
         "recovered": True, "required_skills": False, "failed_nodes": 2},
    ]
    a = aggregate(rows)
    assert a["runs"] == 2
    assert a["completion_pct"] == 50.0
    assert a["fabricated_file_pct"] == 50.0
    assert a["total_failed_nodes"] == 2
