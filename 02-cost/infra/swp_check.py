#!/usr/bin/env python3
"""Validate Secure Web Proxy, mTLS prerequisites, and Agent Gateway resources (02-cost infra).

The installed gcloud exposes only import/export/list/delete for
``network-security gateway-security-policies`` (and ``... rules``), so policy/rule verification
works on ``export --destination`` output, never ``describe``.

Usage (prints one problem per line on stdout; exit 0 = OK, 1 = problems, 2 = usage/parse):
  swp_check.py policy FILE --project P --region R --name POLICY [--tls-inspection-policy TIP] [--project-number N]
  swp_check.py rule   FILE --project P --region R --policy POLICY --name RULE [--host HOST]
  swp_check.py gateway-ref FILE --project P --region R --swp SWP [--project-number N]
               (Agent Gateway JSON/YAML; prints "OK <matched form>" on success)
  swp_check.py swp-gateway FILE --project P --region R --swp SWP --cert CERT
               --server-tls-policy STP --policy POLICY --subnetwork SUBNET [--project-number N]
  swp_check.py server-tls-policy FILE --project P --region R --name STP --trust-config TC [--project-number N]
  swp_check.py trust-config FILE --project P --region R --name TC [--project-number N]
  swp_check.py tls-inspection-list FILE --project P --region R --name TIP --ca-pool POOL [--project-number N]
  swp_check.py authz-policy FILE --project P --region R --name AP --gateway GW --sni SNI [--project-number N]
  swp_check.py shared-ca FILE
  swp_check.py normalize URI
"""

from __future__ import annotations

import argparse
import re
import sys

PREFIXES = (
    "//networkservices.googleapis.com/",
    "//networksecurity.googleapis.com/",
    "//certificatemanager.googleapis.com/",
    "//privateca.googleapis.com/",
    "//compute.googleapis.com/",
    "https://networkservices.googleapis.com/v1/",
    "https://networkservices.googleapis.com/v1beta1/",
    "https://networksecurity.googleapis.com/v1/",
    "https://networksecurity.googleapis.com/v1beta1/",
    "https://certificatemanager.googleapis.com/v1/",
    "https://www.googleapis.com/compute/v1/",
)


def normalize(uri: str) -> str:
    """Canonical service-prefixed or URL forms -> 'projects/P/locations/R/...'."""
    u = (uri or "").strip().strip('"').strip("'")
    for p in PREFIXES:
        if u.startswith(p):
            u = u[len(p):]
            break
    return u.strip("/")


def _project_variants(project: str, project_number: str | None = None) -> set[str]:
    out = {project}
    if project_number and project_number != project:
        out.add(project_number)
    return out


def _expected_paths(project: str, project_number: str | None, suffix: str) -> set[str]:
    return {f"projects/{p}/{suffix.lstrip('/')}" for p in _project_variants(project, project_number)}


def _load(path: str):
    import yaml

    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def check_shared_ca(doc: dict) -> list[str]:
    """Verify Workload Identity Pool inlineCertificateIssuanceConfig.useDefaultSharedCa == true."""
    if not isinstance(doc, dict):
        return ["workload identity pool output is empty or not a mapping"]
    ic = doc.get("inlineCertificateIssuanceConfig")
    if not isinstance(ic, dict) and "useDefaultSharedCa" in doc:
        ic = doc
    if not isinstance(ic, dict):
        return ["inlineCertificateIssuanceConfig is missing (run: gcloud iam workload-identity-pools "
                "update POOL --location=global --use-default-shared-ca)"]
    if ic.get("useDefaultSharedCa") is not True:
        return [f"inlineCertificateIssuanceConfig.useDefaultSharedCa is {ic.get('useDefaultSharedCa')!r}, expected True"]
    return []


