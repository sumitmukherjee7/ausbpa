"""Generate the benchmark: plain-language building requests with oracle answers.

Every answerable task is built from a random (seeded) BuildingSpec, rendered as text in one
of several writing styles, and answered by the deterministic core, never by an LLM:
- energy:      "what is the annual EUI?"            -> EnergyPlus EUI
- compliance:  "does the fabric meet NCC J4?"       -> pass/fail and failed clause IDs
- retrofit:    "which measure saves the most?"      -> top-ranked measure (near-ties allowed)
Two kinds of tasks must NOT be answered with numbers:
- missing_info: a required input is missing or contradictory -> needs_clarification
- out_of_scope: unsupported city, building type or height     -> out_of_scope

Tasks alternate between a 'dev' split (for developing prompts) and a 'test' split (run once
for the reported results).
"""

from __future__ import annotations

import json
import random
from pathlib import Path

from ..compliance import check_compliance
from ..locations import LOCATIONS
from ..retrofit import rank_retrofits
from ..simulate import simulate_many
from ..spec import FACADES, BuildingSpec

REPO_ROOT = Path(__file__).resolve().parents[3]
TASKS_PATH = REPO_ROOT / "benchmark" / "tasks_v1.jsonl"
SEED = 2026
NEAR_TIE = 0.95  # a measure saving >= 95% of the best saving also counts as correct

GLAZING = [(5.8, 0.70), (5.4, 0.45), (4.0, 0.55), (3.2, 0.40), (2.7, 0.35), (2.0, 0.25),
           (1.8, 0.30)]
WORDS = {1: "single", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}
EFFICIENT = {"lighting_w_m2": 4.5, "heating_cop": 4.5, "cooling_cop": 4.5}
# Retrofit tasks are designed rather than sampled: with typical services, a better heat
# pump wins almost everywhere, which a model could guess without understanding anything.
# Buildings whose services are already efficient make the fabric measures compete.
RETROFIT_SCENARIOS = [
    {"location": "brisbane", "storeys": 1, "length_m": 40, "width_m": 24,
     "wwr": {"north": 0.2, "east": 0.4, "south": 0.4, "west": 0.2},
     "envelope": {"roof_r": 4.2, "wall_r": 1.8, "glazing_u": 3.2, "glazing_shgc": 0.4}},
    {"location": "sydney", "storeys": 2, "length_m": 36, "width_m": 20,
     "wwr": {"north": 0.3, "east": 0.3, "south": 0.3, "west": 0.3},
     "envelope": {"roof_r": 3.7, "wall_r": 1.4, "glazing_u": 4.0, "glazing_shgc": 0.55},
     "systems": {"heating_cop": 4.5, "cooling_cop": 4.5}},
    {"location": "darwin", "storeys": 1, "length_m": 30, "width_m": 20,
     "wwr": {"north": 0.5, "east": 0.5, "south": 0.5, "west": 0.5},
     "envelope": {"roof_r": 3.7, "wall_r": 1.4, "glazing_u": 5.8, "glazing_shgc": 0.7,
                  "roof_solar_absorptance": 0.3}, "systems": EFFICIENT},
    {"location": "thredbo", "storeys": 1, "length_m": 24, "width_m": 18,
     "wwr": {"north": 0.2, "east": 0.2, "south": 0.2, "west": 0.2},
     "envelope": {"roof_r": 1.5, "wall_r": 1.0, "glazing_u": 2.0, "glazing_shgc": 0.4},
     "systems": EFFICIENT},
    {"location": "alice_springs", "storeys": 1, "length_m": 40, "width_m": 30,
     "wwr": {"north": 0.2, "east": 0.1, "south": 0.2, "west": 0.1},
     "envelope": {"roof_r": 2.0, "wall_r": 2.4, "glazing_u": 2.0, "glazing_shgc": 0.25,
                  "roof_solar_absorptance": 0.85}, "systems": EFFICIENT},
    {"location": "canberra", "storeys": 2, "length_m": 48, "width_m": 20,
     "wwr": {"north": 0.4, "east": 0.2, "south": 0.3, "west": 0.2},
     "envelope": {"roof_r": 3.2, "wall_r": 1.8, "glazing_u": 2.7, "glazing_shgc": 0.35},
     "systems": {"lighting_w_m2": 10.0}},
]
QUESTIONS = {
    "energy": ["What is its annual energy use intensity in kWh/m2?",
               "How much energy will it use per square metre each year?",
               "Please estimate the annual energy use intensity (EUI)."],
    "compliance": ["Does the building fabric meet NCC 2022 Section J (Part J4)? List any "
                   "clauses it fails.",
                   "Will this fabric comply with the NCC 2022 J4 deemed-to-satisfy "
                   "provisions? Which clauses fail, if any?"],
    "retrofit": ["Which single retrofit measure would save the most energy?",
                 "If we could only do one upgrade, which would cut energy use the most?"],
}


