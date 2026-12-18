"""Router tests with mocked Gemini / Decisions / ADK clients (fully offline)."""

from types import SimpleNamespace

import pytest

from decision_lab.routers.adk_router import AdkRouter
from decision_lab.routers.base import parse_route_json
from decision_lab.routers.decision2 import DecisionRouter
from decision_lab.routers.generative import GenerativeRouter


# ---------- parsing ----------
@pytest.mark.parametrize("text,expected", [
    ('{"route": "billing_agent", "confidence": 0.8}', ("billing_agent", 0.8, True)),
    ('```json\n{"route": "billing_agent", "confidence": 1.7}\n```', ("billing_agent", 1.0, True)),
    ('{"route": "made_up", "confidence": 0.5}', ("made_up", 0.5, False)),
    ("not json", (None, None, False)),
    (None, (None, None, False)),
])
def test_parse_route_json(text, expected):
    assert parse_route_json(text, ["billing_agent"]) == expected


# ---------- A: generative ----------
class FakeModels:
    def __init__(self, text):
        self.text, self.calls = text, []

    def generate_content(self, **kw):
        self.calls.append(kw)
        um = SimpleNamespace(prompt_token_count=420, candidates_token_count=14,
                             thoughts_token_count=37)
        return SimpleNamespace(text=self.text, usage_metadata=um)


def test_generative_router_parses_and_counts_tokens(routes):
    models = FakeModels('{"route": "refund_tool", "confidence": 0.92}')
    r = GenerativeRouter(routes, SimpleNamespace(models=models), "gemini-3.8-flash")
    d = r.route("refund please")
    assert (d.route, d.confidence, d.valid) == ("refund_tool", 0.92, True)
    assert (d.usage.input_tokens, d.usage.output_tokens, d.usage.thinking_tokens) == (420, 14, 37)
    assert d.latency_ms >= 0
    cfg = models.calls[0]["config"]
    assert models.calls[0]["model"] == "gemini-3.8-flash"
    assert cfg.response_schema["properties"]["route"]["enum"] == [x.id for x in routes]
    assert cfg.temperature == 0.0


def test_router_captures_exceptions(routes):
    class Boom:
        def generate_content(self, **kw):
            raise RuntimeError("quota")

    d = GenerativeRouter(routes, SimpleNamespace(models=Boom()), "m").route("x")
    assert d.valid is False and "quota" in d.error and d.route is None


# ---------- C: Decision 2 ----------
class FakeDecisions:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def create(self, **kw):
        self.calls.append(kw)
        return self.resp


def test_decision_router_request_and_response(routes):
    probs = {r.id: 0.01 for r in routes}
    probs["order_status_tool"] = 0.93
    resp = SimpleNamespace(
        answers={"route": SimpleNamespace(choice="order_status_tool", confidence=0.93,
                                          probabilities=probs)},
        usage=SimpleNamespace(total_input_tokens=310, total_output_tokens=0,
                              total_thought_tokens=None),
    )
    dec = FakeDecisions(resp)
    d = DecisionRouter(routes, SimpleNamespace(decisions=dec), "gemini-decision-2").route("where")
    assert d.route == "order_status_tool" and d.confidence == 0.93 and d.valid
    assert d.probabilities["order_status_tool"] == 0.93
    assert d.usage.input_tokens == 310 and d.usage.output_tokens == 0

    call = dec.calls[0]
    assert call["model"] == "gemini-decision-2" and call["input"] == "where"
    q = call["questions"]["route"]
    assert q["type"] == "choice"
    assert list(q["criteria"]) == [r.id for r in routes]


def test_decision_router_accepts_dict_response_and_missing_answer(routes):
    resp = {"answers": {}, "prompt_feedback": {"block_reason": "SAFETY"}, "usage": {}}
    d = DecisionRouter(routes, SimpleNamespace(decisions=FakeDecisions(resp)), "m").route("x")
    assert d.valid is False and "SAFETY" in d.error


# ---------- B: ADK ----------
class FakeSessionService:
    def __init__(self):
        self.created = []

    async def create_session(self, **kw):
        self.created.append(kw)
        return SimpleNamespace(id=kw["session_id"])

    def create_session_sync(self, **kw):  # must NOT be used any more
        raise AssertionError("deprecated sync session API called")


class FakeEvent:
    def __init__(self, text=None, final=False, usage=None):
        self.content = SimpleNamespace(parts=[SimpleNamespace(text=text)]) if text else None
        self._final, self.usage_metadata = final, usage

    def is_final_response(self):
        return self._final


