# Aria evaluation

Golden-set evaluation of the agent, matching the protocol in the research
report (§9). The scoring logic is pure and unit-tested
(`tests/test_eval_score.py`); the runner needs the services up.

## Layout

| File | Role |
|---|---|
| `score.py` | Pure scoring: `score_run` (one run) and `aggregate` (headline table). |
| `tasks.json` | The golden task set: id, query, expected skills, whether an artefact is expected. |
| `run_eval.py` | Live runner: POSTs each task to the agent, captures the run, scores it, prints the table. |

## Metrics

- **completion** - the run produced a non-empty final answer.
- **verified_artifact** - at least one artefact was produced by the renderer.
- **fabricated_file** - the answer claims a file that was never produced.
- **recovered** - a failed node was replaced by a recovery plan.
- **required_skills** - every skill the task requires actually ran.
- **failed_nodes** - nodes that ended failed.

## Run

```powershell
# services up (agent :8500, gateway :8109)
cd S9SharedCode/code
uv run python eval/run_eval.py            # all tasks
uv run python eval/run_eval.py --limit 3  # first three
```

The pure scoring is what CI can run without services:

```powershell
uv run python -m pytest tests/test_eval_score.py -q
```