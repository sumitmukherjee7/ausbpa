"""Build an EnergyPlus epJSON model (a plain Python dict) from a BuildingSpec.

Modelling assumptions (v1, documented in docs/design_log.md):
- Constructions: concrete-based office fabric. The insulation layer's R-value is chosen so
  that the construction's *nominal* total R-value (layers + standard air films) equals the
  spec value. EnergyPlus computes its own dynamic surface coefficients, so the simulated
  U-value differs slightly from the nominal one; code checks always use the nominal value.
- HVAC: ideal loads air system per zone (unlimited capacity, no fans/pumps modelled), with
  heating and cooling converted to electricity by EnergyPlus using the spec's COPs.
  Available weekdays 07:00-18:00, heating setpoint 21 C, cooling setpoint 24 C.
- Internal loads: 10 m2/person at 120 W, outdoor air 10 L/s/person while occupied,
  lighting and equipment power densities from the spec, typical office schedules.
- Infiltration: NCC Specification 34 reference values in every zone: 0.7 air changes per
  hour when no outdoor air is supplied, 0.35 while the HVAC supplies outdoor air.
- Ground floor: uninsulated 150 mm slab; ground temperature constant at the annual mean of
  the weather file's 0.5 m ground temperatures (no detailed slab model).
"""

from __future__ import annotations

from typing import Any

from .geometry import Geometry, build_geometry
from .locations import get_location
from .spec import BuildingSpec
from .weather import read_header

ENERGYPLUS_VERSION = "25.2"

# Standard surface air-film resistances (m2.K/W), ISO 6946 style.
WALL_FILMS_R = 0.13 + 0.04  # inside (horizontal heat flow) + outside
# Simplification: one roof film value for every zone, taken for upward heat flow (inside
# 0.10 + outside 0.04). NCC J4D4(1) states the roof Total R-Value for *downward* heat flow
# in zones 1-6 (ISO 6946 inside film 0.17), so there the insulation layer is R0.07 thicker
# than strictly required. Measured effect on the 8 benchmark energy tasks: at most 0.02%
# EUI (design_log.md). Kept to avoid invalidating cached simulations and oracle answers.
ROOF_FILMS_R = 0.10 + 0.04  # inside (upward heat flow) + outside

# Fixed (non-insulation) layers: name -> (thickness m, conductivity W/m.K, density, specific heat)
MATERIALS = {
    "Precast_100": (0.100, 1.40, 2240.0, 900.0),
    "Concrete_150": (0.150, 1.40, 2240.0, 900.0),
    "Gypsum_13": (0.013, 0.17, 800.0, 1090.0),
}
ROOF_MEMBRANE_R = 0.02
PARTITION_AIRGAP_R = 0.15

WALL_FIXED_R = (MATERIALS["Precast_100"][0] / MATERIALS["Precast_100"][1]
                + MATERIALS["Gypsum_13"][0] / MATERIALS["Gypsum_13"][1])
ROOF_FIXED_R = ROOF_MEMBRANE_R + MATERIALS["Concrete_150"][0] / MATERIALS["Concrete_150"][1]

PEOPLE_M2_PER_PERSON = 10.0
OUTDOOR_AIR_M3S_PER_PERSON = 0.010
INFILTRATION_ACH = 0.7  # Spec 34: 0.7 ACH without mechanical outdoor air, 0.35 with it
HEATING_SETPOINT_C = 21.0
COOLING_SETPOINT_C = 24.0
LOAD_VARIABLES = ("Zone Ideal Loads Supply Air Total Heating Energy",
                  "Zone Ideal Loads Supply Air Total Cooling Energy")


def insulation_r(total_r: float, films_r: float, fixed_r: float) -> float:
    """R-value the insulation layer needs so the nominal total equals ``total_r``."""
    r = total_r - films_r - fixed_r
    if r < 0.01:
        raise ValueError(
            f"total R {total_r} is below the minimum this construction can represent "
            f"({films_r + fixed_r + 0.01:.2f})"
        )
    return r


def _vertices(points) -> list[dict[str, float]]:
    return [{"vertex_x_coordinate": round(x, 4), "vertex_y_coordinate": round(y, 4),
             "vertex_z_coordinate": round(z, 4)} for (x, y, z) in points]


def _compact(name_limits: str, *rules: tuple[str, ...]) -> dict[str, Any]:
    data = [{"field": "Through: 12/31"}]
    for rule in rules:
        data.extend({"field": f} for f in rule)
    return {"schedule_type_limits_name": name_limits, "data": data}


