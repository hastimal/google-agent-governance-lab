import pytest

from shared.config import Settings
from shared.genai_client import ConfigurationError, build_client


@pytest.fixture
def clean_env(monkeypatch):
    for k in ("GOOGLE_GENAI_USE_ENTERPRISE", "GOOGLE_GENAI_USE_VERTEXAI"):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def test_api_key_not_in_repr():
    s = Settings(api_key="SECRET-KEY-123")
    assert "SECRET-KEY-123" not in repr(s)


def test_enterprise_default_true(clean_env):
    assert Settings().use_enterprise is True


def test_default_location_is_global(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    assert Settings().location == "global"


def test_location_env_override(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    assert Settings().location == "us-central1"


@pytest.mark.parametrize("val,expected", [("true", True), ("false", False), ("0", False)])
def test_enterprise_variable_is_primary(clean_env, val, expected):
    clean_env.setenv("GOOGLE_GENAI_USE_ENTERPRISE", val)
    clean_env.setenv("GOOGLE_GENAI_USE_VERTEXAI", str(not expected).lower())  # conflicting
    assert Settings().use_enterprise is expected


def test_deprecated_vertexai_fallback(clean_env):
    clean_env.setenv("GOOGLE_GENAI_USE_VERTEXAI", "false")
    s = Settings()
    assert s.use_enterprise is False and s.use_vertex_ai is False  # alias kept


def test_build_client_enterprise_requires_project(clean_env):
    with pytest.raises(ConfigurationError, match="GOOGLE_GENAI_USE_ENTERPRISE"):
        build_client(Settings(project_id="", use_enterprise=True))


def test_build_client_passes_enterprise_flag(clean_env, monkeypatch):
    from google import genai

    captured = {}
    monkeypatch.setattr(genai, "Client", lambda **kw: captured.update(kw) or "client")
    build_client(Settings(project_id="p", location="global", use_enterprise=True))
    assert captured == {"enterprise": True, "project": "p", "location": "global"}
