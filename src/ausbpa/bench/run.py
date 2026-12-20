"""Run the agent (or the LLM-only baseline) over a benchmark split.

Results are appended task by task to results/runs/<provider>_<mode>_<split>.jsonl, so an
interrupted run (e.g. a free-tier quota running out) resumes where it stopped. Failed
tasks are not written, so they are retried next time. LLM replies are cached, so a
re-run of finished tasks costs no quota.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from ..agent import run as run_agent
from ..agent.reviewer import REVIEWER_VERSION
from ..llm import LLM
from .generate import REPO_ROOT, load
from .metrics import score

RUNS_DIR = REPO_ROOT / "results" / "runs"


def run_path(provider: str, mode: str, split: str) -> Path:
    return RUNS_DIR / f"{provider}_{mode}_{split}.jsonl"


def read_runs(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def run_benchmark(provider: str, mode: str, split: str, model: str | None = None,
                  task_ids: list[str] | None = None, workers: int = 2,
                  log=print) -> Path:
    path = run_path(provider, mode, split)
    path.parent.mkdir(parents=True, exist_ok=True)
    done = {r["id"] for r in read_runs(path)}
    tasks = [t for t in load(split=split) if not task_ids or t["id"] in task_ids]
    llm = LLM(provider, model)
    for t in tasks:
        if t["id"] in done:
            continue
        start = time.monotonic()
        result = run_agent(t["text"], llm, mode=mode, ask_user=None, workers=workers)
        if result.status == "error":
            log(f"{t['id']}: stopped, {result.error}")
            break
        rec = {"id": t["id"], "type": t["type"], "split": t["split"], "provider": provider,
               "model": llm.model, "mode": mode, "result": result.model_dump(),
               "score": score(t, result.model_dump()), "reviewer": REVIEWER_VERSION,
               "calls_include_rejections": True,
               "seconds": round(time.monotonic() - start, 1)}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log(f"{t['id']} {t['type']:12s} {result.status:19s} "
            f"{'OK ' if rec['score']['success'] else 'MISS'} calls={result.llm_calls} "
            f"{rec['seconds']}s")
    return path
