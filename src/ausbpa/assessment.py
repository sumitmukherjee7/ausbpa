"""The full deterministic assessment: simulation, NCC checks, reference comparison, retrofits.

This is what the agent's tools call and what the benchmark uses as ground truth ("oracle").
"""

from __future__ import annotations

from pydantic import BaseModel

from .compliance import ComplianceReport, check_compliance
from .locations import get_location
from .reference import ReferenceComparison, compare, reference_spec
from .retrofit import RetrofitResult, applicable_measures, rank, variants
from .simulate import SimResult, simulate_many
from .spec import BuildingSpec

DISCLAIMER = (
    "AusBPA is an assessment aid. It checks a subset of NCC 2022 Section J building-fabric "
    "provisions and makes a simplified, J1V3-style reference comparison. It is not a "
    "compliance certificate or a NABERS/NatHERS rating."
)


class Assessment(BaseModel):
    spec: BuildingSpec
    city: str
    ncc_zone: int
    simulation: SimResult
    compliance: ComplianceReport
    reference: ReferenceComparison | None
    retrofits: list[RetrofitResult] | None
    disclaimer: str = DISCLAIMER


def assess(spec: BuildingSpec, with_reference: bool = True, with_retrofits: bool = True,
           workers: int = 2) -> Assessment:
    """Run everything, batching all EnergyPlus runs so they share the worker pool."""
    batch = [spec]
    if with_reference:
        batch.append(reference_spec(spec))
    measures = applicable_measures(spec) if with_retrofits else []
    batch += variants(spec, measures)
    results = simulate_many(batch, workers=workers)

    proposed = results[0]
    reference = compare(spec, proposed, results[1]) if with_reference else None
    retrofits = None
    if with_retrofits:
        retrofits = rank(measures, proposed, results[2:] if with_reference else results[1:])
    loc = get_location(spec.location)
    return Assessment(spec=spec, city=loc.city, ncc_zone=loc.ncc_zone, simulation=proposed,
                      compliance=check_compliance(spec), reference=reference,
                      retrofits=retrofits)