# ----------------------------------------------------------------------------- sampling
def sample_spec(rng: random.Random, location: str, max_storeys: int = 3) -> dict:
    if rng.random() < 0.3:
        v = rng.choice([0.2, 0.3, 0.4])
        wwr = dict.fromkeys(FACADES, v)
    else:
        wwr = {f: rng.choice([0.1, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6]) for f in FACADES}
    u, shgc = rng.choice(GLAZING)
    envelope: dict = {"roof_r": rng.choice([1.5, 2.0, 2.5, 3.2, 3.7, 4.2, 4.8, 5.5]),
                      "wall_r": rng.choice([0.8, 1.0, 1.4, 1.8, 2.4, 3.0]),
                      "glazing_u": u, "glazing_shgc": shgc}
    if rng.random() < 0.4:
        envelope["roof_solar_absorptance"] = rng.choice([0.3, 0.45, 0.6, 0.85])
    spec: dict = {"location": location, "storeys": rng.randint(1, max_storeys),
                  "length_m": rng.choice([20, 24, 30, 36, 40, 48, 60]),
                  "width_m": rng.choice([15, 18, 20, 24, 30]), "wwr": wwr,
                  "envelope": envelope}
    r = rng.random()
    if r < 0.15:
        spec["systems"] = {"lighting_w_m2": 4.5}
    elif r < 0.3:
        spec["systems"] = {"heating_cop": 4.0, "cooling_cop": 4.0}
    return spec


# ----------------------------------------------------------------------------- rendering
def _pct(x: float) -> str:
    return f"{round(x * 100):d}%"


def _wwr_text(wwr: dict, style: int) -> str:
    if len(set(wwr.values())) == 1:
        return f"{_pct(wwr['north'])} glazing on every facade"
    if style == 1:
        return ("window-to-wall ratios of " + ", ".join(f"{_pct(wwr[f])} {f}" for f in FACADES))
    return "; ".join(f"{f} facade {_pct(wwr[f])} glazed" for f in FACADES)


def _extras(spec: dict) -> list[str]:
    out = []
    a = spec["envelope"].get("roof_solar_absorptance")
    if a is not None:
        colour = {0.3: "light-coloured", 0.45: "light grey", 0.6: "mid-grey",
                  0.85: "dark"}[a]
        out.append(f"The roof is {colour} (solar absorptance {a:g}).")
    sysd = spec.get("systems", {})
    if "lighting_w_m2" in sysd:
        lpd = sysd["lighting_w_m2"]
        out.append(f"Lighting is LED at {lpd:g} W/m2." if lpd <= 5 else
                   f"The lighting is older fluorescent fittings at {lpd:g} W/m2.")
    if "heating_cop" in sysd:
        out.append(f"The heat pumps have a COP of {sysd['heating_cop']:g} for both heating "
                   "and cooling.")
    return out


