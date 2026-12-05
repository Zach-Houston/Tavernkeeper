"""Rules suite, round 3: the app acts on what the player declares (spell, feature, rest, attack mode),
rolls the hero's own healing, keeps monster damage on the dice, and never asks a dead, stable or
conscious hero for a death save. The model is faked: the referee's JSON answer and the DM's replies are scripted."""

import json
import types

import pytest

from app import db, declared, dice, dicefix, engine, ollama, prompts, referee, rolls, rules, state
from app.character import Character

from .rules_scenarios import cleric, paladin
from .rules_support import Scripted, fighter, wizard
from .test_rules_engine import client, game, hero, last_dm, new_campaign, run, set_hero  # noqa: F401


def referee_says(monkeypatch, **fields):
    """Make the referee answer with these fields (the rest default to 'nothing')."""
    base = {"kind": "none", "skill": "", "dc": 0, "opponent": "", "opponent_skill": "", "opponent_bonus": 0,
            "creature": "", "opponent_ac": 0, "opponent_hp": 0, "weapon": "", "attack_mode": "normal", "spell": "",
            "spell_level": 0, "feature": "", "feature_amount": 0, "heals_self": True, "rest": "", "reason": ""}
    answer = json.dumps({**base, **fields})

    async def chat(settings, messages, temperature=None, schema=None):
        return answer if schema is referee.SCHEMA else "{}"

    monkeypatch.setattr(ollama, "chat", chat)


def rigged(monkeypatch, *faces):
    """The app's dice come out as scripted (the DM's and the app's own rolls)."""
    scripted = Scripted(*faces)
    monkeypatch.setattr(dice, "random", types.SimpleNamespace(SystemRandom=lambda: scripted))
    return scripted


@pytest.fixture
def table(game, monkeypatch):
    cid, replies, sent = game
    db.update_settings({"auto_checks": True, "agency_check": False})
    return cid, replies, sent, monkeypatch


def sheet_lines(cid):
    return [m for m in db.list_messages(cid) if m["role"] == "roll" and m["data"].get("declared")]


def reply_data(cid):
    return [m for m in db.list_messages(cid) if m["role"] == "dm" and not m["data"].get("referee")][-1]["data"]


# --- the referee reports, the app applies ------------------------------------------------------------------

def test_rules_parse_declared_reads_spell_feature_rest_and_ignores_the_rest():
    raw = json.dumps({"kind": "none", "spell": "Cure Wounds", "spell_level": 2, "feature": "Lay on Hands",
                      "feature_amount": 4, "rest": "long", "heals_self": False})
    assert referee.parse_declared(raw) == {"spell": "Cure Wounds", "spell_level": 2, "feature": "Lay on Hands",
                                           "amount": 4, "rest": "long", "heals_self": False}
    assert referee.parse_declared('{"kind": "check", "spell": "", "feature": "", "rest": "", "spell_level": 0}') == {}
    assert referee.parse_declared("not json") == {}
    assert referee.parse_declared(json.dumps({"rest": "week", "spell_level": 12, "spell": "Bless"})) == {"spell": "Bless"}


def test_rules_attack_mode_goes_into_the_attack_request():
    ruling = referee.parse_ruling(json.dumps({"kind": "attack", "weapon": "Longsword", "opponent": "Goblin 1",
                                              "attack_mode": "advantage", "reason": "Stab the prone goblin"}))
    assert referee.request_text(ruling).endswith("[[attack Longsword vs Goblin 1 adv]]")
    tag = rolls.parse_tags(referee.request_text(ruling))[-1]
    assert (tag.mode, tag.foe) == ("advantage", "Goblin 1")
    plain = referee.parse_ruling(json.dumps({"kind": "attack", "weapon": "Longsword", "opponent": "Goblin 1", "reason": "x"}))
    assert referee.request_text(plain).endswith("[[attack Longsword vs Goblin 1]]")


