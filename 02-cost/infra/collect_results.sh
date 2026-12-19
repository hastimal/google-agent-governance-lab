#!/usr/bin/env bash
# Extract the cost_lab JSON report from captured runner output into 02-cost/results/.
#   collect_results.sh <scenario> [logfile]
# logfile defaults to infra/.state/runner-<scenario>.log (written by run_governed.sh from the
# `kubectl exec` stdout). Prints the path of the written summary.json on success.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

scenario="${1:-}"; logfile="${2:-}"
valid_scenario "$scenario" || die "usage: $(basename "$0") <$(echo "$SCENARIOS" | tr ' ' '|')> [logfile]"
require_tools python3
label="$(scenario_label "$scenario")"
logfile="${logfile:-$STATE_DIR/runner-${label}.log}"
[ -s "$logfile" ] || die "no captured runner output at $logfile (run run_governed.sh $scenario)"

ts="$(date -u +%Y%m%dT%H%M%SZ)"
out="${RESULTS_DIR}/${ts}_gke-${label}"
python3 - "$logfile" "$out" <<'PY'
import csv, json, pathlib, sys

log, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
begin, end = "===COST_LAB_REPORT_JSON_BEGIN===", "===COST_LAB_REPORT_JSON_END==="
try:
    i = max(n for n, l in enumerate(lines) if l.strip() == begin)
    j = next(n for n in range(i + 1, len(lines)) if lines[n].strip() == end)
except (ValueError, StopIteration):
    sys.exit("no cost_lab JSON report found in logs (job failed before finishing?)")
report = json.loads("\n".join(lines[i + 1:j]))
steps = report.pop("steps", [])
report["collected_from"] = "gke-runner-exec"
out.mkdir(parents=True, exist_ok=True)
(out / "summary.json").write_text(json.dumps(report, indent=2))
with (out / "steps.jsonl").open("w") as fh:
    for s in steps:
        fh.write(json.dumps(s) + "\n")
if steps:
    with (out / "steps.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(steps[0]))
        w.writeheader(); w.writerows(steps)
(out / "runner.log").write_text(log.read_text(encoding="utf-8", errors="replace"))
print(out / "summary.json")
PY
