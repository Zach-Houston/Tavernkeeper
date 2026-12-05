"""Rules suite, round 4: monster critical hits double the stat-block dice, the referee reports situational
advantage and disadvantage separately (the app combines them with the hero's conditions), a hero who can't act
can't cast or use features, a dying hero can't rest, and the evaluator writes its report. The model is faked."""

import json
import types

from app import db, dice, dicefix, engine, ollama, referee, rolls, rules, state
from app.character import Character

from .rules_scenarios import SCENARIOS
from .rules_support import Scripted, fighter, wizard
from .test_rules_declared import OGRE, referee_says, rigged, table  # noqa: F401
from .test_rules_engine import game, hero, run, set_hero  # noqa: F401
from . import rules_eval

ATTACK = "[[roll 1d20+6 | Ogre greatclub attack vs AC 18]]"
DAMAGE = "[[roll 2d8+4 | Ogre greatclub damage]]"


def dm_roll(cid, tag, *faces):
    result = rolls.resolve_dm(rolls.parse_tags(tag)[0], Scripted(*faces))
    db.add_message(cid, "roll", result["summary"], result)


def ogre_story(cid, *attack_faces_and_damage):
    db.update_campaign(cid, OGRE)
    db.add_message(cid, "player", "I hold my ground.")
    db.add_message(cid, "dm", "The club swings.")


def crit_of(cid, tag):
    camp = db.get_campaign(cid)
    req = rolls.parse_tags(tag)[0]
    return dicefix.crit_request(req, camp, db.list_messages(cid), Character.model_validate(camp["character"])).expression


# --- A. monster critical hits ----------------------------------------------------------------------------------

def test_rules_monster_crit_doubles_the_dice_and_adds_the_modifier_once(game):
    cid, _, _ = game
    set_hero(cid, fighter())
    ogre_story(cid)
    dm_roll(cid, ATTACK, 20)
    assert crit_of(cid, DAMAGE) == "4d8+4"


def test_rules_monster_normal_hit_and_miss_do_not_double(game):
    cid, _, _ = game
    set_hero(cid, fighter())
    ogre_story(cid)
    dm_roll(cid, ATTACK, 14)
    assert crit_of(cid, DAMAGE) == "2d8+4"


def test_rules_each_multiattack_damage_roll_matches_its_own_attack(game):
    cid, _, _ = game
    set_hero(cid, fighter())
    db.update_campaign(cid, {"monsters": ["bandit-captain"], "combat": {"active": True, "hero_init": 1, "combatants": [
        {"name": "Bandit Captain", "base": "Bandit Captain", "monster": "bandit-captain", "hp": 65, "max_hp": 65, "ac": 15, "init": 9}]}})
    db.add_message(cid, "player", "I fight on.")
    atk = "[[roll 1d20+5 | Bandit Captain scimitar attack vs AC 18]]"
    dmg = "[[roll 1d6+3 | Bandit Captain scimitar damage]]"
    dm_roll(cid, atk, 15)   # hit
    dm_roll(cid, atk, 20)   # crit
    assert crit_of(cid, dmg) == "1d6+3"  # the first damage roll is for the ordinary hit
    dm_roll(cid, dmg, 4)
    assert crit_of(cid, dmg) == "2d6+3"  # the second is for the crit
    dm_roll(cid, dmg, 4, 4)
    assert crit_of(cid, dmg) == "1d6+3"  # nothing left to pair with


def test_rules_a_missed_natural_one_or_other_target_never_doubles(game):
    cid, _, _ = game
    set_hero(cid, fighter())
    ogre_story(cid)
    dm_roll(cid, ATTACK, 1)
    assert crit_of(cid, DAMAGE) == "2d8+4"
    dm_roll(cid, ATTACK, 20)
    assert crit_of(cid, "[[roll 2d8+4 | Ogre greatclub damage vs Bram]]") == "2d8+4"


def test_rules_dm_written_damage_roll_after_a_monster_crit_is_doubled_in_the_turn(game, monkeypatch):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=40, max_hp=40))
    ogre_story(cid)
    dm_roll(cid, ATTACK, 20)
    rigged = Scripted(1, 2, 3, 4)  # 4d8: 10 + 4
    monkeypatch.setattr(dice, "random", types.SimpleNamespace(SystemRandom=lambda: rigged))
    replies += [f"The club comes down. {DAMAGE}", "Rubble flies. [[damage 14 bludgeoning]] What do you do?"]
    run(engine.run_dm(cid))
    damage_roll = [m for m in db.list_messages(cid) if m["role"] == "roll" and "damage" in m["data"].get("label", "")][0]
    assert damage_roll["data"]["roll"]["expression"] == "4d8+4" and damage_roll["data"]["total"] == 14
    assert "critical hit" in damage_roll["content"]
    assert hero(cid).hp == 26


