"""01-decision: generative vs ADK vs Gemini Decision 2 routing benchmark."""

import sys
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = MODULE_ROOT / "data"
DEFAULT_ROUTES = DATA_DIR / "routes.yaml"
DEFAULT_DATASET = DATA_DIR / "eval_set.jsonl"
DEFAULT_RESULTS_DIR = MODULE_ROOT / "results"
REPO_ROOT = MODULE_ROOT.parent

# Allow `python -m decision_lab` from 01-decision/ to import the repo-level `shared` package.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
