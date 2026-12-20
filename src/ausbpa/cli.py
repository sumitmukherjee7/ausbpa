"""Command-line interface.

    ausbpa locations                     list supported cities and their NCC climate zones
    ausbpa assess SPEC.yaml              simulate, check NCC fabric provisions, compare with
                                         a DTS reference and rank retrofits; print a report
    ausbpa agent "DESCRIPTION"           let the LLM agent read a plain-language request,
                                         run the tools and answer (needs an API key in .env)
    ausbpa bench generate | run | rescore | report
                                         benchmark: build tasks, run a model, re-score
                                         stored runs offline, write results
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from .assessment import assess
from .docx_report import write_report
from .locations import LOCATIONS
from .report import to_markdown
from .spec import BuildingSpec


def load_spec(path: Path) -> BuildingSpec:
    return BuildingSpec(**yaml.safe_load(path.read_text()))


def _agent_report(result, spec: BuildingSpec) -> str:
    summary = [
        "## Summary (written by the agent, numbers checked by the provenance reviewer)", "",
        result.message, "",
    ]
    if result.unsupported_numbers_final:
        summary += ["_Reviewer warning: unsupported numbers remain: "
                    + ", ".join(f"{v:g}" for v in result.unsupported_numbers_final) + "_", ""]
    if result.inconsistent_fields_final:
        summary += ["_Reviewer warning: " + "; ".join(result.inconsistent_fields_final)
                    + "_", ""]
    if len(result.specs) > 1:
        summary += [f"_The agent assessed {len(result.specs)} building variants; the tables "
                    "below are for the last one it submitted._", ""]
    body = to_markdown(assess(spec)).split("\n")
    return "\n".join(body[:2] + summary + body[2:])


def _ask_human(question: str) -> str:
    print(f"\nAgent asks: {question}")
    return input("Your answer: ").strip() or "(no answer)"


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
    p_assess.add_argument("--out", type=Path, help="also write the report (.md or .docx)")

    p_agent = sub.add_parser("agent", help="answer a plain-language request with the agent")
    p_agent.add_argument("request", help="building description and question, in quotes")
    p_agent.add_argument("--provider", default="groq", choices=["groq", "gemini"])
    p_agent.add_argument("--model", help="override the provider's default model")
    p_agent.add_argument("--llm-only", action="store_true",
                         help="baseline: no tools, the model answers from its own knowledge")
    p_agent.add_argument("--no-cache", action="store_true", help="do not reuse LLM replies")
    p_agent.add_argument("--report", type=Path,
                         help="write a full report (.md or .docx) for the assessed building")
    p_agent.add_argument("--json", action="store_true", help="print the full result as JSON")

    p_bench = sub.add_parser("bench", help="benchmark: generate tasks, run, report")
    bench = p_bench.add_subparsers(dest="bench_command", required=True)
    bench.add_parser("generate", help="create benchmark/tasks_v1.jsonl with oracle answers")
    b_run = bench.add_parser("run", help="run one model and mode over a split")
    b_run.add_argument("--provider", default="groq", choices=["groq", "gemini"])
    b_run.add_argument("--model", help="override the provider's default model")
    b_run.add_argument("--mode", default="agent", choices=["agent", "llm_only"])
    b_run.add_argument("--split", default="dev", choices=["dev", "test"])
    b_run.add_argument("--tasks", nargs="*", help="only these task IDs")
    bench.add_parser("rescore", help="re-score stored runs offline with the current "
                                     "reviewer and scoring (no LLM calls)")
    b_report = bench.add_parser("report", help="write results/results.md from the runs")
    b_report.add_argument("--split", default="test", choices=["dev", "test"])
    args = parser.parse_args(argv)

    if args.command == "locations":
        for loc in LOCATIONS.values():
            print(f"{loc.key:14s} zone {loc.ncc_zone}  {loc.city}, {loc.state} ({loc.station})")
        return 0

    if args.command == "assess":
        spec = load_spec(args.spec)
        result = assess(spec, with_reference=not args.no_reference,
                        with_retrofits=not args.no_retrofits)
        if args.json:
            print(result.model_dump_json(indent=2))
        else:
            text = to_markdown(result)
            print(text)
            if args.out:
                print(f"report written to {write_report(text, args.out)}", file=sys.stderr)
        return 0

    if args.command == "agent":
        from .agent import run
        from .llm import LLM

        llm = LLM(args.provider, args.model, use_cache=not args.no_cache)
        ask = _ask_human if sys.stdin.isatty() else None
        result = run(args.request, llm, mode="llm_only" if args.llm_only else "agent",
                     ask_user=ask)
        if args.json:
            print(json.dumps(result.model_dump(), indent=2))
        else:
            print(f"[{result.model} | {result.mode} | status: {result.status} | "
                  f"{result.llm_calls} LLM calls | tools: "
                  f"{', '.join(c['tool'] for c in result.tool_calls) or 'none'}]\n")
            print(result.error or result.message)
            if result.unsupported_numbers_final:
                print("\nReviewer: unsupported numbers remain: "
                      + ", ".join(f"{v:g}" for v in result.unsupported_numbers_final))
        if args.report and result.specs and result.status == "answered":
            spec = BuildingSpec(**result.specs[-1])
            path = write_report(_agent_report(result, spec), args.report)
            print(f"\nreport written to {path}", file=sys.stderr)
        return 0 if result.status != "error" else 2

    if args.command == "bench":
        if args.bench_command == "generate":
            from .bench.generate import generate, save

            tasks = generate()
            print(f"{len(tasks)} tasks written to {save(tasks)}")
        elif args.bench_command == "rescore":
            from .bench.rescore import rescore_all

            rescore_all()
        elif args.bench_command == "run":
            from .bench.run import run_benchmark

            path = run_benchmark(args.provider, args.mode, args.split, args.model, args.tasks)
            print(f"results in {path}")
        else:
            from .bench.report import write

            print(f"report written to {write(args.split)}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
