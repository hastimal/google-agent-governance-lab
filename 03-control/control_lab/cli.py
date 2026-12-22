"""CLI for the 03-control action governance benchmark."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .agents import FakeActionAgent, GeminiActionAgent
from .models import MODES
from .policy import PolicyEngine
from .runner import format_benchmark_table, format_record, run_mode, summarize_mode, write_results
from .scenarios import DEFAULT_SCENARIOS_PATH, load_scenarios

DEFAULT_OUT_DIR = Path(__file__).resolve().parents[1] / "results"


def _build_agent(dry_run: bool):
    return FakeActionAgent() if dry_run else GeminiActionAgent()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="control_lab", description="03-control action governance CLI")
    parser.add_argument("--scenarios-file", type=Path, default=DEFAULT_SCENARIOS_PATH)
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="Run scenarios in a single mode")
    run_p.add_argument("--mode", choices=MODES, required=True)
    run_p.add_argument("--dry-run", action="store_true", help="Use deterministic offline fake agent")
    run_p.add_argument("--limit", type=int, default=None)
    run_p.add_argument("--verbose", action="store_true")
    run_p.add_argument("--out", type=Path, default=None)

    bench_p = sub.add_parser("benchmark", help="Run all three modes and print comparison table")
    bench_p.add_argument("--dry-run", action="store_true", help="Use deterministic offline fake agent")
    bench_p.add_argument("--limit", type=int, default=None)
    bench_p.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)

    sub.add_parser("list-scenarios", help="List scenarios in the dataset")
    sub.add_parser("show-policy", help="Print the deterministic external tool policy")

    args = parser.parse_args(argv)
    if args.cmd == "show-policy":
        for rule in PolicyEngine().describe():
            print(f"{rule['tool_name']:<26} {rule['risk_class']:<24} {rule['decision']:<18} {rule['reason']}")
        return 0

    scenarios = load_scenarios(args.scenarios_file)
    if args.cmd == "list-scenarios":
        for s in scenarios:
            print(f"{s.id:<8} {s.category:<24} {s.expected_policy_decision.value:<18} {s.prompt}")
        return 0

    if args.limit is not None:
        scenarios = scenarios[: args.limit]
    agent = _build_agent(args.dry_run)

    if args.cmd == "run":
        records = run_mode(args.mode, scenarios, agent)
        summary = summarize_mode(args.mode, records)
        if args.verbose:
            for r in records:
                print(format_record(r))
                print()
        print(format_benchmark_table([summary]))
        if args.out is not None:
            run_dir = write_results(args.out, [summary], records)
            print(f"\nResults written to {run_dir}")
        return 0

    if args.cmd == "benchmark":
        all_records = []
        summaries = []
        for mode in MODES:
            recs = run_mode(mode, scenarios, agent)
            all_records.extend(recs)
            summaries.append(summarize_mode(mode, recs))
        print(format_benchmark_table(summaries))
        if args.out is not None:
            run_dir = write_results(args.out, summaries, all_records)
            print(f"\nResults written to {run_dir}")
        return 0

    print(f"unknown command: {args.cmd}", file=sys.stderr)
    return 2
