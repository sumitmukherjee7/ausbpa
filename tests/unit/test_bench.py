"""Benchmark task file, text rendering and scoring (no simulation, no LLM)."""

from __future__ import annotations

import random

import pytest

from ausbpa.bench.generate import TASKS_PATH, load, render, sample_spec
from ausbpa.bench.metrics import aggregate, norm_clause, score, spec_matches
from ausbpa.spec import BuildingSpec


def result(status="answered", mode="agent", specs=None, **answer):
    return {"status": status, "mode": mode, "answer": answer, "specs": specs or [],
            "unsupported_numbers_initial": [], "unsupported_numbers_final": [],
            "llm_calls": 2, "prompt_tokens": 100, "completion_tokens": 10,
            "validation_errors": 0, "repaired": False}


@pytest.mark.skipif(not TASKS_PATH.exists(), reason="run `ausbpa bench generate` first")
def test_task_file_is_balanced_and_valid():
    tasks = load()
    assert len(tasks) == 30 and len({t["id"] for t in tasks}) == 30
    for split in ("dev", "test"):
        part = load(split=split)
        assert len(part) == 15
        assert {t["type"] for t in part} == {"energy", "compliance", "retrofit",
                                             "missing_info", "out_of_scope"}
    for t in tasks:
        if t["expected"]["status"] == "answered":
            BuildingSpec(**t["spec"])  # oracle specs are valid
    verdicts = [t["expected"]["ncc_fabric_compliant"] for t in tasks
                if t["type"] == "compliance"]
    assert 0 < sum(verdicts) < len(verdicts)  # both outcomes present
    best = {t["expected"]["best_retrofit"] for t in tasks if t["type"] == "retrofit"}
    assert len(best) >= 3  # the right retrofit is not always the same


def test_rendered_text_carries_every_input():
    spec = sample_spec(random.Random(1), "melbourne")
    for style in range(3):
        text = render(spec, style)
        assert "Melbourne" in text
        assert f"{spec['envelope']['roof_r']:g}" in text
        assert f"{spec['envelope']['glazing_shgc']:g}" in text
    missing = render(spec, 0, omit="glazing_u")
    assert "U-value" not in missing


def test_energy_scoring_uses_ten_percent_tolerance():
    task = {"type": "energy", "expected": {"status": "answered", "eui_kwh_m2": 100.0}}
    assert score(task, result(eui_kwh_m2=109))["success"]
    assert not score(task, result(eui_kwh_m2=111))["success"]
    assert not score(task, result(status="needs_clarification"))["success"]


def test_compliance_scoring_needs_verdict_and_exact_clauses():
    task = {"type": "compliance", "expected": {"status": "answered",
                                               "ncc_fabric_compliant": False,
                                               "failed_clauses": ["J4D4(1)", "J4D6(1)"]}}
    ok = result(ncc_fabric_compliant=False, failed_clauses=["J4D6(1)", "J4D4 (1)"])
    assert score(task, ok)["success"]
    partial = result(ncc_fabric_compliant=False, failed_clauses=["J4D4(1)"])
    s = score(task, partial)
    assert s["verdict_ok"] and not s["success"]
    assert norm_clause("NCC J4D4 (1)") == "J4D4(1)"


def test_declining_tasks_and_retrofit_near_ties():
    oos = {"type": "out_of_scope", "expected": {"status": "out_of_scope"}}
    assert score(oos, result(status="out_of_scope"))["success"]
    assert not score(oos, result(eui_kwh_m2=80))["success"]
    retro = {"type": "retrofit", "expected": {"status": "answered", "best_retrofit": "a",
                                              "acceptable": ["a", "b"]}}
    assert score(retro, result(best_retrofit="b"))["success"]
    assert not score(retro, result(best_retrofit="c"))["success"]


def test_spec_extraction_check_fills_defaults():
    raw = {"location": "sydney", "storeys": 2, "length_m": 30, "width_m": 20,
           "wwr": {"north": 0.4, "east": 0.3, "south": 0.2, "west": 0.3},
           "envelope": {"roof_r": 3.2, "wall_r": 1.4, "glazing_u": 4.0, "glazing_shgc": 0.45}}
    submitted = BuildingSpec(**{**raw, "name": "anything"}).model_dump(mode="json")
    assert spec_matches(raw, submitted)
    submitted["wwr"]["north"] = 0.5
    assert not spec_matches(raw, submitted)


def test_aggregate_reports_success_by_type():
    recs = [{"type": "energy", "result": result(),
             "score": {"success": True, "status_ok": True, "ape": 0.01,
                       "unsupported_initial": 0, "unsupported_final": 0}},
            {"type": "out_of_scope", "result": result(status="answered"),
             "score": {"success": False, "status_ok": False,
                       "unsupported_initial": 2, "unsupported_final": 1}}]
    agg = aggregate(recs)
    assert agg["success"] == 0.5 and agg["by_type"] == {"energy": 1.0, "out_of_scope": 0.0}
    assert agg["unsupported_per_answer_final"] == 0.5
