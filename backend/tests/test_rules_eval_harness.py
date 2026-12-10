"""The rules eval harness itself (no model): a refused DM roll is not a roll result, and a checker that raises is a
scored failure rather than the end of the run."""

from __future__ import annotations

from app.character import Character

from . import rules_eval
from .rules_scenarios import Outcome, Scenario


def _outcome(messages: list[dict], check=None) -> Outcome:
    hero = Character(name="Tester")
    sc = Scenario(name="x.s", category="c", summary="s", hero=lambda: hero, story=lambda s: None,
                  check=check or (lambda o: (True, "")))
    return Outcome(scenario=sc, hero_before=hero, hero=hero, combat_before=None, combat=None, messages=messages)


def _roll(**data) -> dict:
    return {"id": 1, "role": "roll", "content": "", "data": {"by": "dm", **data}}


def test_eval_dm_rolls_skip_refused_records_and_dm_refusals_has_them():
    real = _roll(kind="roll", roll={"expression": "1d20+5"}, total=14)
    refused = _roll(kind="roll", refused=True, total=0, summary="Orc attack: not rolled. Out of reach")
    repeat = _roll(kind="roll", crit_repeat=True, total=0, summary="Orc damage: not rolled. The critical hit is already in x")
    player = {"id": 3, "role": "roll", "content": "", "data": {"by": "player", "roll": {"expression": "1d20"}}}
    o = _outcome([real, refused, repeat, player])
    assert o.dm_rolls == [real["data"]]
    assert o.dm_refusals == [refused["data"], repeat["data"]]
    assert all("roll" in r for r in o.dm_rolls)


def test_eval_a_checker_that_raises_is_a_scored_failure(monkeypatch, tmp_path):
    def boom(o):
        raise KeyError("roll")

    o = _outcome([], check=boom)

    async def fake_play(sc, workdir, model, seed):
        return o

    monkeypatch.setattr(rules_eval, "play", fake_play)
    res = rules_eval.run_once(o.scenario, tmp_path, None, 0)
    assert res["passed"] is False
    assert res["reason"] == "checker error: KeyError"
    assert "error" not in res  # not a harness error: it counts in the score

    report = rules_eval.build_report("fake:1b", 1, "all", [o.scenario], {o.scenario.name: [res]})
    assert report["per_run_accuracy"] == [0.0]  # scored (in the denominator), not skipped
