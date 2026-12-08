"""Ability Score Improvements: every ASI level of every class, the 20 cap, refused picks, and the derived values
(skills and saves, Spellcasting DC and attack, weapon rows, AC, retroactive hit points, feature uses) after one."""

from __future__ import annotations

import random

import pytest

from app import levelup, progression, rules
from app.character import ABILITIES, Character, ability_mod, proficiency_bonus, save_modifier, skill_modifier

from .levelup_support import CLASSES, hero, legal, level_to

ASI_CASES = [(cls, lv) for cls in CLASSES for lv in progression.asi_levels(cls)]
NON_ASI_CASES = [(cls, lv) for cls in CLASSES for lv in range(2, 21) if lv not in progression.asi_levels(cls)][::7]


def _ready(cls: str, level: int) -> Character:
    """A hero one level below `level` (ASIs on the way are +2 to the first ability with room)."""
    return level_to(hero(cls), level - 1, asi="spread")


def _snapshot_refusal(c: Character, choices: dict, match: str) -> None:
    snap = c.dump()
    with pytest.raises(levelup.LevelUpError, match=match):
        levelup.apply(c, choices, random.Random(1))
    assert c.dump() == snap


@pytest.mark.parametrize("cls,level", ASI_CASES)
def test_levelup_asi_plus_two_to_one_ability_at_every_asi_level(cls, level):
    c = _ready(cls, level)
    plan = levelup.plan(c)
    assert plan["choices"]["asi"]["points"] == 2 and plan["choices"]["asi"]["max_score"] == 20
    target = next(a for a in ABILITIES if plan["choices"]["asi"]["abilities"][a]["plus2"])
    out, notes = levelup.apply(c, legal(plan, asi={target: 2}))
    assert out.abilities[target] == c.abilities[target] + 2
    assert all(out.abilities[a] == c.abilities[a] for a in ABILITIES if a != target)
    assert any(target.title() in n and "Ability Score Improvement" in n for n in notes)
    assert out.level == level and out.pending_levelup == []


@pytest.mark.parametrize("cls,level", ASI_CASES)
def test_levelup_asi_plus_one_to_two_different_abilities_at_every_asi_level(cls, level):
    c = _ready(cls, level)
    out, _ = levelup.apply(c, legal(levelup.plan(c), asi={"strength": 1, "charisma": 1}))
    assert out.abilities["strength"] == c.abilities["strength"] + 1 and out.abilities["charisma"] == c.abilities["charisma"] + 1
    out2, _ = levelup.apply(c, legal(levelup.plan(c), asi=["wisdom", "dexterity"]))  # the list form
    assert out2.abilities["wisdom"] == c.abilities["wisdom"] + 1 and out2.abilities["dexterity"] == c.abilities["dexterity"] + 1


@pytest.mark.parametrize("cls,level", NON_ASI_CASES)
def test_levelup_asi_is_not_offered_at_levels_without_one(cls, level):
    c = _ready(cls, level)
    plan = levelup.plan(c)
    assert "asi" not in plan["choices"]
    _snapshot_refusal(c, {**legal(plan), "asi": {"strength": 2}}, "no Ability Score Improvement")


def test_levelup_the_fighter_and_rogue_extra_asi_levels_are_offered():
    assert progression.asi_levels("fighter") == [4, 6, 8, 12, 14, 16, 19]
    assert progression.asi_levels("rogue") == [4, 8, 10, 12, 16, 19]
    for cls, lv in (("fighter", 6), ("fighter", 14), ("rogue", 10)):
        assert "asi" in levelup.plan(_ready(cls, lv))["choices"]
    assert "asi" not in levelup.plan(_ready("wizard", 6))["choices"]


def test_levelup_asi_refuses_a_score_above_20_and_changes_nothing():
    c = level_to(hero("fighter"), 3)
    c.abilities["strength"] = 19
    plan = levelup.plan(c)["choices"]["asi"]["abilities"]
    assert plan["strength"] == {"score": 19, "plus1": True, "plus2": False}
    _snapshot_refusal(c, {"asi": {"strength": 2}}, "would pass 20")
    ok, _ = levelup.apply(c, {"asi": {"strength": 1, "dexterity": 1}})  # 19 -> 20 is allowed
    assert ok.abilities["strength"] == 20
    c.abilities["strength"] = 20
    assert levelup.plan(c)["choices"]["asi"]["abilities"]["strength"] == {"score": 20, "plus1": False, "plus2": False}
    _snapshot_refusal(c, {"asi": {"strength": 1, "dexterity": 1}}, "would pass 20")
    _snapshot_refusal(c, {"asi": ["strength", "dexterity"]}, "would pass 20")
    out, _ = levelup.apply(c, {"asi": {"dexterity": 2}})
    assert out.abilities["strength"] == 20 and out.abilities["dexterity"] == c.abilities["dexterity"] + 2
    c.abilities["dexterity"] = 18
    top, _ = levelup.apply(c, {"asi": {"dexterity": 2}})  # 18 + 2 = 20
    assert top.abilities["dexterity"] == 20


