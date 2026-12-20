"""Render an Assessment as Markdown (deterministic; the agent adds narrative around it)."""

from __future__ import annotations

from .assessment import Assessment

STATUS = {"pass": "PASS", "fail": "FAIL", "not_applicable": "n/a", "not_assessed": "not assessed"}


def to_markdown(a: Assessment) -> str:
    s, sim, env = a.spec, a.simulation, a.spec.envelope
    e = sim.electricity_kwh
    area = sim.floor_area_m2
    roof_colour = (f"{env.roof_absorptance:g} assumed, not given"
                   if env.roof_solar_absorptance is None else f"{env.roof_solar_absorptance:g}")
    out = [
        f"# Building performance assessment: {s.name}",
        "",
        f"**Location:** {a.city} (NCC climate zone {a.ncc_zone})  ",
        f"**Building:** {s.storeys}-storey Class 5 office, {s.length_m:g} m x {s.width_m:g} m "
        f"footprint, {area:,.0f} m2 floor area  ",
        f"**Window-to-wall ratio:** N {s.wwr.north:.0%}, E {s.wwr.east:.0%}, "
        f"S {s.wwr.south:.0%}, W {s.wwr.west:.0%}  ",
        f"**Fabric:** roof R{env.roof_r:g} (solar absorptance {roof_colour}), "
        f"walls R{env.wall_r:g}, glazing U{env.glazing_u:g} / SHGC {env.glazing_shgc:g}",
        "",
        "## Annual energy performance (EnergyPlus simulation)",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Energy use intensity | {sim.eui_kwh_m2:.1f} kWh/m2.yr |",
        f"| Heating electricity | {e.heating / area:.1f} kWh/m2.yr |",
        f"| Cooling electricity | {e.cooling / area:.1f} kWh/m2.yr |",
        f"| Lighting electricity | {e.lighting / area:.1f} kWh/m2.yr |",
        f"| Equipment electricity | {e.equipment / area:.1f} kWh/m2.yr |",
        f"| Heating load (thermal) | {sim.heating_load_kwh_m2:.1f} kWh/m2.yr |",
        f"| Cooling load (thermal) | {sim.cooling_load_kwh_m2:.1f} kWh/m2.yr |",
        f"| Peak electrical demand | {sim.peak_electricity_kw:.1f} kW ({sim.peak_w_m2:.1f} W/m2) |",
        "",
        f"## NCC Section J building-fabric checks ({a.compliance.ncc_version})",
        "",
        f"**Overall (checks assessed): {a.compliance.overall.upper()}**",
        "",
        "| Clause | Requirement | Actual | Result |",
        "|---|---|---|---|",
    ]
    for c in a.compliance.checks:
        actual = c.actual + (f" ({c.note})" if c.note else "")
        out.append(f"| {c.clause} {c.title} | {c.required} | {actual} | {STATUS[c.status]} |")
    out += ["", "Not assessed: " + "; ".join(
        f"{n['clause']} ({n['reason']})" for n in a.compliance.not_assessed)]

    if a.reference:
        r = a.reference
        verdict = "uses no more" if r.proposed_within_reference else "uses more"
        out += [
            "", "## Comparison with a Deemed-to-Satisfy reference building", "",
            f"The proposed building {verdict} energy than the DTS-fabric reference "
            f"({r.proposed_eui_kwh_m2:.1f} vs {r.reference_eui_kwh_m2:.1f} kWh/m2.yr, "
            f"{r.difference_pct:+.1f}%).",
        ]
        if r.proposed_ghg_kg is not None:
            out.append(f"Annual emissions: {r.proposed_ghg_kg / 1000:.1f} t CO2-e proposed vs "
                       f"{r.reference_ghg_kg / 1000:.1f} t CO2-e reference "
                       f"({r.ghg_factor_kgco2e_per_gj:g} kgCO2-e/GJ, Spec 34 Table S34C3).")
        ref_env = r.reference_envelope
        out += [f"Reference fabric: roof R{ref_env['roof_r']:g}, walls R{ref_env['wall_r']:g}, "
                f"glazing U{ref_env['glazing_u']:g}.", "", f"_{r.note}_"]

    if a.retrofits is not None:
        out += ["", "## Retrofit options (each simulated on its own)", "",
                "| Rank | Measure | New EUI | Saving |", "|---|---|---|---|"]
        for i, m in enumerate(a.retrofits, start=1):
            out.append(f"| {i} | {m.description} | {m.eui_kwh_m2:.1f} kWh/m2.yr | "
                       f"{m.saving_kwh:,.0f} kWh/yr ({m.saving_pct:.1f}%) |")

    out += ["", "---", f"_{a.disclaimer}_", ""]
    return "\n".join(out)
