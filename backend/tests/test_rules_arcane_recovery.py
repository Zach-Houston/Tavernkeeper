"""Wizard Arcane Recovery (SRD 5.1): once per day, at the end of a short rest, recover expended
spell slots with a combined level up to half the wizard level rounded up, none 6th level or higher."""

import pytest
from fastapi.testclient import TestClient

from app import db, engine, main, rules
from app.character import Character

from .rules_support import at_level, fighter, wizard


def spent_wizard(level=4, **abilities):
    """A wizard of the given level with every slot expended."""
    c = at_level(wizard(), "Wizard", level, **abilities)
    rules.ensure_resources(c)
    for s in c.spell_slots:
        s.remaining = 0
    return c


def slots(c):
    return {s.level: s.remaining for s in c.spell_slots}


def test_rules_arcane_recovery_budget_is_half_the_level_rounded_up():
    assert [rules.arcane_recovery_budget(at_level(wizard(), "Wizard", n)) for n in (1, 2, 3, 4, 5, 20)] == [1, 1, 2, 2, 3, 10]


def test_rules_arcane_recovery_restores_slots_and_spends_the_feature():
    c = spent_wizard(4)  # budget 2: slots 1st x4, 2nd x3
    ok, text = rules.arcane_recovery(c, [2])
    assert ok and "2nd-level" in text
    assert slots(c) == {1: 0, 2: 1}
    assert rules.find_resource(c, "Arcane Recovery").remaining == 0
    assert rules.arcane_recovery(c, [1])[0] is False  # once per day
    assert slots(c) == {1: 0, 2: 1}


def test_rules_arcane_recovery_can_take_several_small_slots():
    c = spent_wizard(6)  # budget 3
    ok, _ = rules.arcane_recovery(c, [1, 1, 1])
    assert ok and slots(c)[1] == 3
    c = spent_wizard(6)
    assert rules.arcane_recovery(c, [1, 2])[0]
    assert slots(c)[1] == 1 and slots(c)[2] == 1


@pytest.mark.parametrize("levels, why", [
    ([], "Choose"),
    ([1, 1, 1], "at most 2"),          # over the budget at level 4
    ([3], "at most 2"),
    ([0], "6th"),
    ([6], "6th"),
])
def test_rules_arcane_recovery_refuses_bad_choices_and_changes_nothing(levels, why):
    c = spent_wizard(4)
    before = c.dump()
    ok, text = rules.arcane_recovery(c, levels)
    assert not ok and why in text
    assert c.dump() == before


def test_rules_arcane_recovery_needs_expended_slots_of_that_level():
    c = spent_wizard(4)
    next(s for s in c.spell_slots if s.level == 2).remaining = 3  # nothing missing at 2nd
    assert rules.arcane_recovery(c, [2])[0] is False
    c = spent_wizard(4)
    next(s for s in c.spell_slots if s.level == 1).remaining = 3  # only one 1st-level slot is spent
    assert rules.arcane_recovery(c, [1, 1])[0] is False
    assert rules.arcane_recovery(c, [3])[0] is False  # no 3rd-level slots at level 4
    assert rules.arcane_recovery(c, [1])[0] is True


def test_rules_arcane_recovery_is_wizard_only_and_not_for_pact_slots():
    f = fighter()
    ok, text = rules.arcane_recovery(f, [1])
    assert not ok and "wizard" in text
    c = spent_wizard(4)
    c.pact_magic = True
    assert rules.arcane_recovery(c, [1])[0] is False


def test_rules_arcane_recovery_comes_back_after_a_long_rest():
    c = spent_wizard(4)
    assert rules.arcane_recovery(c, [2])[0]
    rules.long_rest(c)
    assert rules.find_resource(c, "Arcane Recovery").remaining == 1
    assert slots(c) == {1: 4, 2: 3}


# --- through the sheet action ------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init(tmp_path / "ar.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        yield c


def wizard_campaign(client):
    cid = client.post("/api/campaigns", json={"template_id": "seventh-lamp"}).json()["id"]
    camp = db.get_campaign(cid)
    c = Character.model_validate(camp["character"])
    for s in c.spell_slots:
        s.remaining = 0
    db.update_campaign(cid, {"character": c.dump()})
    return cid


def act(client, cid, **body):
    resp = client.post(f"/api/campaigns/{cid}/sheet-action", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_rules_arcane_recovery_action_records_a_message(client):
    cid = wizard_campaign(client)
    out = act(client, cid, action="arcane_recovery", levels=[1])
    assert out["ok"] and out["character"]["spell_slots"][0]["remaining"] == 1
    msgs = client.get(f"/api/campaigns/{cid}/messages").json()
    assert len(msgs) == 1 and msgs[0]["data"]["kind"] == "sheet" and "Arcane Recovery" in msgs[0]["content"]
    again = act(client, cid, action="arcane_recovery", levels=[1])
    assert again["ok"] is False and len(client.get(f"/api/campaigns/{cid}/messages").json()) == 1


def test_rules_arcane_recovery_rides_on_a_short_rest_atomically(client):
    cid = wizard_campaign(client)
    bad = act(client, cid, action="short_rest", levels=[2])  # a level 1 wizard has no 2nd-level slots
    assert bad["ok"] is False and client.get(f"/api/campaigns/{cid}/messages").json() == []
    out = act(client, cid, action="short_rest", levels=[1])
    assert out["ok"] and out["character"]["spell_slots"][0]["remaining"] == 1
    res = next(r for r in out["character"]["resources"] if r["name"] == "Arcane Recovery")
    assert res["remaining"] == 0
    assert len(client.get(f"/api/campaigns/{cid}/messages").json()) == 1  # one line for the whole rest


def test_rules_arcane_recovery_refused_for_a_non_wizard(client):
    cid = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()["id"]
    assert act(client, cid, action="arcane_recovery", levels=[1])["ok"] is False
    assert engine.SHEET_ACTIONS.count("arcane_recovery") == 1