def _schedules() -> dict[str, Any]:
    weekday_hvac = ("For: Weekdays", "Until: 07:00", 0, "Until: 18:00", 1, "Until: 24:00", 0)
    return {
        "ScheduleTypeLimits": {
            "Fraction": {"lower_limit_value": 0, "upper_limit_value": 1,
                         "numeric_type": "Continuous"},
            "Any Number": {},
            "Control Type": {"lower_limit_value": 0, "upper_limit_value": 4,
                             "numeric_type": "Discrete"},
        },
        "Schedule:Constant": {
            "Activity": {"schedule_type_limits_name": "Any Number", "hourly_value": 120},
            "HeatingSetpoint": {"schedule_type_limits_name": "Any Number",
                                "hourly_value": HEATING_SETPOINT_C},
            "CoolingSetpoint": {"schedule_type_limits_name": "Any Number",
                                "hourly_value": COOLING_SETPOINT_C},
            "DualSetpointControl": {"schedule_type_limits_name": "Control Type",
                                    "hourly_value": 4},
        },
        "Schedule:Compact": {
            "Occupancy": _compact(
                "Fraction",
                ("For: Weekdays", "Until: 07:00", 0, "Until: 08:00", 0.2, "Until: 17:00", 0.9,
                 "Until: 18:00", 0.3, "Until: 24:00", 0),
                ("For: AllOtherDays", "Until: 24:00", 0),
            ),
            "Lighting": _compact(
                "Fraction",
                ("For: Weekdays", "Until: 07:00", 0.1, "Until: 18:00", 0.9, "Until: 24:00", 0.1),
                ("For: AllOtherDays", "Until: 24:00", 0.1),
            ),
            "Equipment": _compact(
                "Fraction",
                ("For: Weekdays", "Until: 07:00", 0.3, "Until: 18:00", 0.9, "Until: 24:00", 0.3),
                ("For: AllOtherDays", "Until: 24:00", 0.3),
            ),
            "HVACAvailability": _compact(
                "Fraction", weekday_hvac, ("For: AllOtherDays", "Until: 24:00", 0)
            ),
            # 1.0 x 0.7 ACH when the HVAC is off, 0.5 x 0.7 = 0.35 ACH while it supplies air
            "InfiltrationFraction": _compact(
                "Fraction",
                ("For: Weekdays", "Until: 07:00", 1, "Until: 18:00", 0.5, "Until: 24:00", 1),
                ("For: AllOtherDays", "Until: 24:00", 1),
            ),
        },
    }


def _materials_and_constructions(spec: BuildingSpec) -> dict[str, Any]:
    env = spec.envelope
    materials = {
        name: {"roughness": "MediumRough", "thickness": t, "conductivity": k, "density": rho,
               "specific_heat": cp, "thermal_absorptance": 0.9, "solar_absorptance": 0.6,
               "visible_absorptance": 0.6}
        for name, (t, k, rho, cp) in MATERIALS.items()
    }
    nomass = {
        "WallInsulation": {"roughness": "Rough", "thermal_resistance":
                           insulation_r(env.wall_r, WALL_FILMS_R, WALL_FIXED_R)},
        "RoofInsulation": {"roughness": "Rough", "thermal_resistance":
                           insulation_r(env.roof_r, ROOF_FILMS_R, ROOF_FIXED_R)},
        "RoofMembrane": {"roughness": "Rough", "thermal_resistance": ROOF_MEMBRANE_R,
                         "solar_absorptance": env.roof_absorptance,
                         "thermal_absorptance": 0.9},
        "PartitionAirGap": {"roughness": "Smooth", "thermal_resistance": PARTITION_AIRGAP_R},
    }
    return {
        "Material": materials,
        "Material:NoMass": nomass,
        "WindowMaterial:SimpleGlazingSystem": {
            "GlazingSystem": {"u_factor": env.glazing_u,
                              "solar_heat_gain_coefficient": env.glazing_shgc},
        },
        "Construction": {
            "ExtWall": {"outside_layer": "Precast_100", "layer_2": "WallInsulation",
                        "layer_3": "Gypsum_13"},
            "Roof": {"outside_layer": "RoofMembrane", "layer_2": "RoofInsulation",
                     "layer_3": "Concrete_150"},
            "GroundFloor": {"outside_layer": "Concrete_150"},
            "InteriorFloor": {"outside_layer": "Concrete_150"},
            "Partition": {"outside_layer": "Gypsum_13", "layer_2": "PartitionAirGap",
                          "layer_3": "Gypsum_13"},
            "Glazing": {"outside_layer": "GlazingSystem"},
        },
    }


