"""The agent's tools: JSON schemas for the LLM and the Python that executes them.

There are deliberately few tools, because free-tier quotas count requests:
- ``assess_building``: validate a building spec and run the requested analyses in one call
  (validation errors are returned to the model so it can repair the spec);
- ``ask_user``: ask for missing or contradictory information instead of guessing;
- ``final_answer``: the structured answer that ends the episode.
The LLM never computes results itself: every number it sees comes from these tools.
"""

from __future__ import annotations

import copy
from typing import Any

from pydantic import BaseModel, ValidationError

from ..assessment import assess
from ..compliance import check_compliance
from ..retrofit import MEASURES
from ..spec import BuildingSpec

ANALYSES = ("energy", "ncc_compliance", "reference", "retrofits")
STATUSES = ("answered", "needs_clarification", "out_of_scope")


# ----------------------------------------------------------------------------- schemas
def inline_schema(schema: dict) -> dict:
    """Resolve $ref/$defs and drop 'title' keys: some OpenAI-compatible endpoints accept
    only a self-contained subset of JSON Schema."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                target = defs[node["$ref"].split("/")[-1]]
                merged = {**walk(copy.deepcopy(target)),
                          **{k: walk(v) for k, v in node.items() if k != "$ref"}}
                return merged
            return {k: walk(v) for k, v in node.items() if k not in ("title", "$defs")}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def spec_schema() -> dict:
    return inline_schema(BuildingSpec.model_json_schema())


def _fn(name: str, description: str, parameters: dict) -> dict:
    return {"type": "function",
            "function": {"name": name, "description": description, "parameters": parameters}}


ASSESS_TOOL = _fn(
    "assess_building",
    "Validate a building spec and run the requested analyses with EnergyPlus and the NCC "
    "rules. Returns results, or validation errors to fix. 'energy': annual simulation; "
    "'ncc_compliance': NCC 2022 Part J4 fabric checks (no simulation); 'reference': "
    "comparison with a Deemed-to-Satisfy reference building; 'retrofits': ranked savings "
    "of standard retrofit measures.",
    {"type": "object",
     "properties": {
         "spec": spec_schema(),
         "analyses": {"type": "array", "items": {"type": "string", "enum": list(ANALYSES)},
                      "description": "Analyses to run; request only what the question needs"},
     },
     "required": ["spec", "analyses"]},
)

ASK_TOOL = _fn(
    "ask_user",
    "Ask the user one question when a required input is missing or contradictory.",
    {"type": "object",
     "properties": {"question": {"type": "string", "description": "The question to ask"}},
     "required": ["question"]},
)

FINAL_TOOL = _fn(
    "final_answer",
    "Give the final answer to the user and end the task.",
    {"type": "object",
     "properties": {
         "status": {"type": "string", "enum": list(STATUSES),
                    "description": "answered; needs_clarification (required information is "
                                   "missing or contradictory); out_of_scope"},
         "message": {"type": "string",
                     "description": "The answer for the user in plain language. Cite NCC "
                                    "clause IDs and state any default assumptions used."},
         # optional fields accept null: Groq validates arguments server-side and rejects
         # the whole request if a model sends null for a field typed "number"
         "eui_kwh_m2": {"type": ["number", "null"],
                        "description": "Annual energy use intensity in kWh/m2, if asked"},
         "ncc_fabric_compliant": {"type": ["boolean", "null"],
                                  "description": "Whether every assessed NCC fabric check "
                                                 "passes, if asked"},
         "failed_clauses": {"type": ["array", "null"], "items": {"type": "string"},
                            "description": "Clause IDs of failed checks, e.g. 'J4D4(1)'"},
         "best_retrofit": {"type": ["string", "null"], "enum": [*MEASURES, None],
                           "description": "The single measure with the largest energy "
                                          "saving, if asked"},
     },
     "required": ["status", "message"]},
)

AGENT_TOOLS = [ASSESS_TOOL, ASK_TOOL, FINAL_TOOL]
LLM_ONLY_TOOLS = [FINAL_TOOL]


# ----------------------------------------------------------------------------- execution
def defaults_used(raw: dict, model: type[BaseModel] = BuildingSpec, prefix: str = "") -> dict:
    """Fields the caller left out, so the model's default value was used."""
    used: dict[str, Any] = {}
    for name, info in model.model_fields.items():
        sub = info.annotation if isinstance(info.annotation, type) else None
        nested = sub is not None and issubclass(sub, BaseModel)
        if name not in raw:
            if nested:
                used.update(defaults_used({}, sub, f"{prefix}{name}."))
            elif not info.is_required():
                used[f"{prefix}{name}"] = info.get_default(call_default_factory=True)
        elif nested and isinstance(raw[name], dict):
            used.update(defaults_used(raw[name], sub, f"{prefix}{name}."))
    return used


