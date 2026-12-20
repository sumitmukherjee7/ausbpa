"""Read the header of an EPW weather file (site location and ground temperatures)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class EpwHeader:
    city: str
    latitude: float
    longitude: float
    time_zone: float
    elevation_m: float
    ground_temps_c: list[float] | None  # 12 monthly values at the shallowest depth, if present


def read_header(path: Path) -> EpwHeader:
    lines = path.read_text(errors="replace").splitlines()[:8]
    loc = next(line for line in lines if line.startswith("LOCATION")).split(",")
    ground = None
    gt_line = next((line for line in lines if line.startswith("GROUND TEMPERATURES")), None)
    if gt_line:
        parts = gt_line.split(",")
        # GROUND TEMPERATURES, n_depths, depth1, cond, dens, spec_heat, Jan..Dec, depth2, ...
        if int(parts[1]) >= 1 and len(parts) >= 18:
            ground = [float(v) for v in parts[6:18]]
    return EpwHeader(
        city=loc[1],
        latitude=float(loc[6]),
        longitude=float(loc[7]),
        time_zone=float(loc[8]),
        elevation_m=float(loc[9]),
        ground_temps_c=ground,
    )