def _geometry_objects(geo: Geometry) -> dict[str, Any]:
    surfaces = {}
    for s in geo.surfaces:
        obj: dict[str, Any] = {
            "surface_type": s.surface_type,
            "construction_name": s.construction,
            "zone_name": s.zone,
            "outside_boundary_condition": s.boundary,
            "sun_exposure": "SunExposed" if s.boundary == "Outdoors" else "NoSun",
            "wind_exposure": "WindExposed" if s.boundary == "Outdoors" else "NoWind",
            "number_of_vertices": len(s.vertices),
            "vertices": _vertices(s.vertices),
        }
        if s.boundary_object:
            obj["outside_boundary_condition_object"] = s.boundary_object
        surfaces[s.name] = obj

    windows = {}
    for w in geo.windows:
        obj = {"surface_type": "Window", "construction_name": "Glazing",
               "building_surface_name": w.wall, "number_of_vertices": 4, "multiplier": 1}
        for i, (x, y, z) in enumerate(w.vertices, start=1):
            obj[f"vertex_{i}_x_coordinate"] = round(x, 4)
            obj[f"vertex_{i}_y_coordinate"] = round(y, 4)
            obj[f"vertex_{i}_z_coordinate"] = round(z, 4)
        windows[w.name] = obj

    zones = {z.name: {"direction_of_relative_north": 0, "x_origin": 0, "y_origin": 0,
                      "z_origin": 0, "multiplier": 1} for z in geo.zones}
    return {"Zone": zones, "BuildingSurface:Detailed": surfaces,
            "FenestrationSurface:Detailed": windows}


def _zone_loads_and_hvac(spec: BuildingSpec, geo: Geometry) -> dict[str, Any]:
    sysm = spec.systems
    people, lights, equip, infil = {}, {}, {}, {}
    thermostats, dual_sp, conns, eq_lists, ideal, dsoa = {}, {}, {}, {}, {}, {}
    for z in geo.zones:
        n = z.name
        people[f"{n}_People"] = {
            "zone_or_zonelist_or_space_or_spacelist_name": n,
            "number_of_people_schedule_name": "Occupancy",
            "number_of_people_calculation_method": "Area/Person",
            "floor_area_per_person": PEOPLE_M2_PER_PERSON,
            "fraction_radiant": 0.3,
            "activity_level_schedule_name": "Activity",
        }
        lights[f"{n}_Lights"] = {
            "zone_or_zonelist_or_space_or_spacelist_name": n, "schedule_name": "Lighting",
            "design_level_calculation_method": "Watts/Area",
            "watts_per_floor_area": sysm.lighting_w_m2,
            "fraction_radiant": 0.7, "fraction_visible": 0.2,
        }
        equip[f"{n}_Equipment"] = {
            "zone_or_zonelist_or_space_or_spacelist_name": n, "schedule_name": "Equipment",
            "design_level_calculation_method": "Watts/Area",
            "watts_per_floor_area": sysm.equipment_w_m2, "fraction_radiant": 0.5,
        }
        infil[f"{n}_Infiltration"] = {  # Spec 34: infiltration "throughout all zones"
            "zone_or_zonelist_or_space_or_spacelist_name": n,
            "schedule_name": "InfiltrationFraction",
            "design_flow_rate_calculation_method": "AirChanges/Hour",
            "air_changes_per_hour": INFILTRATION_ACH,
            "constant_term_coefficient": 1, "temperature_term_coefficient": 0,
            "velocity_term_coefficient": 0, "velocity_squared_term_coefficient": 0,
        }
        dual_sp[f"{n}_DualSP"] = {
            "heating_setpoint_temperature_schedule_name": "HeatingSetpoint",
            "cooling_setpoint_temperature_schedule_name": "CoolingSetpoint",
        }
        thermostats[f"{n}_Thermostat"] = {
            "zone_or_zonelist_name": n, "control_type_schedule_name": "DualSetpointControl",
            "control_1_object_type": "ThermostatSetpoint:DualSetpoint",
            "control_1_name": f"{n}_DualSP",
        }
        dsoa[f"{n}_OA"] = {"outdoor_air_method": "Flow/Person",
                           "outdoor_air_flow_per_person": OUTDOOR_AIR_M3S_PER_PERSON,
                           "outdoor_air_schedule_name": "HVACAvailability"}
        ideal[f"{n}_IdealLoads"] = {
            "availability_schedule_name": "HVACAvailability",
            "zone_supply_air_node_name": f"{n}_Supply",
            "zone_exhaust_air_node_name": f"{n}_Exhaust",
            "design_specification_outdoor_air_object_name": f"{n}_OA",
            "heating_fuel_type": "Electricity",
            "heating_fuel_efficiency_schedule_name": "HeatingCOP",
            "cooling_fuel_type": "Electricity",
            "cooling_fuel_efficiency_schedule_name": "CoolingCOP",
        }
        eq_lists[f"{n}_Equipment_List"] = {
            "load_distribution_scheme": "SequentialLoad",
            "equipment": [{"zone_equipment_object_type": "ZoneHVAC:IdealLoadsAirSystem",
                           "zone_equipment_name": f"{n}_IdealLoads",
                           "zone_equipment_cooling_sequence": 1,
                           "zone_equipment_heating_or_no_load_sequence": 1}],
        }
        conns[f"{n}_Connections"] = {
            "zone_name": n, "zone_conditioning_equipment_list_name": f"{n}_Equipment_List",
            "zone_air_inlet_node_or_nodelist_name": f"{n}_Supply",
            "zone_air_exhaust_node_or_nodelist_name": f"{n}_Exhaust",
            "zone_air_node_name": f"{n}_AirNode",
            "zone_return_air_node_or_nodelist_name": f"{n}_Return",
        }
    return {
        "People": people, "Lights": lights, "ElectricEquipment": equip,
        "ZoneInfiltration:DesignFlowRate": infil,
        "ThermostatSetpoint:DualSetpoint": dual_sp, "ZoneControl:Thermostat": thermostats,
        "DesignSpecification:OutdoorAir": dsoa, "ZoneHVAC:IdealLoadsAirSystem": ideal,
        "ZoneHVAC:EquipmentList": eq_lists, "ZoneHVAC:EquipmentConnections": conns,
        "_extra_constant_schedules": {
            "HeatingCOP": {"schedule_type_limits_name": "Any Number",
                           "hourly_value": sysm.heating_cop},
            "CoolingCOP": {"schedule_type_limits_name": "Any Number",
                           "hourly_value": sysm.cooling_cop},
        },
    }