def _r(x: float, nd: int = 1) -> float:
    return round(float(x), nd)


class ToolSession:
    """Holds the specs an agent has submitted and everything the tools have returned."""

    def __init__(self, workers: int = 2):
        self.workers = workers
        self.specs: list[BuildingSpec] = []
        self.results: list[dict] = []  # every tool result, for the provenance reviewer
        self.validation_errors = 0
        self.calls: list[dict] = []

    def assess_building(self, args: dict) -> dict:
        raw = args.get("spec")
        analyses = [a for a in (args.get("analyses") or []) if a in ANALYSES]
        analyses = analyses or ["energy", "ncc_compliance"]
        if not isinstance(raw, dict):
            self.validation_errors += 1
            return {"ok": False, "errors": [{"field": "spec", "problem": "must be an object"}]}
        try:
            spec = BuildingSpec(**raw)
        except ValidationError as exc:
            self.validation_errors += 1
            return {"ok": False, "errors": [
                {"field": ".".join(str(p) for p in e["loc"]) or "spec", "problem": e["msg"],
                 "input": e.get("input") if not isinstance(e.get("input"), dict) else "..."}
                for e in exc.errors()]}

        self.specs.append(spec)
        out: dict[str, Any] = {"ok": True, "spec_id": f"S{len(self.specs)}",
                               "defaults_used": defaults_used(raw)}
        if "ncc_compliance" in analyses:
            c = check_compliance(spec)
            out["ncc_compliance"] = {
                "climate_zone": c.ncc_zone, "overall": c.overall,
                "checks": [{"clause": k.clause, "title": k.title, "status": k.status,
                            "required": k.required, "actual": k.actual,
                            **({"note": k.note} if k.note else {})} for k in c.checks],
                "not_assessed": [n["clause"] for n in c.not_assessed],
            }
        if any(a in analyses for a in ("energy", "reference", "retrofits")):
            a = assess(spec, with_reference="reference" in analyses,
                       with_retrofits="retrofits" in analyses, workers=self.workers)
            sim, area = a.simulation, a.simulation.floor_area_m2
            e = sim.electricity_kwh
            out["energy"] = {
                "city": a.city, "climate_zone": a.ncc_zone, "floor_area_m2": _r(area, 0),
                "eui_kwh_m2": _r(sim.eui_kwh_m2),
                "annual_electricity_kwh": _r(e.total, 0),
                "end_uses_kwh_m2": {k: _r(getattr(e, k) / area)
                                    for k in ("heating", "cooling", "lighting", "equipment")},
                "heating_load_kwh_m2": _r(sim.heating_load_kwh_m2),
                "cooling_load_kwh_m2": _r(sim.cooling_load_kwh_m2),
                "peak_demand_kw": _r(sim.peak_electricity_kw),
                "peak_demand_w_m2": _r(sim.peak_w_m2),
            }
            if a.reference:
                r = a.reference
                out["reference"] = {
                    "proposed_eui_kwh_m2": _r(r.proposed_eui_kwh_m2),
                    "reference_eui_kwh_m2": _r(r.reference_eui_kwh_m2),
                    "difference_pct": r.difference_pct,
                    "proposed_uses_no_more_energy": r.proposed_within_reference,
                    "proposed_ghg_t_co2e": (None if r.proposed_ghg_kg is None
                                            else _r(r.proposed_ghg_kg / 1000)),
                    "reference_ghg_t_co2e": (None if r.reference_ghg_kg is None
                                             else _r(r.reference_ghg_kg / 1000)),
                    "reference_fabric": {k: r.reference_envelope[k]
                                         for k in ("roof_r", "wall_r", "glazing_u")},
                    "note": r.note,
                }
            if a.retrofits is not None:
                out["retrofits"] = [
                    {"rank": i, "measure": m.key, "description": m.description,
                     "new_eui_kwh_m2": _r(m.eui_kwh_m2), "saving_kwh": _r(m.saving_kwh, 0),
                     "saving_pct": m.saving_pct}
                    for i, m in enumerate(a.retrofits, start=1)]
        return out

    def record(self, name: str, args: dict, result: dict) -> None:
        self.results.append(result)
        self.calls.append({"tool": name, "ok": bool(result.get("ok", True)),
                           "analyses": args.get("analyses") if name == "assess_building"
                           else None})
