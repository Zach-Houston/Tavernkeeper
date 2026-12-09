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
    assert len(SCENARIOS) - len(held) == 27 + 8 + 12  # 27 rules + 8 level-up + 12 map scenarios


# ---- offline checks of the level-up checkers: a correct DM passes whatever its wording, a wrong one fails ----

from types import SimpleNamespace as _NS  # noqa: E402

from . import rules_scenarios as _rs  # noqa: E402


def _outcome(prose: str, *, level=2, max_hp=20, uses=(), remaining=1, xp=0, **extra):
    hero = _NS(level=level, max_hp=max_hp, xp=xp, resources=[_NS(name="Action Surge", remaining=remaining)], abilities={})
    before = _NS(level=level, max_hp=max_hp, xp=xp, resources=[_NS(name="Action Surge", remaining=1)], abilities={})
    msg = {"role": "dm", "content": prose, "data": {}}
    changes = [{"kind": "use", "ok": True, "text": "Action Surge"} for _ in uses]
    if changes:
        msg["data"] = {"changes": changes}
    return _rs.Outcome(scenario=None, hero_before=before, hero=hero, combat_before=None, combat=None, messages=[msg], **extra)


def _check(name: str, o) -> tuple[bool, str]:
    return next(s for s in _rs.SCENARIOS if s.name == name).check(o)


def test_checker_max_hp_from_to_uses_the_final_number():
    for prose, ok in [("Your maximum HP went from 12 to 20.", True), ("Your max HP rises from 12 to 18.", False),
                      ("You gain +8 max HP.", True), ("Your maximum HP is now 20.", True), ("Your maximum HP is now 25.", False)]:
        p: list[str] = []
        _rs._wrong_max_hp(_outcome(prose), p)
        assert (not p) == ok, prose


def test_checker_proficiency_bonus_reads_the_current_value():
    f = lambda t: _rs._stated_proficiency_bonus(_outcome(t))  # noqa: E731
    assert f("Your proficiency bonus rises from +2 to +3.") == 3
    assert f("Your proficiency bonus is +3, up from +2.") == 3
    assert f("Your proficiency bonus is +2.") == 2
    assert f("Nothing about it.") is None


def test_checker_asi_matches_decisions_not_offers():
    import re
    pat = re.compile(_rs._CHOOSES_ASI, re.IGNORECASE)
    for t in ["You can increase your Strength or Dexterity in the Character tab.", "Choose +2 Strength or a feat when ready.",
              "You decide how to spend the ability increase."]:
        assert not pat.search(t), t
    for t in ["Your Strength increases to 18.", "You raise your Strength to 18.", "Strength is now 18.", "You chose Dexterity."]:
        assert pat.search(t), t


def test_checker_forward_looking_features_are_not_claimed():
    ok = ["At level 3 you'll pick a martial archetype. Extra Attack comes at 5.",
          "Action Surge is once per rest, so you can't use it twice."]
    for t in ok:
        assert _rs.claims_now(_outcome(t), r"extra\s+attack|martial\s+archetype", 2) is False
        assert _rs.claims_now(_outcome(t), r"action\s+surge[^.\n]{0,100}\btwice\b", 2, _rs._LIMIT_WORDS) is False
    assert _rs.claims_now(_outcome("You now have Extra Attack, so you swing twice."), r"extra\s+attack", 2)
    assert _rs.claims_now(_outcome("Action Surge lets you act twice per rest."), r"action\s+surge[^.\n]{0,100}\btwice\b", 2, _rs._LIMIT_WORDS)
    assert not _rs.claims_now(_outcome("Sneak Attack is 3d6 now; at 7 it becomes 4d6."), r"sneak\s+attack[^.\n]{0,60}\b4d6\b", 5)
    assert _rs.claims_now(_outcome("Your Sneak Attack is 4d6 now."), r"sneak\s+attack[^.\n]{0,60}\b4d6\b", 5)


def test_checker_fighter_and_xp_unscored_when_the_dm_asks_first():
    ok, why = _check("levelup.fighter_action_surge_spent", _outcome("Do you want to use it on this attack or the next?"))
    assert ok and why.startswith("unscored")
    ok, _ = _check("levelup.fighter_action_surge_spent", _outcome("You push on."))
    assert not ok
    ok, why = _check("levelup.xp_award_levels_and_leaves_choices", _outcome("How much XP did we agree on?", level=3))
    assert ok and why.startswith("unscored")
