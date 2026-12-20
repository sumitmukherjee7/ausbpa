"""Simplified, J1V3-style comparison against a Deemed-to-Satisfy reference building.

NCC J1V3 compares the proposed building's annual greenhouse-gas emissions with those of a
reference building that just meets the DTS provisions (Specification 34). AusBPA's version
is deliberately simpler and only varies the *building fabric*:

- Same geometry, glazing areas, location, schedules and services as the proposed building.
- Roof at the J4D4(1) minimum Total R-Value; roof solar absorptance at the J4D4(2) limit
  (0.45) where it applies, otherwise as proposed. If the proposed roof colour is unknown,
  the reference's is left unknown too: both simulations use the same assumed value, so the
  guess cannot skew the comparison, and J4D4(2) is "not assessed" for both.
- Walls at the J4D6(4) minimum Total R-Value. The spec has one wall R-value for all
  facades, so the reference takes the highest per-facade requirement (a facade that is
  80% or more wall can need more than the others); the other facades are then slightly
  better than their minimum.
- Glazing U-value chosen so the combined wall-glazing Total System U-Value equals the
  J4D6(1) limit (U2.0) under Specification 37 Method 2, rounded *down* to 0.001 so
  rounding can never push it over the limit, and clamped to a realistic 0.8-7.0. When
  the clamp applies (very little glazing), the reference is better than U2.0; the
  comparison's note says so.
- Glazing SHGC as proposed, because solar admittance (J4D6(5)) is not modelled.

By construction the reference passes every check that compliance.py assesses
(``tests/unit/test_compliance.py`` verifies this over the benchmark buildings and random
ones).

Both buildings are all-electric, so the emissions ratio equals the electricity ratio; the
Specification 34 Table S34C3 state factor only scales the absolute numbers.
"""

from __future__ import annotations

import math

from pydantic import BaseModel

from .compliance import rules, wall_glazing_u, wall_r_required
from .locations import get_location
from .simulate import SimResult, simulate_many
from .spec import FACADES, BuildingSpec

GJ_PER_KWH = 0.0036
GLAZING_U_RANGE = (0.8, 7.0)


class ReferenceComparison(BaseModel):
    proposed_eui_kwh_m2: float
    reference_eui_kwh_m2: float
    difference_pct: float  # (proposed - reference) / reference
    proposed_ghg_kg: float | None
    reference_ghg_kg: float | None
    ghg_factor_kgco2e_per_gj: float | None
    proposed_within_reference: bool
    reference_envelope: dict[str, float | None]
    note: str


def reference_design(spec: BuildingSpec) -> tuple[BuildingSpec, list[str]]:
    """The DTS reference building, plus notes on any departure from the exact limits."""
    r = rules()
    zone = get_location(spec.location).ncc_zone
    env = spec.envelope
    notes: list[str] = []

    roof_r = float(r["roof_total_r_min"]["by_zone"][zone])
    absorb = r["roof_solar_absorptance_max"]
    if env.roof_solar_absorptance is None:
        roof_abs = None  # unknown in both buildings; both simulate with the same default
    elif zone in absorb["zones"]:
        roof_abs = float(absorb["value"])
    else:
        roof_abs = env.roof_solar_absorptance

    wall_r = max(wall_r_required(zone, wall_glazing_u(spec, (f,))[1]) for f in FACADES)

    gross = sum(spec.gross_wall_area_m2(f) for f in FACADES)
    glass = sum(spec.window_area_m2(f) for f in FACADES)
    if glass > 0:
        u_limit = float(r["wall_glazing_u_max"]["value"])
        solved = (u_limit * gross - (gross - glass) / wall_r) / glass
        glazing_u = min(max(solved, GLAZING_U_RANGE[0]), GLAZING_U_RANGE[1])
        glazing_u = math.floor(glazing_u * 1000) / 1000
        if solved > GLAZING_U_RANGE[1]:
            notes.append(f"With so little glazing, meeting U{u_limit:g} exactly would need "
                         f"glazing worse than U{GLAZING_U_RANGE[1]:g}; the reference uses "
                         f"U{GLAZING_U_RANGE[1]:g}, so its wall-glazing U-value is better "
                         "than the limit.")
        elif solved < GLAZING_U_RANGE[0]:
            notes.append(f"The reference needs glazing better than U{GLAZING_U_RANGE[0]:g} "
                         "to meet the wall-glazing limit; it uses "
                         f"U{GLAZING_U_RANGE[0]:g}.")
    else:
        glazing_u = env.glazing_u

    new_env = env.model_copy(update={"roof_r": roof_r, "roof_solar_absorptance": roof_abs,
                                     "wall_r": wall_r, "glazing_u": glazing_u})
    ref = spec.model_copy(update={"name": f"{spec.name}-reference", "envelope": new_env})
    return ref, notes


def reference_spec(spec: BuildingSpec) -> BuildingSpec:
    return reference_design(spec)[0]


def ghg_factor(spec: BuildingSpec) -> float | None:
    state = get_location(spec.location).state
    return rules()["ghg_factor_kgco2e_per_gj_electricity"]["by_state"][state]


def compare(spec: BuildingSpec, proposed: SimResult | None = None,
            reference: SimResult | None = None) -> ReferenceComparison:
    ref_spec, ref_notes = reference_design(spec)
    if proposed is None or reference is None:
        proposed, reference = simulate_many([spec, ref_spec])
    factor = ghg_factor(spec)

    def ghg(res: SimResult) -> float | None:
        if factor is None:
            return None
        return round(res.electricity_kwh.total * GJ_PER_KWH * factor, 1)

    diff = (proposed.eui_kwh_m2 - reference.eui_kwh_m2) / reference.eui_kwh_m2
    note = ("Simplified J1V3-style comparison: only the building fabric differs from the "
            "reference; services, schedules and glazing SHGC are as proposed.")
    if factor is None:
        note += " No Specification 34 emissions factor for the ACT; compared on electricity."
    if spec.envelope.roof_solar_absorptance is None:
        note += (" Roof colour not given: both buildings assume solar absorptance "
                 f"{spec.envelope.roof_absorptance:g}.")
    for extra in ref_notes:
        note += " " + extra
    return ReferenceComparison(
        proposed_eui_kwh_m2=proposed.eui_kwh_m2, reference_eui_kwh_m2=reference.eui_kwh_m2,
        difference_pct=round(100 * diff, 1) + 0.0,  # + 0.0 turns -0.0 into 0.0
        proposed_ghg_kg=ghg(proposed), reference_ghg_kg=ghg(reference),
        ghg_factor_kgco2e_per_gj=factor,
        proposed_within_reference=proposed.electricity_kwh.total
        <= reference.electricity_kwh.total,
        reference_envelope=ref_spec.envelope.model_dump(),
        note=note,
    )