def build_model(spec: BuildingSpec, geo: Geometry | None = None) -> dict[str, Any]:
    """Return the complete epJSON model for ``spec`` as a dict."""
    geo = geo or build_geometry(spec)
    loc = get_location(spec.location)
    hdr = read_header(loc.epw_path)
    ground = hdr.ground_temps_c or [18.0] * 12
    ground_mean = round(sum(ground) / len(ground), 2)
    months = ["january", "february", "march", "april", "may", "june", "july", "august",
              "september", "october", "november", "december"]

    model: dict[str, Any] = {
        "Version": {"Version 1": {"version_identifier": ENERGYPLUS_VERSION}},
        "SimulationControl": {"SimulationControl 1": {
            "do_zone_sizing_calculation": "No", "do_system_sizing_calculation": "No",
            "do_plant_sizing_calculation": "No",
            "run_simulation_for_sizing_periods": "No",
            "run_simulation_for_weather_file_run_periods": "Yes"}},
        # Constant name: the spec label must not change the model (keeps the cache effective).
        "Building": {"AusBPA Building": {
            "north_axis": 0, "terrain": "City", "solar_distribution": "FullExterior",
            "loads_convergence_tolerance_value": 0.04,
            "temperature_convergence_tolerance_value": 0.4,
            "maximum_number_of_warmup_days": 25, "minimum_number_of_warmup_days": 6}},
        "Timestep": {"Timestep 1": {"number_of_timesteps_per_hour": 4}},
        "GlobalGeometryRules": {"GlobalGeometryRules 1": {
            "starting_vertex_position": "UpperLeftCorner",
            "vertex_entry_direction": "Counterclockwise", "coordinate_system": "World"}},
        "Site:Location": {hdr.city: {"latitude": hdr.latitude, "longitude": hdr.longitude,
                                     "time_zone": hdr.time_zone, "elevation": hdr.elevation_m}},
        "RunPeriod": {"Annual": {"begin_month": 1, "begin_day_of_month": 1, "end_month": 12,
                                 "end_day_of_month": 31,
                                 "use_weather_file_holidays_and_special_days": "No",
                                 "use_weather_file_daylight_saving_period": "No"}},
        "Site:GroundTemperature:BuildingSurface": {"Ground 1": {
            f"{m}_ground_temperature": ground_mean for m in months}},
        "Output:SQLite": {"Output:SQLite 1": {"option_type": "SimpleAndTabular"}},
        "Output:Table:SummaryReports": {"Output:Table:SummaryReports 1": {
            "reports": [{"report_name": "AnnualBuildingUtilityPerformanceSummary"}]}},
        "Output:Meter": {
            "Output:Meter 1": {"key_name": "Electricity:Facility", "reporting_frequency": "Hourly"},
        },
        "Output:Variable": {
            f"Output:Variable {i}": {"key_value": "*", "reporting_frequency": "RunPeriod",
                                     "variable_name": var}
            for i, var in enumerate(LOAD_VARIABLES, start=1)
        },
    }
    model.update(_schedules())
    model.update(_materials_and_constructions(spec))
    model.update(_geometry_objects(geo))
    hvac = _zone_loads_and_hvac(spec, geo)
    model["Schedule:Constant"].update(hvac.pop("_extra_constant_schedules"))
    model.update({k: v for k, v in hvac.items() if v})
    return model