def test_levelup_asi_refuses_the_same_ability_twice_and_any_wrong_total():
    c = level_to(hero("cleric"), 3)
    for bad, why in (({"strength": 1, "strength ": 1}, "named twice"), (["strength", "strength"], "same ability twice"),
                     ({"strength": 1}, "choose"), ({"strength": 3}, "choose"), ({"strength": 2, "dexterity": 1}, "choose"),
                     ({"strength": 1, "dexterity": 1, "wisdom": 1}, "choose"), ({"nonsense": 2}, "unknown ability"),
                     ({"strength": 0, "dexterity": 2}, "choose"), (["strength"], "choose"), ("strength", "choose"), ({}, "required")):
        _snapshot_refusal(c, {"asi": bad}, why)


# --- derived values after an ASI -----------------------------------------------------------------

FIGHTER_SCORES = {"strength": 15, "dexterity": 13, "constitution": 14, "intelligence": 10, "wisdom": 12, "charisma": 8}


def _asi(c: Character, **pts: int) -> tuple[Character, list[str]]:
    return levelup.apply(c, legal(levelup.plan(c), asi=pts), random.Random(1))


def test_levelup_asi_raises_skills_and_saves_through_the_modifier():
    c = level_to(hero("fighter", scores=FIGHTER_SCORES), 3)  # STR 16, human
    out, _ = _asi(c, strength=2)
    assert out.abilities["strength"] == 18
    assert skill_modifier(out, "athletics") == skill_modifier(c, "athletics") + 1
    assert save_modifier(out, "strength") == save_modifier(c, "strength") + 1
    assert skill_modifier(out, "stealth") == skill_modifier(c, "stealth")


def test_levelup_asi_to_the_casting_ability_raises_dc_attack_and_spell_rows():
    c = level_to(hero("wizard"), 3)
    assert ability_mod(c.abilities["intelligence"]) == 3  # 16
    out, _ = _asi(c, intelligence=2)
    mod = ability_mod(out.abilities["intelligence"])
    assert mod == 4
    line = next(f for f in out.features if f.startswith("Spellcasting"))
    assert f"spell save DC {8 + 2 + mod}, spell attack +{2 + mod}" in line
    assert f"prepare {4 + mod} spells" in line
    assert all(a.to_hit == 2 + mod for a in out.attacks if "spell attack" in a.notes)
    assert any("spell attack" in a.notes for a in out.attacks)


def test_levelup_asi_to_the_casting_ability_of_a_cleric_or_bard_changes_their_line_and_uses():
    cleric = level_to(hero("cleric"), 3)
    out, _ = _asi(cleric, wisdom=2)
    mod = ability_mod(out.abilities["wisdom"])
    line = next(f for f in out.features if f.startswith("Spellcasting"))
    assert f"spell save DC {8 + 2 + mod}" in line and f"prepare {4 + mod} spells" in line
    bard = level_to(hero("bard"), 3)
    before = {r.name: r.max for r in bard.resources}["Bardic Inspiration"]
    out, _ = _asi(bard, charisma=2)
    got = {r.name: (r.max, r.remaining) for r in out.resources}["Bardic Inspiration"]
    assert got[0] == max(1, ability_mod(out.abilities["charisma"])) and got[0] >= before and got[1] == got[0] - (before - before)
    pal = level_to(hero("paladin"), 3)
    out, _ = _asi(pal, charisma=2)
    uses = {r.name: r.max for r in out.resources}["Divine Sense"]
    assert uses == 1 + max(0, ability_mod(out.abilities["charisma"]))