def test_rules_attack_and_damage_in_one_reply_still_double_on_a_crit(game, monkeypatch):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=40, max_hp=40))
    ogre_story(cid)
    rigged = Scripted(20, 1, 1, 1, 1)
    monkeypatch.setattr(dice, "random", types.SimpleNamespace(SystemRandom=lambda: rigged))
    replies += [f"The club swings. {ATTACK} {DAMAGE}", "It lands. [[damage 8 bludgeoning]] What do you do?"]
    run(engine.run_dm(cid))
    dmg = [m["data"] for m in db.list_messages(cid) if m["role"] == "roll" and "damage" in m["data"].get("label", "")][0]
    assert dmg["roll"]["expression"] == "4d8+4"


def test_rules_app_rolled_damage_after_a_monster_crit_is_doubled(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=40, max_hp=40))
    ogre_story(cid)
    dm_roll(cid, ATTACK, 20)
    replies.append("The blow lands. [[damage 5 bludgeoning]] What do you do?")
    run(engine.run_dm(cid))
    made = [m["data"] for m in db.list_messages(cid) if m["role"] == "roll" and "damage" in m["data"].get("label", "")]
    assert made and made[0]["roll"]["expression"] == "4d8+4"


# --- B. attack advantage and disadvantage come from two reports ------------------------------------------------

def attack_answer(**fields):
    return json.dumps({"kind": "attack", "weapon": "Longsword", "opponent": "Goblin 1", "reason": "Stab the goblin", **fields})


def test_rules_referee_reports_advantage_and_disadvantage_separately():
    both = referee.parse_ruling(attack_answer(attack_advantage=True, attack_disadvantage=True))
    assert (both["advantage"], both["disadvantage"], both["mode"]) == (True, True, "normal")
    assert referee.request_text(both).endswith("[[attack Longsword vs Goblin 1 adv dis]]")
    adv = referee.parse_ruling(attack_answer(attack_advantage=True))
    assert referee.request_text(adv).endswith("vs Goblin 1 adv]]") and adv["mode"] == "advantage"
    dis = referee.parse_ruling(attack_answer(attack_disadvantage=True))
    assert referee.request_text(dis).endswith("vs Goblin 1 dis]]") and dis["mode"] == "disadvantage"
    assert referee.request_text(referee.parse_ruling(attack_answer())).endswith("vs Goblin 1]]")


def test_rules_the_old_single_attack_mode_field_still_reads():
    old = referee.parse_ruling(attack_answer(attack_mode="disadvantage"))
    assert (old["mode"], old["disadvantage"], old["advantage"]) == ("disadvantage", True, False)
    assert referee.request_text(old).endswith("vs Goblin 1 dis]]")
    # a ruling stored before this change has only "mode"
    assert referee.request_text({"kind": "attack", "reason": "", "weapon": "Longsword", "opponent": "G", "creature": "", "ac": 12,
                                 "hp": 7, "mode": "advantage"}).endswith(" adv]]")


def test_rules_a_tag_with_both_words_parses_as_both():
    tag = rolls.parse_tags("[[attack Longsword vs Goblin 1 adv dis]]")[0]
    assert (tag.mode, tag.foe, tag.target) == ("both", "Goblin 1", "Longsword")


def roll_mode(tag, c, *faces):
    return rolls.resolve_player(rolls.parse_tags(tag)[0], c, Scripted(*faces))["mode"]


def test_rules_a_blinded_hero_attacking_a_blinded_goblin_rolls_normally():
    # the goblin can't see the hero (advantage); the hero is blinded (disadvantage): they cancel
    c = fighter(conditions=["Blinded"])
    assert roll_mode("[[attack Longsword vs Goblin 1 adv]]", c, 5, 6, 4, 4, 4) == "normal"
    assert roll_mode("[[attack Longsword vs Goblin 1]]", c, 5, 6, 4, 4, 4) == "disadvantage"


def test_rules_situational_advantage_and_disadvantage_cancel_whatever_the_heros_conditions():
    assert roll_mode("[[attack Longsword vs Goblin 1 adv dis]]", fighter(), 5, 6, 4, 4, 4) == "normal"
    # one source each way is still one cancel: the hero's own disadvantage doesn't tip it back
    assert roll_mode("[[attack Longsword vs Goblin 1 adv dis]]", fighter(conditions=["Poisoned"]), 5, 6, 4, 4, 4) == "normal"
    assert roll_mode("[[attack Longsword vs Goblin 1 adv dis]]", fighter(conditions=["Invisible"]), 5, 6, 4, 4, 4) == "normal"
    # advantage stacked with the hero's own invisibility is still just advantage
    assert roll_mode("[[attack Longsword vs Goblin 1 adv]]", fighter(conditions=["Invisible"]), 5, 6, 4, 4, 4) == "advantage"