def test_rules_attack_advantage_and_the_heros_poison_cancel_instead_of_stacking():
    c = fighter(conditions=["Poisoned"])
    adv = rolls.resolve_player(rolls.parse_tags("[[attack Longsword vs Goblin 1 adv]]")[0], c, Scripted(12, 3, 4))
    assert adv["mode"] == "normal"
    clear = fighter()
    assert rolls.resolve_player(rolls.parse_tags("[[attack Longsword vs Goblin 1 adv]]")[0], clear, Scripted(12, 13, 4))["mode"] == "advantage"


def test_rules_declared_cast_spends_the_slot_before_the_dm_narrates(table):
    cid, replies, sent, mp = table
    set_hero(cid, wizard())
    referee_says(mp, spell="Shield")
    replies.append("A shimmering ward flares around you. What do you do?")
    events = run(engine.player_turn(cid, "I cast Shield."))
    assert hero(cid).spell_slots[0].remaining == 1
    (line,) = sheet_lines(cid)
    assert line["data"]["changes"][0]["ok"] and "Shield" in line["content"] and line["data"]["state_before"]["spell_slots"][0]["remaining"] == 2
    assert any(e["type"] == "character" for e in events)
    prompt = "\n".join(m["content"] for m in sent[-1])  # the DM was told, and the sheet line comes before its reply
    assert "[Sheet] The app cast Shield" in prompt and "no [[cast]] tag is needed" in prompt


def test_rules_declared_cast_with_no_slot_is_refused_and_the_dm_is_told(table):
    cid, replies, sent, mp = table
    c = wizard()
    for s in c.spell_slots:
        s.remaining = 0
    set_hero(cid, c)
    referee_says(mp, spell="Shield")
    replies.append("The words die on your lips. What do you do?")
    run(engine.player_turn(cid, "I cast Shield."))
    assert all(s.remaining == 0 for s in hero(cid).spell_slots)
    (line,) = sheet_lines(cid)
    assert line["data"]["changes"][0]["refused"]
    assert "The app refused the spell" in "\n".join(m["content"] for m in sent[-1])


def test_rules_declared_spell_not_on_the_sheet_costs_nothing(table):
    cid, replies, sent, mp = table
    set_hero(cid, wizard())
    referee_says(mp, spell="Fireball")
    replies.append("Nothing happens. What do you do?")
    run(engine.player_turn(cid, "I cast Fireball at them."))
    assert [s.remaining for s in hero(cid).spell_slots] == [2]
    assert "isn't on the character's sheet" in sheet_lines(cid)[0]["content"]


def test_rules_the_dms_own_cast_tag_for_a_declared_cast_is_ignored(table):
    cid, replies, _, mp = table
    set_hero(cid, wizard())
    referee_says(mp, spell="Shield")
    replies.append("The ward flares. [[cast Shield]] What do you do?")
    run(engine.player_turn(cid, "I cast Shield."))
    assert hero(cid).spell_slots[0].remaining == 1  # spent once, not twice
    data = reply_data(cid)
    assert [(c["kind"], c["ok"], bool(c.get("duplicate"))) for c in data["changes"]] == [("cast", False, True)]  # only the DM's own tag
    assert sheet_lines(cid)[0]["data"]["changes"][0]["ok"]  # the app's cast lives on its sheet line
    assert data["requests"] == []


def test_rules_declared_concentration_switches_in_the_app(table):
    cid, replies, _, mp = table
    c = slots_and_concentration()
    set_hero(cid, c)
    referee_says(mp, spell="Shield of Faith")
    replies.append("A glimmering field surrounds you. What do you do?")
    run(engine.player_turn(cid, "I cast Shield of Faith on myself."))
    h = hero(cid)
    assert h.concentration == "Shield of Faith" and h.spell_slots[0].remaining == 0


def slots_and_concentration() -> Character:
    c = cleric(concentration="Bless")
    c.spell_slots[0].remaining = 1
    return c


