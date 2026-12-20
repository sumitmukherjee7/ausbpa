"""Run EnergyPlus on a BuildingSpec and return a compact, cached result.

Each simulation runs in a fresh ``python -m ausbpa.simulate`` subprocess (EnergyPlus keeps
global state inside its library, so process isolation is the safe way to run many models);
a thread pool runs several subprocesses in parallel. Results are cached on
disk keyed by a hash of the exact model, weather file and engine version, so repeated
runs of the same building (common across benchmark tasks and ablations) are free.
"""

from __future__ import annotations

import concurrent.futures as cf
import contextlib
import functools
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from pydantic import BaseModel

from .locations import get_location
from .model import ENERGYPLUS_VERSION, build_model
from .spec import BuildingSpec

RESULT_SCHEMA = "1"
J_PER_KWH = 3.6e6
GJ_TO_KWH = 277.7778


def cache_dir() -> Path:
    default = Path.home() / ".cache" / "ausbpa" / "sims"
    path = Path(os.environ.get("AUSBPA_CACHE_DIR", default))
    path.mkdir(parents=True, exist_ok=True)
    return path


class SimulationError(RuntimeError):
    pass


class EndUses(BaseModel):
    heating: float
    cooling: float
    lighting: float
    equipment: float
    total: float


class SimResult(BaseModel):
    """Annual results. Energy in kWh, intensities per m2 of conditioned floor area."""

    spec_digest: str
    location: str
    ncc_zone: int
    floor_area_m2: float
    electricity_kwh: EndUses
    eui_kwh_m2: float
    heating_load_kwh_m2: float  # thermal energy delivered by the HVAC, before COP
    cooling_load_kwh_m2: float
    peak_electricity_kw: float
    peak_w_m2: float
    energyplus_warnings: int
    runtime_s: float


# ---------------------------------------------------------------------------- worker side
def _parse_outputs(out_dir: Path) -> dict:
    # closing(): sqlite3's own context manager commits but does not close the handle
    with contextlib.closing(sqlite3.connect(out_dir / "eplusout.sql")) as con:
        rows = con.execute(
            "SELECT RowName, Value FROM TabularDataWithStrings "
            "WHERE ReportName='AnnualBuildingUtilityPerformanceSummary' AND TableName='End Uses' "
            "AND ColumnName='Electricity' AND Units='GJ'"
        ).fetchall()
        end_uses_gj = {name.strip(): float(val) for name, val in rows if val.strip()}
        (peak_j,) = con.execute(
            "SELECT MAX(d.Value) FROM ReportData d JOIN ReportDataDictionary k "
            "ON d.ReportDataDictionaryIndex = k.ReportDataDictionaryIndex "
            "WHERE k.Name='Electricity:Facility' AND k.ReportingFrequency='Hourly'"
        ).fetchone()
        loads = dict(con.execute(
            "SELECT k.Name, SUM(d.Value) FROM ReportData d JOIN ReportDataDictionary k "
            "ON d.ReportDataDictionaryIndex = k.ReportDataDictionaryIndex "
            "WHERE k.Name LIKE 'Zone Ideal Loads Supply Air Total %ing Energy' GROUP BY k.Name"
        ).fetchall())
    err = (out_dir / "eplusout.err").read_text(errors="replace")
    return {
        "end_uses_gj": end_uses_gj,
        "peak_j": peak_j or 0.0,
        "heating_load_j": loads.get("Zone Ideal Loads Supply Air Total Heating Energy", 0.0),
        "cooling_load_j": loads.get("Zone Ideal Loads Supply Air Total Cooling Energy", 0.0),
        "warnings": err.count("** Warning **"),
    }


def _worker_main(work_dir: str, epw: str) -> None:
    """Child-process entry point: run one model in ``work_dir`` and write result.json."""
    from pyenergyplus.api import EnergyPlusAPI  # loaded only in the child process

    work = Path(work_dir)
    api = EnergyPlusAPI()
    state = api.state_manager.new_state()
    api.runtime.set_console_output_status(state, False)
    start = time.perf_counter()
    code = api.runtime.run_energyplus(
        state, ["--weather", epw, "--output-directory", str(work / "out"),
                str(work / "model.epJSON")])
    elapsed = time.perf_counter() - start
    api.state_manager.delete_state(state)
    err_path = work / "out" / "eplusout.err"
    if code != 0:
        tail = err_path.read_text(errors="replace")[-3000:] if err_path.exists() else ""
        result = {"error": f"EnergyPlus exited with code {code}", "err_tail": tail}
    else:
        result = _parse_outputs(work / "out")
        result["runtime_s"] = elapsed
    (work / "result.json").write_text(json.dumps(result))


