"""NCC fabric checks against hand-calculated cases (no simulation needed)."""

from __future__ import annotations

import pytest

from ausbpa.compliance import check_compliance, wall_glazing_u, wall_r_required
from ausbpa.reference import ghg_factor, reference_spec
from tests.conftest import make_spec

ENV = {"roof_r": 3.7, "wall_r": 2.0, "glazing_u": 4.0, "glazing_shgc": 0.4,
       "roof_solar_absorptance": 0.3}


def uniform(v: float) -> dict:
    return {"north": v, "east": v, "south": v, "west": v}


def check(report, clause: str):
    return next(c for c in report.checks if c.clause == clause)


@pytest.mark.parametrize("location,zone_min", [
    ("darwin", 3.7), ("sydney", 3.7), ("melbourne", 3.2), ("canberra", 3.7), ("thredbo", 4.8),
])
def test_roof_r_value_minimum_by_zone(location, zone_min):
    passing = make_spec(location=location, envelope={**ENV, "roof_r": zone_min})
    failing = make_spec(location=location, envelope={**ENV, "roof_r": zone_min - 0.1})
    assert check(check_compliance(passing), "J4D4(1)").status == "pass"
    assert check(check_compliance(failing), "J4D4(1)").status == "fail"


def test_roof_absorptance_limit_and_zone_8_exemption():
    dark = {**ENV, "roof_solar_absorptance": 0.8}
    assert check(check_compliance(make_spec(location="sydney", envelope=dark)),
                 "J4D4(2)").status == "fail"
    assert check(check_compliance(make_spec(location="thredbo", envelope={**dark, "roof_r": 5})),
                 "J4D4(2)").status == "not_applicable"


def test_unknown_roof_colour_is_not_assessed_and_not_penalised_in_reference():
    unknown = {k: v for k, v in ENV.items() if k != "roof_solar_absorptance"}
    spec = make_spec(location="sydney", envelope=unknown)
    c = check(check_compliance(spec), "J4D4(2)")
    assert c.status == "not_assessed" and spec.envelope.roof_absorptance == 0.6
    ref = reference_spec(spec)
    assert ref.envelope.roof_solar_absorptance is None  # unknown in both buildings ...
    assert ref.envelope.roof_absorptance == 0.6  # ... so both simulate with the same value
    assert check_compliance(spec).overall == "pass"  # unknown is not a failure


def test_wall_glazing_u_is_area_weighted():
    # wall U = 1/2.0 = 0.5, glazing U = 4.0, WWR 0.3 everywhere -> 0.7*0.5 + 0.3*4.0 = 1.55
    spec = make_spec(wwr=uniform(0.3), envelope=ENV)
    u, wall_fraction = wall_glazing_u(spec)
    assert u == pytest.approx(1.55)
    assert wall_fraction == pytest.approx(0.7)
    c = check(check_compliance(spec), "J4D6(1)")
    assert c.status == "pass" and "Method 1" in c.note


def test_method_2_trading_between_aspects():
    # 30 m x 20 m footprint. North 60% glazed, other aspects 10%, wall R1.5, glass U3.0.
    # North alone: 0.4/1.5 + 0.6*3.0 = 2.067 > 2.0 (Method 1 fails);
    # all aspects: glass = 0.6*30 + 0.1*(30+20+20) = 25 of 100 -> (75/1.5 + 25*3)/100 = 1.25
    spec = make_spec(wwr={"north": 0.6, "east": 0.1, "south": 0.1, "west": 0.1},
                     envelope={**ENV, "wall_r": 1.5, "glazing_u": 3.0})
    north_u, _ = wall_glazing_u(spec, ("north",))
    all_u, _ = wall_glazing_u(spec)
    assert north_u == pytest.approx(0.4 / 1.5 + 1.8)
    assert all_u == pytest.approx(1.25)
    c = check(check_compliance(spec), "J4D6(1)")
    assert c.status == "pass" and "Method 2" in c.note


def test_wall_glazing_u_fails_both_methods():
    spec = make_spec(wwr=uniform(0.6), envelope={**ENV, "glazing_u": 5.0})
    assert check(check_compliance(spec), "J4D6(1)").status == "fail"
    assert check_compliance(spec).overall == "fail"


def test_wall_component_r_value_depends_on_wall_fraction():
    assert wall_r_required(1, 0.7) == 1.0  # wall < 80% of the facade
    assert wall_r_required(1, 0.9) == 2.4  # Table J4D6a, climate zone 1
    assert wall_r_required(5, 0.9) == 1.4
    mostly_wall = {**ENV, "wall_r": 1.5}
    darwin = make_spec(location="darwin", wwr=uniform(0.1), envelope=mostly_wall)
    sydney = make_spec(location="sydney", wwr=uniform(0.1), envelope=mostly_wall)
    assert check(check_compliance(darwin), "J4D6(4)").status == "fail"
    assert check(check_compliance(sydney), "J4D6(4)").status == "pass"


def test_reference_building_sits_exactly_on_the_dts_limits():
    spec = make_spec(location="sydney", wwr=uniform(0.4),
                     envelope={**ENV, "roof_r": 2.0, "wall_r": 3.0, "glazing_u": 5.5})
    ref = reference_spec(spec)
    assert ref.envelope.roof_r == 3.7
    assert ref.envelope.wall_r == 1.0  # wall is 60% of the facade -> R1.0
    assert ref.envelope.roof_solar_absorptance == 0.45
    assert wall_glazing_u(ref)[0] == pytest.approx(2.0, abs=1e-3)
    assert ref.envelope.glazing_shgc == spec.envelope.glazing_shgc
    assert check_compliance(ref).overall == "pass"


def test_ghg_factors_follow_spec_34():
    assert ghg_factor(make_spec(location="sydney")) == 236
    assert ghg_factor(make_spec(location="melbourne")) == 279
    assert ghg_factor(make_spec(location="canberra")) is None  # ACT: no national factor


def test_reference_building_passes_its_own_checks():
    """The DTS reference must satisfy every assessed check, for the benchmark buildings and
    for random ones (including facades on either side of the 80% wall threshold)."""
    import random

    from ausbpa.bench.generate import TASKS_PATH, load, sample_spec
    from ausbpa.locations import LOCATIONS
    from ausbpa.spec import BuildingSpec

    specs = [BuildingSpec(**t["spec"]) for t in load()] if TASKS_PATH.exists() else []
    rng = random.Random(7)
    specs += [BuildingSpec(**sample_spec(rng, rng.choice(list(LOCATIONS))))
              for _ in range(300)]
    for s in specs:
        report = check_compliance(reference_spec(s))
        assert not report.failed(), (s.model_dump(), [c.clause for c in report.failed()])


def test_reference_takes_the_strictest_facade_and_notes_clamping():
    from ausbpa.reference import reference_design

    # Darwin (zone 1): south facade is 90% wall, so it needs R2.4 although overall is 70%
    s = make_spec(location="darwin",
                  wwr={"north": 0.5, "east": 0.3, "south": 0.1, "west": 0.3}, envelope=ENV)
    assert reference_spec(s).envelope.wall_r == 2.4
    tiny = make_spec(wwr=uniform(0.05), envelope=ENV)
    ref, notes = reference_design(tiny)
    assert ref.envelope.glazing_u == 7.0 and wall_glazing_u(ref)[0] < 2.0
    assert notes and "better than the limit" in notes[0]