def test_rules_cure_wounds_is_rolled_by_the_app_and_a_duplicate_heal_is_ignored(table):
    cid, replies, sent, mp = table
    set_hero(cid, cleric(hp=1))  # wisdom 15 + 1 (human) = +3
    referee_says(mp, spell="Cure Wounds")
    rigged(mp, 5)  # 1d8 -> 5, +3 = 8
    replies.append("Warmth floods the cut. [[heal 12]] What do you do?")  # the DM invents 12
    run(engine.player_turn(cid, "I cast Cure Wounds on myself."))
    h = hero(cid)
    assert h.hp == 9 and h.spell_slots[0].remaining == 1
    dm = last_dm(cid)
    assert "[[heal 12]]" in dm["content"]  # the DM's text is kept; the app ignored the tag
    assert [c for c in dm["data"]["changes"] if c["kind"] == "heal" and c.get("duplicate")]
    assert any("ignored your [[heal]]" in n for n in dm["data"]["corrections"])
    heal_roll = [m for m in db.list_messages(cid) if m["role"] == "roll" and m["data"].get("label") == "Cure Wounds healing"][0]
    assert heal_roll["data"]["total"] == 8 and heal_roll["data"]["roll"]["expression"] == "1d8+3" and heal_roll["data"]["by"] == "dm"
    assert "rolled 1d8+3 = 8" in "\n".join(m["content"] for m in sent[-1])


def test_rules_upcast_healing_adds_a_die_per_slot_level():
    c = cleric(hp=1)
    assert rules.spell_heal_expression(c, "Cure Wounds", 1) == "1d8+3"
    assert rules.spell_heal_expression(c, "Cure Wounds", 3) == "3d8+3"
    assert rules.spell_heal_expression(c, "Healing Word", 2) == "2d4+3"
    assert rules.spell_heal_expression(c, "Bless", 1) is None


def test_rules_refused_cure_wounds_heals_nothing_even_if_the_dm_tags_it(table):
    cid, replies, _, mp = table
    c = cleric(hp=4)
    c.spell_slots[0].remaining = 0
    set_hero(cid, c)
    referee_says(mp, spell="Cure Wounds")
    replies.append("The light gutters out. [[cast Cure Wounds]] [[heal 7]] What do you do?")
    run(engine.player_turn(cid, "I cast Cure Wounds on myself."))
    assert hero(cid).hp == 4
    assert all(c.get("duplicate") for c in reply_data(cid)["changes"] if c["kind"] in ("heal", "cast") and not c.get("app"))


def test_rules_healing_aimed_at_someone_else_heals_the_hero_nothing(table):
    cid, replies, _, mp = table
    set_hero(cid, cleric(hp=4))
    referee_says(mp, spell="Cure Wounds", heals_self=False)
    rigged(mp, 4)
    replies.append("Bram gasps. What do you do?")
    run(engine.player_turn(cid, "I cast Cure Wounds on Bram."))
    h = hero(cid)
    assert h.hp == 4 and h.spell_slots[0].remaining == 1


def test_rules_second_wind_is_rolled_by_the_app_with_the_fighter_level():
    c = fighter(hp=4)
    done = declared.apply(c, {"feature": "Second Wind"}, Scripted(6))  # 1d10 -> 6, +1 level
    assert c.hp == 11 and rules.find_resource(c, "Second Wind").remaining == 0
    assert done["skip"] == [("use", "secondwind"), ("heal", "once")]
    assert done["rolls"][0]["roll"]["expression"] == "1d10+1"
    again = declared.apply(c, {"feature": "Second Wind"}, Scripted())
    assert c.hp == 11 and again["changes"][0]["refused"] and ("heal", "all") in again["skip"]


def test_rules_lay_on_hands_heals_exactly_the_points_spent():
    c = paladin(hp=3)
    done = declared.apply(c, {"feature": "Lay on Hands", "amount": 4}, Scripted())
    assert c.hp == 7 and rules.find_resource(c, "Lay on Hands").remaining == 1 and done["rolls"] == []
    refused = declared.apply(c, {"feature": "Lay on Hands", "amount": 4}, Scripted())  # only 1 left
    assert c.hp == 7 and refused["changes"][0]["refused"]
    nothing = declared.apply(c, {"feature": "Lay on Hands"}, Scripted())  # no amount for a pool
    assert not nothing["changes"][0]["ok"]


