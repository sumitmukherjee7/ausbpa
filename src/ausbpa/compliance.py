"""Deterministic NCC 2022 Section J building-fabric checks (a subset of Part J4).

Checks for a Class 5 building:
- J4D4(1) roof/ceiling Total R-Value by climate zone
- J4D4(2) roof solar absorptance (climate zones 1-7)
- J4D6(1) wall-glazing Total System U-Value, via Specification 37 Method 1 (per aspect)
          or Method 2 (all aspects together); either method satisfies the clause
- J4D6(4) wall component Total R-Value, per aspect

The wall U-value is 1 / Total R-Value (S37C3(2)); the wall-glazing U-value is the
area-weighted average of wall and glazing U-values (S37C3(3)). Thresholds and clause IDs
come from rules/ncc2022_j4.yaml.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

from .locations import get_location
from .spec import FACADES, BuildingSpec

RULES_PATH = Path(__file__).parent / "rules" / "ncc2022_j4.yaml"
Status = Literal["pass", "fail", "not_applicable", "not_assessed"]


@lru_cache(maxsize=1)
def rules() -> dict:
    return yaml.safe_load(RULES_PATH.read_text())


class Check(BaseModel):
    clause: str
    title: str
    status: Status
    required: str
    actual: str
    note: str = ""


class ComplianceReport(BaseModel):
    ncc_version: str
    ncc_zone: int
    overall: Literal["pass", "fail"]
    checks: list[Check]
    not_assessed: list[dict[str, str]]

    def failed(self) -> list[Check]:
        return [c for c in self.checks if c.status == "fail"]


def _pass(ok: bool) -> Status:
    return "pass" if ok else "fail"


def wall_glazing_u(spec: BuildingSpec, facades=FACADES) -> tuple[float, float]:
    """Area-weighted Total System U-Value and opaque-wall fraction over the given aspects."""
    u_wall = 1.0 / spec.envelope.wall_r
    gross = sum(spec.gross_wall_area_m2(f) for f in facades)
    glass = sum(spec.window_area_m2(f) for f in facades)
    wall = gross - glass
    u = (wall * u_wall + glass * spec.envelope.glazing_u) / gross
    return u, wall / gross


def wall_r_required(zone: int, wall_fraction: float) -> float:
    rule = rules()["wall_component_r_min"]
    if wall_fraction < rule["wall_fraction_threshold"]:
        return float(rule["below_threshold"])
    return float(rule["at_or_above_threshold_by_zone"][zone])


def check_compliance(spec: BuildingSpec) -> ComplianceReport:
    r = rules()
    zone = get_location(spec.location).ncc_zone
    env = spec.envelope
    checks: list[Check] = []

    roof = r["roof_total_r_min"]
    roof_min = float(roof["by_zone"][zone])
    checks.append(Check(
        clause=roof["clause"], title=roof["title"], status=_pass(env.roof_r >= roof_min),
        required=f">= R{roof_min} (heat flow {roof['heat_flow'][zone]}, climate zone {zone})",
        actual=f"R{env.roof_r:g}"))

    absr = r["roof_solar_absorptance_max"]
    note = ""
    if zone not in absr["zones"]:
        status, required = "not_applicable", f"no limit in climate zone {zone}"
    else:
        required = f"<= {absr['value']}"
        if env.roof_solar_absorptance is None:
            status, note = "not_assessed", "roof colour not given"
        else:
            status = _pass(env.roof_solar_absorptance <= absr["value"])
    actual = ("not given" if env.roof_solar_absorptance is None
              else f"{env.roof_solar_absorptance:g}")
    checks.append(Check(clause=absr["clause"], title=absr["title"], status=status,
                        required=required, actual=actual, note=note))

    ug = r["wall_glazing_u_max"]
    limit = float(ug["value"])
    per_aspect = {f: wall_glazing_u(spec, (f,))[0] for f in FACADES}
    method_1 = all(u <= limit for u in per_aspect.values())
    u_all, _ = wall_glazing_u(spec)
    method_2 = u_all <= limit
    aspects = ", ".join(f"{f} U{u:.2f}" for f, u in per_aspect.items())
    if method_1:
        how = f"meets {ug['method_1_clause']} Method 1 (every aspect)"
    elif method_2:
        how = f"meets {ug['method_2_clause']} Method 2 (aspects combined) only"
    else:
        how = "fails both Method 1 and Method 2"
    checks.append(Check(
        clause=ug["clause"], title=ug["title"], status=_pass(method_1 or method_2),
        required=f"<= U{limit}", actual=f"U{u_all:.2f} all aspects; {aspects}", note=how))

    wr = r["wall_component_r_min"]
    shortfalls = []
    details = []
    for f in FACADES:
        _, frac = wall_glazing_u(spec, (f,))
        need = wall_r_required(zone, frac)
        details.append(f"{f} wall {frac:.0%} of facade needs R{need}")
        if env.wall_r < need:
            shortfalls.append(f)
    checks.append(Check(
        clause=wr["clause"], title=wr["title"], status=_pass(not shortfalls),
        required="; ".join(details), actual=f"R{env.wall_r:g}",
        note=f"short on: {', '.join(shortfalls)}" if shortfalls else ""))

    overall = "fail" if any(c.status == "fail" for c in checks) else "pass"
    return ComplianceReport(ncc_version=r["ncc_version"], ncc_zone=zone, overall=overall,
                            checks=checks, not_assessed=r["not_assessed"])
