"""Offline checks for infra/lib.sh Agent Gateway protocol validation (synthetic gcloud schema)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1] / "infra"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")

SCHEMA = """properties:
  name:
    type: string
  protocols:
    description: Deprecated.
    type: array
    items:
      type: string
      enum:
{enum}
  registries:
    type: array
"""


def _sdk(tmp_path, values):
    d = tmp_path / "sdk/lib/googlecloudsdk/schemas/networkservices/v1beta1"
    d.mkdir(parents=True)
    enum = "\n".join(f"      - {v}" for v in values)
    (d / "AgentGateway.yaml").write_text(SCHEMA.format(enum=enum))
    return tmp_path / "sdk"


def _run(script, sdk_root, protocols=None):
    env = {**os.environ, "GCLOUD_SDK_ROOT": str(sdk_root), "PROJECT_ID": "demo"}
    env.pop("AGENT_GATEWAY_PROTOCOLS", None)
    if protocols is not None:
        env["AGENT_GATEWAY_PROTOCOLS"] = protocols
    return subprocess.run(["bash", "-c", f"source ./lib.sh; {script}"], cwd=INFRA, env=env,
                          capture_output=True, text=True)


def test_schema_enum_parsed(tmp_path):
    r = _run("load_supported_gateway_protocols; echo \"$SUPPORTED_GATEWAY_PROTOCOLS\"",
             _sdk(tmp_path, ["MCP", "PROTOCOL_UNSPECIFIED"]))
    assert r.stdout.strip() == "MCP PROTOCOL_UNSPECIFIED"


def test_default_is_mcp_and_valid(tmp_path):
    r = _run("validate_gateway_protocols; echo \"[$AGENT_GATEWAY_PROTOCOLS]\"",
             _sdk(tmp_path, ["MCP", "PROTOCOL_UNSPECIFIED"]))
    assert r.returncode == 0 and "[MCP]" in r.stdout


@pytest.mark.parametrize("value", ["REST", "GRPC", "MCP REST", "mcp"])
def test_unsupported_values_fail_before_gcloud(tmp_path, value):
    r = _run("validate_gateway_protocols", _sdk(tmp_path, ["MCP", "PROTOCOL_UNSPECIFIED"]), value)
    assert r.returncode != 0 and "not accepted" in r.stderr


def test_schema_can_widen_allowed_values(tmp_path):
    r = _run("validate_gateway_protocols", _sdk(tmp_path, ["MCP", "HTTP"]), "HTTP")
    assert r.returncode == 0


def test_fallback_without_schema(tmp_path):
    ok = _run("validate_gateway_protocols", tmp_path / "missing", "PROTOCOL_UNSPECIFIED")
    bad = _run("validate_gateway_protocols", tmp_path / "missing", "REST")
    assert ok.returncode == 0 and "fallback" in ok.stderr
    assert bad.returncode != 0


def test_render_protocols_yaml(tmp_path):
    r = _run("render_protocols; printf '%s' \"$AGENT_GATEWAY_PROTOCOLS_YAML\"",
             _sdk(tmp_path, ["MCP"]), "MCP PROTOCOL_UNSPECIFIED")
    assert r.stdout == "  - MCP\n  - PROTOCOL_UNSPECIFIED"


def test_manifest_default_renders_mcp():
    text = (INFRA / "manifests/agent_gateway.yaml").read_text()
    assert "${AGENT_GATEWAY_PROTOCOLS_YAML}" in text and "selfManaged:" in text
    lib = (INFRA / "lib.sh").read_text()
    assert 'AGENT_GATEWAY_PROTOCOLS="${AGENT_GATEWAY_PROTOCOLS:-MCP}"' in lib
