"""02-cost: runaway agent token spend vs Agent Gateway token budgets."""

import sys
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = MODULE_ROOT.parent
DATA_DIR = MODULE_ROOT / "data"
DEFAULT_SCENARIOS = DATA_DIR / "scenarios.yaml"
DEFAULT_RESULTS_DIR = MODULE_ROOT / "results"
POLICY_DIR = MODULE_ROOT / "policies"

# Allow `python -m cost_lab` from 02-cost/ to import the repo-level `shared` package.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
