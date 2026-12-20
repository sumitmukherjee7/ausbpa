"""Physics sanity checks on real EnergyPlus runs (marked slow; results are cached)."""

from __future__ import annotations

import pytest

from ausbpa.locations import LOCATIONS
from ausbpa.simulate import simulate, simulate_many
from tests.conftest import make_spec, needs_weather

pytestmark = [pytest.mark.slow, needs_weather]

ENVELOPE = {"roof_r": 3.2, "wall_r": 1.4, "glazing_u": 4.0, "glazing_shgc": 0.45}


def one_storey(**kw):
    base = {"storeys": 1, "length_m": 20.0, "width_m": 20.0, "envelope": dict(ENVELOPE)}
    base.update(kw)
    return make_spec(**base)


def test_every_climate_zone_runs_with_plausible_results():
    specs = [one_storey(location=key) for key in LOCATIONS]
    results = simulate_many(specs, workers=2)
    for spec, r in zip(specs, results, strict=True):
        assert 30 < r.eui_kwh_m2 < 300, spec.location
        e = r.electricity_kwh
        assert e.total == pytest.approx(e.heating + e.cooling + e.lighting + e.equipment, rel=1e-3)
        # EnergyPlus converts thermal load to electricity with the spec's COP
        cop = spec.systems
        if r.heating_load_kwh_m2 > 1:
            assert e.heating / r.floor_area_m2 == pytest.approx(
                r.heating_load_kwh_m2 / cop.heating_cop, rel=0.02)
        if r.cooling_load_kwh_m2 > 1:
            assert e.cooling / r.floor_area_m2 == pytest.approx(
                r.cooling_load_kwh_m2 / cop.cooling_cop, rel=0.02)
    by_loc = dict(zip(LOCATIONS, results, strict=True))
    assert by_loc["darwin"].cooling_load_kwh_m2 > by_loc["darwin"].heating_load_kwh_m2
    assert by_loc["thredbo"].heating_load_kwh_m2 > by_loc["thredbo"].cooling_load_kwh_m2
    assert by_loc["darwin"].cooling_load_kwh_m2 > by_loc["thredbo"].cooling_load_kwh_m2


def test_more_roof_insulation_reduces_heating_in_a_cold_climate():
    low = simulate(one_storey(location="canberra", envelope={**ENVELOPE, "roof_r": 1.0}))
    high = simulate(one_storey(location="canberra", envelope={**ENVELOPE, "roof_r": 5.0}))
    assert high.heating_load_kwh_m2 < low.heating_load_kwh_m2


def test_higher_shgc_increases_cooling_in_a_hot_climate():
    low = simulate(one_storey(location="darwin", envelope={**ENVELOPE, "glazing_shgc": 0.25}))
    high = simulate(one_storey(location="darwin", envelope={**ENVELOPE, "glazing_shgc": 0.7}))
    assert high.cooling_load_kwh_m2 > low.cooling_load_kwh_m2


def test_more_glazing_increases_cooling_in_a_hot_climate():
    wwr = lambda v: {"north": v, "east": v, "south": v, "west": v}  # noqa: E731
    small = simulate(one_storey(location="brisbane", wwr=wwr(0.1)))
    large = simulate(one_storey(location="brisbane", wwr=wwr(0.7)))
    assert large.cooling_load_kwh_m2 > small.cooling_load_kwh_m2


def test_full_assessment_is_consistent():
    from ausbpa.assessment import assess
    from ausbpa.report import to_markdown

    # Weaker than the DTS reference in every element (roof, walls, glazing, roof colour).
    # Note: weakening only the roof is not enough. Better-than-reference walls and glazing
    # can offset it, which is exactly the trading a reference-building method allows.
    weak = {**ENVELOPE, "roof_r": 2.0, "wall_r": 1.0, "glazing_u": 5.8}
    spec = one_storey(location="canberra", envelope=weak)
    a = assess(spec)
    assert a.compliance.overall == "fail"  # roof R2.0 < R3.7 in climate zone 7
    assert a.reference is not None and a.retrofits
    assert not a.reference.proposed_within_reference
    savings = [m.saving_kwh for m in a.retrofits]
    assert savings == sorted(savings, reverse=True)
    roof = next(m for m in a.retrofits if m.key == "roof_insulation")
    assert roof.saving_kwh > 0
    text = to_markdown(a)
    assert "J4D4(1)" in text and "FAIL" in text and "not a" in text
