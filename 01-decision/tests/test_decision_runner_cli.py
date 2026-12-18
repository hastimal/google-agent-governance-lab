import csv
import json

from decision_lab.cli import main
from decision_lab.routers import build_router
from decision_lab.routers.fake import FakeRouter
from decision_lab.runner import evaluate_router, run_benchmark


def test_evaluate_router_repeats_and_concurrency(routes, cases):
    r = FakeRouter(routes)
    seq = evaluate_router(r, cases[:10], repeats=2)
    par = evaluate_router(r, cases[:10], repeats=2, concurrency=4)
    assert len(seq) == 20
    assert [x.case_id for x in seq] == [x.case_id for x in par]
    assert [x.predicted_route for x in seq] == [x.predicted_route for x in par]


def test_run_benchmark_writes_outputs(tmp_path, routes, cases):
    routers = [build_router(n, routes, dry_run=True) for n in ("generative", "adk", "decision2")]
    rep = run_benchmark(routers, cases, out_dir=tmp_path, dry_run=True)
    out = rep["output_dir"]
    summary = json.loads(open(f"{out}/summary.json").read())
    assert set(summary["summaries"]) == {"generative", "adk", "decision2"}
    assert summary["summaries"]["decision2"]["tokens"]["output_total"] == 0
    rows = list(csv.DictReader(open(f"{out}/cases.csv")))
    assert len(rows) == 3 * len(cases)
    s_rows = list(csv.DictReader(open(f"{out}/summary.csv")))
    assert [r["router"] for r in s_rows] == ["generative", "adk", "decision2"]


def test_cli_dry_run(tmp_path, capsys):
    assert main(["run", "--dry-run", "--limit", "5", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "decision2" in out


def test_cli_validate_and_list(capsys):
    assert main(["validate-dataset"]) == 0
    assert main(["list-routes"]) == 0
    assert "refund_tool" in capsys.readouterr().out


def test_cli_rejects_unknown_router(tmp_path):
    assert main(["run", "--dry-run", "--routers", "nope", "--out", str(tmp_path)]) == 2