class FakeRunner:
    def __init__(self):
        self.session_service = FakeSessionService()
        self.run_calls = []

    def run(self, **kw):  # must NOT be used any more
        raise AssertionError("sync Runner.run called")

    async def run_async(self, **kw):
        self.run_calls.append(kw)
        um = SimpleNamespace(prompt_token_count=500, candidates_token_count=20,
                             thoughts_token_count=0)
        yield FakeEvent(usage=um)  # intermediate event: tokens summed across events
        yield FakeEvent(text='{"route": "human_escalation", "confidence": 0.7}', final=True,
                        usage=um)


def test_adk_router_uses_fresh_session_per_query(routes):
    runner = FakeRunner()
    r = AdkRouter(routes, model="gemini-3.8-flash", runner=runner)
    d1 = r.route("manager now")
    r.route("again")
    assert d1.route == "human_escalation" and d1.valid and d1.usage.input_tokens == 1000
    assert d1.usage.output_tokens == 40 and d1.latency_ms > 0
    ids = [c["session_id"] for c in runner.session_service.created]
    assert len(set(ids)) == 2
    assert [c["session_id"] for c in runner.run_calls] == ids  # run uses the fresh session


def test_adk_router_thread_safe_under_concurrency(routes, cases):
    from decision_lab.runner import evaluate_router

    runner = FakeRunner()
    r = AdkRouter(routes, model="m", runner=runner)
    res = evaluate_router(r, cases[:20], concurrency=8)
    assert all(x.error is None for x in res)
    assert len({c["session_id"] for c in runner.session_service.created}) == 20
    r.close()


def test_adk_router_emits_no_deprecation_warning(routes, caplog):
    """ADK logs (not warns) 'Deprecated. Please migrate to the async method.'"""
    pytest.importorskip("google.adk")
    import logging

    real = AdkRouter(routes, model="m")
    r = AdkRouter(routes, model="m", runner=FakeRunner())
    r.runner.session_service = real.runner.session_service  # real InMemorySessionService
    with caplog.at_level(logging.DEBUG):
        d = r.route("manager now")
    assert d.error is None, d.error
    assert "Please migrate to the async method" not in caplog.text

    # sanity: the sync API really does emit it, so this test can detect regressions
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        real.runner.session_service.create_session_sync(app_name="a", user_id="u")
    assert "Please migrate to the async method" in caplog.text


def test_thinking_level_applied_to_generative(routes):
    models = FakeModels('{"route": "refund_tool", "confidence": 0.9}')
    GenerativeRouter(routes, SimpleNamespace(models=models), "m", thinking_level="low").route("x")
    assert models.calls[0]["config"].thinking_config.thinking_level.value == "LOW"


def test_no_thinking_level_means_model_default(routes):
    models = FakeModels('{"route": "refund_tool", "confidence": 0.9}')
    GenerativeRouter(routes, SimpleNamespace(models=models), "m").route("x")
    assert models.calls[0]["config"].thinking_config is None


def test_invalid_thinking_level_rejected(routes):
    with pytest.raises(ValueError):
        GenerativeRouter(routes, SimpleNamespace(models=None), "m", thinking_level="TURBO")


def test_adk_and_generative_share_thinking_config(routes):
    pytest.importorskip("google.adk")
    adk = AdkRouter(routes, model="m", thinking_level="LOW")
    gen = GenerativeRouter(routes, SimpleNamespace(models=None), "m", thinking_level="LOW")
    cfg = adk.runner.agent.generate_content_config
    assert cfg.thinking_config == gen._thinking
    assert cfg.thinking_config.thinking_level.value == "LOW"


def test_build_router_uses_env_thinking_level(routes, monkeypatch):
    from decision_lab.routers import build_router
    from shared.config import Settings

    monkeypatch.setenv("DECISION_LAB_THINKING_LEVEL", "low")
    r = build_router("generative", routes, settings=Settings(), client=SimpleNamespace())
    assert r.thinking_level == "LOW"


def test_adk_router_builds_real_agent(routes):
    """Constructs a real ADK LlmAgent + runner (no network call)."""
    pytest.importorskip("google.adk")
    r = AdkRouter(routes, model="gemini-3.8-flash")
    agent = r.runner.agent
    assert agent.model == "gemini-3.8-flash" and agent.output_schema is not None
