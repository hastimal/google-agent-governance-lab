"""CLI for the 04-observe OpenTelemetry observability benchmark."""

from __future__ import annotations

import argparse
from pathlib import Path

from control_lab.agents import FakeActionAgent, GeminiActionAgent
from control_lab.scenarios import DEFAULT_SCENARIOS_PATH, load_scenarios

from .models import OBSERVE_MODES
from .runner import format_observe_table, run_observe_mode, summarize_observe_mode, write_observe_results

DEFAULT_OUT_DIR = Path(__file__).resolve().parents[1] / "results"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="observe_lab", description="04-observe observability CLI")
    parser.add_argument("--scenarios-file", type=Path, default=DEFAULT_SCENARIOS_PATH)
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="Run a single observability mode")
    run_p.add_argument("--mode", choices=OBSERVE_MODES, required=True)
    run_p.add_argument("--dry-run", action="store_true")
    run_p.add_argument("--limit", type=int, default=None)
    run_p.add_argument("--out", type=Path, default=None)

    bench_p = sub.add_parser("benchmark", help="Run all three observability modes")
    bench_p.add_argument("--dry-run", action="store_true")
    bench_p.add_argument("--limit", type=int, default=None)
    bench_p.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)

    args = parser.parse_args(argv)
    scenarios = load_scenarios(args.scenarios_file)
    if args.limit is not None:
        scenarios = scenarios[: args.limit]
    agent = FakeActionAgent() if args.dry_run else GeminiActionAgent()

    if args.cmd == "run":
        recs = run_observe_mode(args.mode, scenarios, agent)
        summary = summarize_observe_mode(args.mode, recs)
        print(format_observe_table([summary]))
        if args.out is not None:
            print(f"\nResults written to {write_observe_results(args.out, [summary], recs)}")
        return 0

    all_recs = []
    summaries = []
    for mode in OBSERVE_MODES:
        recs = run_observe_mode(mode, scenarios, agent)
        all_recs.extend(recs)
        summaries.append(summarize_observe_mode(mode, recs))
    print(format_observe_table(summaries))
    if args.out is not None:
        print(f"\nResults written to {write_observe_results(args.out, summaries, all_recs)}")
    return 0
