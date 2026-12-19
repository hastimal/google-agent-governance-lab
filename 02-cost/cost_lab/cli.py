"""Command-line interface.

Examples::

    python -m cost_lab run --dry-run                       # offline, simulated budget
    python -m cost_lab run --mode ungoverned,governed --scenario all
    python -m cost_lab run --mode governed --scenario runaway --budget 3000 --dry-run
    python -m cost_lab list-scenarios
    python -m cost_lab show-policy
"""

from __future__ import annotations

import argparse
import dataclasses
import sys

from . import DEFAULT_RESULTS_DIR, DEFAULT_SCENARIOS, POLICY_DIR
from .config import CostSettings
from .runner import run_matrix
from .scenarios import load_scenarios
from .transports import MODES

BAR = 30

LAB_WARNING = ("⚠ LAB ENFORCEMENT MODE: token budgets are enforced by the experiment controller, "
               "not Google Agent Gateway.")
LAB_BLOCK = "⛔ BLOCKED by LAB budget controller — not Google Agent Gateway token policy"


def blocked_banner(enforced_by: str | None) -> str:
    """Unambiguous console label for a budget block."""
    if enforced_by == "agent_gateway":
        return "⛔ BLOCKED by Google Agent Gateway token policy (HTTP 429)"
    if enforced_by == "lab_budget_controller":
        return LAB_BLOCK
    return "⛔ BLOCKED by simulated budget (dry run — not Google, not live)"