def test_levelup_asi_changes_weapon_to_hit_and_damage_for_strength_dexterity_and_finesse():
    f = level_to(hero("fighter", scores=FIGHTER_SCORES), 3)  # STR 16 (+3), DEX 14 (+2)
    out, _ = _asi(f, strength=2)
    sword = lambda c: next(a for a in c.attacks if a.name == "Longsword")
    assert sword(out).to_hit == sword(f).to_hit + 1 and sword(out).damage == "1d8+4" and "1d10+4 two-handed" in sword(out).notes
    # a DEX increase doesn't touch a STR weapon
    dex_out, _ = _asi(f, dexterity=2)
    assert sword(dex_out).to_hit == sword(f).to_hit and sword(dex_out).damage == sword(f).damage
    # ranged weapons use DEX, melee ones STR
    rng_scores = {"strength": 14, "dexterity": 15, "constitution": 13, "intelligence": 10, "wisdom": 12, "charisma": 8}
    r = level_to(hero("ranger", scores=rng_scores), 3)  # DEX 16
    out, _ = _asi(r, dexterity=2)
    bow = lambda c: next(a for a in c.attacks if a.name == "Longbow")
    assert bow(out).to_hit == bow(r).to_hit + 1 and bow(out).damage == "1d8+4"
    # finesse: the better of STR and DEX, so only the higher one matters
    ro = level_to(hero("rogue", scores={"strength": 14, "dexterity": 15, "constitution": 13, "intelligence": 10, "wisdom": 12, "charisma": 8}), 3)
    rapier = lambda c: next(a for a in c.attacks if a.name in ("Rapier", "Shortsword"))
    a0 = rapier(ro)
    str_up, _ = _asi(ro, strength=2)  # STR 15 -> 17 is +3, DEX 16 is already +3: the better of the two doesn't change
    assert rapier(str_up).to_hit == a0.to_hit
    low_str, _ = _asi(ro, constitution=2)
    assert rapier(low_str).to_hit == a0.to_hit
    dex_up, _ = _asi(ro, dexterity=2)
    assert rapier(dex_up).to_hit == a0.to_hit + 1


def test_levelup_asi_changes_ac_for_unarmored_defense_and_armor_and_leaves_heavy_armor_alone():
    scores = {"strength": 13, "dexterity": 14, "constitution": 15, "intelligence": 8, "wisdom": 12, "charisma": 10}
    barb = level_to(hero("barbarian", scores=scores), 3)
    assert barb.ac == 10 + ability_mod(barb.abilities["dexterity"]) + ability_mod(barb.abilities["constitution"])
    out, _ = _asi(barb, dexterity=2)
    assert out.ac == barb.ac + 1
    out, _ = _asi(barb, constitution=2)
    assert out.ac == barb.ac + 1
    out, _ = _asi(barb, strength=2)
    assert out.ac == barb.ac
    monk = level_to(hero("monk", scores={"strength": 8, "dexterity": 15, "constitution": 12, "intelligence": 10, "wisdom": 14, "charisma": 13}), 3)
    out, _ = _asi(monk, wisdom=2)
    assert out.ac == monk.ac + 1 and out.ac == 10 + ability_mod(out.abilities["dexterity"]) + ability_mod(out.abilities["wisdom"])
    # light armor: full DEX; medium: at most +2; heavy: none
    rogue = level_to(hero("rogue", scores={"strength": 8, "dexterity": 15, "constitution": 13, "intelligence": 12, "wisdom": 10, "charisma": 14}), 3)
    assert rogue.armor == "leather"
    out, _ = _asi(rogue, dexterity=2)
    assert out.ac == rogue.ac + 1
    ranger = level_to(hero("ranger", scores={"strength": 8, "dexterity": 15, "constitution": 13, "intelligence": 10, "wisdom": 14, "charisma": 12}), 3)
    assert ranger.armor == "scale-mail" and ranger.ac == 14 + 2  # DEX 16 is capped at +2
    out, _ = _asi(ranger, dexterity=2)
    assert out.ac == ranger.ac  # +4 is capped
    low = level_to(hero("ranger", scores={"strength": 15, "dexterity": 8, "constitution": 13, "intelligence": 10, "wisdom": 14, "charisma": 12}), 3)
    assert low.abilities["dexterity"] == 9
    out, _ = _asi(low, dexterity=2)  # 9 -> 11: -1 -> +0
    assert out.ac == low.ac + 1
    out, _ = _asi(low, dexterity=1, strength=1)  # 9 -> 10
    assert out.ac == low.ac + 1
    fighter = level_to(hero("fighter", scores=FIGHTER_SCORES), 3)
    assert fighter.armor == "chain-mail"
    out, _ = _asi(fighter, dexterity=2)
    assert out.ac == fighter.ac  # heavy armor ignores DEX
    sorc = level_to(hero("sorcerer", scores={"strength": 8, "dexterity": 13, "constitution": 14, "intelligence": 10, "wisdom": 12, "charisma": 15}), 3)
    out, _ = _asi(sorc, dexterity=2)  # Draconic Resilience: 13 + DEX
    assert out.ac == 13 + ability_mod(out.abilities["dexterity"]) and out.ac == sorc.ac + 1
    shield_ac = level_to(hero("cleric"), 3)
    assert shield_ac.shield  # the shield's +2 survives
    out, _ = _asi(shield_ac, dexterity=2)
    assert out.ac >= shield_ac.ac


