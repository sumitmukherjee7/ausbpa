"""Simulate a fixed menu of retrofit measures and rank them by annual electricity saved.

Each measure is applied on its own to the proposed building (no combinations), and only if
it would actually improve on the current value. Costs are out of scope for v1, so measures
are ranked purely by simulated energy savings.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel

from .simulate import SimResult, simulate_many
from .spec import BuildingSpec

# Two measures whose savings are this close count as tied for "largest saving": used both by
# the benchmark's scoring and by the agent's reviewer, so they agree.
NEAR_TIE = 0.95  # a saving of at least 95% of the best saving


class Measure(BaseModel):
    key: str
    description: str


class RetrofitResult(BaseModel):
    key: str
    description: str
    eui_kwh_m2: float
    saving_kwh: float
    saving_pct: float


def _env(spec: BuildingSpec, **changes) -> BuildingSpec:
    return spec.model_copy(update={"envelope": spec.envelope.model_copy(update=changes)})


def _sys(spec: BuildingSpec, **changes) -> BuildingSpec:
    return spec.model_copy(update={"systems": spec.systems.model_copy(update=changes)})


# key -> (description, applies?, transform)
MEASURES: dict[str, tuple[str, Callable[[BuildingSpec], bool],
                          Callable[[BuildingSpec], BuildingSpec]]] = {
    "roof_insulation": (
        "Add roof insulation (+R2.0)",
        lambda s: s.envelope.roof_r <= 8.0,
        lambda s: _env(s, roof_r=round(s.envelope.roof_r + 2.0, 2))),
    "wall_insulation": (
        "Add wall insulation (+R1.5)",
        lambda s: s.envelope.wall_r <= 6.5,
        lambda s: _env(s, wall_r=round(s.envelope.wall_r + 1.5, 2))),
    "high_performance_glazing": (
        "High-performance double glazing (U1.8, SHGC 0.30)",
        lambda s: s.envelope.glazing_u > 1.8 or s.envelope.glazing_shgc > 0.30,
        lambda s: _env(s, glazing_u=min(s.envelope.glazing_u, 1.8),
                       glazing_shgc=min(s.envelope.glazing_shgc, 0.30))),
    "cool_roof": (
        "Cool roof coating (solar absorptance 0.30)",
        lambda s: s.envelope.roof_absorptance > 0.30,
        lambda s: _env(s, roof_solar_absorptance=0.30)),
    "led_lighting": (
        "LED lighting upgrade (4.5 W/m2)",
        lambda s: s.systems.lighting_w_m2 > 4.5,
        lambda s: _sys(s, lighting_w_m2=4.5)),
    "efficient_hvac": (
        "High-efficiency heat pump / chiller (COP 4.5 heating and cooling)",
        lambda s: s.systems.heating_cop < 4.5 or s.systems.cooling_cop < 4.5,
        lambda s: _sys(s, heating_cop=max(s.systems.heating_cop, 4.5),
                       cooling_cop=max(s.systems.cooling_cop, 4.5))),
}


def applicable_measures(spec: BuildingSpec) -> list[Measure]:
    return [Measure(key=k, description=d) for k, (d, ok, _) in MEASURES.items() if ok(spec)]


def rank(measures: list[Measure], baseline: SimResult,
         variant_results: list[SimResult]) -> list[RetrofitResult]:
    """Savings of each measure relative to the baseline, largest saving first."""
    base_kwh = baseline.electricity_kwh.total
    ranked = [
        RetrofitResult(
            key=m.key, description=m.description, eui_kwh_m2=r.eui_kwh_m2,
            # "+ 0.0" turns a rounded -0.0 into 0.0
            saving_kwh=round(base_kwh - r.electricity_kwh.total, 1) + 0.0,
            saving_pct=round(100 * (base_kwh - r.electricity_kwh.total) / base_kwh, 1) + 0.0)
        for m, r in zip(measures, variant_results, strict=True)
    ]
    return sorted(ranked, key=lambda x: x.saving_kwh, reverse=True)


def variants(spec: BuildingSpec, measures: list[Measure]) -> list[BuildingSpec]:
    return [MEASURES[m.key][2](spec) for m in measures]


def rank_retrofits(spec: BuildingSpec, workers: int = 2) -> list[RetrofitResult]:
    measures = applicable_measures(spec)
    baseline, *results = simulate_many([spec, *variants(spec, measures)], workers=workers)
    return rank(measures, baseline, results)