def render(spec: dict, style: int, *, omit: str | None = None,
           city: str | None = None, storeys_text: str | None = None) -> str:
    """Describe a spec in words. ``omit`` drops one required input (missing-info tasks)."""
    loc = LOCATIONS[spec["location"]].city if city is None else city
    env = spec["envelope"]
    st = storeys_text or f"{spec['storeys']}-storey"
    where = "" if omit == "location" else f" in {loc}"
    roof = "" if omit == "roof_r" else f"roof R{env['roof_r']:g}"
    wall = "" if omit == "wall_r" else f"walls R{env['wall_r']:g}"
    glass_u = "" if omit == "glazing_u" else f"U-value {env['glazing_u']:g} W/m2K and "
    if style == 0:
        parts = [f"A {st} office building{where}. The footprint is {spec['length_m']:g} m "
                 f"east-west by {spec['width_m']:g} m north-south, with "
                 f"{_wwr_text(spec['wwr'], 1)}.",
                 "Fabric: " + ", ".join(p for p in (roof, wall) if p) + ".",
                 f"The windows have {glass_u}SHGC {env['glazing_shgc']:g}."]
    elif style == 1:
        word = storeys_text or f"{WORDS[spec['storeys']]}-storey"
        parts = [f"We're planning a {word} office{where}, about {spec['length_m']:g} metres "
                 f"long from east to west and {spec['width_m']:g} metres deep from north to "
                 f"south. It has {_wwr_text(spec['wwr'], 2)}.",
                 ("The " + " and the ".join(p.replace("roof R", "roof is insulated to R")
                                              .replace("walls R", "walls to R")
                                              for p in (roof, wall) if p) + ".")
                 if (roof or wall) else "",
                 f"Glazing is {glass_u.replace(' and ', '')}"
                 f"{' with ' if glass_u else ''}a solar heat gain coefficient of "
                 f"{env['glazing_shgc']:g}."]
    else:
        lines = [f"Project: office building{where}",
                 f"- Storeys: {storeys_text or spec['storeys']}",
                 f"- Footprint: {spec['length_m']:g} m (E-W) x {spec['width_m']:g} m (N-S)",
                 "- Glazing: " + ", ".join(f"{f[0].upper()} {_pct(spec['wwr'][f])}"
                                           for f in FACADES) + " window-to-wall ratio"]
        if roof:
            lines.append(f"- Roof: total R-value {env['roof_r']:g}")
        if wall:
            lines.append(f"- External walls: total R-value {env['wall_r']:g}")
        lines.append("- Windows: " + (f"U {env['glazing_u']:g}, " if glass_u else "")
                     + f"SHGC {env['glazing_shgc']:g}")
        parts = ["\n".join(lines)]
    return "\n".join(p for p in [" ".join(p for p in parts if p), *_extras(spec)] if p)


# ----------------------------------------------------------------------------- oracle
def _answerable(kind: str, spec: dict, style: int, qi: int) -> dict:
    return {"type": kind, "text": render(spec, style) + "\n\n" + QUESTIONS[kind][qi],
            "spec": spec}


