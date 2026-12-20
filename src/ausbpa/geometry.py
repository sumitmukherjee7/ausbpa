"""Turn a BuildingSpec into EnergyPlus zones, surfaces and windows.

Each storey is split into four perimeter zones and one core zone (the standard
"perimeter/core" zoning used in office energy models). Coordinates are World coordinates:
x points east, y points north, z points up, origin at the south-west ground corner.

EnergyPlus convention: surface vertices are listed counter-clockwise as seen from *outside*
the zone, starting at the upper-left corner, so the right-hand rule gives the outward normal.
For a footprint polygon listed counter-clockwise from above, the outward normal of edge a->b
points to the right of the direction a->b, and a wall on that edge is [a_top, a_bot, b_bot, b_top].
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .spec import FACADES, BuildingSpec

Point2 = tuple[float, float]
Point3 = tuple[float, float, float]

PERIMETER_DEPTH_MAX_M = 4.5
WINDOW_SIDE_MARGIN_M = 0.02


@dataclass
class Zone:
    name: str
    storey: int  # 0-based
    kind: str  # "core" or one of FACADES
    polygon: list[Point2]  # counter-clockwise from above

    @property
    def floor_area_m2(self) -> float:
        return polygon_area(self.polygon)


@dataclass
class Surface:
    name: str
    zone: str
    surface_type: str  # Wall, Floor, Roof, Ceiling
    construction: str
    boundary: str  # Outdoors, Ground, Surface
    vertices: list[Point3]
    boundary_object: str | None = None
    facade: str | None = None  # for exterior walls

    @property
    def area_m2(self) -> float:
        return polygon_area_3d(self.vertices)


@dataclass
class Window:
    name: str
    wall: str
    facade: str
    vertices: list[Point3]

    @property
    def area_m2(self) -> float:
        return polygon_area_3d(self.vertices)


@dataclass
class Geometry:
    zones: list[Zone] = field(default_factory=list)
    surfaces: list[Surface] = field(default_factory=list)
    windows: list[Window] = field(default_factory=list)


# ---------------------------------------------------------------------------- helpers
def polygon_area(poly: list[Point2]) -> float:
    """Signed shoelace area; positive for counter-clockwise polygons."""
    n = len(poly)
    return 0.5 * sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1]
                     for i in range(n))


def _cross(a: Point3, b: Point3) -> Point3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def newell_normal(verts: list[Point3]) -> Point3:
    """Area-weighted normal (Newell's method); its length is twice the polygon area."""
    nx = ny = nz = 0.0
    n = len(verts)
    for i in range(n):
        x1, y1, z1 = verts[i]
        x2, y2, z2 = verts[(i + 1) % n]
        nx += (y1 - y2) * (z1 + z2)
        ny += (z1 - z2) * (x1 + x2)
        nz += (x1 - x2) * (y1 + y2)
    return (nx, ny, nz)


def polygon_area_3d(verts: list[Point3]) -> float:
    nx, ny, nz = newell_normal(verts)
    return 0.5 * (nx * nx + ny * ny + nz * nz) ** 0.5


def _wall(a: Point2, b: Point2, z0: float, z1: float) -> list[Point3]:
    return [(a[0], a[1], z1), (a[0], a[1], z0), (b[0], b[1], z0), (b[0], b[1], z1)]


def _key(a: Point2, b: Point2) -> tuple:
    return (round(a[0], 6), round(a[1], 6), round(b[0], 6), round(b[1], 6))


def perimeter_depth(spec: BuildingSpec) -> float:
    return min(PERIMETER_DEPTH_MAX_M, 0.25 * min(spec.length_m, spec.width_m))


def zone_polygons(spec: BuildingSpec) -> dict[str, list[Point2]]:
    """Five counter-clockwise polygons; each perimeter polygon starts with its exterior edge."""
    L, W, p = spec.length_m, spec.width_m, perimeter_depth(spec)
    return {
        "south": [(0, 0), (L, 0), (L - p, p), (p, p)],
        "east": [(L, 0), (L, W), (L - p, W - p), (L - p, p)],
        "north": [(L, W), (0, W), (p, W - p), (L - p, W - p)],
        "west": [(0, W), (0, 0), (p, p), (p, W - p)],
        "core": [(p, p), (L - p, p), (L - p, W - p), (p, W - p)],
    }


def zone_name(storey: int, kind: str) -> str:
    return f"L{storey + 1}_{kind.capitalize()}"


# ---------------------------------------------------------------------------- builder
def build_geometry(spec: BuildingSpec) -> Geometry:
    geo = Geometry()
    polys = zone_polygons(spec)
    h = spec.floor_to_floor_m
    top = spec.storeys - 1

    for s in range(spec.storeys):
        z0, z1 = s * h, (s + 1) * h
        # Index every directed footprint edge of this storey to find shared partitions.
        edges: dict[tuple, str] = {}
        for kind, poly in polys.items():
            for i in range(len(poly)):
                edges[_key(poly[i], poly[(i + 1) % len(poly)])] = kind

        for kind, poly in polys.items():
            zname = zone_name(s, kind)
            geo.zones.append(Zone(zname, s, kind, poly))

            # Walls
            for i in range(len(poly)):
                a, b = poly[i], poly[(i + 1) % len(poly)]
                neighbour = edges.get(_key(b, a))
                if neighbour is None:  # exterior edge
                    wname = f"{zname}_ExtWall"
                    geo.surfaces.append(Surface(wname, zname, "Wall", "ExtWall", "Outdoors",
                                                _wall(a, b, z0, z1), facade=kind))
                    window = _window(spec, wname, kind, a, b, z0, z1)
                    if window is not None:
                        geo.windows.append(window)
                else:
                    other = zone_name(s, neighbour)
                    geo.surfaces.append(Surface(
                        f"{zname}_to_{other}", zname, "Wall", "Partition", "Surface",
                        _wall(a, b, z0, z1), boundary_object=f"{other}_to_{zname}"))

            # Floor: vertices clockwise from above so the normal points down
            floor = [(x, y, z0) for (x, y) in reversed(poly)]
            if s == 0:
                geo.surfaces.append(Surface(f"{zname}_Floor", zname, "Floor", "GroundFloor",
                                            "Ground", floor))
            else:
                below = zone_name(s - 1, kind)
                geo.surfaces.append(Surface(f"{zname}_Floor", zname, "Floor", "InteriorFloor",
                                            "Surface", floor, boundary_object=f"{below}_Ceiling"))

            # Ceiling or roof: counter-clockwise from above so the normal points up
            ceiling = [(x, y, z1) for (x, y) in poly]
            if s == top:
                geo.surfaces.append(Surface(f"{zname}_Roof", zname, "Roof", "Roof", "Outdoors",
                                            ceiling))
            else:
                above = zone_name(s + 1, kind)
                geo.surfaces.append(Surface(f"{zname}_Ceiling", zname, "Ceiling", "InteriorFloor",
                                            "Surface", ceiling, boundary_object=f"{above}_Floor"))
    return geo


def _window(spec: BuildingSpec, wall: str, facade: str, a: Point2, b: Point2,
            z0: float, z1: float) -> Window | None:
    """A horizontal strip window centred on the wall with area = WWR x wall area."""
    wwr = spec.wwr.of(facade)  # type: ignore[arg-type]
    if wwr <= 0:
        return None
    length = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
    height = z1 - z0
    width = length - 2 * WINDOW_SIDE_MARGIN_M
    win_h = wwr * length * height / width
    if win_h > height - 0.02:
        raise ValueError(f"window on {wall} does not fit (WWR {wwr})")
    sill = z0 + (height - win_h) / 2
    t0, t1 = WINDOW_SIDE_MARGIN_M / length, 1 - WINDOW_SIDE_MARGIN_M / length
    pa = (a[0] + t0 * (b[0] - a[0]), a[1] + t0 * (b[1] - a[1]))
    pb = (a[0] + t1 * (b[0] - a[0]), a[1] + t1 * (b[1] - a[1]))
    return Window(f"{wall}_Win", wall, facade, _wall(pa, pb, sill, sill + win_h))


def facade_summary(geo: Geometry) -> dict[str, dict[str, float]]:
    """Gross wall and window area per facade, summed over storeys."""
    out = {f: {"wall_m2": 0.0, "window_m2": 0.0} for f in FACADES}
    for srf in geo.surfaces:
        if srf.facade:
            out[srf.facade]["wall_m2"] += srf.area_m2
    for win in geo.windows:
        out[win.facade]["window_m2"] += win.area_m2
    return out
