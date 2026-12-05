"""Rules suite: incapacitated heroes, racial spells, level edits, feature names, sheet messages."""

import pytest

from app import db, engine, prompts, rolls, state
from app.character import Character

from .rules_support import Scripted, fighter, wizard
from .test_rules_engine import client, game, hero, last_dm, new_campaign, run, set_hero  # noqa: F401


def test_rules_sheet_messages_read_sensibly_to_the_dm_and_the_keepers(game):
    cid, _, _ = game
    out = engine.sheet_action(db.get_campaign(cid), "long_rest")
    msg = out["message"]
    assert msg["data"]["kind"] == "sheet" and "roll" not in msg["data"]
    assert prompts.history_message(msg)["content"].startswith("[Sheet] Rowan Hale takes a long rest")


@pytest.mark.parametrize("condition", ["Paralyzed", "Stunned", "Petrified", "Unconscious", "Incapacitated"])
def test_rules_incapacitated_hero_cannot_attack_or_check(condition):
    c = fighter(conditions=[condition])
    for tag in ("[[attack Longsword AC 10]]", "[[check Perception DC 10]]"):
        r = rolls.resolve_player(rolls.parse_tags(tag)[0], c, Scripted())  # no dice are rolled
        assert r["refused"] and r["success"] is False and "can't act" in r["summary"] and "roll" not in r


def test_rules_hero_at_zero_hp_cannot_act_but_still_makes_death_saves():
    c = fighter(hp=0)
    r = rolls.resolve_player(rolls.parse_tags("[[check Athletics DC 5]]")[0], c, Scripted())
    assert r["refused"]
    r = rolls.resolve_player(rolls.parse_tags("[[save Death]]")[0], c, Scripted(12))
    assert r["success"] and "refused" not in r


def test_rules_referee_skipped_and_dm_told_when_the_hero_cannot_act(game):
    cid, replies, sent = game
    db.update_settings({"auto_checks": True})
    replies.append("Quiet. What do you do?")
    run(engine.player_turn(cid, "(wait)"))
    set_hero(cid, fighter(hp=0, conditions=["Unconscious"]))
    replies.append("The goblin looms. What do you do?")
    run(engine.player_turn(cid, "I search the room for the key."))  # would normally call the referee
    assert [m["role"] for m in db.list_messages(cid)] == ["player", "dm", "player", "dm"]
    prompt = "\n".join(m["content"] for m in sent[-1])
    assert "can't take actions or reactions" in prompt


def test_rules_out_of_character_messages_pass_normally(game):
    cid, replies, sent = game
    set_hero(cid, fighter(hp=0, conditions=["Unconscious"]))
    replies += ["Sure.", "Sure."]
    run(engine.player_turn(cid, "(OOC) how do death saves work?"))
    run(engine.player_turn(cid, "(what is my AC?)"))
    assert "can't take actions" not in "\n".join(m["content"] for m in sent[-1])


def test_rules_a_healthy_hero_gets_no_incapacity_note(game):
    cid, replies, sent = game
    replies.append("Fine.")
    run(engine.player_turn(cid, "I look around."))
    assert "can't take actions" not in "\n".join(m["content"] for m in sent[-1])


def tiefling() -> Character:
    c = wizard()
    c.spells.append("Hellish Rebuke (level 1, racial): x")
    c.spells.append("Thaumaturgy (cantrip, racial): x")
    return c


def test_rules_racial_leveled_spell_is_once_per_long_rest_and_racial_cantrips_are_free():
    c = tiefling()
    c, ch = state.apply_tags("[[cast Hellish Rebuke]]", c)
    assert ch[0]["ok"] and [s.remaining for s in c.spell_slots] == [2]  # no slot spent
    c, ch = state.apply_tags("[[cast Hellish Rebuke]] [[cast Thaumaturgy]] [[cast Thaumaturgy]]", c)
    assert [x["ok"] for x in ch] == [False, True, True] and ch[0]["refused"]
    c, ch = state.apply_tags("[[rest long]] [[cast Hellish Rebuke]]", c)
    assert ch[1]["ok"]


def test_rules_editing_level_in_the_sheet_syncs_slots_and_features(client):
    cid = new_campaign(client)
    char = client.get(f"/api/campaigns/{cid}").json()["character"]
    char.update({"class": "Wizard", "level": 3, "hit_dice": "3d6"})
    out = client.patch(f"/api/campaigns/{cid}", json={"character": char}).json()["character"]
    assert [(s["level"], s["max"], s["remaining"]) for s in out["spell_slots"]] == [(1, 4, 4), (2, 2, 2)]
    assert "Arcane Recovery" in [r["name"] for r in out["resources"]]
    out["name"] = "Renamed"  # an edit that leaves level and class alone doesn't touch the maxima
    out["spell_slots"][0]["remaining"] = 1
    again = client.patch(f"/api/campaigns/{cid}", json={"character": out}).json()["character"]
    assert again["spell_slots"][0]["remaining"] == 1


def test_rules_feature_names_ending_in_x_are_not_truncated():
    c = fighter()
    c.resources.append(rules_resource("Hex", 2))
    c, ch = state.apply_tags("[[use Hex]] [[use Hex x1]] [[use Hex 1]]", c)
    assert [x["ok"] for x in ch] == [True, True, False] and "Hex" in ch[0]["text"]
    c.resources.append(rules_resource("Rage", 3))
    c, ch = state.apply_tags("[[use Rage x2]]", c)
    assert ch[0]["ok"] and "Rage (1/3 left)" in ch[0]["text"]


def rules_resource(name, n):
    from app.character import Resource
    return Resource(name=name, max=n, remaining=n, recharge="long")
