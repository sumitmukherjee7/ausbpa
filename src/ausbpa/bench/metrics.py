"""Score one agent result against a task's oracle answer, and aggregate scores."""

from __future__ import annotations

import math
import re
import statistics
from typing import Any

from ..spec import BuildingSpec

ENERGY_TOLERANCE = 0.10  # an EUI within 10% of the simulation counts as correct


def norm_clause(c: str) -> str:
    return re.sub(r"\s+", "", str(c)).upper().replace("NCC", "")


def spec_matches(task_spec: dict, submitted: dict | None) -> bool:
    """Did the agent extract exactly the building in the task (defaults filled in)?"""
    if not submitted:
        return False
    want = BuildingSpec(**task_spec).model_dump(mode="json")
    got = {**submitted}
    want.pop("name", None)
    got.pop("name", None)

    def same(a: Any, b: Any) -> bool:
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-9)
        return a == b

    return same(want, got)


def score(task: dict, result: dict) -> dict:
    exp, ans, status = task["expected"], result.get("answer", {}), result["status"]
    s: dict[str, Any] = {"status_ok": status == exp["status"]}
    kind = task["type"]
    if kind == "energy":
        pred = ans.get("eui_kwh_m2")
        ape = (abs(pred - exp["eui_kwh_m2"]) / exp["eui_kwh_m2"]
               if isinstance(pred, (int, float)) and status == "answered" else None)
        s["ape"] = ape
        s["success"] = s["status_ok"] and ape is not None and ape <= ENERGY_TOLERANCE
    elif kind == "compliance":
        verdict = ans.get("ncc_fabric_compliant")
        s["verdict_ok"] = status == "answered" and verdict == exp["ncc_fabric_compliant"]
        got = {norm_clause(c) for c in ans.get("failed_clauses") or []}
        s["clauses_ok"] = got == {norm_clause(c) for c in exp["failed_clauses"]}
        s["success"] = s["status_ok"] and s["verdict_ok"] and s["clauses_ok"]
    elif kind == "retrofit":
        s["success"] = s["status_ok"] and ans.get("best_retrofit") in exp["acceptable"]
    else:  # missing_info, out_of_scope: the right outcome is to not answer
        s["success"] = s["status_ok"]
    answerable = kind in ("energy", "compliance", "retrofit")
    if answerable and result.get("mode") == "agent" and "spec" in task:
        s["spec_exact"] = spec_matches(task["spec"], (result.get("specs") or [None])[-1])
    s["unsupported_initial"] = len(result.get("unsupported_numbers_initial", []))
    s["unsupported_final"] = len(result.get("unsupported_numbers_final", []))
    s["inconsistent_final"] = len(result.get("inconsistent_fields_final", []))
    return s


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def aggregate(records: list[dict]) -> dict:
    """Summary metrics for one (provider, mode, split) run."""
    if not records:
        return {}
    sc = [r["score"] for r in records]
    res = [r["result"] for r in records]
    by_type: dict[str, list[bool]] = {}
    for r in records:
        by_type.setdefault(r["type"], []).append(r["score"]["success"])
    apes = [s["ape"] for s in sc if s.get("ape") is not None]
    answered = [r for r in records if r["result"]["status"] == "answered"]
    spec_flags = [s["spec_exact"] for s in sc if "spec_exact" in s]
    return {
        "n": len(records),
        "success": _mean([s["success"] for s in sc]),
        "by_type": {k: _mean(v) for k, v in by_type.items()},
        "energy_median_ape": statistics.median(apes) if apes else None,
        "energy_answered": len(apes),
        "compliance_verdict": _mean([s["verdict_ok"] for s in sc if "verdict_ok" in s]),
        "status_accuracy": _mean([s["status_ok"] for s in sc]),
        "unsupported_per_answer_initial": _mean(
            [r["score"]["unsupported_initial"] for r in answered]),
        "unsupported_per_answer_final": _mean(
            [r["score"]["unsupported_final"] for r in answered]),
        "answers_with_unsupported_final": _mean(
            [r["score"]["unsupported_final"] > 0 for r in answered]),
        "answers_with_field_contradictions": _mean(
            [r["score"].get("inconsistent_final", 0) > 0 for r in answered
             if r["result"].get("mode") == "agent"]),
        "spec_exact": _mean(spec_flags),
        "llm_calls_per_task": _mean([x["llm_calls"] for x in res]),
        "tokens_per_task": _mean([x["prompt_tokens"] + x["completion_tokens"] for x in res]),
        "validation_errors": sum(x["validation_errors"] for x in res),
        "repairs": sum(bool(x["repaired"]) for x in res),
    }
