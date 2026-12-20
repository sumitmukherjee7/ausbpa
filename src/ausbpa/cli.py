"""Command-line interface.

    ausbpa locations                     list supported cities and their NCC climate zones
    ausbpa assess SPEC.yaml [--json]     simulate, check NCC fabric provisions, compare with
                                         a DTS reference and rank retrofits; print a report
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from .assessment import assess
from .locations import LOCATIONS
from .report import to_markdown
from .spec import BuildingSpec


def load_spec(path: Path) -> BuildingSpec:
    return BuildingSpec(**yaml.safe_load(path.read_text()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ausbpa", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("locations", help="list supported locations")
    p_assess = sub.add_parser("assess", help="assess a building spec (YAML)")
    p_assess.add_argument("spec", type=Path)
    p_assess.add_argument("--json", action="store_true", help="print machine-readable JSON")
    p_assess.add_argument("--no-reference", action="store_true", help="skip the reference run")
    p_assess.add_argument("--no-retrofits", action="store_true", help="skip retrofit runs")
    p_assess.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)

    if args.command == "locations":
        for loc in LOCATIONS.values():
            print(f"{loc.key:14s} zone {loc.ncc_zone}  {loc.city}, {loc.state} ({loc.station})")
        return 0

    if args.command == "assess":
        spec = load_spec(args.spec)
        result = assess(spec, with_reference=not args.no_reference,
                        with_retrofits=not args.no_retrofits)
        text = result.model_dump_json(indent=2) if args.json else to_markdown(result)
        print(text)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