def check_policy(doc: dict, project: str, region: str, name: str,
                 tls_inspection_policy: str | None = None,
                 project_number: str | None = None) -> list[str]:
    probs = []
    if not isinstance(doc, dict):
        return ["policy export is empty or not a mapping"]
    got = doc.get("name")
    if got:
        n = normalize(got)
        wants = _expected_paths(project, project_number,
                                f"locations/{region}/gatewaySecurityPolicies/{name}")
        if n not in wants:
            probs.append(f"policy name '{n}' != expected 'projects/{project}/locations/{region}/gatewaySecurityPolicies/{name}'")
        m = re.match(r"projects/[^/]+/locations/([^/]+)/", n)
        if not m or m.group(1) != region:
            probs.append(f"policy location '{m.group(1) if m else '?'}' != expected '{region}'")
    if tls_inspection_policy:
        tip = normalize(str(doc.get("tlsInspectionPolicy") or ""))
        want_tips = _expected_paths(
            project, project_number,
            f"locations/{region}/tlsInspectionPolicies/{tls_inspection_policy}")
        if tip not in want_tips:
            probs.append(
                f"tlsInspectionPolicy '{tip}' != expected "
                f"'projects/{project}/locations/{region}/tlsInspectionPolicies/{tls_inspection_policy}'")
    return probs


def check_rule(doc: dict, project: str, region: str, policy: str, name: str,
               host: str | None = None) -> list[str]:
    probs = []
    if not isinstance(doc, dict):
        return ["rule export is empty or not a mapping"]
    if doc.get("name"):
        want = (f"projects/{project}/locations/{region}/gatewaySecurityPolicies/{policy}"
                f"/rules/{name}")
        if normalize(doc["name"]) != want:
            probs.append(f"rule name '{normalize(doc['name'])}' != expected '{want}'")
    if str(doc.get("basicProfile", "")).upper() != "ALLOW":
        probs.append(f"basicProfile is '{doc.get('basicProfile')}', expected ALLOW")
    if doc.get("enabled") is not True:
        probs.append(f"enabled is '{doc.get('enabled')}', expected true")
    want_host = host or f"{region}-aiplatform.googleapis.com"
    matcher = str(doc.get("sessionMatcher", ""))
    hosts = re.findall(r"host\(\)\s*==\s*['\"]([^'\"]+)['\"]", matcher)
    if want_host not in hosts:
        probs.append(f"sessionMatcher '{matcher}' does not match host() == '{want_host}'")
    return probs


def check_trust_config(doc: dict, project: str, region: str, name: str,
                       project_number: str | None = None) -> list[str]:
    if not isinstance(doc, dict) or not doc:
        return ["TrustConfig is empty or not a mapping"]
    probs = []
    if doc.get("name"):
        n = normalize(doc["name"])
        wants = _expected_paths(project, project_number, f"locations/{region}/trustConfigs/{name}")
        if n not in wants:
            probs.append(f"TrustConfig name '{n}' not in {sorted(wants)}")
    stores = doc.get("trustStores") or []
    spiffe_stores = doc.get("spiffeTrustStores") or {}
    has_anchor = False
    if isinstance(stores, list):
        for s in stores:
            if isinstance(s, dict):
                for a in s.get("trustAnchors") or []:
                    if isinstance(a, dict) and "BEGIN CERTIFICATE" in str(a.get("pemCertificate", "")):
                        has_anchor = True
    if isinstance(spiffe_stores, dict) and spiffe_stores:
        has_anchor = True
    if not has_anchor:
        probs.append("TrustConfig has no non-empty PEM trustAnchors (or spiffeTrustStores)")
    return probs


