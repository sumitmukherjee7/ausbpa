from __future__ import annotations

import pytest

from ausbpa.locations import LOCATIONS
from ausbpa.spec import BuildingSpec

WEATHER_MISSING = not all(loc.epw_path.exists() for loc in LOCATIONS.values())
needs_weather = pytest.mark.skipif(
    WEATHER_MISSING, reason="weather files missing: run scripts/download_weather.py"
)


def make_spec(**overrides) -> BuildingSpec:
    """A small, valid office spec; keyword overrides replace top-level fields."""
    base = {
        "name": "test",
        "location": "sydney",
        "storeys": 2,
        "length_m": 30.0,
        "width_m": 20.0,
        "wwr": {"north": 0.4, "east": 0.3, "south": 0.2, "west": 0.3},
        "envelope": {"roof_r": 3.2, "wall_r": 1.4, "glazing_u": 4.0, "glazing_shgc": 0.45},
    }
    base.update(overrides)
    return BuildingSpec(**base)


@pytest.fixture
def spec() -> BuildingSpec:
    return make_spec()
