"""Re-score stored benchmark runs offline, without calling any LLM.

Each record keeps the full transcript (request, tool results, final answers), so a change
to the reviewer or to the scoring can be applied to existing runs deterministically:

- the provenance review is recomputed with the current reviewer for the first and the last
  final answer (the repair round itself is *not* re-run: answers stay as generated);
- ``llm_calls`` is corrected to include requests the provider rejected (HTTP 400 on a
  tool call), which runs before reviewer v2 did not count;
- the task score is recomputed.

Records saved before transcripts were stored (the earliest dev runs) are left unchanged
and keep ``"reviewer": "v1"``.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..agent import reviewer
from ..agent.prompts import PROMPT_FACTS
from .generate import load
from .metrics import score
from .run import RUNS_DIR, read_runs

NUDGE_PREFIX = "Please call the final_answer tool now"


def _finals(transcript: list[dict]) -> list[tuple[dict, list]]:
    """Every answer in order, with the tool results available at that point: each
    final_answer call, and (as the agent loop does) plain text sent after the nudge."""
    out, results, nudged = [], [], False
    for m in transcript:
        role = m.get("role")
        if role == "tool":
            try:
                results.append(json.loads(m.get("content") or "{}"))
            except json.JSONDecodeError:
                results.append({})
        elif role == "user" and str(m.get("content", "")).startswith(NUDGE_PREFIX):
            nudged = True
        elif role == "assistant" and nudged and not m.get("tool_calls") \
                and str(m.get("content") or "").strip():
            out.append(({"status": "answered", "message": m["content"]}, list(results)))
        for tc in m.get("tool_calls") or []:
            if tc.get("function", {}).get("name") == "final_answer":
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                out.append((args, list(results)))
    return out


def rescore_record(rec: dict, task: dict) -> dict:
    res = rec["result"]
    transcript = res.get("transcript") or []
    if not transcript:
        rec.setdefault("reviewer", "v1")
        return rec
    check_fields = res["mode"] == "agent"
    tool_results = [json.loads(m["content"]) for m in transcript
                    if m.get("role") == "tool" and m.get("content")]
    finals = _finals(transcript)

    def verdict(answer: dict, results: list) -> reviewer.Review:
        return reviewer.review(answer, task["text"], results, facts=PROMPT_FACTS,
                               check_fields=check_fields)

    if res.get("answer"):
        last = verdict(res["answer"], tool_results)
        first = verdict(*finals[0]) if res.get("repaired") and finals else last
    else:
        first = last = reviewer.Review()
    res["unsupported_numbers_initial"] = first.unsupported
    res["unsupported_numbers_final"] = last.unsupported
    res["inconsistent_fields_initial"] = first.inconsistent
    res["inconsistent_fields_final"] = last.inconsistent
    if not rec.get("calls_include_rejections"):
        res["llm_calls"] = res["llm_calls"] + res.get("tool_rejections", 0)
        rec["calls_include_rejections"] = True
    rec["score"] = score(task, res)
    rec["reviewer"] = reviewer.REVIEWER_VERSION
    return rec


def rescore_all(runs_dir: Path = RUNS_DIR, log=print) -> None:
    tasks = {t["id"]: t for t in load()}
    for path in sorted(runs_dir.glob("*.jsonl")):
        recs = read_runs(path)
        before = sum(r["score"]["success"] for r in recs)
        recs = [rescore_record(r, tasks[r["id"]]) for r in recs]
        after = sum(r["score"]["success"] for r in recs)
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs),
                        encoding="utf-8")
        unsup = sum(len(r["result"]["unsupported_numbers_final"]) for r in recs)
        fields = sum(len(r["result"].get("inconsistent_fields_final", [])) for r in recs)
        log(f"{path.name}: {len(recs)} records, successes {before} -> {after}, "
            f"unsupported numbers {unsup}, field contradictions {fields}")
