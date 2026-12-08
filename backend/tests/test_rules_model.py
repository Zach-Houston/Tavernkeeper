"""The model-in-the-loop rules scenarios (the original set and the held-out set) as pytest cases. They need a live Ollama, so they are skipped unless
AIDND_MODEL_TESTS=1 (the normal suite stays fast, offline and deterministic). For accuracy over several runs use
`python -m tests.rules_eval --runs 3` from backend/."""

import os

import httpx
import pytest

from app import db

from . import rules_scenarios_heldout  # noqa: F401  (registers the held-out scenarios)
from .rules_eval import run_once, scenario_set
from .rules_scenarios import SCENARIOS

ENABLE = "Model scenarios are skipped; set AIDND_MODEL_TESTS=1 with Ollama running to run them."


def _ollama_up() -> bool:
    try:
        return httpx.get(db.DEFAULT_SETTINGS["ollama_url"].rstrip("/") + "/api/tags", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.mark.parametrize("sc", SCENARIOS, ids=[s.name for s in SCENARIOS])
def test_rules_model_scenario(sc, tmp_path):
    if os.environ.get("AIDND_MODEL_TESTS") != "1":
        pytest.skip(ENABLE)
    if not _ollama_up():
        pytest.skip("Ollama isn't answering; " + ENABLE)
    r = run_once(sc, tmp_path, None, 0)
    assert "error" not in r, r.get("error")
    assert r["passed"], r["reason"]


def test_scenario_registry_is_consistent():
    """Deterministic: no model needed. Both sets are registered and every name is unique."""
    names = [s.name for s in SCENARIOS]
    assert len(set(names)) == len(names)
    held = [s for s in SCENARIOS if scenario_set(s) == "heldout"]
    assert len(held) >= 15
    assert all(s.name.startswith("heldout.") for s in held)
    assert len(SCENARIOS) - len(held) == 27 + 8  # 27 rules + 8 level-up scenarios