def test_levelup_asi_to_constitution_changes_max_hp_retroactively():
    scores = {"strength": 15, "dexterity": 12, "constitution": 13, "intelligence": 10, "wisdom": 14, "charisma": 8}
    c = level_to(hero("fighter", scores=scores), 3)  # CON 14 (+2), human
    assert ability_mod(c.abilities["constitution"]) == 2
    # +2 CON: 14 -> 16 (+3). The 3 earlier levels each gain 1, and the new level uses the new modifier.
    out, notes = _asi(c, constitution=2)
    assert out.max_hp == c.max_hp + (10 // 2 + 1 + 3) + 3 * 1
    assert out.hp == out.max_hp
    assert any("max HP +3 for 3 earlier levels" in n for n in notes)
    # +1 CON from an even score doesn't change the modifier
    even, _ = _asi(c, constitution=1, strength=1)
    assert even.max_hp == c.max_hp + (10 // 2 + 1 + 2)
    # a lowered modifier (a hand edit refreshed against its earlier sheet) takes the hit points back
    edited = Character.model_validate(c.dump())
    edited.abilities["constitution"] = 12  # +1
    notes = levelup.refresh_derived(edited, before=c)
    assert edited.max_hp == c.max_hp - 3 and edited.hp == c.hp - 3 and any("-3" in n for n in notes)


def test_levelup_a_hit_dice_roll_after_an_asi_uses_the_new_constitution_modifier():
    scores = {"strength": 15, "dexterity": 12, "constitution": 13, "intelligence": 10, "wisdom": 14, "charisma": 8}
    c = level_to(hero("fighter", scores=scores), 3)
    from .rules_support import Scripted
    out, _ = levelup.apply(c, legal(levelup.plan(c), asi={"constitution": 2}, hp="roll"), Scripted(4))
    assert out.max_hp == c.max_hp + (4 + 3) + 3


def test_levelup_refresh_derived_without_a_before_sheet_recomputes_rows_and_leaves_hp_and_ac():
    c = level_to(hero("fighter", scores=FIGHTER_SCORES), 3)
    edited = Character.model_validate(c.dump())
    edited.abilities["strength"] = 20
    hp, ac = edited.max_hp, edited.ac
    levelup.refresh_derived(edited)
    sword = next(a for a in edited.attacks if a.name == "Longsword")
    assert sword.to_hit == 5 + 2 and sword.damage == "1d8+5" and edited.max_hp == hp and edited.ac == ac
    again = Character.model_validate(edited.dump())
    levelup.refresh_derived(again)
    assert again.dump() == edited.dump()  # idempotent


def test_levelup_a_magic_weapon_bonus_and_a_hand_edited_ac_survive_a_level_up():
    c = level_to(hero("fighter", scores=FIGHTER_SCORES), 3)
    sword = next(a for a in c.attacks if a.name == "Longsword")
    sword.to_hit += 1
    sword.damage = "1d8+4"  # a +1 longsword
    c.ac += 1  # a +1 shield or a ring
    out, _ = _asi(c, strength=2)
    new_sword = next(a for a in out.attacks if a.name == "Longsword")
    assert new_sword.to_hit == sword.to_hit + 1 and new_sword.damage == "1d8+5"
    assert out.ac == c.ac
    five, _ = levelup.apply(level_to(out, 4), {})  # level 5: proficiency 2 -> 3
    assert next(a for a in five.attacks if a.name == "Longsword").to_hit == new_sword.to_hit + 1
