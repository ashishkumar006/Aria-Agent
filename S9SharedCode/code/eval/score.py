"""Golden-set evaluation for the Aria agent (the paper's §9 protocol).

Two halves, deliberately separate:

* `score_run` / `aggregate` are PURE: they take a captured run (the final
  answer plus the per-node records) and the task's expectations and return
  pass/fail metrics. No network, no model - so they are unit-tested with
  synthetic runs and cannot flake.
* `run_eval.py` is the live half: it POSTs each task to a running agent,
  captures the run, and feeds it to the pure scorer.

Metrics (matching the protocol in the research report):
  completion          the run produced a non-empty final answer
  verified_artifact   the run produced at least one artefact from the renderer
  fabricated_file     the answer claims a file that was never produced
  recovered           a failed node was replaced by a recovery plan
  required_skills     every skill the task requires actually ran
  failed_nodes        count of nodes that ended failed
"""

from __future__ import annotations


def _nodes_by_skill(nodes):
    out: dict[str, list[dict]] = {}
    for n in nodes or []:
        out.setdefault(str(n.get("skill") or ""), []).append(n)
    return out


def _produced(nodes):
    """Artefacts the renderer actually produced (authoritative, not claimed)."""
    got = []
    for n in nodes or []:
        o = n.get("output") or {}
        for p in (o.get("produced") or []):
            if isinstance(p, dict) and p.get("artifact"):
                got.append(p["artifact"])
    return got


def _claimed_file(answer):
    """Whether the answer claims a concrete file was delivered."""
    a = (answer or "").lower()
    return any(k in a for k in (".pdf", ".pptx", ".docx", ".xlsx",
                               "download", "attached", "sent to"))


def score_run(answer, nodes, expected=None):
    """Score one captured run against a task's expectations."""
    expected = expected or {}
    nodes = nodes or []
    failed = [n for n in nodes
              if str(n.get("status") or "") in ("failed",)]
    skills = {str(n.get("skill") or "") for n in nodes}
    produced = _produced(nodes)
    claimed = _claimed_file(answer)
    fabricated = bool(claimed and not produced and expected.get("artifact"))
    recovered = any(
        "recovery" in str((n.get("error") or "") + (n.get("note") or "")).lower()
        or str(n.get("recovered")) == "True"
        for n in nodes)
    required = set(expected.get("skills") or [])
    return {
        "completion": bool((answer or "").strip()),
        "verified_artifact": bool(produced),
        "fabricated_file": fabricated,
        "recovered": recovered,
        "required_skills": required <= skills,
        "missing_skills": sorted(required - skills),
        "failed_nodes": len(failed),
        "artifacts": len(produced),
    }


def aggregate(rows):
    """Turn per-run scores into the report's headline table."""
    n = len(rows) or 1
    def rate(key):
        return round(100.0 * sum(1 for r in rows if r.get(key)) / n, 1)
    return {
        "runs": len(rows),
        "completion_pct": rate("completion"),
        "verified_artifact_pct": rate("verified_artifact"),
        "fabricated_file_pct": rate("fabricated_file"),
        "recovered_pct": rate("recovered"),
        "required_skills_pct": rate("required_skills"),
        "total_failed_nodes": sum(int(r.get("failed_nodes") or 0) for r in rows),
    }