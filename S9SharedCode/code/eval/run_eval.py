"""Live golden-set runner. Needs the agent (:8500) and gateway (:8109) up.

    uv run python eval/run_eval.py [--limit N] [--json out.json]

For each task in tasks.json: POST /api/chat, capture the answer and every
node's status/output, score it with score.score_run, then print the
aggregate table. Pure scoring lives in score.py and is unit-tested.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
CODE_ROOT = HERE.parent
sys.path.insert(0, str(CODE_ROOT))

from eval.score import aggregate, score_run  # noqa: E402

BASE = "http://127.0.0.1:8500"


def _token() -> str:
    return (CODE_ROOT / "state" / "agent.token").read_text(encoding="utf-8").strip()


def _run(query: str, cid: str, headers: dict) -> dict:
    answer, sid, logs = "", "", []
    with httpx.Client(timeout=600.0, headers=headers) as c:
        with c.stream("POST", BASE + "/api/chat",
                      json={"query": query, "conversation_id": cid}) as r:
            if r.status_code != 200:
                return {"answer": "", "sid": "", "error": f"HTTP {r.status_code}"}
            for raw in r.iter_lines():
                if not raw or not raw.startswith("data:"):
                    continue
                try:
                    fr = json.loads(raw[5:].strip())
                except Exception:
                    continue
                t = fr.get("type")
                if t == "log":
                    logs.append(str(fr.get("text", "")))
                elif t == "done":
                    answer = str(fr.get("answer") or answer)
                    sid = str(fr.get("session_id") or sid)
                elif t == "error":
                    answer = answer or f"(error) {fr.get('text')}"
    return {"answer": answer, "sid": sid, "logs": logs}


def _nodes(sid: str, headers: dict) -> list[dict]:
    out = []
    if not sid:
        return out
    g = httpx.get(f"{BASE}/api/sessions/{sid}/graph?light=true",
                  headers=headers, timeout=20).json()
    for n in (g.get("nodes") or []):
        nid = n.get("id") or n.get("node_id")
        d = httpx.get(f"{BASE}/api/sessions/{sid}/nodes/{nid}",
                      headers=headers, timeout=20).json()
        res = d.get("result") or {}
        out.append({"skill": d.get("skill"), "status": d.get("status"),
                    "error": res.get("error") or "",
                    "output": res.get("output") or {}})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    headers = {"X-Aria-Token": _token(), "Content-Type": "application/json"}
    tasks = json.loads((HERE / "tasks.json").read_text(encoding="utf-8"))
    if args.limit:
        tasks = tasks[: args.limit]

    rows, detail = [], []
    for t in tasks:
        t0 = time.time()
        r = _run(t["query"], f"eval-{t['id']}-{int(time.time())}", headers)
        nodes = _nodes(r.get("sid", ""), headers)
        s = score_run(r["answer"], nodes, t)
        s.update(id=t["id"], seconds=round(time.time() - t0, 1),
                 answer=(r["answer"] or "")[:300])
        rows.append(s)
        detail.append(s)
        print(f"[{t['id']}] {s['seconds']}s completion={s['completion']} "
              f"artifact={s['verified_artifact']} fabricated={s['fabricated_file']} "
              f"recovered={s['recovered']} failed={s['failed_nodes']} "
              f"missing={s['missing_skills']}", flush=True)

    print("\n== aggregate ==")
    agg = aggregate(rows)
    for k, v in agg.items():
        print(f"  {k}: {v}")
    if args.json:
        Path(args.json).write_text(
            json.dumps({"aggregate": agg, "runs": detail}, indent=2),
            encoding="utf-8")
    return 0 if all(r["completion"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())