def check_server_tls_policy(doc: dict, project: str, region: str, name: str,
                            trust_config: str,
                            project_number: str | None = None) -> list[str]:
    if not isinstance(doc, dict) or not doc:
        return ["ServerTlsPolicy is empty or not a mapping"]
    probs = []
    if doc.get("name"):
        n = normalize(doc["name"])
        wants = _expected_paths(project, project_number,
                                f"locations/{region}/serverTlsPolicies/{name}")
        if n not in wants:
            probs.append(f"ServerTlsPolicy name '{n}' not in {sorted(wants)}")
    if doc.get("allowOpen") is True:
        probs.append("ServerTlsPolicy allowOpen is True, expected False")
    mtls = doc.get("mtlsPolicy")
    if not isinstance(mtls, dict):
        probs.append("ServerTlsPolicy mtlsPolicy is missing")
        return probs
    mode = mtls.get("clientValidationMode")
    if mode != "ALLOW_INVALID_OR_MISSING_CLIENT_CERT":
        probs.append(
            f"mtlsPolicy.clientValidationMode is {mode!r}, "
            "expected 'ALLOW_INVALID_OR_MISSING_CLIENT_CERT'")
    tc = normalize(str(mtls.get("clientValidationTrustConfig") or ""))
    want_tcs = _expected_paths(project, project_number,
                               f"locations/{region}/trustConfigs/{trust_config}")
    if tc not in want_tcs:
        probs.append(f"mtlsPolicy.clientValidationTrustConfig '{tc}' not in {sorted(want_tcs)}")
    return probs


def check_tls_inspection_list(doc: list | dict, project: str, region: str, name: str,
                              ca_pool: str,
                              project_number: str | None = None) -> list[str]:
    """Verify TlsInspectionPolicy from `gcloud network-security tls-inspection-policies list` output.
    The installed gcloud has no `describe` subcommand for tls-inspection-policies."""
    items = doc if isinstance(doc, list) else []
    wants = _expected_paths(project, project_number,
                            f"locations/{region}/tlsInspectionPolicies/{name}")
    match = None
    for item in items:
        if not isinstance(item, dict):
            continue
        n = normalize(str(item.get("name") or ""))
        if n in wants or n.endswith(f"/locations/{region}/tlsInspectionPolicies/{name}"):
            match = item
            break
    if match is None:
        return [f"TlsInspectionPolicy '{name}' not found in list output for location '{region}'"]
    probs = []
    n = normalize(str(match.get("name") or ""))
    m = re.match(r"projects/[^/]+/locations/([^/]+)/", n)
    if not m or m.group(1) != region:
        probs.append(f"TlsInspectionPolicy location '{m.group(1) if m else '?'}' != expected '{region}'")
    pool = normalize(str(match.get("caPool") or ""))
    if not pool.endswith(f"/caPools/{ca_pool}"):
        probs.append(f"TlsInspectionPolicy caPool '{pool}' does not end with '/caPools/{ca_pool}'")
    return probs


def check_swp_gateway(doc: dict, project: str, region: str, swp: str, cert: str,
                      server_tls_policy: str, policy: str, subnetwork: str,
                      project_number: str | None = None) -> list[str]:
    """Verify SWP gateway has frontend mTLS (certificateUrls, serverTlsPolicy), ports [443, 80],
    EXPLICIT_ROUTING_MODE (or omitted default), gatewaySecurityPolicy, and standard subnetwork."""
    if not isinstance(doc, dict) or not doc:
        return ["SWP gateway description is empty or not a mapping"]
    probs = []
    if doc.get("type") != "SECURE_WEB_GATEWAY":
        probs.append(f"type is {doc.get('type')!r}, expected 'SECURE_WEB_GATEWAY'")
    routing_mode = doc.get("routingMode")
    if routing_mode not in (None, "", "EXPLICIT_ROUTING_MODE"):
        probs.append(f"routingMode is {routing_mode!r}, expected 'EXPLICIT_ROUTING_MODE' (or omitted default)")
    ports = {int(p) for p in (doc.get("ports") or []) if str(p).isdigit()}
    for required_port in (443, 80):
        if required_port not in ports:
            probs.append(f"ports {sorted(ports)} missing required port {required_port}")
    certs = [normalize(c) for c in (doc.get("certificateUrls") or [])]
    want_certs = _expected_paths(project, project_number,
                                 f"locations/{region}/certificates/{cert}")
    if not certs:
        probs.append("certificateUrls is missing or empty")
    elif not (set(certs) & want_certs):
        probs.append(f"certificateUrls {certs} do not include expected {sorted(want_certs)}")
    stp = normalize(str(doc.get("serverTlsPolicy") or ""))
    want_stps = _expected_paths(project, project_number,
                                f"locations/{region}/serverTlsPolicies/{server_tls_policy}")
    if not stp:
        probs.append("serverTlsPolicy is missing")
    elif stp not in want_stps:
        probs.append(f"serverTlsPolicy '{stp}' not in {sorted(want_stps)}")
    gsp = normalize(str(doc.get("gatewaySecurityPolicy") or ""))
    want_gsps = _expected_paths(project, project_number,
                                f"locations/{region}/gatewaySecurityPolicies/{policy}")
    if gsp not in want_gsps:
        probs.append(f"gatewaySecurityPolicy '{gsp}' not in {sorted(want_gsps)}")
    sub = normalize(str(doc.get("subnetwork") or ""))
    want_subs = _expected_paths(project, project_number,
                                f"regions/{region}/subnetworks/{subnetwork}")
    if sub not in want_subs:
        probs.append(f"subnetwork '{sub}' not in {sorted(want_subs)} (must use standard subnet, never proxy-only)")
    return probs


