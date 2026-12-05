"""Rules suite: conditions applied and removed by tag, and short-rest edge cases. Deterministic, no model."""

from app import rules, state
from app.character import Character

from .rules_support import Scripted, at_level, fighter, wizard


def apply(text, c):
    return state.apply_tags(text, c)


def res(c, name):
    return next(r for r in c.resources if r.name == name)


# --- conditions by tag ----------------------------------------------------------------------------

def test_rules_condition_tags_add_and_remove_by_name_case_insensitively():
    c, ch = apply("[[condition add poisoned]]", fighter())
    assert c.conditions == ["Poisoned"] and ch[0]["ok"] and ch[0]["verb"] == "add"
    c, _ = apply("[[condition add Poisoned]]", c)  # adding it twice doesn't double it
    assert c.conditions == ["Poisoned"]
    c, ch = apply("[[condition remove POISONED]]", c)
    assert c.conditions == [] and ch[0]["ok"] and ch[0]["verb"] == "remove"


def test_rules_removing_a_condition_the_hero_does_not_have_changes_nothing():
    c, ch = apply("[[condition remove Frightened]]", fighter(conditions=["Prone"]))
    assert c.conditions == ["Prone"] and ch[0]["ok"]


def test_rules_several_conditions_can_be_held_and_removed_one_at_a_time():
    c, _ = apply("[[condition add Prone]] [[condition add Restrained]]", fighter())
    assert c.conditions == ["Prone", "Restrained"]
    c, _ = apply("[[condition remove Prone]]", c)
    assert c.conditions == ["Restrained"]


def test_rules_conditions_added_by_tag_change_the_hero_s_rolls():
    c, _ = apply("[[condition add Poisoned]]", fighter())
    assert rules.roll_effects(c, "attack").mode() == "disadvantage"
    c, _ = apply("[[condition remove Poisoned]]", c)
    assert rules.roll_effects(c, "attack").mode() == "normal"


def test_rules_dropping_to_zero_adds_unconscious_and_the_hero_cannot_act():
    c, _ = apply("[[damage 15 slashing]]", fighter())
    assert c.hp == 0 and "Unconscious" in c.conditions
    assert rules.cannot_act(c) == "unconscious at 0 HP"
    assert rules.is_dying(c)


def test_rules_removing_unconscious_by_tag_does_not_heal_or_end_the_dying_state():
    c, _ = apply("[[damage 15 slashing]]", fighter())
    c, ch = apply("[[condition remove Unconscious]]", c)
    assert ch[0]["ok"] and "Unconscious" not in c.conditions
    # The condition is only a label: the hero is still at 0 HP, dying, and still can't act.
    assert c.hp == 0 and rules.is_dying(c) and rules.cannot_act(c) == "unconscious at 0 HP"


def test_rules_healing_removes_unconscious_and_death_save_counts():
    c, _ = apply("[[damage 15 slashing]] [[damage 3]]", fighter())
    assert c.death_saves.failures == 1
    c, _ = apply("[[heal 4]]", c)
    assert c.hp == 4 and "Unconscious" not in c.conditions
    assert c.death_saves.failures == 0 and rules.cannot_act(c) == ""


def test_rules_unconscious_added_by_tag_at_positive_hp_stops_the_hero_acting_but_is_not_dying():
    c, _ = apply("[[condition add Unconscious]]", fighter())
    assert rules.cannot_act(c) == "unconscious" and not rules.is_dying(c)  # e.g. put to sleep by a spell


def test_rules_death_keeps_the_unconscious_condition():
    c, _ = apply("[[damage 40 slashing]]", fighter())
    assert c.dead and "Unconscious" in c.conditions


def test_rules_a_long_rest_clears_unconscious_that_a_dying_hero_no_longer_needs():
    c, _ = apply("[[damage 15]] [[heal 1]] [[rest long]]", fighter())
    assert c.hp == c.max_hp and "Unconscious" not in c.conditions


# --- short rests ----------------------------------------------------------------------------------

def test_rules_short_rest_leaves_a_wizard_s_slots_and_long_rest_features_alone():
    c = wizard()
    for s in c.spell_slots:
        s.remaining = 0
    res(c, "Arcane Recovery").remaining = 0
    c, ch = apply("[[rest short]]", c)
    assert [s.remaining for s in c.spell_slots] == [0] * len(c.spell_slots)
    assert res(c, "Arcane Recovery").remaining == 0  # a long-rest feature in this app
    assert ch[0]["ok"]


def test_rules_short_rest_does_not_restore_hp_or_hit_dice():
    c = at_level(fighter(), "Fighter", 3)
    c.hp, c.hit_dice_spent = 4, 2
    c, _ = apply("[[rest short]]", c)
    assert c.hp == 4 and c.hit_dice_spent == 2


def test_rules_short_rest_keeps_death_saves_and_does_not_help_a_dying_hero():
    c, _ = apply("[[damage 15]]", fighter())
    c, _ = apply("[[rest short]]", c)
    assert c.hp == 0 and rules.is_dying(c)


def test_rules_short_rest_is_refused_for_the_dead():
    c, _ = apply("[[damage 40]]", fighter())
    c, ch = apply("[[rest short]]", c)
    assert ch[0]["refused"] and c.dead


def test_rules_spending_hit_dice_adds_the_die_and_con_and_never_beyond_max_hp():
    c = at_level(fighter(), "Fighter", 3, constitution=14)  # d10, CON +2
    c.max_hp, c.hp = 30, 24
    ok, _, healed = rules.spend_hit_die(c, Scripted(9))  # 9 + 2 = 11, but only 6 missing
    assert ok and healed == 6 and c.hp == 30 and c.hit_dice_spent == 1


def test_rules_spending_hit_dice_stops_when_none_remain_and_a_short_rest_does_not_refill_them():
    c = at_level(fighter(), "Fighter", 2, constitution=12)  # d10, CON +1, two dice
    c.max_hp, c.hp = 40, 5
    assert rules.spend_hit_die(c, Scripted(4))[2] == 5 and c.hp == 10
    assert rules.spend_hit_die(c, Scripted(6))[2] == 7 and c.hp == 17
    assert rules.hit_dice_remaining(c) == 0
    ok, text, healed = rules.spend_hit_die(c, Scripted())
    assert not ok and healed == 0 and "No hit dice" in text and c.hp == 17
    apply("[[rest short]]", c)
    c, _ = apply("[[rest short]]", c)
    assert rules.hit_dice_remaining(c) == 0
    c, _ = apply("[[rest long]]", c)  # a long rest returns half the total (1 of 2)
    assert rules.hit_dice_remaining(c) == 1


def test_rules_hit_dice_spent_is_per_character_and_survives_a_dump_round_trip():
    c = at_level(fighter(), "Fighter", 3)
    c.hp, c.hit_dice_spent = 3, 1
    again = Character.model_validate(c.dump())
    assert rules.hit_dice_remaining(again) == 2
