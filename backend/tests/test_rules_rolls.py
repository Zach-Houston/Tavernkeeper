"""Rules suite: advantage and disadvantage, conditions, critical hits, death and concentration saves.

All deterministic: dice come from a scripted RNG, no model calls."""

import pytest

from app import dice, rolls, rules
from app.character import Character

from .rules_support import Scripted, fighter


def roll(tag, c, *faces):
    rng = Scripted(*faces)
    result = rolls.resolve_player(rolls.parse_tags(tag)[0], c, rng)
    assert rng.done(), f"unused dice: {rng.faces}"
    return result


def with_conditions(*names, **fields):
    return fighter(conditions=list(names), **fields)


# --- advantage and disadvantage ----------------------------------------------------------------

def test_rules_advantage_keeps_the_higher_die_and_disadvantage_the_lower():
    # Perception +3 for Rowan (WIS +1, proficient +2)
    adv = roll("[[check Perception DC 15 adv]]", fighter(), 4, 17)
    assert (adv["natural"], adv["total"], adv["mode"], adv["success"]) == (17, 20, "advantage", True)
    dis = roll("[[check Perception DC 15 dis]]", fighter(), 4, 17)
    assert (dis["natural"], dis["total"], dis["mode"], dis["success"]) == (4, 7, "disadvantage", False)
    assert "with advantage" in adv["summary"] and "with disadvantage" in dis["summary"]


def test_rules_a_plain_roll_uses_one_die():
    r = roll("[[check Perception DC 10]]", fighter(), 9)
    assert (r["mode"], r["natural"], r["total"]) == ("normal", 9, 12)


def test_rules_advantage_and_disadvantage_cancel_to_a_single_die():
    r = roll("[[check Perception DC 10 adv]]", with_conditions("Poisoned"), 9)  # poisoned: dis on checks
    assert r["mode"] == "normal" and r["natural"] == 9
    assert "cancel out" in r["note"] and "Poisoned" in r["note"]


def test_rules_several_disadvantage_sources_never_stack_and_one_advantage_still_cancels_them():
    c = with_conditions("Poisoned", "Frightened", exhaustion=1)  # three sources of disadvantage on checks
    r = roll("[[check Perception DC 10 dis]]", c, 15, 6)
    assert r["mode"] == "disadvantage" and r["natural"] == 6  # still just 2d20 keep lowest
    r = roll("[[check Perception DC 10 adv]]", c, 15)  # one advantage against three disadvantages: normal
    assert r["mode"] == "normal"


def test_rules_conditions_alone_impose_disadvantage_on_checks():
    r = roll("[[check Athletics DC 10]]", with_conditions("Poisoned"), 18, 3)
    assert (r["mode"], r["natural"]) == ("disadvantage", 3)
    assert r["conditions_applied"] == ["Poisoned (ability checks)"] and "Poisoned" in r["summary"]
    r = roll("[[check Athletics DC 10]]", with_conditions("Frightened"), 18, 3)
    assert r["mode"] == "disadvantage"
    r = roll("[[check Athletics DC 10]]", with_conditions("Prone"), 18)  # prone doesn't hamper checks
    assert r["mode"] == "normal"


@pytest.mark.parametrize("condition", ["Poisoned", "Blinded", "Prone", "Restrained", "Frightened"])
def test_rules_conditions_impose_disadvantage_on_attacks(condition):
    r = roll("[[attack Longsword AC 12]]", with_conditions(condition), 19, 4)
    assert (r["mode"], r["natural"]) == ("disadvantage", 4) and r["success"] is False
    assert condition in r["note"]


def test_rules_invisible_gives_advantage_on_attacks():
    r = roll("[[attack Longsword AC 12]]", with_conditions("Invisible"), 4, 17, 3)
    assert (r["mode"], r["natural"], r["success"]) == ("advantage", 17, True)


def test_rules_invisible_and_poisoned_cancel_on_attacks():
    r = roll("[[attack Longsword AC 30]]", with_conditions("Invisible", "Poisoned"), 10)
    assert r["mode"] == "normal" and r["natural"] == 10 and "cancel" in r["note"]


def test_rules_restrained_hampers_dexterity_saves_but_not_strength_saves():
    dex = roll("[[save Dexterity DC 12]]", with_conditions("Restrained"), 18, 5)
    assert (dex["mode"], dex["natural"]) == ("disadvantage", 5)
    strength = roll("[[save Strength DC 12]]", with_conditions("Restrained"), 18)
    assert strength["mode"] == "normal"