def check_authz_policy(doc: dict, project: str, region: str, name: str,
                       gateway: str, sni: str,
                       project_number: str | None = None) -> list[str]:
    """Verify L4 AuthzPolicy attaches to agentGateways/GATEWAY and allows expected Vertex SNI."""
    if not isinstance(doc, dict) or not doc:
        return ["AuthzPolicy is empty or not a mapping"]
    probs = []
    if doc.get("name"):
        n = normalize(doc["name"])
        wants = _expected_paths(project, project_number, f"locations/{region}/authzPolicies/{name}")
        if n not in wants:
            probs.append(f"AuthzPolicy name '{n}' not in {sorted(wants)}")
    if doc.get("action") != "ALLOW":
        probs.append(f"AuthzPolicy action is {doc.get('action')!r}, expected 'ALLOW'")
    prof = doc.get("policyProfile")
    if prof and prof != "REQUEST_AUTHZ":
        probs.append(f"AuthzPolicy policyProfile is {prof!r}, expected 'REQUEST_AUTHZ'")
    target = doc.get("target") or {}
    if target.get("loadBalancingScheme"):
        probs.append("target.loadBalancingScheme must not be set when targeting an Agent Gateway")
    res = [normalize(r) for r in (target.get("resources") or [])]
    want_gws = _expected_paths(project, project_number,
                               f"locations/{region}/agentGateways/{gateway}")
    if not (set(res) & want_gws):
        probs.append(f"AuthzPolicy target.resources {res} does not target {sorted(want_gws)}")
    snis_found: list[str] = []
    for rule in doc.get("networkRules") or []:
        if not isinstance(rule, dict):
            continue
        to = rule.get("to") or {}
        for op in to.get("operations") or []:
            if not isinstance(op, dict):
                continue
            for sm in op.get("snis") or []:
                if isinstance(sm, dict) and sm.get("exact"):
                    snis_found.append(str(sm["exact"]))
    if sni not in snis_found:
        probs.append(f"AuthzPolicy networkRules exact SNIs {snis_found} do not include '{sni}'")
    return probs


def expected_gateway_refs(project: str, region: str, swp: str,
                          project_number: str | None = None) -> dict[str, str]:
    """Equivalent full SWP paths. The Agent Gateway API may canonicalize the project ID to
    the project NUMBER when the resource is read back, so both forms are valid."""
    refs = {f"projects/{project}/locations/{region}/gateways/{swp}": "project ID"}
    if project_number and project_number != project:
        refs[f"projects/{project_number}/locations/{region}/gateways/{swp}"] = (
            f"canonicalized project number {project_number}")
    return refs


