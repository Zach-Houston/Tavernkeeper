"""Rules suite: a stat-block rider (extra damage on the same action: the Giant Spider's 2d8 poison on a failed
save, "plus 7 (2d6) fire damage") keeps its own dice, while the primary damage still gets the primary dice.
A crit doubles the attack's damage (and riders that come from the hit), not a save-based rider. The model is faked."""

import pytest

from app import content, dicefix

from .test_rules_engine import game, hero, run, set_hero  # noqa: F401
from .test_rules_goal2_fixes import turn

SPIDER = {"monsters": ["giant-spider"], "combat": {"active": True, "hero_init": 12, "combatants": [
    {"name": "Giant Spider", "base": "Giant Spider", "monster": "giant-spider", "hp": 26, "max_hp": 26, "ac": 14, "init": 9}]}}
ATTACK = "[[roll 1d20+5 | Giant Spider bite attack vs AC 18]]"


def fix(text, campaign=SPIDER):
    return dicefix.fix_monster_rolls(text, campaign)


def damage_exprs(rolled):
    return [r["roll"]["expression"] for r in rolled if "d20" not in r["roll"]["expression"]]


@pytest.mark.parametrize("label", ["Giant Spider bite poison", "Giant Spider poison damage", "Giant Spider bite extra damage",
                                   "Giant Spider bite poison damage on a failed save", "Giant Spider poison"])
def test_rules_spider_poison_keeps_its_2d8(label):
    text, notes = fix(f"The fangs sink in. [[roll 2d8 | {label}]]")
    assert "[[roll 2d8 |" in text and not notes
    assert dicefix.classify("2d8", label, SPIDER)[0] == "damage"


def test_rules_wrongly_written_poison_dice_become_the_riders_not_the_bites():
    text, _ = fix("[[roll 3d8 | Giant Spider bite poison damage]]")
    assert text.startswith("The") or "[[roll 2d8 |" in text


def test_rules_spider_bite_damage_still_becomes_1d8_plus_3():
    text, notes = fix("[[roll 1d6 | Giant Spider bite damage]]")
    assert "[[roll 1d8+3 |" in text and notes


def test_rules_bite_and_poison_in_one_reply_both_survive():
    text, _ = fix("[[roll 1d8+3 | Giant Spider bite damage]] [[roll 2d8 | Giant Spider bite poison]]")
    assert "1d8+3" in text and "2d8" in text


def test_rules_repeated_bite_damage_is_still_dropped_for_a_creature_without_multiattack():
    text, notes = fix("[[roll 1d8+3 | Giant Spider bite damage]] [[roll 1d8+3 | Giant Spider bite damage]]")
    assert text.count("[[roll") == 1 and "repeated" in notes[0]


def test_rules_riders_are_read_from_the_stat_block():
    spider = content.monsters()["giant-spider"]["actions"][0]
    assert dicefix.riders(spider) == [("2d8", "poison", True)]


def test_rules_crit_doubles_the_bite_not_the_save_based_poison(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20] + [1] * 5,
                  f"The spider lunges. {ATTACK} [[roll 1d8+3 | Giant Spider bite damage]] [[roll 2d8 | Giant Spider bite poison]]",
                  SPIDER)
    assert damage_exprs(rolled) == ["2d8+3", "2d8"]


def test_rules_poison_written_before_the_bite_is_not_doubled_and_does_not_steal_the_crit(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20] + [1] * 5,
                  f"{ATTACK} [[roll 2d8 | Giant Spider bite poison]] [[roll 1d8+3 | Giant Spider bite damage]]", SPIDER)
    assert sorted(damage_exprs(rolled)) == ["2d8", "2d8+3"]


FLAME = {**content.monsters()["goblin"], "id": "flame-skeleton", "name": "Flame Skeleton", "actions": [
    {"name": "Scorching Sword", "text": "Melee +4, reach 5 ft. Hit: 6 (1d8+2) slashing damage plus 7 (2d6) fire damage."}]}
FLAME_CAMP = {"monsters": ["flame-skeleton"], "combat": {"active": True, "hero_init": 12, "combatants": [
    {"name": "Flame Skeleton", "base": "Flame Skeleton", "monster": "flame-skeleton", "hp": 30, "max_hp": 30, "ac": 13, "init": 9}]}}


@pytest.fixture
def flame(monkeypatch):
    real = dict(content.monsters())
    monkeypatch.setattr(content, "monsters", lambda: {**real, "flame-skeleton": FLAME})


def test_rules_a_hit_based_rider_keeps_its_dice_and_doubles_on_a_crit(flame, game, monkeypatch):
    assert dicefix.riders(FLAME["actions"][0]) == [("2d6", "fire", False)]
    text, _ = fix("[[roll 2d6 | Flame Skeleton scorching sword extra fire damage]]", FLAME_CAMP)
    assert text.startswith("[[roll 2d6 |")
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20] + [1] * 8,
                  "[[roll 1d20+4 | Flame Skeleton scorching sword attack vs AC 18]] [[roll 1d8+2 | Flame Skeleton scorching sword damage]] "
                  "[[roll 2d6 | Flame Skeleton scorching sword fire damage]]", FLAME_CAMP)
    assert damage_exprs(rolled) == ["2d8+2", "4d6"]


def test_rules_a_primary_roll_with_wrong_dice_and_a_save_in_its_label_is_corrected_not_taken_for_the_rider():
    text, notes = fix("[[roll 1d6+3 | Giant Spider bite, DC 11 Con save]]")
    assert "[[roll 2d8" not in text and notes
    assert "[[roll 1d8+3 |" in text
    text, _ = fix("[[roll 1d6+3 | Giant Spider bite damage vs DC 11 Con save]]")
    assert "[[roll 1d8+3 |" in text and "2d8" not in text
    assert dicefix.classify("1d6+3", "Giant Spider bite, DC 11 Con save", SPIDER) is None or         dicefix.classify("1d6+3", "Giant Spider bite, DC 11 Con save", SPIDER)[4] != "2d8"


def test_rules_a_rider_aimed_at_another_creature_or_naming_a_spell_is_not_the_monsters_damage():
    camp = {**SPIDER, "combat": {**SPIDER["combat"], "combatants": SPIDER["combat"]["combatants"] + [
        {"name": "Goblin 2", "base": "Goblin", "monster": "goblin", "hp": 7, "max_hp": 7, "ac": 15, "init": 8}]}}
    assert dicefix.classify("2d8", "Giant Spider poison on Goblin 2", camp) is None
    assert dicefix.classify("2d8", "Giant Spider poison damage vs Goblin 2", camp) is None
    assert dicefix.classify("2d8", "Giant Spider poison from Fireball", camp) is None
    text, notes = fix("[[roll 2d8 | Giant Spider poison on Goblin 2]]", camp)
    assert text == "[[roll 2d8 | Giant Spider poison on Goblin 2]]" and not notes
    assert dicefix.classify("2d8", "Giant Spider bite poison", camp)[0] == "damage"
