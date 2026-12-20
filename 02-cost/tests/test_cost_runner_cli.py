import csv
import json

from cost_lab.cli import main
from cost_lab.runner import run_matrix


def test_run_matrix_outputs(tmp_path, scenarios, cfg):
    rep = run_matrix(list(scenarios.values()), ["ungoverned", "governed"], cfg,
                     dry_run=True, out_dir=tmp_path)
    d = rep["output_dir"]
    summary = json.loads(open(f"{d}/summary.json").read())
    assert summary["budget_enforcement"] == "simulator" and summary["dry_run"] is True
    assert summary["pricing_usd_per_m"]["provisional"] is True
    assert len(summary["runs"]) == 8
    rows = list(csv.DictReader(open(f"{d}/steps.csv")))
    assert {r["mode"] for r in rows} == {"ungoverned", "governed"}
    assert any(r["status"] == "blocked" for r in rows)
    assert len(list(csv.DictReader(open(f"{d}/summary.csv")))) == 8


def test_cli_dry_run_shows_block(tmp_path, capsys):
    assert main(["run", "--dry-run", "--scenario", "runaway", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "BLOCKED by simulated budget" in out and "HTTP 429" in out and "DRY RUN" in out
    assert "runaway_capped" in out and "blocked_by_budget" in out


def test_cli_budget_override(tmp_path, capsys):
    assert main(["run", "--dry-run", "--mode", "governed", "--scenario", "normal",
                 "--budget", "300", "--out", str(tmp_path), "-q"]) == 0
    assert "blocked_by_budget" in capsys.readouterr().out


def test_cli_governed_live_requires_gateway(tmp_path, monkeypatch, capsys):
    for k in ("COST_LAB_GATEWAY_URL", "COST_LAB_GATEWAY_REGION", "COST_LAB_GATEWAY_MODE"):
        monkeypatch.delenv(k, raising=False)
    assert main(["run", "--mode", "governed", "--out", str(tmp_path)]) == 2
    assert "COST_LAB_GATEWAY_REGION" in capsys.readouterr().err  # default regional_endpoint
    monkeypatch.setenv("COST_LAB_GATEWAY_MODE", "proxy_url")
    assert main(["run", "--mode", "governed", "--out", str(tmp_path)]) == 2
    assert "COST_LAB_GATEWAY_URL" in capsys.readouterr().err


def test_cli_misc(capsys):
    assert main(["list-scenarios"]) == 0
    assert main(["show-policy"]) == 0
    out = capsys.readouterr().out
    assert "runaway" in out and "tokenPools" in out
    assert main(["run", "--dry-run", "--scenario", "nope"]) == 2