def test_rules_features_that_dont_heal_just_spend(table):
    cid, replies, _, mp = table
    set_hero(cid, fighter(hp=5))
    referee_says(mp, feature="Action Surge")  # not on a level 1 fighter
    replies.append("You cannot. What do you do?")
    run(engine.player_turn(cid, "I use Action Surge."))
    assert hero(cid).hp == 5 and sheet_lines(cid)[0]["data"]["changes"][0]["refused"]


def test_rules_declared_long_rest_applies_before_the_dm_narrates(table):
    cid, replies, sent, mp = table
    set_hero(cid, fighter(hp=5, hit_dice_spent=1))
    referee_says(mp, rest="long")
    replies.append("Morning light. [[rest long]] What do you do?")
    run(engine.player_turn(cid, "I bar the door and sleep through the night."))
    h = hero(cid)
    assert h.hp == h.max_hp and h.hit_dice_spent == 0
    assert [c for c in reply_data(cid)["changes"] if c["kind"] == "rest" and c.get("duplicate")]
    assert "The app applied the long rest" in "\n".join(m["content"] for m in sent[-1])


def test_rules_declared_short_rest_refills_short_rest_features_only(table):
    cid, replies, _, mp = table
    c = fighter(hp=5)
    rules.find_resource(c, "Second Wind").remaining = 0
    set_hero(cid, c)
    referee_says(mp, rest="short")
    replies.append("An hour passes. What do you do?")
    run(engine.player_turn(cid, "I rest for an hour."))
    h = hero(cid)
    assert rules.find_resource(h, "Second Wind").remaining == 1 and h.hp == 5


def test_rules_declared_changes_rewind_with_the_sheet_line(table):
    cid, replies, _, mp = table
    set_hero(cid, wizard())
    referee_says(mp, spell="Shield")
    replies.append("Flare. What do you do?")
    run(engine.player_turn(cid, "I cast Shield."))
    engine.rewind(cid, sheet_lines(cid)[0]["id"])
    assert hero(cid).spell_slots[0].remaining == 2


def test_rules_nothing_declared_changes_nothing(table):
    cid, replies, _, mp = table
    referee_says(mp)
    replies.append("You look around. What do you do?")
    run(engine.player_turn(cid, "I look around."))
    assert sheet_lines(cid) == [] and "changes" not in reply_data(cid)


# --- monster damage matches the dice -------------------------------------------------------------------------

OGRE = {"monsters": ["ogre"], "combat": {"active": True, "hero_init": 12, "combatants": [
    {"name": "Ogre", "base": "Ogre", "monster": "ogre", "hp": 59, "max_hp": 59, "ac": 11, "init": 9}]}}


def campaign_with(cid):
    return db.get_campaign(cid)


def test_rules_monster_roll_tags_use_the_stat_block_dice(game):
    cid, _, _ = game
    db.update_campaign(cid, {"monsters": ["ogre"]})
    camp = campaign_with(cid)
    text, notes = dicefix.fix_monster_rolls(
        "[[roll 1d8+4 | Ogre greatclub damage]] [[roll 1d8+4 | Ogre greatclub damage]] [[roll 1d20+3 | Ogre greatclub attack vs AC 18]]", camp)
    assert text.count("[[roll 2d8+4 | Ogre greatclub damage]]") == 1  # fixed, and the repeat dropped
    assert "[[roll 1d20+6 | Ogre greatclub attack vs AC 18]]" in text
    assert len(notes) == 3
    same, none = dicefix.fix_monster_rolls("[[roll 2d8+4 | Ogre greatclub damage]] [[roll 1d6 | Ogre initiative]]", camp)
    assert none == [] and same.startswith("[[roll 2d8+4")
    unknown = "[[roll 1d6 | Fire trap damage]]"
    assert dicefix.fix_monster_rolls(unknown, camp) == (unknown, [])