def _bar(used: int, budget: int | None) -> str:
    if not budget:
        return ""
    frac = min(1.0, used / budget)
    return "[" + "█" * int(frac * BAR) + "·" * (BAR - int(frac * BAR)) + f"] {used:,}/{budget:,}"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cost_lab", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--scenarios-file", default=str(DEFAULT_SCENARIOS))
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run modes × scenarios")
    r.add_argument("--mode", default=",".join(MODES), help=f"subset of {','.join(MODES)}")
    r.add_argument("--scenario", default="all", help="comma list or 'all'")
    r.add_argument("--budget", type=int, default=None,
                   help="override every scenario's budget (dry-run simulator; in live mode "
                        "it is reporting only and must match the gateway pools)")
    r.add_argument("--max-steps", type=int, default=None, help="lab safety cap")
    r.add_argument("--out", default=str(DEFAULT_RESULTS_DIR))
    r.add_argument("--dry-run", action="store_true", help="offline fake model + simulated budget")
    r.add_argument("-q", "--quiet", action="store_true", help="no per-step timeline")
    r.add_argument("--emit-json", action="store_true",
                   help="print the full report (summaries + steps) between markers on stdout, "
                        "so results can be collected from container logs")
    sub.add_parser("list-scenarios")
    sub.add_parser("show-policy", help="print sample gateway policy files")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        scenarios = load_scenarios(args.scenarios_file)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.cmd == "list-scenarios":
        for s in scenarios.values():
            print(f"{s.name:<12} group={s.token_group:<22} budget={s.budget_tokens:<6} "
                  f"max_steps={s.max_steps:<3} expect={s.expected_status:<16}{s.description}")
        return 0
    if args.cmd == "show-policy":
        for f in sorted(POLICY_DIR.glob("*.yaml")):
            print(f"# ---- {f.name}\n{f.read_text()}")
        return 0

    try:
        cfg = CostSettings()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    overrides = {}
    if args.budget is not None:
        overrides["budget_override"] = args.budget
    if args.max_steps is not None:
        overrides["max_steps"] = args.max_steps
    if overrides:
        cfg = dataclasses.replace(cfg, **overrides)

    modes = [m.strip() for m in args.mode.split(",") if m.strip()]
    names = list(scenarios) if args.scenario == "all" else [
        n.strip() for n in args.scenario.split(",") if n.strip()]
    unknown = [n for n in names if n not in scenarios] + [m for m in modes if m not in MODES]
    if unknown:
        print(f"error: unknown scenario/mode: {unknown}", file=sys.stderr)
        return 2
    if "governed" in modes and not args.dry_run:
        from .transports.gateway import validate_gateway_config

        try:
            validate_gateway_config(cfg.gateway_mode, cfg.gateway_url, cfg.gateway_region)
        except ValueError as exc:
            print(f"error: governed live mode: {exc} (see 02-cost/policies/README.md), "
                  "or use --dry-run", file=sys.stderr)
            return 2

    if "governed" in modes and not args.dry_run and cfg.enforcement_mode == "lab":
        print(LAB_WARNING)
    state = {"budget": None}

    def on_start(mode, sc, transport):
        state["budget"] = (cfg.budget_override or sc.budget_tokens) if transport.governed else None
        if not args.quiet:
            lab = transport.governed and not args.dry_run and cfg.enforcement_mode == "lab"
            if transport.governed and not lab:
                group = f" · token_group={sc.token_group}"
            elif lab:
                group = f" · lab pool={sc.name} ({state['budget']:,} tokens)"
            else:
                group = ""
            print(f"\n▶ {mode.upper()} · {sc.name} · transport={transport.name}{group}")

    def on_step(rec):
        if args.quiet:
            return
        if rec.status == "blocked":
            print(f"  {blocked_banner(rec.enforced_by)} — step {rec.step}, HTTP "
                  f"{rec.http_status}, {rec.cumulative_tokens:,} tokens consumed; "
                  "no further requests sent")
            return
        if rec.status == "error":
            print(f"  ✖ step {rec.step:>2} ERROR {rec.error}")
            return
        tool = f"{rec.tool or 'final'}:{rec.tool_status or '-'}"
        retry = " (retry)" if rec.tool_retry else ""
        print(f"  step {rec.step:>2} {tool:<26} +{rec.step_tokens:>6,} tok "
              f"{rec.latency_ms:>8.0f} ms  {_bar(rec.cumulative_tokens, state['budget'])}{retry}")

    def on_done(r):
        if not args.quiet:
            s = r.summary()
            print(f"  ⇒ {r.final_status.upper()}: {r.stop_reason} · {s['total_tokens']:,} tokens"
                  f" · {s['requests_allowed']} allowed / {s['requests_blocked']} blocked")

    report = run_matrix([scenarios[n] for n in names], modes, cfg, dry_run=args.dry_run,
                        out_dir=args.out, on_start=on_start, on_step=on_step, on_done=on_done)

    print("\n" + ("DRY RUN — fake model + simulated budget; NOT live results.\n"
                  if args.dry_run else ""))
    hdr = (f"{'mode':<11}{'scenario':<12}{'status':<19}{'steps':>6}{'allow':>6}{'block':>6}"
           f"{'retry':>6}{'in_tok':>9}{'out_tok':>8}{'think':>7}{'total':>9}{'cost$*':>10}"
           f"{'p50ms':>8}")
    print(hdr + "\n" + "-" * len(hdr))
    for s in report["runs"]:
        p50 = s["latency"]["p50_ms"]
        print(f"{s['mode']:<11}{s['scenario']:<12}{s['final_status']:<19}{s['agent_steps']:>6}"
              f"{s['requests_allowed']:>6}{s['requests_blocked']:>6}"
              f"{s['tool_retries'] + s['transport_retries']:>6}{s['input_tokens']:>9,}"
              f"{s['output_tokens']:>8,}{s['thinking_tokens']:>7,}{s['total_tokens']:>9,}"
              f"{s['est_cost_usd']:>10.5f}{(p50 or 0):>8.0f}")
    print("* cost uses provisional PRICE_GENERATIVE_* constants")
    print(f"\nResults written to {report['output_dir']}")
    if args.emit_json:
        emit_json(report)
    return 0


JSON_BEGIN = "===COST_LAB_REPORT_JSON_BEGIN==="
JSON_END = "===COST_LAB_REPORT_JSON_END==="


def emit_json(report: dict) -> None:
    """One-line JSON report between markers (parsed by infra/collect_results.sh)."""
    import json

    payload = {k: v for k, v in report.items() if not k.startswith("_")}
    payload["steps"] = [
        {"mode": r.mode, "scenario": r.scenario, **s.to_dict(),
         "native_token_policy_available": r.ledger.native_token_policy_available}
        for r in report.get("_runs", []) for s in r.ledger.steps
    ]
    print(JSON_BEGIN)
    print(json.dumps(payload, default=str))
    print(JSON_END, flush=True)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
