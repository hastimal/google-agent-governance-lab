from cost_lab.cli import JSON_BEGIN, JSON_END, main


def test_emit_json_report_between_markers(tmp_path, capsys):
    import json

    assert main(["run", "--dry-run", "--mode", "governed", "--scenario", "runaway",
                 "--emit-json", "-q", "--out", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    i, j = lines.index(JSON_BEGIN), lines.index(JSON_END)
    assert j == i + 2, "report must be a single JSON line"
    rep = json.loads(lines[i + 1])
    assert rep["runs"][0]["final_status"] == "blocked_by_budget"
    assert rep["runs"][0]["token_group"] == "cost-lab-runaway"
    assert rep["steps"] and rep["steps"][-1]["status"] == "blocked"
    assert not any(k.startswith("_") for k in rep)