def test_rules_multiattack_creatures_keep_their_repeated_damage_rolls(game):
    cid, _, _ = game
    db.update_campaign(cid, {"monsters": ["bandit-captain"]})
    camp = campaign_with(cid)
    text, _ = dicefix.fix_monster_rolls("[[roll 1d8+2 | Bandit Captain scimitar damage]] [[roll 1d8+2 | Bandit Captain scimitar damage]]", camp)
    assert text.count("[[roll") == 2


def story_ogre_hit(cid, attack_faces=15):
    db.update_campaign(cid, OGRE)
    db.add_message(cid, "player", "I hold my ground.")
    tag = "[[roll 1d20+6 | Ogre greatclub attack vs AC 18]]"
    db.add_message(cid, "dm", f"The club swings. {tag}")
    result = rolls.resolve_dm(rolls.parse_tags(tag)[0], Scripted(attack_faces))
    db.add_message(cid, "roll", result["summary"], result)


def test_rules_damage_tag_uses_the_total_of_the_damage_roll(game, monkeypatch):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=30, max_hp=30))
    story_ogre_hit(cid)
    tag = "[[roll 2d8+4 | Ogre greatclub damage]]"
    result = rolls.resolve_dm(rolls.parse_tags(tag)[0], Scripted(3, 4))  # 11
    db.add_message(cid, "roll", result["summary"], result)
    replies.append("The blow lands. [[damage 16 bludgeoning]] What do you do?")
    run(engine.run_dm(cid))
    dm = last_dm(cid)
    assert "[[damage 11 bludgeoning]]" in dm["content"] and hero(cid).hp == 19
    assert any("changed your [[damage 16]] to 11" in n for n in dm["data"]["corrections"])


def test_rules_a_skipped_damage_roll_is_rolled_by_the_app_from_the_stat_block(game, monkeypatch):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=30, max_hp=30))
    story_ogre_hit(cid)
    rigged(monkeypatch, 5, 6)  # 2d8 -> 11, +4 = 15
    replies.append("The blow lands. [[damage 13 bludgeoning]] What do you do?")
    events = run(engine.run_dm(cid))
    msgs = db.list_messages(cid)
    rolled = [m for m in msgs if m["role"] == "roll" and "damage" in m["data"].get("label", "")]
    assert len(rolled) == 1 and rolled[0]["data"]["roll"]["expression"] == "2d8+4" and rolled[0]["data"]["total"] == 15
    assert rolled[0]["id"] < last_dm(cid)["id"]  # the dice come before the narration that uses them
    assert "[[damage 15 bludgeoning]]" in last_dm(cid)["content"] and hero(cid).hp == 15
    assert [e["message"]["id"] for e in events if e["type"] == "message"][:2] == [rolled[0]["id"], last_dm(cid)["id"]]


def test_rules_a_crit_doubles_the_apps_damage_dice(game, monkeypatch):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=40, max_hp=40))
    story_ogre_hit(cid, attack_faces=20)
    rigged(monkeypatch, 1, 1, 1, 1)  # 4d8 -> 4, +4
    replies.append("A crushing blow. [[damage 9]] What do you do?")
    run(engine.run_dm(cid))
    rolled = [m for m in db.list_messages(cid) if "damage" in m["data"].get("label", "")][0]
    assert rolled["data"]["roll"]["expression"] == "4d8+4" and hero(cid).hp == 40 - 8


def test_rules_a_missed_attack_or_no_attack_leaves_damage_tags_alone(game, monkeypatch):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=30, max_hp=30))
    story_ogre_hit(cid, attack_faces=1)  # 1+6 = 7 vs AC 18: a miss, the app rolls nothing
    replies.append("Rubble falls. [[damage 3 bludgeoning]] What do you do?")
    run(engine.run_dm(cid))
    assert not [m for m in db.list_messages(cid) if "damage" in m["data"].get("label", "")]
    assert hero(cid).hp == 27


