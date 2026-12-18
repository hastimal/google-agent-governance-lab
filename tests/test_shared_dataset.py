import json

import pytest

from shared.dataset import DatasetError, load_cases, load_routes, validate
from shared.schemas import EvalCase, Route


def test_load_routes_rejects_duplicates(tmp_path):
    p = tmp_path / "r.yaml"
    p.write_text("routes:\n- {id: a, description: x}\n- {id: a, description: y}\n")
    with pytest.raises(DatasetError):
        load_routes(p)


def test_load_cases_reports_line_number(tmp_path):
    p = tmp_path / "d.jsonl"
    p.write_text(json.dumps({"id": "1", "query": "q", "expected_route": "a"}) + "\n{bad json}\n")
    with pytest.raises(DatasetError, match=":2:"):
        load_cases(p)


def test_validate_unknown_label():
    routes = [Route(id="a", description="x"), Route(id="b", description="y")]
    with pytest.raises(DatasetError, match="zzz"):
        validate([EvalCase(id="1", query="q", expected_route="zzz")], routes)