def test_rules_describe_request_shows_the_combined_mode():
    c = fighter(conditions=["Blinded"])
    req = rolls.parse_tags("[[attack Longsword vs Goblin 1 adv]]")[0].to_dict()
    assert "adv" not in rolls.describe_request(req, c) and "dis" not in rolls.describe_request(req, c)
    req = rolls.parse_tags("[[attack Longsword vs Goblin 1]]")[0].to_dict()
    assert ", dis" in rolls.describe_request(req, c)


def test_rules_referee_prompt_asks_for_both_reports_and_ignores_the_heros_conditions():
    text = referee.TASK
    assert "attack_advantage" in text and "attack_disadvantage" in text and "attack_mode" not in text
    assert "Never count {name}'s own conditions" in text
    assert "attack_disadvantage" in referee.SCHEMA["required"] and "attack_mode" not in referee.SCHEMA["properties"]


def test_rules_the_referees_two_reports_reach_the_attack_roll_in_a_turn(table):
    cid, replies, _, mp = table
    set_hero(cid, fighter(conditions=["Blinded"]))
    referee_says(mp, kind="attack", weapon="Longsword", opponent="Goblin 1", creature="Goblin",
                 attack_advantage=True, attack_disadvantage=False, reason="Stab the goblin")
    replies.append("You swing blindly. What do you do?")
    run(engine.player_turn(cid, "I stab the blinded goblin."))
    req = next(m for m in db.list_messages(cid) if m["role"] == "dm" and m["data"].get("referee"))["data"]["requests"][0]
    assert req["mode"] == "advantage"
    assert rules.roll_effects(hero(cid), "attack", request_mode=req["mode"]).mode() == "normal"


# --- C. review findings ----------------------------------------------------------------------------------------

def test_rules_dm_cast_and_use_tags_are_refused_while_the_hero_cannot_act():
    for cond in ("Paralyzed", "Stunned", "Incapacitated", "Petrified", "Unconscious"):
        c = wizard(conditions=[cond])
        _, changes = state.apply_tags("[[cast Magic Missile]] [[use Arcane Recovery]]", c)
        assert all(ch["refused"] for ch in changes), cond
        assert c.spell_slots[0].remaining == 2
    c = wizard(hp=0, stable=True)
    _, changes = state.apply_tags("[[cast Magic Missile]]", c)
    assert changes[0]["refused"]
    _, changes = state.apply_tags("[[cast Magic Missile]]", wizard())
    assert changes[0]["ok"]
    f = fighter(conditions=["Stunned"])
    _, changes = state.apply_tags("[[use Second Wind]]", f)
    assert changes[0]["refused"] and f.resources[0].remaining == 1
    _, changes = state.apply_tags("[[use Second Wind]]", fighter())
    assert changes[0]["ok"]


def test_rules_a_dying_hero_cannot_short_rest_or_arcane_recover_but_a_stable_one_can_rest(game):
    cid, _, _ = game
    set_hero(cid, fighter(hp=0))
    for action in ("short_rest", "arcane_recovery"):
        out = engine.sheet_action(db.get_campaign(cid), action, levels=[1])
        assert not out["ok"] and "dying" in out["text"] and out["message"] is None
    set_hero(cid, fighter(hp=0, stable=True))
    assert engine.sheet_action(db.get_campaign(cid), "short_rest")["ok"]
    set_hero(cid, fighter(hp=3))
    assert engine.sheet_action(db.get_campaign(cid), "short_rest")["ok"]


def test_rules_apply_sheet_tags_docstring_does_not_claim_app_marked_changes():
    assert "marked" not in (engine._apply_sheet_tags.__doc__ or "")


# --- D. the evaluator's report ---------------------------------------------------------------------------------

def test_rules_eval_report_is_built_from_results_without_a_model():
    original = next(s for s in SCENARIOS if not s.name.startswith("heldout."))
    held = next(s for s in SCENARIOS if s.name.startswith("heldout."))
    results = {original.name: [{"passed": True, "seconds": 1.0}, {"passed": False, "seconds": 1.0, "reason": "x"}],
               held.name: [{"passed": True, "seconds": 1.0}, {"error": "ollama down", "seconds": 1.0}]}
    report = rules_eval.build_report("fake:1b", 2, "all", [original, held], results)
    assert report["per_run_accuracy"] == [1.0, 0.0] and report["average"] == 0.5
    assert report["accuracy_by_set"]["original"]["average"] == 0.5
    assert report["accuracy_by_set"]["heldout"]["per_run_accuracy"] == [1.0, 0.0]  # the errored run is not scored
    assert report["scenarios"][held.name]["set"] == "heldout"
    json.dumps(report)  # serializable


