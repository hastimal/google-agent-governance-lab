#!/usr/bin/env python3
"""Print the final workflow status + verdict for one governed run (02-cost infra).

usage: verdict.py SUMMARY_JSON SCENARIO ENFORCEMENT_MODE
Verdict wording keeps native vs lab enforcement strictly separate.
"""

import json
import sys


def report(rep: dict, scenario: str, mode: str) -> None:
    run = next(r for r in rep["runs"] if r["mode"] == "governed")
    lab = mode == "lab"
    print(f"  enforcement     : {run.get('enforcement_mode')}"
          f"  (native_token_policy_available={run.get('native_token_policy_available')})")
    if lab:
        print(f"  scenario        : {run['scenario']}  (lab pool; no Google token-group attribution)")
    else:
        print(f"  scenario        : {run['scenario']}  (token_group={run.get('token_group')})")
    print(f"  final_status    : {run['final_status'].upper()}  ({run['stop_reason']})")
    print(f"  requests        : {run['requests_allowed']} allowed / {run['requests_blocked']} blocked"
          f" / {run['requests_error']} error")
    print(f"  tokens          : {run['tokens_consumed']:,} consumed / budget {run.get('budget_tokens')}"
          f" / remaining {run.get('budget_remaining')}")
    print(f"  blocked         : {run['blocked_by_budget']}  step={run['blocked_at_step']}"
          f"  http_status={run.get('http_status')}  enforced_by={run['enforced_by']}")
    blocked = run["final_status"] == "blocked_by_budget"
    if lab and run["enforced_by"] == "agent_gateway":
        verdict = "INCONSISTENT: lab mode must never report agent_gateway enforcement."
    elif scenario == "normal":
        if run["final_status"] != "completed":
            verdict = "UNEXPECTED: normal should complete within its pool."
        elif lab:
            verdict = ("OK: completed within the LAB pool. Traffic used the Agent Gateway network "
                       "path; there is no Google token-group attribution in lab mode.")
        else:
            verdict = ("OK: completed within budget. NOW confirm in gateway telemetry that usage is "
                       "attributed to cost-lab-normal (not Default) before running other scenarios.")
    elif blocked and lab and run["enforced_by"] == "lab_budget_controller":
        verdict = ("BUDGET ENFORCED by the LAB budget controller (synthetic 429) — NOT Google Agent "
                   "Gateway token policy.")
    elif blocked and not lab and run["enforced_by"] == "agent_gateway":
        verdict = "BUDGET ENFORCED by Google Agent Gateway (HTTP 429 -> blocked_by_budget)."
    elif run["final_status"] == "runaway_capped":
        verdict = ("NOT GOVERNED: hit the lab safety cap without a budget block." if not lab else
                   "NOT ENFORCED: lab safety cap hit before the lab pool was exhausted (check budget).")
    elif run["final_status"] == "error":
        verdict = "ERROR: not budget enforcement (check SWP allow rule / authorization / IAM)."
    else:
        verdict = "No budget block occurred (pool larger than usage?). Not counted as enforcement."
    print(f"\n  VERDICT: {verdict}")


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as fh:
        report(json.load(fh), sys.argv[2], sys.argv[3])
