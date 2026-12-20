from __future__ import annotations

import pytest
from pydantic import ValidationError

from ausbpa.geometry import build_geometry, facade_summary, newell_normal, polygon_area
from ausbpa.spec import FACADES
from tests.conftest import make_spec

OUTWARD = {"north": (0, 1), "south": (0, -1), "east": (1, 0), "west": (-1, 0)}


def test_spec_rejects_unknown_fields_and_bad_values():
    with pytest.raises(ValidationError):
        make_spec(colour="blue")
    with pytest.raises(ValidationError):
        make_spec(location="perth")  # not a supported city
    with pytest.raises(ValidationError):
        make_spec(storeys=0)
    with pytest.raises(ValidationError):
        make_spec(envelope={"roof_r": 3, "wall_r": 1.4, "glazing_u": 4.0, "glazing_shgc": 1.5})


def test_spec_digest_is_stable_and_sensitive(spec):
    assert spec.digest() == make_spec().digest()
    assert spec.digest() != make_spec(storeys=3).digest()


def test_zone_areas_sum_to_footprint(spec):
    geo = build_geometry(spec)
    for s in range(spec.storeys):
        area = sum(z.floor_area_m2 for z in geo.zones if z.storey == s)
        assert area == pytest.approx(spec.length_m * spec.width_m)
    assert all(polygon_area(z.polygon) > 0 for z in geo.zones)  # counter-clockwise


@pytest.mark.parametrize("wwr", [0.0, 0.1, 0.45, 0.9])
def test_window_to_wall_ratio_is_exact(wwr):
    spec = make_spec(wwr={"north": wwr, "east": wwr, "south": wwr, "west": wwr})
    summary = facade_summary(build_geometry(spec))
    for facade in FACADES:
        assert summary[facade]["wall_m2"] == pytest.approx(spec.gross_wall_area_m2(facade))
        assert summary[facade]["window_m2"] == pytest.approx(spec.window_area_m2(facade))


def test_exterior_walls_and_windows_face_outward(spec):
    geo = build_geometry(spec)
    walls = {s.name: s for s in geo.surfaces}
    for srf in geo.surfaces:
        nx, ny, nz = newell_normal(srf.vertices)
        if srf.facade:
            ex, ey = OUTWARD[srf.facade]
            assert nx * ex + ny * ey > 0 and abs(nz) < 1e-9
        elif srf.surface_type == "Roof":
            assert nz > 0
        elif srf.surface_type == "Floor":
            assert nz < 0
    for win in geo.windows:
        wn, ww = newell_normal(win.vertices), newell_normal(walls[win.wall].vertices)
        assert sum(a * b for a, b in zip(wn, ww, strict=True)) > 0


def test_interzone_surfaces_are_paired_and_mirrored(spec):
    geo = build_geometry(spec)
    by_name = {s.name: s for s in geo.surfaces}
    paired = [s for s in geo.surfaces if s.boundary == "Surface"]
    assert paired
    for srf in paired:
        other = by_name[srf.boundary_object]
        assert other.boundary_object == srf.name
        assert other.zone != srf.zone
        assert sorted(srf.vertices) == sorted(other.vertices)
        assert srf.area_m2 == pytest.approx(other.area_m2)


def test_one_roof_and_ground_floor_per_zone_column(spec):
    geo = build_geometry(spec)
    roofs = [s for s in geo.surfaces if s.surface_type == "Roof"]
    ground = [s for s in geo.surfaces if s.boundary == "Ground"]
    assert len(roofs) == len(ground) == 5
    assert sum(r.area_m2 for r in roofs) == pytest.approx(spec.length_m * spec.width_m)