def test_rules_damage_that_was_already_applied_is_not_matched_to_old_rolls(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=30, max_hp=30))
    story_ogre_hit(cid)
    result = rolls.resolve_dm(rolls.parse_tags("[[roll 2d8+4 | Ogre greatclub damage]]")[0], Scripted(3, 4))
    db.add_message(cid, "roll", result["summary"], result)
    replies += ["Hit. [[damage 11 bludgeoning]] The room spins. What do you do?",
                "Then a falling beam. [[damage 4 bludgeoning]] What do you do?"]
    run(engine.run_dm(cid))
    run(engine.run_dm(cid))
    assert hero(cid).hp == 30 - 11 - 4


# --- death saves ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("make", [
    lambda: fighter(hp=12),                                     # conscious
    lambda: fighter(hp=0, stable=True),                         # stable
    lambda: fighter(hp=0, dead=True),                           # dead
])
def test_rules_no_death_save_for_a_hero_who_is_not_dying(game, make):
    cid, replies, _ = game
    set_hero(cid, make())
    replies.append("You stir. [[save Death]]")
    run(engine.player_turn(cid, "I lie there."))
    assert [r for r in last_dm(cid)["data"]["requests"] if rolls.is_death_save(r["target"])] == []


def test_rules_a_dying_hero_still_gets_one_death_save(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=0))
    replies.append("The goblin looms. [[save Death]]")
    run(engine.player_turn(cid, "I lie still."))
    assert len([r for r in last_dm(cid)["data"]["requests"] if rolls.is_death_save(r["target"])]) == 1


def test_rules_dropping_to_zero_in_the_same_reply_keeps_the_death_save(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=4))
    replies.append("The blade bites deep. [[damage 9 slashing]] [[save Death]]")
    run(engine.player_turn(cid, "I hold the line."))
    assert len([r for r in last_dm(cid)["data"]["requests"] if rolls.is_death_save(r["target"])]) == 1


# --- level edits keep hit dice in step ---------------------------------------------------------------------------------

def test_rules_editing_the_level_sets_the_hit_dice_count_and_keeps_the_die(client):
    cid = new_campaign(client)
    char = client.get(f"/api/campaigns/{cid}").json()["character"]
    char.update({"class": "Wizard", "level": 3, "hit_dice": "1d6", "hit_dice_spent": 1})
    out = client.patch(f"/api/campaigns/{cid}", json={"character": char}).json()["character"]
    assert out["hit_dice"] == "3d6" and out["hit_dice_spent"] == 1
    char = out | {"level": 1}
    down = client.patch(f"/api/campaigns/{cid}", json={"character": char}).json()["character"]
    assert down["hit_dice"] == "1d6" and down["hit_dice_spent"] == 1


def test_rules_level_up_still_adds_one_hit_die():
    c = fighter()
    state.apply_tags("[[level up]]", c)
    c, _ = state.apply_tags("[[level up]]", c)
    assert c.level == 2 and c.hit_dice == "2d10"


def test_rules_a_ghoul_hit_always_asks_for_its_paralysis_save(game):
    cid, replies, _ = game
    db.update_campaign(cid, {"monsters": ["ghoul"]})
    set_hero(cid, fighter(hp=30, max_hp=30))
    db.add_message(cid, "player", "I back away.")
    result = rolls.resolve_dm(rolls.parse_tags("[[roll 2d4+2 | Ghoul claws damage]]")[0], Scripted(3, 2))
    db.add_message(cid, "roll", result["summary"], result)
    replies.append("The claws rake you. [[damage 7 slashing]] What do you do?")
    run(engine.run_dm(cid))
    saves = [r for r in last_dm(cid)["data"]["requests"] if r["kind"] == "save"]
    assert [(r["target"], r["dc"]) for r in saves] == [("Constitution", 10)]


# --- review fixes ---------------------------------------------------------------------------------------------

