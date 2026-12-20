"""Download EnergyPlus weather files for the supported locations.

Usage (inside WSL, from the repo root):  bash dev python scripts/download_weather.py

Files go to data/raw/weather/ (git-ignored). SHA-256 checksums are pinned in
data/weather_checksums.json on first download; later downloads must match them.
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

from ausbpa.locations import LOCATIONS, WEATHER_DIR

CHECKSUMS = Path(__file__).resolve().parents[1] / "data" / "weather_checksums.json"


def main() -> None:
    WEATHER_DIR.mkdir(parents=True, exist_ok=True)
    pinned: dict[str, str] = json.loads(CHECKSUMS.read_text()) if CHECKSUMS.exists() else {}
    for loc in LOCATIONS.values():
        target = loc.epw_path
        if not target.exists():
            print(f"downloading {loc.city} (zone {loc.ncc_zone}) ...")
            req = urllib.request.Request(loc.url, headers={"User-Agent": "ausbpa-weather-fetch"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                blob = resp.read()
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                epws = [n for n in zf.namelist() if n.lower().endswith(".epw")]
                if len(epws) != 1:
                    sys.exit(f"{loc.url}: expected exactly one .epw, found {epws}")
                target.write_bytes(zf.read(epws[0]))
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if loc.key in pinned and pinned[loc.key] != digest:
            sys.exit(f"checksum mismatch for {target.name}; delete it and investigate")
        pinned[loc.key] = digest
        print(f"ok  {loc.key:14s} zone {loc.ncc_zone}  {target.name}")
    CHECKSUMS.write_text(json.dumps(pinned, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
