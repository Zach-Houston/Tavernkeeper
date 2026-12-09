"""Rules suite: a monk's Martial Arts bonus unarmed strike is the app's job. After an Attack action made with an
unarmed strike or a monk weapon the app posts one extra unarmed strike request (the Martial Arts die of the
monk's level); Flurry of Blows uses the same bonus action and replaces it; it is refused for a non-monk, a monk
in armor or with a shield, and an attack with a weapon that is not a monk weapon. The model is faked."""

import pytest

from app import declared, engine, rules
from app.character import Attack

from .rules_support import at_level, fighter
from .test_rules_declared import referee_says, sheet_lines, table  # noqa: F401
from .test_rules_engine import client, game, hero, last_dm, run, set_hero  # noqa: F401
from .test_rules_level_features import attack_tags, ki, monk

UNARMED = "[[attack Unarmed strike vs Goblin]]"


def strike(cid, mp, text="I attack the goblin, then a bonus unarmed strike.", weapon="Unarmed strike", **extra):
    referee_says(mp, kind="attack", weapon=weapon, opponent="Goblin", creature="Goblin", bonus_unarmed_strike=True,
                 reason="Attack", **extra)
    run(engine.player_turn(cid, text))
    return attack_tags(last_dm(cid))


def unarmed_monk(level):
    c = monk(level)
    c.armor, c.shield = "none", False
    return c


@pytest.mark.parametrize("level,die", [(1, "1d4"), (4, "1d4"), (5, "1d6"), (10, "1d6"), (11, "1d8"), (16, "1d8"), (17, "1d10"), (20, "1d10")])
def test_rules_martial_arts_die_by_level(level, die):
    assert rules.martial_die(level) == die


def test_rules_level_1_monk_gets_one_attack_and_one_bonus_strike(table):
    cid, replies, sent, mp = table
    set_hero(cid, unarmed_monk(1))
    assert strike(cid, mp) == [UNARMED, UNARMED]
    assert "Martial Arts" in sheet_lines(cid)[0]["content"] and "1d4" in sheet_lines(cid)[0]["content"]
    assert hero(cid).attacks[-1].damage == "1d4+3"


def test_rules_level_5_monk_gets_two_attacks_and_one_bonus_strike_with_a_d6(table):
    cid, replies, sent, mp = table
    set_hero(cid, unarmed_monk(5))
    assert strike(cid, mp, weapon="Shortsword") == ["[[attack Shortsword vs Goblin]]"] * 2 + [UNARMED]
    assert hero(cid).attacks[-1].damage == "1d6+3"  # the sheet's unarmed strike now uses the level 5 die


def test_rules_the_sheet_unarmed_strike_row_is_brought_to_the_level_die(table):
    cid, replies, sent, mp = table
    c = unarmed_monk(5)
    c.attacks[-1].damage = "1d4+3"  # a stale sheet
    set_hero(cid, c)
    strike(cid, mp)
    assert hero(cid).attacks[-1].damage == "1d6+3"


def test_rules_flurry_and_martial_arts_in_one_turn_give_only_flurry(table):
    cid, replies, sent, mp = table
    set_hero(cid, unarmed_monk(5))
    tags = strike(cid, mp, weapon="Shortsword", feature="Flurry of Blows")
    assert tags == ["[[attack Shortsword vs Goblin]]"] * 2 + [UNARMED] * 2  # two Flurry strikes, no third
    assert ki(cid) == 4


def test_rules_a_refused_flurry_leaves_the_bonus_action_for_martial_arts(table):
    cid, replies, sent, mp = table
    c = unarmed_monk(2)
    next(r for r in c.resources if r.name == "Ki").remaining = 0
    set_hero(cid, c)
    assert strike(cid, mp, weapon="Shortsword", feature="Flurry of Blows") == ["[[attack Shortsword vs Goblin]]", UNARMED]