@pytest.mark.parametrize("condition", ["Paralyzed", "Stunned", "Petrified", "Unconscious"])
@pytest.mark.parametrize("ability", ["Strength", "Dexterity"])
def test_rules_incapacitating_conditions_auto_fail_strength_and_dexterity_saves(condition, ability):
    r = roll(f"[[save {ability} DC 5]]", with_conditions(condition), 20)  # even a natural 20 fails
    assert r["success"] is False and r["auto_fail"] is True and "automatically fails" in r["summary"]


def test_rules_incapacitating_conditions_leave_other_saves_alone():
    r = roll("[[save Wisdom DC 5]]", with_conditions("Paralyzed"), 12)
    assert r["success"] is True and "auto_fail" not in r


def test_rules_exhaustion_levels():
    check = roll("[[check Perception DC 10]]", fighter(exhaustion=1), 14, 2)
    assert check["mode"] == "disadvantage"
    attack = roll("[[attack Longsword AC 30]]", fighter(exhaustion=2), 14)
    assert attack["mode"] == "normal"  # attacks and saves only from level 3
    attack = roll("[[attack Longsword AC 10]]", fighter(exhaustion=3), 14, 2)
    assert attack["mode"] == "disadvantage"
    save = roll("[[save Wisdom DC 10]]", fighter(exhaustion=3), 14, 2)
    assert save["mode"] == "disadvantage"


def test_rules_button_label_shows_the_mode_conditions_give():
    req = rolls.parse_tags("[[check Perception DC 10]]")[0].to_dict()
    assert rolls.describe_request(req, with_conditions("Poisoned")) == "Wisdom (Perception) check (+3, dis)"
    assert rolls.describe_request(req, fighter()) == "Wisdom (Perception) check (+3)"
    adv = rolls.parse_tags("[[check Perception DC 10 adv]]")[0].to_dict()
    assert rolls.describe_request(adv, with_conditions("Poisoned")) == "Wisdom (Perception) check (+3)"


def test_rules_contest_uses_the_conditions_too():
    tag = "[[contest Athletics vs Guard Athletics +1]]"
    r = roll(tag, with_conditions("Poisoned"), 19, 4, 10)
    assert r["mode"] == "disadvantage" and r["natural"] == 4


# --- critical hits -------------------------------------------------------------------------------

def test_rules_natural_20_hits_any_ac_and_doubles_the_damage_dice_not_the_modifier():
    r = roll("[[attack Longsword AC 40]]", fighter(), 20, 3, 6)  # 1d8+5 becomes 2d8+5
    assert r["crit"] and r["success"] and r["damage"]["total"] == 3 + 6 + 5
    assert "CRITICAL HIT" in r["summary"]


def test_rules_natural_1_always_misses_even_with_a_huge_bonus():
    c = fighter()
    c.attacks[0].to_hit = 30
    r = roll("[[attack Longsword AC 5]]", c, 1)
    assert r["success"] is False and r["fumble"] and "damage" not in r


def test_rules_hit_and_miss_follow_ac():
    assert roll("[[attack Longsword AC 15]]", fighter(), 10, 4)["success"] is True  # 10+5 = 15
    assert roll("[[attack Longsword AC 16]]", fighter(), 10)["success"] is False


def test_rules_a_crit_with_advantage_uses_the_better_die():
    r = roll("[[attack Longsword AC 30 adv]]", fighter(), 3, 20, 1, 1)
    assert r["crit"] and r["damage"]["total"] == 1 + 1 + 5


@pytest.mark.parametrize("expression, doubled", [
    ("1d8+3", "2d8+3"),
    ("2d6", "4d6"),
    ("1d8+1d6+2", "2d8+2d6+2"),
    ("d10", "2d10"),
    ("3", "3"),
])
def test_rules_double_dice_doubles_dice_only(expression, doubled):
    assert dice.double_dice(expression) == doubled


# --- death saving throws ----------------------------------------------------------------------------

def dying(**counts):
    c = fighter(hp=0, conditions=["Unconscious"])
    c.death_saves.successes = counts.get("successes", 0)
    c.death_saves.failures = counts.get("failures", 0)
    return c