# --- E. round 4 review fixes -----------------------------------------------------------------------------------

def test_rules_a_crit_on_another_creature_does_not_double_the_next_damage(game):
    cid, _, _ = game
    set_hero(cid, fighter())
    ogre_story(cid)
    dm_roll(cid, "[[roll 1d20+6 | Ogre greatclub attack vs Bram]]", 20)
    dm_roll(cid, "[[roll 2d8+4 | Ogre greatclub damage vs Bram]]", 3, 3)
    dm_roll(cid, ATTACK, 15)  # misses the hero's AC 18
    assert crit_of(cid, DAMAGE) == "2d8+4"


def test_rules_a_crit_on_the_hero_still_doubles_its_damage(game):
    cid, _, _ = game
    set_hero(cid, fighter())
    ogre_story(cid)
    dm_roll(cid, ATTACK, 20)
    assert crit_of(cid, DAMAGE) == "4d8+4"
    dm_roll(cid, "[[roll 2d8+4 | Ogre greatclub damage vs Bram]]", 3, 3)  # someone else's damage takes no pairing
    assert crit_of(cid, DAMAGE) == "4d8+4"


def test_rules_a_miss_on_another_creature_does_not_hide_a_hit_on_the_hero():
    hero_c = fighter()
    window = [{"label": "Ogre greatclub attack vs AC 18", "total": 25, "natural": 19},
              {"label": "Ogre greatclub attack vs Bram", "total": 3, "natural": 1},
              {"label": "Ogre greatclub damage", "total": 12}]
    assert [r["total"] for r in dicefix._damage_on_hero(window, hero_c)] == [12]


def test_rules_dm_short_rest_tag_is_refused_for_a_dying_hero_but_not_a_stable_one():
    c = fighter(hp=0)
    _, changes = state.apply_tags("[[rest short]]", c)
    assert changes[0]["refused"] and not changes[0]["ok"]
    c = fighter(hp=0, stable=True)
    _, changes = state.apply_tags("[[rest short]]", c)
    assert changes[0]["ok"]


def test_rules_a_monster_spawned_in_the_same_reply_can_crit(game, monkeypatch):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=40, max_hp=40))
    db.update_campaign(cid, {"monsters": [], "combat": {"active": True, "hero_init": 12, "combatants": []}})
    db.add_message(cid, "player", "I hold my ground.")
    rigged = Scripted(5, 20, 1, 1, 1, 1)
    monkeypatch.setattr(dice, "random", types.SimpleNamespace(SystemRandom=lambda: rigged))
    replies += [f"An ogre lumbers in. [[spawn Ogre]] {ATTACK} {DAMAGE}", "It lands. [[damage 8 bludgeoning]] What now?"]
    run(engine.run_dm(cid))
    damage_roll = [m for m in db.list_messages(cid) if m["role"] == "roll" and "damage" in m["data"].get("label", "")][0]
    assert damage_roll["data"]["roll"]["expression"] == "4d8+4"


def test_rules_damage_doubling_is_flagged_as_crit_damage_not_crit(game, monkeypatch):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=40, max_hp=40))
    ogre_story(cid)
    dm_roll(cid, ATTACK, 20)
    replies += [f"The club comes down. {DAMAGE}", "Rubble flies. [[damage 8 bludgeoning]] What do you do?"]
    run(engine.run_dm(cid))
    last = [m for m in db.list_messages(cid) if m["role"] == "roll" and "damage" in m["data"].get("label", "")][0]["data"]
    assert last["crit_damage"] and "crit" not in last and last["roll"]["expression"] == "4d8+4"


def test_rules_eval_report_counts_unscored_passes_and_scores_them_as_failures():
    original = next(s for s in SCENARIOS if not s.name.startswith("heldout."))
    held = next(s for s in SCENARIOS if s.name.startswith("heldout."))
    results = {original.name: [{"passed": True, "seconds": 1.0, "reason": ""}, {"passed": True, "seconds": 1.0, "reason": ""}],
               held.name: [{"passed": True, "seconds": 1.0, "reason": "unscored: no attack roll was requested"},
                           {"passed": True, "seconds": 1.0, "reason": ""}]}
    report = rules_eval.build_report("fake:1b", 2, "all", [original, held], results)
    assert report["average"] == 1.0  # the checkers' decision is unchanged
    assert report["accuracy_by_set"]["original"]["unscored"] == 0
    assert report["accuracy_by_set"]["heldout"]["unscored"] == 1
    assert report["accuracy_by_set"]["heldout"]["scored_accuracy"] == 0.5
    assert report["unscored"] == 1 and report["scored_accuracy"] == 0.75
