"""Direct + gateway transports with a mocked google-genai client."""

from types import SimpleNamespace

import pytest

from cost_lab.config import CostSettings
from cost_lab.transports import build_transport
from cost_lab.transports.base import BLOCKED, ERROR, OK
from cost_lab.transports.direct import DirectTransport, error_status
from cost_lab.transports.fake import FakeTransport, SimulatedBudgetTransport
from cost_lab.transports.gateway import (
    GatewayTransport,
    build_gateway_client,
    is_budget_block,
    validate_gateway_config,
)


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


BASE = SimpleNamespace(project_id="p", location="global")


@pytest.fixture
def fake_genai(monkeypatch):
    from google import genai

    captured = {}
    monkeypatch.setattr(genai, "Client", lambda **kw: captured.update(kw) or "client")
    return captured


def test_regional_endpoint_mode_uses_gateway_region_no_base_url(fake_genai):
    hdr = {"x-cost-lab-token-group": "cost-lab-runaway"}
    build_gateway_client("regional_endpoint", "", "us-central1", hdr, BASE)
    assert fake_genai["enterprise"] is True and fake_genai["location"] == "us-central1"
    assert fake_genai["http_options"].base_url is None, "must use the standard regional endpoint"
    assert fake_genai["http_options"].headers == hdr


def test_proxy_url_mode_routes_base_url(fake_genai):
    hdr = {"x-cost-lab-token-group": "cost-lab-normal"}
    build_gateway_client("proxy_url", "https://gw.example", "us-central1", hdr, BASE)
    assert fake_genai["http_options"].base_url == "https://gw.example"
    assert fake_genai["http_options"].headers == hdr
    assert fake_genai["location"] == "us-central1"


@pytest.mark.parametrize("mode,url,region,match", [
    ("regional_endpoint", "", "", "COST_LAB_GATEWAY_REGION"),
    ("regional_endpoint", "", "global", "COST_LAB_GATEWAY_REGION"),
    ("regional_endpoint", "https://gw.example", "us-central1", "ignores"),
    ("proxy_url", "", "us-central1", "COST_LAB_GATEWAY_URL"),
    ("proxy_url", "http://insecure", "", "https://"),
    ("magic", "", "us-central1", "invalid"),
])
def test_gateway_config_validation(mode, url, region, match, fake_genai):
    with pytest.raises(ValueError, match=match):
        validate_gateway_config(mode, url, region)
    with pytest.raises(ValueError):
        build_gateway_client(mode, url, region, {}, BASE)
    assert fake_genai == {}, "no client may be built from invalid config"


@pytest.mark.parametrize("mode,url,region", [
    ("regional_endpoint", "", "us-central1"),
    ("proxy_url", "https://gw.example", ""),
])
def test_gateway_config_valid(mode, url, region):
    validate_gateway_config(mode, url, region)


def test_gateway_mode_env(monkeypatch):
    monkeypatch.delenv("COST_LAB_GATEWAY_MODE", raising=False)
    assert CostSettings().gateway_mode == "regional_endpoint"
    monkeypatch.setenv("COST_LAB_GATEWAY_MODE", "PROXY_URL")
    monkeypatch.setenv("COST_LAB_GATEWAY_REGION", "europe-west4")
    s = CostSettings()
    assert s.gateway_mode == "proxy_url" and s.gateway_region == "europe-west4"


def test_factory_governed_both_modes_send_token_group(cfg, monkeypatch):
    import dataclasses

    import cost_lab.transports.gateway as gw

    calls = []
    monkeypatch.setattr(gw, "build_gateway_client",
                        lambda *a: calls.append(a) or SimpleNamespace())
    for c in (dataclasses.replace(cfg, gateway_region="us-central1"),
              dataclasses.replace(cfg, gateway_mode="proxy_url", gateway_url="https://gw.example")):
        t = build_transport("governed", c, token_group="cost-lab-retry")
        assert t.gateway_mode == c.gateway_mode
    assert [a[0] for a in calls] == ["regional_endpoint", "proxy_url"]
    assert all(a[3]["x-cost-lab-token-group"] == "cost-lab-retry" for a in calls)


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
