"""Direct + gateway transports with a mocked google-genai client."""

from types import SimpleNamespace

import pytest

from cost_lab.config import CostSettings
from cost_lab.transports import build_transport
from cost_lab.transports.base import BLOCKED, ERROR, OK
from cost_lab.transports.direct import DirectTransport, error_status
from cost_lab.transports.fake import FakeTransport, SimulatedBudgetTransport
from cost_lab.transports.gateway import GatewayTransport, build_gateway_client, is_budget_block


class ApiErr(Exception):
    def __init__(self, code, msg="err"):
        super().__init__(msg)
        self.code = code


class Models:
    def __init__(self, script):
        self.script, self.calls = list(script), []

    def generate_content(self, **kw):
        self.calls.append(kw)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        um = SimpleNamespace(prompt_token_count=item, candidates_token_count=12,
                             thoughts_token_count=30)
        return SimpleNamespace(text='{"action": "call_tool"}', usage_metadata=um)


def _client(script):
    return SimpleNamespace(models=Models(script))


def test_direct_success_counts_tokens_and_applies_thinking():
    c = _client([400])
    t = DirectTransport(c, "gemini-3.8-flash", "LOW", backoff_s=0)
    call = t.generate("sys", "prompt")
    assert call.status == OK and call.usage.total_tokens == 442 and call.retries == 0
    cfg = c.models.calls[0]["config"]
    assert cfg.thinking_config.thinking_level.value == "LOW" and cfg.temperature == 0.0
    assert c.models.calls[0]["model"] == "gemini-3.8-flash"


def test_direct_retries_transient_then_succeeds():
    t = DirectTransport(_client([ApiErr(503), ApiErr(429), 100]), "m", backoff_s=0)
    call = t.generate("s", "p")
    assert call.status == OK and call.retries == 2


def test_direct_429_is_not_a_budget_block():
    t = DirectTransport(_client([ApiErr(429)] * 3), "m", max_retries=2, backoff_s=0)
    call = t.generate("s", "p")
    assert call.status == ERROR and call.http_status == 429 and call.retries == 2


def test_direct_non_transient_error_no_retry():
    t = DirectTransport(_client([ApiErr(400, "bad request")]), "m", backoff_s=0)
    call = t.generate("s", "p")
    assert call.status == ERROR and call.retries == 0 and "bad request" in call.error


def test_gateway_429_blocks_without_retry():
    c = _client([ApiErr(429, "token budget exhausted for pool cost-lab-pool"), 100])
    t = GatewayTransport(c, "m", backoff_s=0)
    call = t.generate("s", "p")
    assert call.status == BLOCKED and call.enforced_by == "agent_gateway"
    assert call.http_status == 429 and call.retries == 0 and len(c.models.calls) == 1


def test_gateway_other_errors_still_retry():
    t = GatewayTransport(_client([ApiErr(503), 50]), "m", backoff_s=0)
    assert t.generate("s", "p").status == OK


@pytest.mark.parametrize("status,msg,strict,expected", [
    (429, "anything", False, False),
    (429, "Token budget exceeded", False, True),
    (429, "anything", True, True),
    (503, "budget", True, False),
])
def test_is_budget_block(status, msg, strict, expected):
    assert is_budget_block(Exception(msg), status, treat_all_429=strict) is expected


def test_error_status_variants():
    assert error_status(ApiErr(429)) == 429
    e = Exception()
    e.response = SimpleNamespace(status_code=502)
    assert error_status(e) == 502
    assert error_status(Exception()) is None


def test_build_gateway_client_requires_url():
    with pytest.raises(ValueError, match="COST_LAB_GATEWAY_URL"):
        build_gateway_client("", {}, SimpleNamespace(project_id="p", location="global"))


def test_build_gateway_client_routes_base_url(monkeypatch):
    from google import genai

    captured = {}
    monkeypatch.setattr(genai, "Client", lambda **kw: captured.update(kw) or "client")
    build_gateway_client("https://gw.example", {"x-agent-id": "cost-lab-agent"},
                         SimpleNamespace(project_id="p", location="global"))
    assert captured["enterprise"] is True
    assert captured["http_options"].base_url == "https://gw.example"
    assert captured["http_options"].headers == {"x-agent-id": "cost-lab-agent"}


def test_factory(cfg):
    assert isinstance(build_transport("ungoverned", cfg, dry_run=True), FakeTransport)
    g = build_transport("governed", cfg, dry_run=True, budget_tokens=8000)
    assert isinstance(g, SimulatedBudgetTransport) and g.budget_tokens == 8000 and g.governed
    assert isinstance(build_transport("ungoverned", cfg, client=_client([])), DirectTransport)
    gw = build_transport("governed", cfg, client=_client([]))
    assert isinstance(gw, GatewayTransport) and gw.governed
    with pytest.raises(ValueError):
        build_transport("nope", cfg)


def test_gateway_headers_env(monkeypatch):
    monkeypatch.setenv("COST_LAB_GATEWAY_HEADERS", '{"x-agent-id": "a"}')
    assert CostSettings().gateway_headers == {"x-agent-id": "a"}
    monkeypatch.setenv("COST_LAB_GATEWAY_HEADERS", "[1]")
    with pytest.raises(ValueError):
        CostSettings()
