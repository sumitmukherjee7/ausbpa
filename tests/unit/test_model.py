from __future__ import annotations

import pytest

from ausbpa.model import (
    ROOF_FILMS_R,
    ROOF_FIXED_R,
    WALL_FILMS_R,
    WALL_FIXED_R,
    build_model,
    insulation_r,
)
from tests.conftest import needs_weather


def test_insulation_layer_makes_up_the_total_r_value():
    r = insulation_r(2.5, WALL_FILMS_R, WALL_FIXED_R)
    assert r + WALL_FILMS_R + WALL_FIXED_R == pytest.approx(2.5)
    with pytest.raises(ValueError):
        insulation_r(0.2, ROOF_FILMS_R, ROOF_FIXED_R)


@needs_weather
def test_model_references_resolve(spec):
    m = build_model(spec)
    constructions = set(m["Construction"])
    zones = set(m["Zone"])
    surfaces = m["BuildingSurface:Detailed"]
    schedules = set(m["Schedule:Compact"]) | set(m["Schedule:Constant"])
    for name, s in surfaces.items():
        assert s["construction_name"] in constructions, name
        assert s["zone_name"] in zones, name
        if s["outside_boundary_condition"] == "Surface":
            assert s["outside_boundary_condition_object"] in surfaces, name
    for name, w in m["FenestrationSurface:Detailed"].items():
        assert w["building_surface_name"] in surfaces, name
        assert w["construction_name"] in constructions
    for kind in ("People", "Lights", "ElectricEquipment"):
        for obj in m[kind].values():
            sched = obj.get("number_of_people_schedule_name") or obj.get("schedule_name")
            assert sched in schedules
    for ideal in m["ZoneHVAC:IdealLoadsAirSystem"].values():
        assert ideal["heating_fuel_efficiency_schedule_name"] in schedules
        assert ideal["cooling_fuel_efficiency_schedule_name"] in schedules


@needs_weather
def test_model_does_not_depend_on_spec_name(spec):
    renamed = spec.model_copy(update={"name": "something else"})
    assert build_model(spec) == build_model(renamed)
