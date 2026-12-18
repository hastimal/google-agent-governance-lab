"""Command-line interface.

Examples::

    python -m decision_lab run --dry-run
    python -m decision_lab run --routers generative,adk,decision2 --repeats 3
    python -m decision_lab validate-dataset
    python -m decision_lab list-routes
"""

from __future__ import annotations

import argparse
import logging
import sys

from shared.dataset import DatasetError, load_cases, load_routes, validate

from . import DEFAULT_DATASET, DEFAULT_RESULTS_DIR, DEFAULT_ROUTES
from .routers import AVAILABLE, build_router
from .runner import run_benchmark


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="decision_lab", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--routes", default=str(DEFAULT_ROUTES), help="route catalog YAML")
    p.add_argument("--dataset", default=str(DEFAULT_DATASET), help="eval dataset JSONL")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run the benchmark")
    r.add_argument("--routers", default=",".join(AVAILABLE),
                   help=f"comma-separated subset of {','.join(AVAILABLE)}")
    r.add_argument("--repeats", type=int, default=1, help="passes over the dataset")
    r.add_argument("--concurrency", type=int, default=1,
                   help="parallel requests (keep 1 for clean latency numbers)")
    r.add_argument("--warmup", type=int, default=2, help="unrecorded warm-up calls per router")
    r.add_argument("--limit", type=int, default=None, help="only first N cases")
    r.add_argument("--category", default=None, help="filter by case category")
    r.add_argument("--out", default=str(DEFAULT_RESULTS_DIR), help="results base directory")
    r.add_argument("--dry-run", action="store_true",
                   help="offline: use deterministic fake routers (no API calls)")

    sub.add_parser("validate-dataset", help="validate dataset against route catalog")
    sub.add_parser("list-routes", help="print the route catalog")
    return p


def _print_table(summaries: dict[str, dict]) -> None:
    hdr = f"{'router':<11}{'acc':>7}{'F1':>7}{'p50ms':>9}{'p95ms':>9}{'in_tok':>8}" \
          f"{'out_tok':>8}{'think':>7}{'conf':>7}{'ECE':>7}{'invalid':>8}{'cost$':>10}"
    print(hdr)
    print("-" * len(hdr))
    for name, s in summaries.items():
        lat, tok, conf = s["latency"], s["tokens"], s["confidence"]
        f = lambda v, nd=1: "-" if v is None else f"{v:.{nd}f}"  # noqa: E731
        print(f"{name:<11}{s['accuracy']:>7.3f}{s['macro_f1']:>7.3f}{f(lat['p50_ms']):>9}"
              f"{f(lat['p95_ms']):>9}{tok['input_mean']:>8.0f}{tok['output_mean']:>8.1f}"
              f"{tok['thinking_mean']:>7.1f}{f(conf['mean'], 3):>7}{f(conf['ece'], 3):>7}"
              f"{s['invalid_outputs']:>8}{s['est_cost_usd']:>10.5f}")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        routes = load_routes(args.routes)
        cases = load_cases(args.dataset)
        validate(cases, routes)
    except (DatasetError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.cmd == "list-routes":
        for r in routes:
            print(f"{r.id:<24}{r.kind:<9}{r.description}")
        return 0
    if args.cmd == "validate-dataset":
        cats: dict[str, int] = {}
        for c in cases:
            cats[c.category] = cats.get(c.category, 0) + 1
        print(f"OK: {len(cases)} cases, {len(routes)} routes, categories={cats}")
        return 0

    if args.category:
        cases = [c for c in cases if c.category == args.category]
    if args.limit:
        cases = cases[: args.limit]
    names = [n.strip() for n in args.routers.split(",") if n.strip()]
    try:
        routers = [build_router(n, routes, dry_run=args.dry_run) for n in names]
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 2

    report = run_benchmark(routers, cases, repeats=args.repeats, concurrency=args.concurrency,
                           warmup=args.warmup, out_dir=args.out, dataset_path=args.dataset,
                           dry_run=args.dry_run)
    if args.dry_run:
        print("DRY RUN — fake keyword routers, numbers are NOT model results.\n")
    _print_table(report["summaries"])
    print(f"\nResults written to {report['output_dir']}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