def test_rules_agency_rewrite_does_not_heal_twice(table):
    from app import agency
    cid, replies, _, mp = table
    set_hero(cid, cleric(hp=1))
    referee_says(mp, spell="Cure Wounds")
    rigged(mp, 5)  # 1d8+3 = 8
    replies.append("Warmth. [[heal 8]] What do you do?")
    run(engine.player_turn(cid, "I cast Cure Wounds on myself."))
    assert hero(cid).hp == 9
    msg = last_dm(cid)
    data = agency._redo_sheet(cid, msg, "Warmth, shorter. [[heal 8]] What do you do?")
    assert hero(cid).hp == 9 and data["changes"][0]["duplicate"]


def test_rules_no_second_death_save_while_one_is_pending(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=0))
    replies.append("The goblin looms. What do you do?")
    run(engine.player_turn(cid, "I lie still."))
    first = last_dm(cid)
    assert len(first["data"]["requests"]) == 1
    c = hero(cid)
    again = engine._requests_for("More.", c, [], True, cid)  # a new reply this turn while the first is unresolved
    assert again == []
    first["data"]["requests"][0]["resolved"] = 99
    db.update_message_data(first["id"], first["data"])
    assert len(engine._requests_for("More.", c, [], True, cid)) == 1


def test_rules_sheet_use_is_refused_for_a_hero_who_cannot_act(game):
    cid, _, _ = game
    set_hero(cid, fighter(hp=5, conditions=["Stunned"]))
    out = engine.sheet_action(db.get_campaign(cid), "use", "Second Wind")
    assert not out["ok"] and "stunned" in out["text"] and rules.find_resource(hero(cid), "Second Wind").remaining == 1
    set_hero(cid, fighter(hp=5))
    assert engine.sheet_action(db.get_campaign(cid), "use", "Second Wind")["ok"]


def test_rules_a_spell_cannot_be_cast_below_its_own_level():
    c = wizard()
    c.spells.append("Fireball (level 3): x")
    c.spell_slots[0].remaining = 2
    _, ch = state.apply_tags("[[cast Fireball at 1st level]]", c)
    assert ch[0]["refused"] and "3rd-level spell" in ch[0]["text"]
    _, ch = state.apply_tags("[[cast Magic Missile at 1st level]]", c)
    assert ch[0]["ok"]


def window_of(*rolls_):
    return [{"role": "roll", "data": {"by": "dm", "roll": {}, **r}} for r in rolls_]


def test_rules_only_damage_for_hits_on_the_hero_is_counted():
    hero_ = fighter()
    miss = {"label": "Ogre greatclub attack vs AC 18", "total": 9, "natural": 3}
    hit = {"label": "Ogre greatclub attack vs AC 18", "total": 21, "natural": 15}
    dmg = lambda n, label="Ogre greatclub damage": {"label": label, "total": n}  # noqa: E731
    seen = lambda *rs: [r["total"] for r in dicefix._damage_on_hero([m["data"] for m in window_of(*rs)], hero_)]  # noqa: E731
    assert seen(miss, dmg(9), hit, dmg(12)) == [12]
    assert seen(hit, dmg(12), dmg(7, "Ogre greatclub damage vs Bram")) == [12]
    assert seen(hit, dmg(12), dmg(7, f"Ogre greatclub damage vs {hero_.name}")) == [12, 7]


def test_rules_damage_tag_ignores_a_missed_attacks_damage_roll(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=30, max_hp=30))
    story_ogre_hit(cid, attack_faces=1)  # a miss
    result = rolls.resolve_dm(rolls.parse_tags("[[roll 2d8+4 | Ogre greatclub damage]]")[0], Scripted(8, 8))
    db.add_message(cid, "roll", result["summary"], result)
    replies.append("Rubble. [[damage 3 bludgeoning]] What do you do?")
    run(engine.run_dm(cid))
    assert hero(cid).hp == 27  # the DM's 3 stands: the 20 rolled was for a miss