def test_rules_a_monk_with_a_longbow_gets_no_bonus_strike(table):
    cid, replies, sent, mp = table
    c = unarmed_monk(1)
    c.attacks.insert(0, Attack(name="Longbow", to_hit=5, damage="1d8+3", damage_type="piercing", notes="ranged, heavy, two-handed"))
    set_hero(cid, c)
    assert strike(cid, mp, weapon="Longbow") == ["[[attack Longbow vs Goblin]]"]
    line = sheet_lines(cid)[0]
    assert line["data"]["changes"][0]["refused"] and "monk weapon" in line["data"]["summary"]


def test_rules_an_attack_ruling_with_no_weapon_name_gets_no_bonus_strike():
    # the referee normally defaults the weapon to "Unarmed strike"; odd input with none must not count as unarmed
    changes, notes, mods = [], [], {}
    declared._martial_arts(unarmed_monk(1), {"weapon": ""}, True, changes, notes, mods)
    assert changes[0]["refused"] and "martial_arts" not in mods
    assert not rules.is_monk_weapon(unarmed_monk(1), "") and rules.is_monk_weapon(unarmed_monk(1), "Unarmed strike")


def test_rules_a_non_monk_is_refused(table):
    cid, replies, sent, mp = table
    set_hero(cid, fighter())
    assert strike(cid, mp, weapon="Longsword") == ["[[attack Longsword vs Goblin]]"]
    assert "not a monk" in sheet_lines(cid)[0]["data"]["summary"]


def test_rules_a_monk_in_armor_or_with_a_shield_is_refused(table):
    cid, replies, sent, mp = table
    c = unarmed_monk(1)
    c.shield = True
    set_hero(cid, c)
    assert strike(cid, mp) == [UNARMED]
    assert "no armor and no shield" in sheet_lines(cid)[0]["data"]["summary"]


def test_rules_the_player_saying_it_in_words_is_enough(table):
    cid, replies, sent, mp = table
    set_hero(cid, unarmed_monk(1))
    referee_says(mp, kind="attack", weapon="Unarmed strike", opponent="Goblin", creature="Goblin", reason="Attack")
    run(engine.player_turn(cid, "I punch the goblin and make a bonus action unarmed strike."))
    assert attack_tags(last_dm(cid)) == [UNARMED, UNARMED]


@pytest.mark.parametrize("text,expected", [
    ("I jab, then a bonus unarmed strike", True), ("and punch with my off hand", True),
    ("an unarmed strike as a bonus action", True), ("I attack the goblin", False), ("I punch the goblin", False)])
def test_rules_wording_of_the_bonus_strike(text, expected):
    assert declared.wants_bonus_strike(text) is expected


@pytest.mark.parametrize("text", [
    "I slash with my shortsword and strike with my off-hand dagger",
    "(can I make a bonus unarmed strike?)", "OOC: can I make a bonus unarmed strike?", "ooc can i punch with my off hand"])
def test_rules_two_weapon_wording_and_out_of_character_text_are_not_a_bonus_strike(text):
    assert declared.wants_bonus_strike(text) is False


def test_rules_a_non_monk_saying_it_in_words_gets_no_refusal(table):
    cid, replies, sent, mp = table
    set_hero(cid, fighter())
    referee_says(mp, kind="attack", weapon="Shortsword", opponent="Goblin", creature="Goblin", reason="Attack")
    run(engine.player_turn(cid, "I slash with my shortsword and strike with my off-hand dagger."))
    assert not any("Martial Arts" in str(m["data"]) for m in sheet_lines(cid))


def test_rules_an_out_of_character_question_from_a_monk_is_not_a_bonus_strike(table):
    cid, replies, sent, mp = table
    set_hero(cid, unarmed_monk(1))
    replies.append("Yes, after an Attack action. What do you do?")
    run(engine.player_turn(cid, "(can I make a bonus unarmed strike?)"))
    assert not any("Martial Arts" in str(m["data"]) for m in sheet_lines(cid))