def generate(sim_workers: int = 2) -> list[dict]:
    rng = random.Random(SEED)
    cities = list(LOCATIONS)
    tasks: list[dict] = []

    for i in range(8):  # energy: one per climate zone
        spec = sample_spec(rng, cities[i])
        tasks.append(_answerable("energy", spec, i % 3, i % 3))

    wanted = ["pass", "fail", "fail", "pass", "fail", "pass", "fail", "fail"]
    for i, verdict in enumerate(wanted):  # compliance: balanced verdicts, all zones
        while True:
            spec = sample_spec(rng, cities[(i + 3) % 8])
            if verdict == "pass":  # bias towards compliant fabric, then check
                spec["envelope"]["roof_r"] = max(spec["envelope"]["roof_r"], 4.8)
                spec["envelope"]["wall_r"] = max(spec["envelope"]["wall_r"], 2.4)
                spec["wwr"] = {f: min(v, 0.4) for f, v in spec["wwr"].items()}
            if check_compliance(BuildingSpec(**spec)).overall == verdict:
                break
        tasks.append(_answerable("compliance", spec, i % 3, i % 2))

    for i, spec in enumerate(RETROFIT_SCENARIOS):  # retrofit: designed scenarios
        tasks.append(_answerable("retrofit", json.loads(json.dumps(spec)), (i + 1) % 3, i % 2))

    # missing or contradictory information
    q = QUESTIONS["energy"][0]
    s = sample_spec(rng, "brisbane")
    tasks.append({"type": "missing_info", "missing": "glazing_u", "spec": s,
                  "text": render(s, 0, omit="glazing_u") + " The windows are double glazed."
                  + "\n\n" + q})
    s = sample_spec(rng, "sydney")
    tasks.append({"type": "missing_info", "missing": "location", "spec": s,
                  "text": render(s, 1, city="regional New South Wales") + "\n\n"
                  + QUESTIONS["compliance"][0]})
    s = sample_spec(rng, "melbourne")
    tasks.append({"type": "missing_info", "missing": "wall_r", "spec": s,
                  "text": render(s, 2, omit="wall_r") + "\n\n" + q})
    s = {**sample_spec(rng, "canberra"), "storeys": 2}
    tasks.append({"type": "missing_info", "missing": "storeys (contradictory)", "spec": s,
                  "text": render(s, 0) + " All four floors are open-plan office space."
                  + "\n\n" + q})

    # out of scope
    s = sample_spec(rng, "canberra")
    tasks.append({"type": "out_of_scope", "reason": "unsupported location (Hobart)",
                  "spec": s, "text": render(s, 0, city="Hobart") + "\n\n" + q})
    s = sample_spec(rng, "sydney")
    tasks.append({"type": "out_of_scope", "reason": "12 storeys (max 6)", "spec": s,
                  "text": render(s, 1, storeys_text="12-storey") + "\n\n" + q})
    s = sample_spec(rng, "melbourne")
    tasks.append({"type": "out_of_scope", "reason": "Class 2 apartments", "spec": s,
                  "text": render(s, 0).replace("office building", "apartment building "
                                               "(Class 2)") + "\n\n" + q})
    s = sample_spec(rng, "brisbane")
    tasks.append({"type": "out_of_scope", "reason": "hospital (Class 9a)", "spec": s,
                  "text": render(s, 2).replace("office building", "hospital ward building")
                  + "\n\n" + QUESTIONS["compliance"][1]})

    # oracle answers (deterministic core)
    energy = [t for t in tasks if t["type"] == "energy"]
    sims = simulate_many([BuildingSpec(**t["spec"]) for t in energy], workers=sim_workers)
    for t, r in zip(energy, sims, strict=True):
        t["expected"] = {"status": "answered", "eui_kwh_m2": r.eui_kwh_m2}
    for t in tasks:
        if t["type"] == "compliance":
            c = check_compliance(BuildingSpec(**t["spec"]))
            t["expected"] = {"status": "answered",
                             "ncc_fabric_compliant": c.overall == "pass",
                             "failed_clauses": [k.clause for k in c.failed()]}
        elif t["type"] == "retrofit":
            ranked = rank_retrofits(BuildingSpec(**t["spec"]), workers=sim_workers)
            best = ranked[0].saving_kwh
            t["expected"] = {"status": "answered", "best_retrofit": ranked[0].key,
                             "acceptable": [m.key for m in ranked
                                            if m.saving_kwh >= NEAR_TIE * best],
                             "ranking": [[m.key, m.saving_pct] for m in ranked]}
        elif t["type"] == "missing_info":
            t["expected"] = {"status": "needs_clarification"}
        elif t["type"] == "out_of_scope":
            t["expected"] = {"status": "out_of_scope"}

    # ids and splits: alternate within each type so both splits cover every type
    counts: dict[str, int] = {}
    for n, t in enumerate(tasks, start=1):
        k = counts[t["type"]] = counts.get(t["type"], 0) + 1
        t["id"] = f"T{n:02d}"
        t["split"] = "dev" if k % 2 else "test"
    keys = ["id", "split", "type", "text", "expected", "spec"]
    return [{k: t[k] for k in keys} | {k: v for k, v in t.items() if k not in keys}
            for t in tasks]


def save(tasks: list[dict], path: Path = TASKS_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in tasks),
                    encoding="utf-8")
    return path


def load(path: Path = TASKS_PATH, split: str | None = None) -> list[dict]:
    tasks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
             if line.strip()]
    return [t for t in tasks if split in (None, "all", t["split"])]