def match_gateway_ref(doc: dict, project: str, region: str, swp: str,
                      project_number: str | None = None) -> tuple[str | None, list[str]]:
    """Return (matched-form-description, problems). Compares COMPLETE normalized paths."""
    sm = (doc or {}).get("selfManaged") if isinstance(doc, dict) else None
    if not isinstance(sm, dict):
        return None, ["Agent Gateway is not selfManaged"]
    refs = expected_gateway_refs(project, region, swp, project_number)
    uris = [normalize(u) for u in sm.get("resourceUris", []) or []]
    for u in uris:
        if u in refs:
            return refs[u], []
    return None, [f"selfManaged.resourceUris {uris} match none of {sorted(refs)}"]


def check_gateway_ref(doc: dict, project: str, region: str, swp: str,
                      project_number: str | None = None) -> list[str]:
    return match_gateway_ref(doc, project, region, swp, project_number)[1]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for cmd in ("policy", "rule", "gateway-ref", "swp-gateway", "server-tls-policy",
                "trust-config", "tls-inspection-list", "authz-policy"):
        s = sub.add_parser(cmd)
        s.add_argument("file")
        s.add_argument("--project", required=True)
        s.add_argument("--region", required=True)
        s.add_argument("--project-number", default=None)
        if cmd == "policy":
            s.add_argument("--name", required=True)
            s.add_argument("--tls-inspection-policy", default=None)
        elif cmd == "rule":
            s.add_argument("--policy", required=True)
            s.add_argument("--name", required=True)
            s.add_argument("--host", default=None)
        elif cmd == "gateway-ref":
            s.add_argument("--swp", required=True)
        elif cmd == "swp-gateway":
            s.add_argument("--swp", required=True)
            s.add_argument("--cert", required=True)
            s.add_argument("--server-tls-policy", required=True)
            s.add_argument("--policy", required=True)
            s.add_argument("--subnetwork", required=True)
        elif cmd == "server-tls-policy":
            s.add_argument("--name", required=True)
            s.add_argument("--trust-config", required=True)
        elif cmd == "trust-config":
            s.add_argument("--name", required=True)
        elif cmd == "tls-inspection-list":
            s.add_argument("--name", required=True)
            s.add_argument("--ca-pool", required=True)
        elif cmd == "authz-policy":
            s.add_argument("--name", required=True)
            s.add_argument("--gateway", required=True)
            s.add_argument("--sni", required=True)
    sca = sub.add_parser("shared-ca")
    sca.add_argument("file")
    n = sub.add_parser("normalize")
    n.add_argument("uri")
    a = p.parse_args(argv)
    if a.cmd == "normalize":
        print(normalize(a.uri))
        return 0
    try:
        doc = _load(a.file)
    except Exception as exc:  # noqa: BLE001
        print(f"cannot parse {a.file}: {exc}")
        return 2
    if a.cmd == "shared-ca":
        probs = check_shared_ca(doc)
    elif a.cmd == "policy":
        probs = check_policy(doc, a.project, a.region, a.name, a.tls_inspection_policy,
                             a.project_number)
    elif a.cmd == "rule":
        probs = check_rule(doc, a.project, a.region, a.policy, a.name, a.host)
    elif a.cmd == "gateway-ref":
        matched, probs = match_gateway_ref(doc, a.project, a.region, a.swp, a.project_number)
        if not probs:
            print(f"OK {matched}")
            return 0
    elif a.cmd == "swp-gateway":
        probs = check_swp_gateway(doc, a.project, a.region, a.swp, a.cert,
                                  a.server_tls_policy, a.policy, a.subnetwork, a.project_number)
    elif a.cmd == "server-tls-policy":
        probs = check_server_tls_policy(doc, a.project, a.region, a.name, a.trust_config,
                                        a.project_number)
    elif a.cmd == "trust-config":
        probs = check_trust_config(doc, a.project, a.region, a.name, a.project_number)
    elif a.cmd == "tls-inspection-list":
        probs = check_tls_inspection_list(doc, a.project, a.region, a.name, a.ca_pool,
                                          a.project_number)
    else:
        probs = check_authz_policy(doc, a.project, a.region, a.name, a.gateway, a.sni,
                                   a.project_number)
    for pr in probs:
        print(pr)
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