def _run_isolated(model: dict, epw: Path, timeout_s: int = 1800) -> dict:
    """Run one model in a fresh Python process (EnergyPlus keeps global library state)."""
    work = Path(tempfile.mkdtemp(prefix="ausbpa_run_"))
    try:
        (work / "model.epJSON").write_text(json.dumps(model))
        proc = subprocess.run(
            [sys.executable, "-m", "ausbpa.simulate", str(work), str(epw)],
            capture_output=True, text=True, timeout=timeout_s)
        result_path = work / "result.json"
        if not result_path.exists():
            return {"error": f"worker failed (exit {proc.returncode})",
                    "err_tail": proc.stderr[-3000:]}
        return json.loads(result_path.read_text())
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------- parent side
@functools.lru_cache(maxsize=32)
def _file_digest(path: str, size: int, mtime_ns: int) -> str:
    """SHA-256 of a weather file; memoised per (path, size, mtime) so a changed file is
    re-hashed but an unchanged one is read only once per process."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _cache_key(model: dict, epw: Path) -> str:
    st = epw.stat()
    h = hashlib.sha256()
    h.update(json.dumps(model, sort_keys=True).encode())
    h.update(_file_digest(str(epw), st.st_size, st.st_mtime_ns).encode())
    h.update(f"{ENERGYPLUS_VERSION}|{RESULT_SCHEMA}".encode())
    return h.hexdigest()[:24]


def _to_result(spec: BuildingSpec, raw: dict) -> SimResult:
    loc = get_location(spec.location)
    area = spec.floor_area_m2
    gj = raw["end_uses_gj"]
    eu = EndUses(
        heating=gj.get("Heating", 0.0) * GJ_TO_KWH,
        cooling=gj.get("Cooling", 0.0) * GJ_TO_KWH,
        lighting=gj.get("Interior Lighting", 0.0) * GJ_TO_KWH,
        equipment=gj.get("Interior Equipment", 0.0) * GJ_TO_KWH,
        total=gj.get("Total End Uses", 0.0) * GJ_TO_KWH,
    )
    peak_kw = raw["peak_j"] / 3600.0 / 1000.0
    return SimResult(
        spec_digest=spec.digest(), location=spec.location, ncc_zone=loc.ncc_zone,
        floor_area_m2=round(area, 2),
        electricity_kwh=EndUses(**{k: round(v, 1) for k, v in eu.model_dump().items()}),
        eui_kwh_m2=round(eu.total / area, 2),
        heating_load_kwh_m2=round(raw["heating_load_j"] / J_PER_KWH / area, 2),
        cooling_load_kwh_m2=round(raw["cooling_load_j"] / J_PER_KWH / area, 2),
        peak_electricity_kw=round(peak_kw, 2),
        peak_w_m2=round(peak_kw * 1000 / area, 2),
        energyplus_warnings=raw["warnings"], runtime_s=round(raw["runtime_s"], 2),
    )


def simulate_many(specs: list[BuildingSpec], workers: int = 2,
                  use_cache: bool = True) -> list[SimResult]:
    """Simulate several specs, reusing cached results; at most ``workers`` runs at once."""
    jobs: dict[int, tuple[dict, Path, Path]] = {}
    results: dict[int, SimResult] = {}
    for i, spec in enumerate(specs):
        model = build_model(spec)
        epw = get_location(spec.location).epw_path
        cached = cache_dir() / f"{_cache_key(model, epw)}.json"
        if use_cache and cached.exists():
            raw = json.loads(cached.read_text())
            results[i] = _to_result(spec, raw)
        else:
            jobs[i] = (model, epw, cached)
    if jobs:
        with cf.ThreadPoolExecutor(max_workers=min(workers, len(jobs))) as ex:
            futures = {ex.submit(_run_isolated, m, e): i for i, (m, e, _) in jobs.items()}
            for fut in cf.as_completed(futures):
                i = futures[fut]
                raw = fut.result()
                if "error" in raw:
                    raise SimulationError(f"{specs[i].name}: {raw['error']}\n{raw['err_tail']}")
                jobs[i][2].write_text(json.dumps(raw))
                results[i] = _to_result(specs[i], raw)
    return [results[i] for i in range(len(specs))]


def simulate(spec: BuildingSpec, use_cache: bool = True) -> SimResult:
    return simulate_many([spec], workers=1, use_cache=use_cache)[0]


if __name__ == "__main__":
    _worker_main(sys.argv[1], sys.argv[2])
