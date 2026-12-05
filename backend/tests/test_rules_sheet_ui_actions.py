"""Backend support for the sheet UI: damage and heal actions, legacy exhaustion, restore refusals."""

from app import db, engine, rules, state
from app.character import Character
from app.content import load_template

from .rules_support import fighter, wizard


def campaign(tmp_path, template="briarhollow", **fields):
    db.init(tmp_path / "t.sqlite3")
    camp = db.create_campaign(load_template(template))
    ch = Character.model_validate(camp["character"])
    for k, v in fields.items():
        setattr(ch, k, v)
    db.update_campaign(camp["id"], {"character": ch.dump()})
    return db.get_campaign(camp["id"])


def test_rules_legacy_exhaustion_condition_becomes_the_counter():
    c = fighter(conditions=["Poisoned", "Exhaustion"])
    c = Character.model_validate(c.dump())
    assert c.exhaustion == 1 and c.conditions == ["Poisoned"]
    c = Character.model_validate({**c.dump(), "exhaustion": 2, "conditions": ["Exhaustion 4"]})
    assert c.exhaustion == 4 and c.conditions == []
    c = Character.model_validate({**c.dump(), "exhaustion": 5, "conditions": ["exhaustion"]})
    assert c.exhaustion == 5 and c.conditions == []


def test_rules_condition_tag_raises_and_lowers_the_exhaustion_counter():
    c = fighter()
    c, _ = state.apply_tags("[[condition add Exhaustion]] [[condition add Exhaustion]]", c)
    assert c.exhaustion == 2 and "Exhaustion" not in c.conditions
    c, _ = state.apply_tags("[[condition remove Exhaustion]]", c)
    assert c.exhaustion == 1


def test_rules_sheet_damage_follows_the_tag_rules_and_queues_a_concentration_save(tmp_path):
    camp = campaign(tmp_path, template="seventh-lamp", concentration="Bless")
    out = engine.sheet_action(camp, "damage", amount=3)
    assert out["ok"] and out["character"]["hp"] == camp["character"]["hp"] - 3
    msg = out["message"]
    assert msg["data"]["kind"] == "sheet"
    reqs = msg["data"]["requests"]
    assert reqs[0]["kind"] == "save" and reqs[0]["purpose"] == "concentration" and reqs[0]["dc"] == 10
    # The player can roll it from the sheet message.
    roll = engine.resolve_pending(db.get_campaign(camp["id"]), msg["id"], 0)
    assert roll["role"] == "roll" and db.get_message(msg["id"])["data"]["requests"][0]["resolved"] == roll["id"]


def test_rules_sheet_damage_at_zero_hp_is_a_death_save_failure_and_massive_damage_kills(tmp_path):
    camp = campaign(tmp_path, hp=0, stable=False)
    out = engine.sheet_action(camp, "damage", amount=2)
    assert out["character"]["death_saves"]["failures"] == 1
    out = engine.sheet_action(db.get_campaign(camp["id"]), "damage", amount=999)
    assert out["character"]["dead"] is True
    out = engine.sheet_action(db.get_campaign(camp["id"]), "heal", amount=5)
    assert out["ok"] is False  # can't heal the dead


def test_rules_sheet_heal_wakes_a_downed_hero(tmp_path):
    camp = campaign(tmp_path, hp=0)
    out = engine.sheet_action(camp, "heal", amount=4)
    ch = out["character"]
    assert out["ok"] and ch["hp"] == 4 and "Unconscious" not in ch["conditions"]


def test_rules_restore_on_a_full_target_is_refused(tmp_path):
    camp = campaign(tmp_path, template="seventh-lamp")
    out = engine.sheet_action(camp, "restore", name="Arcane Recovery")
    assert out["ok"] is False and "full" in out["text"] and db.list_messages(camp["id"]) == []
    out = engine.sheet_action(camp, "restore", level=1)
    assert out["ok"] is False and db.list_messages(camp["id"]) == []


def test_rules_character_exposes_the_arcane_recovery_budget():
    assert wizard().dump()["arcane_budget"] == 1
    assert Character.model_validate({**wizard().dump(), "level": 5}).arcane_budget == 3
