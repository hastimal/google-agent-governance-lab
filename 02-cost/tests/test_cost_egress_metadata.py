"""Regression: the GKE metadata server must always bypass ambient egress (Workload Identity)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

INFRA = Path(__file__).resolve().parents[1] / "infra"
META = "169.254.169.254/32"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")

GCLOUD = """#!/bin/bash
case "$*" in
  *servicesIpv4Cidr*) echo "34.118.224.0/20";;
  *clusterIpv4Cidr*) echo "10.20.0.0/14";;
  *) exit 0;;
esac
"""


def _render(tmp_path, extra=""):
    (tmp_path / "gcloud").write_text(GCLOUD)
    (tmp_path / "gcloud").chmod(0o755)
    env = {**os.environ, "PROJECT_ID": "demo", "EXTRA_EXCLUDE_CIDRS": extra,
           "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    out = tmp_path / "egress.yaml"
    r = subprocess.run(["bash", "-c", "set -euo pipefail; source ./lib.sh; build_exclude_cidrs; "
                        f"render manifests/egress_policy.yaml {out}; echo \"$EXCLUDE_CIDRS\""],
                       cwd=INFRA, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return yaml.safe_load(out.read_text())["spec"]["to"]["excludeCIDRRanges"], r.stdout.strip()


def test_metadata_cidr_present_exactly_once_and_first(tmp_path):
    cidrs, _ = _render(tmp_path)
    assert cidrs.count(META) == 1 and cidrs[0] == META
    # existing exclusions preserved
    assert {"34.118.224.0/20", "10.20.0.0/14", "10.10.0.0/20", "10.10.16.0/23"} <= set(cidrs)


def test_metadata_cidr_deduplicated_with_extra(tmp_path):
    cidrs, flat = _render(tmp_path, extra=f"{META} 192.168.0.0/16 10.10.0.0/20")
    assert cidrs.count(META) == 1
    assert len(cidrs) == len(set(cidrs)) == 6
    assert "192.168.0.0/16" in cidrs
    assert flat.split() == cidrs


def test_metadata_cidr_not_overridable():
    lib = (INFRA / "lib.sh").read_text()
    assert f'GKE_METADATA_CIDR="{META}"' in lib  # constant, not ${GKE_METADATA_CIDR:-...}
    assert 'all="$GKE_METADATA_CIDR ' in lib


def test_verify_checks_metadata_cidr_explicitly():
    v = (INFRA / "verify_gateway.sh").read_text()
    assert "for c in $GKE_METADATA_CIDR $svc $pods $SUBNET_RANGE $PROXY_SUBNET_RANGE; do" in v
    assert 'pass "excluded from proxy: $c"' in v


def test_verify_exclusion_loop_output(tmp_path):
    """Run verify's exclusion loop: metadata CIDR reported as excluded, missing one fails."""
    v = (INFRA / "verify_gateway.sh").read_text()
    start = v.index("for c in $GKE_METADATA_CIDR")
    loop = v[start:v.index("done", start) + 4]
    script = ('source ./lib.sh; FAILS=0; pass(){ echo "✔ $*"; }; fail(){ echo "✘ $*"; '
              'FAILS=$((FAILS+1)); }; svc=34.118.224.0/20; pods=10.20.0.0/14; '
              'excl="$EXCL"; ' + loop + '; echo FAILS=$FAILS')
    env = {**os.environ, "PROJECT_ID": "demo"}
    full = f"{META} 34.118.224.0/20 10.20.0.0/14 10.10.0.0/20 10.10.16.0/23"
    ok = subprocess.run(["bash", "-c", script], cwd=INFRA, env={**env, "EXCL": full},
                        capture_output=True, text=True)
    assert f"✔ excluded from proxy: {META}" in ok.stdout and "FAILS=0" in ok.stdout
    bad = subprocess.run(["bash", "-c", script], cwd=INFRA,
                         env={**env, "EXCL": full.replace(META + " ", "")},
                         capture_output=True, text=True)
    assert f"✘ internal CIDR {META} not in excludeCIDRRanges" in bad.stdout
    assert "FAILS=1" in bad.stdout


def test_dead_istio_sidecar_annotation_absent_from_ambient_workloads(tmp_path):
    env = {**os.environ, "PROJECT_ID": "demo", "PROJECT_NUMBER": "1",
           "COST_LAB_STATE_DIR": str(tmp_path / "s"), "COST_LAB_BUILD_DIR": str(tmp_path / "b")}
    for tmpl in ("manifests/runner_deployment.yaml", "manifests/metadata_smoke_deployment.yaml",
                 "manifests/plain_client_deployment.yaml"):
        out = tmp_path / Path(tmpl).name
        r = subprocess.run(["bash", "-c", "source ./lib.sh; runner_vars; IMAGE=img; "
                            f"render {tmpl} {out}"],
                           cwd=INFRA, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        d = yaml.safe_load(out.read_text())
        ann = (d["spec"]["template"].get("metadata") or {}).get("annotations") or {}
        assert "traffic.sidecar.istio.io/excludeOutboundIPRanges" not in ann