def save_death(c, face):
    return roll("[[save Death]]", c, face)


def test_rules_death_save_ten_or_more_is_a_success_below_is_a_failure():
    c = dying()
    r = save_death(c, 10)
    assert (c.death_saves.successes, c.death_saves.failures, r["success"]) == (1, 0, True)
    r = save_death(c, 9)
    assert (c.death_saves.successes, c.death_saves.failures, r["success"]) == (1, 1, False)
    assert r["sheet_changed"] and "1 success, 1 failure" in r["summary"]


def test_rules_death_saves_ignore_ability_modifiers():
    c = dying()
    c.abilities["constitution"] = 20
    c.save_proficiencies = ["constitution"]
    r = save_death(c, 9)
    assert r["total"] == 9 and r["success"] is False and c.death_saves.failures == 1


def test_rules_natural_20_regains_one_hit_point_and_resets_the_counters():
    c = dying(successes=1, failures=2)
    r = save_death(c, 20)
    assert (c.hp, c.stable, c.dead) == (1, False, False) and "Unconscious" not in c.conditions
    assert (c.death_saves.successes, c.death_saves.failures) == (0, 0)
    assert r["death"]["outcome"] == "revived" and "regains 1 hit point" in r["summary"]


def test_rules_natural_1_is_two_failures():
    c = dying()
    r = save_death(c, 1)
    assert c.death_saves.failures == 2 and not c.dead and "two failures" in r["summary"]
    c = dying(failures=1)
    save_death(c, 1)
    assert c.dead and c.death_saves.failures == 3


def test_rules_three_successes_make_the_hero_stable_at_zero_hp():
    c = dying(successes=2)
    r = save_death(c, 14)
    assert c.stable and c.hp == 0 and "Unconscious" in c.conditions and not c.dead
    assert (c.death_saves.successes, c.death_saves.failures) == (0, 0)
    assert r["death"]["outcome"] == "stable" and "stable" in r["summary"].lower()


def test_rules_three_failures_kill_the_hero():
    c = dying(failures=2)
    r = save_death(c, 5)
    assert c.dead and r["death"]["outcome"] == "dead" and "dead" in r["summary"].lower()


def test_rules_successes_and_failures_accumulate_in_any_order():
    c = dying()
    for face in (12, 3, 15, 2):
        save_death(c, face)
    assert (c.death_saves.successes, c.death_saves.failures, c.stable, c.dead) == (2, 2, False, False)
    save_death(c, 18)
    assert c.stable


def test_rules_a_death_save_while_not_dying_changes_nothing():
    for c in (fighter(), dying()):
        if c.hp == 0:
            c.stable = True
        before = c.model_dump()
        r = save_death(c, 3)
        assert c.model_dump() == before and "sheet_changed" not in r


# --- concentration saves -------------------------------------------------------------------------------

def conc_save(c, dc, *faces):
    req = rolls.RollRequest(kind="save", raw="", target="Constitution", dc=dc, purpose="concentration", spell="Bless")
    rng = Scripted(*faces)
    return rolls.resolve_player(req, c, rng)


def test_rules_failed_concentration_save_ends_the_spell():
    c = fighter(concentration="Bless")  # CON +2, proficient +2 = +4
    r = conc_save(c, 12, 7)  # 11 < 12
    assert r["success"] is False and c.concentration == "" and r["sheet_changed"]
    assert "Concentration on Bless ends" in r["summary"] and r["label"] == "Concentration save"


def test_rules_passed_concentration_save_keeps_the_spell():
    c = fighter(concentration="Bless")
    r = conc_save(c, 12, 8)  # 12 >= 12
    assert r["success"] is True and c.concentration == "Bless" and "sheet_changed" not in r
    assert "Keeps concentrating" in r["summary"]


def test_rules_concentration_save_for_a_spell_already_gone_changes_nothing():
    c = fighter(concentration="Shield of Faith")
    r = conc_save(c, 30, 2)
    assert c.concentration == "Shield of Faith" and "sheet_changed" not in r


def test_rules_concentration_save_button_label():
    req = rolls.RollRequest(kind="save", raw="", target="Constitution", dc=10, purpose="concentration", spell="Bless")
    assert rolls.describe_request(req.to_dict(), fighter()) == "Concentration save (+4)"
    assert rolls.describe_request({"kind": "save", "target": "Death"}, fighter()) == "Death saving throw"
