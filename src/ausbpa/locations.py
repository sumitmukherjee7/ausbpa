"""Supported locations: one representative city per NCC climate zone.

Each city's NCC climate zone was checked against the ABCB climate zone map service
(see docs/design_log.md, 2026-12-21). Weather data are climate.onebuilding.org
"TMYx 2011-2025" files: typical meteorological years built from 2011-2025 observations.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

BASE_URL = "https://climate.onebuilding.org/WMO_Region_5_Southwest_Pacific/AUS_Australia"
WEATHER_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "weather"


@dataclass(frozen=True)
class Location:
    key: str  # short id used in building specs, e.g. "sydney"
    city: str
    state: str  # used later for the electricity emission factor
    ncc_zone: int
    station: str
    zip_path: str  # path of the zip under BASE_URL

    @property
    def url(self) -> str:
        return f"{BASE_URL}/{self.zip_path}"

    @property
    def epw_path(self) -> Path:
        return WEATHER_DIR / Path(self.zip_path).name.replace(".zip", ".epw")


LOCATIONS: dict[str, Location] = {
    loc.key: loc
    for loc in [
        Location("darwin", "Darwin", "NT", 1, "Darwin Intl AP",
                 "NT_Northern_Territory/AUS_NT_Darwin.Intl.AP.941200_TMYx.2011-2025.zip"),
        Location("brisbane", "Brisbane", "QLD", 2, "Brisbane Intl AP",
                 "QLD_Queensland/AUS_QLD_Brisbane.Intl.AP.945780_TMYx.2011-2025.zip"),
        Location("alice_springs", "Alice Springs", "NT", 3, "Alice Springs AP",
                 "NT_Northern_Territory/AUS_NT_Alice.Springs.AP.943260_TMYx.2011-2025.zip"),
        Location("wagga_wagga", "Wagga Wagga", "NSW", 4, "Wagga Wagga AP",
                 "NSW_New_South_Wales/AUS_NSW_Wagga.Wagga.AP-RAAF.Wagga.949100_TMYx.2011-2025.zip"),
        Location("sydney", "Sydney", "NSW", 5, "Sydney Intl AP (Mascot)",
                 "NSW_New_South_Wales/AUS_NSW_Mascot.AP-Sydney.Intl.AP.947670_TMYx.2011-2025.zip"),
        Location("melbourne", "Melbourne", "VIC", 6, "Melbourne Intl AP (Tullamarine)",
                 "VIC_Victoria/AUS_VIC_Tullamarine-Melbourne.Intl.AP.948660_TMYx.2011-2025.zip"),
        Location("canberra", "Canberra", "ACT", 7, "Canberra Intl AP",
                 "ACT_Australian_Capital_Territory/AUS_ACT_Canberra.Intl.AP.949260_TMYx.2011-2025.zip"),
        Location("thredbo", "Thredbo", "NSW", 8, "Thredbo Village",
                 "NSW_New_South_Wales/AUS_NSW_Thredbo.Village.959080_TMYx.2011-2025.zip"),
    ]
}


def get_location(key: str) -> Location:
    try:
        return LOCATIONS[key]
    except KeyError:
        supported = ", ".join(LOCATIONS)
        raise ValueError(f"unsupported location {key!r}; supported: {supported}") from None
