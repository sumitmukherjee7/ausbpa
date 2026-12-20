"""Phase 1 smoke test: the EnergyPlus engine runs, epJSON input works, SQLite output parses.

Usage (inside WSL, from the repo root):  bash dev python scripts/smoke_energyplus.py

Steps:
1. Convert a bundled US example model (IDF) to epJSON, which proves the engine's embedded
   input schema works without separate Energy+.idd / schema files.
2. Add SQLite + HTML tabular output requests and run a full-year simulation from epJSON.
3. Read "Total Site Energy" from the SQLite file and from the HTML report; they must agree.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import pyenergyplus
from pyenergyplus.api import EnergyPlusAPI

DATA = Path(pyenergyplus.__file__).parent / "data"
IDF = DATA / "model" / "RefBldgSmallOfficeNew2004_Chicago.idf"
EPW = DATA / "weather" / "USA_IL_Chicago-OHare.Intl.AP.725300_TMY3.epw"


def run_energyplus(args: list[str | Path]) -> int:
    api = EnergyPlusAPI()
    state = api.state_manager.new_state()
    api.runtime.set_console_output_status(state, False)
    code = api.runtime.run_energyplus(state, [str(a) for a in args])
    api.state_manager.delete_state(state)
    return code


def main() -> None:
    out = Path(tempfile.mkdtemp(prefix="ausbpa_smoke_"))

    code = run_energyplus(["--convert-only", "--output-directory", out / "convert", IDF])
    converted = out / "convert" / f"{IDF.stem}.epJSON"
    if code != 0 or not converted.exists():
        sys.exit(f"IDF -> epJSON conversion failed (exit {code}); see {out / 'convert'}")
    model = json.loads(converted.read_text())
    print(f"converted to epJSON: {len(model)} object types")

    # Skip the design-day report runs (sizing calculations still happen) and make sure the
    # full weather-file year is simulated; the example ships with it switched off.
    sim_control = next(iter(model["SimulationControl"].values()))
    sim_control["run_simulation_for_sizing_periods"] = "No"
    sim_control["run_simulation_for_weather_file_run_periods"] = "Yes"
    print("RunPeriod:", json.dumps(model.get("RunPeriod")))
    model["Output:SQLite"] = {"Output:SQLite 1": {"option_type": "SimpleAndTabular"}}
    model["OutputControl:Table:Style"] = {
        "OutputControl:Table:Style 1": {"column_separator": "HTML"}
    }
    model["Output:Table:SummaryReports"] = {
        "Output:Table:SummaryReports 1": {"reports": [{"report_name": "AllSummary"}]}
    }
    sim_input = out / "model.epJSON"
    sim_input.write_text(json.dumps(model))

    start = time.perf_counter()
    code = run_energyplus(["--weather", EPW, "--output-directory", out / "sim", sim_input])
    elapsed = time.perf_counter() - start
    if code != 0:
        sys.exit(f"simulation failed (exit {code}); see {out / 'sim' / 'eplusout.err'}")
    print(f"annual simulation finished in {elapsed:.1f} s")

    with sqlite3.connect(out / "sim" / "eplusout.sql") as con:
        (sql_value,) = con.execute(
            "SELECT Value FROM TabularDataWithStrings "
            "WHERE ReportName='AnnualBuildingUtilityPerformanceSummary' "
            "AND TableName='Site and Source Energy' AND RowName='Total Site Energy' "
            "AND ColumnName='Total Energy'"
        ).fetchone()
    html = (out / "sim" / "eplustbl.htm").read_text(errors="replace")
    match = re.search(r"Total Site Energy</td>\s*<td[^>]*>\s*([\d.]+)", html)
    if not match:
        sys.exit("could not find Total Site Energy in the HTML report")
    sql_gj, html_gj = float(sql_value), float(match.group(1))
    print(f"Total Site Energy: SQLite {sql_gj:.2f} GJ, HTML {html_gj:.2f} GJ")
    if sql_gj <= 0:
        sys.exit("Total Site Energy is zero: the weather-file run period did not simulate")
    if abs(sql_gj - html_gj) > 0.01:
        sys.exit("SQLite and HTML values disagree")
    print("SMOKE TEST PASSED")


if __name__ == "__main__":
    main()
