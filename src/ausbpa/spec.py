"""BuildingSpec: the single, validated description of a building that every tool consumes.

The LLM agent's only job at intake is to fill this structure from plain language; everything
downstream (geometry, EnergyPlus model, code checks) is deterministic Python driven by it.
Field descriptions double as documentation for the LLM through the generated JSON schema.

Conventions
- Footprint is a rectangle aligned with the compass: ``length_m`` runs east-west and
  ``width_m`` runs north-south. (Rotated buildings are out of scope for v1.)
- R-values are NCC-style *total* R-values in m^2.K/W, i.e. they include the air films.
- Only NCC Class 5 offices are supported in v1.
"""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .locations import LOCATIONS

LocationKey = Literal[tuple(LOCATIONS)]  # type: ignore[valid-type]
FACADES = ("north", "east", "south", "west")
Facade = Literal["north", "east", "south", "west"]


DEFAULT_ROOF_ABSORPTANCE = 0.6  # mid-tone roof, used when the roof colour is unknown


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WindowToWallRatios(_Strict):
    """Glazed area divided by gross external wall area, per facade (0 = no windows)."""

    north: float = Field(ge=0.0, le=0.9, description="Window-to-wall ratio of the north facade")
    east: float = Field(ge=0.0, le=0.9, description="Window-to-wall ratio of the east facade")
    south: float = Field(ge=0.0, le=0.9, description="Window-to-wall ratio of the south facade")
    west: float = Field(ge=0.0, le=0.9, description="Window-to-wall ratio of the west facade")

    def of(self, facade: Facade) -> float:
        return float(getattr(self, facade))


class Envelope(_Strict):
    """Thermal properties of the building fabric."""

    roof_r: float = Field(
        ge=0.5, le=10.0,
        description="Total R-value of the roof/ceiling in m2.K/W, including air films",
    )
    wall_r: float = Field(
        ge=0.5, le=8.0,
        description="Total R-value of the opaque external walls in m2.K/W, including air films",
    )
    glazing_u: float = Field(
        ge=0.8, le=7.0,
        description="Whole-window U-value (glass plus frame) in W/m2.K",
    )
    glazing_shgc: float = Field(
        ge=0.1, le=0.9,
        description="Whole-window solar heat gain coefficient (0-1)",
    )
    roof_solar_absorptance: float | None = Field(
        default=None, ge=0.1, le=0.95,
        description="Solar absorptance of the roof's upper surface (light ~0.3, mid ~0.6, "
                    "dark ~0.85). Leave out if unknown: the simulation then assumes "
                    "0.6 and the NCC roof-colour check is not assessed.",
    )

    @property
    def roof_absorptance(self) -> float:
        """Value used by the simulation (the assumed default when not given)."""
        return DEFAULT_ROOF_ABSORPTANCE if self.roof_solar_absorptance is None \
            else self.roof_solar_absorptance


class Systems(_Strict):
    """Building services and internal loads. Defaults are typical-office assumptions."""

    heating_cop: float = Field(
        default=3.0, ge=0.8, le=6.0,
        description="Seasonal heating efficiency (COP) of the electric heat-pump system",
    )
    cooling_cop: float = Field(
        default=3.0, ge=1.5, le=8.0,
        description="Seasonal cooling efficiency (EER/COP) of the electric cooling system",
    )
    lighting_w_m2: float = Field(
        default=6.0, ge=1.0, le=20.0, description="Installed lighting power density in W/m2"
    )
    equipment_w_m2: float = Field(
        default=10.0, ge=0.0, le=40.0, description="Plug and office equipment power density in W/m2"
    )


class BuildingSpec(_Strict):
    """A rectangular, compass-aligned NCC Class 5 office building."""

    name: str = Field(default="building", max_length=60, description="Short label for reports")
    location: LocationKey = Field(  # type: ignore[valid-type]
        description="Supported city key; each represents one NCC climate zone"
    )
    storeys: int = Field(ge=1, le=6, description="Number of above-ground storeys")
    length_m: float = Field(ge=10.0, le=120.0, description="East-west footprint length in metres")
    width_m: float = Field(ge=10.0, le=120.0, description="North-south footprint width in metres")
    floor_to_floor_m: float = Field(
        default=3.6, ge=2.7, le=5.0, description="Storey height in metres"
    )
    wwr: WindowToWallRatios
    envelope: Envelope
    systems: Systems = Field(default_factory=Systems)

    # ---- derived quantities -------------------------------------------------
    @property
    def floor_area_m2(self) -> float:
        return self.length_m * self.width_m * self.storeys

    def facade_length_m(self, facade: Facade) -> float:
        return self.length_m if facade in ("north", "south") else self.width_m

    def gross_wall_area_m2(self, facade: Facade) -> float:
        return self.facade_length_m(facade) * self.floor_to_floor_m * self.storeys

    def window_area_m2(self, facade: Facade) -> float:
        return self.gross_wall_area_m2(facade) * self.wwr.of(facade)

    def canonical_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()[:16]
