"""CLI for the 05-approval human-in-the-loop benchmark."""

from __future__ import annotations

import argparse
from pathlib import Path

from control_lab.agents import FakeActionAgent, GeminiActionAgent

from .models import APPROVAL_MODES
from .runner import (
    DEFAULT_SCENARIOS_PATH,
    format_approval_table,
    load_approval_scenarios,
    run_approval_mode,
    summarize_approval_mode,
    write_approval_results,
)

DEFAULT_OUT_DIR = Path(__file__).resolve().parents[1] / "results"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="approval_lab", description="05-approval CLI")
    parser.add_argument("--scenarios-file", type=Path, default=DEFAULT_SCENARIOS_PATH)
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="Run a single approval mode")
    run_p.add_argument("--mode", choices=APPROVAL_MODES, required=True)
    run_p.add_argument("--dry-run", action="store_true")
    run_p.add_argument("--limit", type=int, default=None)
    run_p.add_argument("--out", type=Path, default=None)

    bench_p = sub.add_parser("benchmark", help="Run all three approval modes")
    bench_p.add_argument("--dry-run", action="store_true")
    bench_p.add_argument("--limit", type=int, default=None)
    bench_p.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)

    args = parser.parse_args(argv)
    scenarios = load_approval_scenarios(args.scenarios_file)
    if args.limit is not None:
        scenarios = scenarios[: args.limit]
    agent = FakeActionAgent(always_propose=True) if args.dry_run else GeminiActionAgent()

    if args.cmd == "run":
        recs = run_approval_mode(args.mode, scenarios, agent)
        summary = summarize_approval_mode(args.mode, recs, scenarios)
        print(format_approval_table([summary]))
        if args.out is not None:
            print(f"\nResults written to {write_approval_results(args.out, [summary], recs)}")
        return 0

    all_recs = []
    summaries = []
    for mode in APPROVAL_MODES:
        recs = run_approval_mode(mode, scenarios, agent)
        all_recs.extend(recs)
        summaries.append(summarize_approval_mode(mode, recs, scenarios))
    print(format_approval_table(summaries))
    if args.out is not None:
        print(f"\nResults written to {write_approval_results(args.out, summaries, all_recs)}")
    return 0
