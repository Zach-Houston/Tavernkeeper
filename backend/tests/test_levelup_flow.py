"""The level-up engine: every SRD class from level 1 to 5 (and to 20), HP by average and by roll, the plan,
refused choices, derived values, and the DM-tag path (pending choices and resolve)."""

from __future__ import annotations

import random
import re

import pytest

from app import dice, levelup, progression, rules, state
from app.character import Character, ability_mod, proficiency_bonus, skill_modifier

from .levelup_support import CLASSES, hero, legal, level_to
from .rules_support import Scripted

HIT_DIE = {"barbarian": 12, "bard": 8, "cleric": 8, "druid": 8, "fighter": 10, "monk": 8, "paladin": 10, "ranger": 10,
           "rogue": 8, "sorcerer": 6, "warlock": 8, "wizard": 6}
SUBCLASS_LEVEL = {"barbarian": 3, "bard": 3, "cleric": 1, "druid": 2, "fighter": 3, "monk": 3, "paladin": 3, "ranger": 3,
                  "rogue": 3, "sorcerer": 1, "warlock": 1, "wizard": 2}
SLOTS_L5 = {"bard": {1: 4, 2: 3, 3: 2}, "cleric": {1: 4, 2: 3, 3: 2}, "druid": {1: 4, 2: 3, 3: 2}, "sorcerer": {1: 4, 2: 3, 3: 2},
            "wizard": {1: 4, 2: 3, 3: 2}, "paladin": {1: 4, 2: 2}, "ranger": {1: 4, 2: 2}, "warlock": {3: 2},
            "barbarian": {}, "fighter": {}, "monk": {}, "rogue": {}}
RESOURCES_L5 = {"barbarian": {"Rage": 3}, "bard": {"Bardic Inspiration": None}, "cleric": {"Channel Divinity": 1},
                "druid": {"Wild Shape": 2, "Natural Recovery": 1}, "fighter": {"Second Wind": 1, "Action Surge": 1},
                "monk": {"Ki": 5}, "paladin": {"Divine Sense": None, "Lay on Hands": 25, "Channel Divinity": 1},
                "ranger": {}, "rogue": {}, "sorcerer": {"Sorcery Points": 5}, "warlock": {}, "wizard": {"Arcane Recovery": 1}}
# cantrips and known/spellbook spells at level 5 (SRD tables); prepared casters are checked by formula
CANTRIPS_L5 = {"bard": 3, "cleric": 4, "druid": 3, "sorcerer": 5, "warlock": 3, "wizard": 4}
KNOWN_L5 = {"bard": 8, "ranger": 4, "sorcerer": 6, "warlock": 6}


def _res(c: Character) -> dict[str, int]:
    return {r.name: r.max for r in c.resources}


def _expected_hp_gain(c: Character, cls: str) -> int:
    bonus = 1 if cls == "sorcerer" else 0  # Draconic Resilience
    return max(1, HIT_DIE[cls] // 2 + 1 + ability_mod(c.abilities["constitution"]) + bonus)


def _class_lines(c: Character) -> list[str]:
    """The sheet's fixed class feature lines (not choice lines, not the Spellcasting line)."""
    choices = set()
    cd = progression.class_data(c.char_class.lower())
    for f in cd["features"] + cd["subclass"]["features"]:
        if f.get("choice"):
            choices.add(f["name"])
    choices |= {x["name"] for x in cd.get("choice_lines", [])}
    out = []
    for line in c.features:
        n = progression.feature_name(line)
        if progression.is_class_feature(n) and n not in choices and n != "Spellcasting":
            out.append(line)
    return out


def _check_sheet(c: Character, cls: str, level: int) -> None:
    assert c.level == level and c.hit_dice == f"{level}d{HIT_DIE[cls]}"
    assert proficiency_bonus(level) == 2 + (level - 1) // 4
    # the exact class feature set, no stale or duplicated lines
    assert sorted(_class_lines(c)) == sorted(progression.class_features(cls, level, c.subclass))
    # the subclass arrives at the right level
    if level >= SUBCLASS_LEVEL[cls]:
        assert c.subclass == progression.subclass_for(cls)
    else:
        assert c.subclass == ""
    # slots and resources follow the class tables
    slots, pact = rules.class_slots(c)
    assert [(s.level, s.max) for s in c.spell_slots] == slots and c.pact_magic == pact
    assert {r.name: r.max for r in c.resources} == {r["name"]: r["max"] for r in rules.class_resources(c)}
    assert all(r.remaining <= r.max for r in c.resources) and all(s.remaining <= s.max for s in c.spell_slots)
    # spells on the sheet follow the tables
    lines = [x for x in levelup._sheet_spells(c) if not x["racial"]]
    assert len([x for x in lines if x["level"] == 0 and not x["secrets"]]) == progression.cantrips_known(cls, level)
    leveled = [x for x in lines if x["level"] >= 1 and not x["always"]]
    max_lv = progression.max_spell_level(cls, level)
    assert all(x["level"] <= max_lv or x["arcanum"] for x in lines)
    if cls == "wizard":
        assert len(leveled) == progression.spellbook_size(level)
    elif cls in KNOWN_L5:
        secrets = 2 * sum(1 for lv in (10, 14, 18) if lv <= level) if cls == "bard" else 0
        assert len([x for x in leveled if not x["arcanum"]]) == progression.spells_known(cls, level) - secrets + 0
    elif progression.prepared_count(cls, level, rules.spellcasting_mod(c)) is not None:
        # an ASI to the casting ability raises the count after the plan was made, so one more may be pickable
        prepared = progression.prepared_count(cls, level, rules.spellcasting_mod(c))
        assert prepared - 1 <= len(leveled) <= prepared
    # the Spellcasting line and spell attack rows
    sc = [f for f in c.features if f.startswith("Spellcasting")]
    ability = progression.spellcasting_ability(cls)
    if ability and max_lv:
        mod = ability_mod(c.abilities[ability])
        prof = proficiency_bonus(level)
        assert len(sc) == 1
        assert f"spell save DC {8 + prof + mod}, spell attack {prof + mod:+d}" in sc[0]
        for a in c.attacks:
            s = rules.srd_spells().get(rules.spell_key(a.name))
            if "spell attack" in a.notes and s:
                assert a.to_hit == prof + mod
                if s["level"] == 0 and s["id"] != "eldritch-blast":
                    n = int(s["attack"]["damage"].split("d")[0])
                    assert a.damage.startswith(f"{n * (1 + (level >= 5) + (level >= 11) + (level >= 17))}d")
    else:
        assert not sc


@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_every_class_from_1_to_5_by_average(cls):
    c = hero(cls)
    _check_sheet(c, cls, 1)
    for level in range(2, 6):
        before = c.max_hp
        plan = levelup.plan(c)
        assert plan["level"] == level and plan["hp"]["gain_average"] == _expected_hp_gain(c, cls)
        asi = {"charisma": 1, "wisdom": 1} if level == 4 else None
        c, notes = levelup.apply(c, legal(plan, asi=asi), random.Random(1))
        assert c.max_hp == before + _expected_hp_gain(c, cls) and c.hp == c.max_hp
        assert notes[0].startswith(f"Level {level}!") and "(average)" in notes[0]
        _check_sheet(c, cls, level)
    assert {k: v for k, v in _res(c).items() if k in RESOURCES_L5[cls] and RESOURCES_L5[cls][k]} == \
        {k: v for k, v in RESOURCES_L5[cls].items() if v}
    assert set(RESOURCES_L5[cls]) <= set(_res(c))
    assert {s.level: s.max for s in c.spell_slots} == SLOTS_L5[cls]
    if cls in CANTRIPS_L5:
        assert len([x for x in levelup._sheet_spells(c) if x["level"] == 0]) == CANTRIPS_L5[cls]
    if cls in KNOWN_L5:
        assert len([x for x in levelup._sheet_spells(c) if x["level"] >= 1]) == KNOWN_L5[cls]
    assert c.pending_levelup == []


@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_every_class_from_1_to_5_by_seeded_roll(cls):
    c = hero(cls)
    seed = 7
    rng, mirror = random.Random(seed), random.Random(seed)
    for level in range(2, 6):
        before = c.max_hp
        asi = {"charisma": 1, "wisdom": 1} if level == 4 else None
        c2, notes = levelup.apply(c, legal(levelup.plan(c), asi=asi, hp="roll"), rng)
        expect = max(1, mirror.randint(1, HIT_DIE[cls]) + ability_mod(c2.abilities["constitution"]) + (1 if cls == "sorcerer" else 0))
        assert c2.max_hp == before + expect and "rolled" in notes[0]
        c = c2
        _check_sheet(c, cls, level)


def test_levelup_a_rolled_hit_die_is_the_apps_dice_module_and_has_a_floor_of_one():
    c = hero("wizard", scores={"strength": 15, "dexterity": 14, "constitution": 8, "intelligence": 13, "wisdom": 12, "charisma": 10})
    assert ability_mod(c.abilities["constitution"]) == -1  # CON 9
    c2, notes = levelup.apply(c, legal(levelup.plan(c), hp="roll"), Scripted(1))  # d6 = 1, -1 = 0 -> minimum 1
    assert c2.max_hp == c.max_hp + 1 and "rolled" in notes[0]
    c3, _ = levelup.apply(c, legal(levelup.plan(c), hp="roll"), Scripted(6))
    assert c3.max_hp == c.max_hp + 5
    avg, _ = levelup.apply(c, legal(levelup.plan(c)), None)
    assert avg.max_hp == c.max_hp + 3  # d6 average 4, CON -1


@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_every_class_reaches_level_20_with_legal_choices(cls):
    c = hero(cls)
    seen_features: set[str] = set()
    for level in range(2, 21):
        c, _ = levelup.apply(c, legal(levelup.plan(c), asi=None), random.Random(level))
        _check_sheet(c, cls, level)
        seen_features |= {progression.feature_name(x) for x in c.features}
    assert levelup.plan(c)["can_level"] is False
    with pytest.raises(levelup.LevelUpError, match="level 20"):
        levelup.apply(c, {})
    assert c.max_hp > 20 and not c.pending_levelup


def test_levelup_apply_never_mutates_its_input():
    c = hero("wizard")
    snapshot = c.dump()
    levelup.apply(c, legal(levelup.plan(c)), random.Random(1))
    assert c.dump() == snapshot


# --- the plan ----------------------------------------------------------------------------------

def test_levelup_plan_for_a_fighter_levelling_to_2_and_to_5():
    c = hero("fighter")
    p = levelup.plan(c)
    assert p["level"] == 2 and p["can_level"] and p["proficiency_bonus"] == {"before": 2, "after": 2}
    assert p["hp"]["die"] == 10 and p["hp"]["average"] == 6 and p["hp"]["con_mod"] == 2 and p["hp"]["gain_average"] == 8
    assert p["hp"]["roll"] == "1d10+2"
    assert [x.split(":")[0] for x in p["features"]["added"]] == ["Action Surge (1 per short or long rest)"]
    assert p["resources"]["after"] == [{"name": "Second Wind", "max": 1, "recharge": "short"},
                                       {"name": "Action Surge", "max": 1, "recharge": "short"}]
    assert p["choices"] == {} and p["slots"]["after"] == []
    c = level_to(c, 4)
    p = levelup.plan(c)
    assert p["proficiency_bonus"] == {"before": 2, "after": 3}
    assert [x.split(":")[0] for x in p["features"]["added"]] == ["Extra Attack (2 attacks)"]
    assert p["choices"] == {} or "asi" not in p["choices"]


def test_levelup_plan_lists_the_changed_and_removed_features_and_slots():
    c = level_to(hero("barbarian"), 2)
    p = levelup.plan(c)  # level 3: Rage uses 2 -> 3, subclass arrives
    assert any(x["old"].startswith("Rage (2 per long rest)") and x["new"].startswith("Rage (3 per long rest)") for x in p["features"]["replaced"])
    assert p["choices"]["subclass"]["options"] == [{"value": "Path of the Berserker", "label": "Path of the Berserker",
                                                          "summary": "You channel your rage into raw violence"}]
    stale = Character.model_validate({**c.dump(), "features": c.features + ["Reckless Attack (stale copy): x"]})
    assert levelup.plan(stale)["level"] == 3
    w = hero("wizard")
    p = levelup.plan(w)
    assert p["slots"]["before"] == [{"level": 1, "max": 2, "pact": False}]
    assert p["slots"]["after"] == [{"level": 1, "max": 3, "pact": False}]
    assert p["choices"]["spells"]["count"] == 2 and p["choices"]["spells"]["kind"] == "spellbook"


def test_levelup_plan_offers_only_legal_spell_options():
    c = level_to(hero("wizard"), 4)
    spec = levelup.plan(c)["choices"]["spells"]
    known = levelup._known_keys(c)
    assert all(o["level"] <= 3 and rules.spell_key(o["label"]) not in known for o in spec["options"])
    assert any(o["level"] == 3 for o in spec["options"]) and not any(o["level"] == 4 for o in spec["options"])
    cleric = hero("cleric")
    p = levelup.plan(cleric)
    assert p["choices"]["spells"]["exact"] is False and p["choices"]["spells"]["count"] == 1  # 2nd level: prepared 2 + WIS
    warlock = level_to(hero("warlock"), 2)
    p = levelup.plan(level_to(warlock, 4))  # level 5
    names = {o["value"] for o in p["choices"]["invocations"]["options"]}
    assert "Thirsting Blade" not in names  # needs the Pact of the Blade
    assert "Mire the Mind" in names and "Ascendant Step" not in names  # level 9
    assert "swap" in p["choices"] and p["choices"]["spells"]["options"]


# --- refused choices change nothing --------------------------------------------------------------

def _refused(c: Character, choices: dict, match: str) -> None:
    snapshot = c.dump()
    with pytest.raises(levelup.LevelUpError, match=match):
        levelup.apply(c, choices, random.Random(1))
    assert c.dump() == snapshot


def test_levelup_refuses_every_kind_of_invalid_choice_and_changes_nothing():
    w = hero("wizard")
    good = legal(levelup.plan(w))
    _refused(w, {**good, "spells": good["spells"][:1]}, "exactly 2")                       # wrong count
    _refused(w, {**good, "spells": good["spells"] + ["shield"]}, "exactly 2")
    _refused(w, {**good, "spells": ["fireball", good["spells"][0]]}, "up to level 1")      # above the max spell level
    _refused(w, {**good, "spells": ["cure-wounds", good["spells"][0]]}, "not on the wizard")  # not on the list
    known = next(x for x in levelup._sheet_spells(w) if x["level"] == 1)["name"]
    _refused(w, {**good, "spells": [known, good["spells"][0]]}, "already known")          # already known
    _refused(w, {**good, "spells": [good["spells"][0], good["spells"][0]]}, "twice")
    _refused(w, {**good, "spells": ["not-a-spell", good["spells"][0]]}, "not an SRD spell")
    no_spells = {k: v for k, v in good.items() if k != "spells"}
    _refused(w, no_spells, "required")                                                    # missing required choice
    _refused(w, {**good, "cantrips": ["fire-bolt"]}, "no Cantrips choice")                # a choice the level doesn't have
    _refused(w, {**good, "asi": {"strength": 2}}, "no Ability Score Improvement at level 2")
    _refused(w, {**good, "hp": "max"}, "average")
    _refused(w, {**good, "subclass": "Oath of Vengeance"}, "isn't a subclass option")
    _refused(w, {**good, "mystery": [1]}, "no mystery choice")
    # a cantrip slot refuses a leveled spell and the reverse
    w3 = level_to(hero("wizard"), 3)
    g3 = legal(levelup.plan(w3))
    _refused(w3, {**g3, "cantrips": ["shield"]} if "cantrips" in g3 else {**g3, "spells": ["fire-bolt", g3["spells"][0]]}, "cantrip")
    # known casters: swap must drop a spell they know and learn one they can
    s = level_to(hero("sorcerer"), 3)
    gs = legal(levelup.plan(s))
    drop = next(x for x in levelup._sheet_spells(s) if x["level"] == 1)
    _refused(s, {**gs, "swap": {"drop": "fireball", "learn": gs["spells"][0]}}, "isn't a spell you know")
    _refused(s, {**gs, "swap": {"drop": drop["key"], "learn": "wish"}}, "up to level 2")
    _refused(s, {**gs, "swap": {"drop": drop["key"]}}, "Replace a known spell")
    # class choices: fighting style, expertise, invocations, pact
    p = hero("paladin")
    _refused(p, {**legal(levelup.plan(p)), "fighting_style": ["two-weapon"]}, "not a legal")
    _refused(p, {**legal(levelup.plan(p)), "fighting_style": []}, "required")
    r = level_to(hero("rogue"), 5)
    gr = legal(levelup.plan(r))
    _refused(r, {**gr, "expertise": ["arcana", gr["expertise"][1]] if "arcana" not in r.skill_proficiencies else ["x"]}, "not a legal")
    wl = level_to(hero("warlock"), 4)
    gw = legal(levelup.plan(wl))
    _refused(wl, {**gw, "invocations": ["Thirsting Blade"]}, "isn't available")
    _refused(wl, {**gw, "invocations": []}, "required")
    # a warlock's Mystic Arcanum must be a spell of that level
    w11 = level_to(hero("warlock"), 10)
    g11 = legal(levelup.plan(w11))
    _refused(w11, {**g11, "mystic_arcanum": ["fireball"]}, "choose a spell of level 6")
    _refused(w11, {**g11, "mystic_arcanum": []}, "required")


def test_levelup_asi_is_required_for_a_player_level_up_but_only_when_the_level_has_one():
    f = level_to(hero("fighter"), 3)
    _refused(f, {"hp": "average"}, "Ability Score Improvement: a choice is required")


# --- derived values ------------------------------------------------------------------------------

def test_levelup_weapon_rows_follow_proficiency_bonus_and_modifiers():
    f = level_to(hero("fighter"), 4)
    atk = next(a for a in f.attacks if a.name == "Longsword")
    mod = ability_mod(f.abilities["strength"])
    assert atk.to_hit == mod + 2 and atk.damage == f"1d8{mod:+d}"
    f5, _ = levelup.apply(f, legal(levelup.plan(f)))
    atk = next(a for a in f5.attacks if a.name == "Longsword")
    assert atk.to_hit == mod + 3 and atk.damage == f"1d8{mod:+d}"  # proficiency 2 -> 3, damage unchanged
    assert f"1d10{mod:+d} two-handed" in atk.notes
    bow = level_to(hero("ranger"), 5)
    lb = next(a for a in bow.attacks if a.name == "Longbow")
    dex = ability_mod(bow.abilities["dexterity"])
    assert lb.to_hit == dex + 3 + (2 if any("Archery" in x for x in bow.features) else 0) and lb.damage == f"1d8{dex:+d}"
    monk = level_to(hero("monk"), 5)
    um = next(a for a in monk.attacks if a.name == "Unarmed strike")
    assert um.damage.startswith("1d6") and um.to_hit == ability_mod(monk.abilities["dexterity"]) + 3


def test_levelup_cantrip_damage_scales_at_5_11_and_17_and_eldritch_blast_adds_beams():
    w = hero("wizard")
    dmg = lambda c: next(a for a in c.attacks if a.name == "Fire Bolt").damage if any(a.name == "Fire Bolt" for a in c.attacks) else None
    c = level_to(w, 4)
    if dmg(c) is None:
        pytest.skip("hero has no Fire Bolt")
    assert dmg(c) == "1d10"
    for level, dice_count in ((5, 2), (11, 3), (17, 4)):
        c = level_to(c, level)
        assert dmg(c) == f"{dice_count}d10"
    wl = level_to(hero("warlock"), 4)
    row = next((a for a in wl.attacks if a.name == "Eldritch Blast"), None)
    if row:
        assert "beams" not in row.notes
        assert "2 beams" in next(a for a in level_to(wl, 5).attacks if a.name == "Eldritch Blast").notes


def test_levelup_ac_follows_unarmored_defense_armor_and_the_defense_style():
    barb = level_to(hero("barbarian"), 3)
    assert barb.armor == "none" and barb.ac == 10 + ability_mod(barb.abilities["dexterity"]) + ability_mod(barb.abilities["constitution"])
    monk = level_to(hero("monk"), 3)
    assert monk.ac == 10 + ability_mod(monk.abilities["dexterity"]) + ability_mod(monk.abilities["wisdom"])
    sorc = level_to(hero("sorcerer"), 3)
    assert sorc.ac == 13 + ability_mod(sorc.abilities["dexterity"])
    fighter = hero("fighter")  # chain mail, Defense style
    assert fighter.armor == "chain-mail" and fighter.ac == 16 + 1 + 2 * fighter.shield
    paladin = level_to(hero("paladin"), 2)  # picks up Defense at level 2
    base = paladin.ac
    assert any("Defense" in x for x in paladin.features)
    assert base == 16 + 1 + (2 if paladin.shield else 0)


def test_levelup_an_old_sheet_without_armor_keeps_its_ac_and_says_so():
    c = hero("fighter")
    c.armor, c.shield = "", False
    c.ac = 18
    c = level_to(c, 3)
    assert c.ac == 18
    c4, notes = levelup.apply(c, legal(levelup.plan(c), asi={"dexterity": 2}))
    assert c4.ac == 18 and any("no record of its armor" in n for n in notes)


def test_levelup_a_race_with_toughness_adds_a_hit_point_per_level():
    dwarf = hero("fighter", "hill-dwarf")
    c, notes = levelup.apply(dwarf, {})
    assert c.max_hp == dwarf.max_hp + 6 + ability_mod(dwarf.abilities["constitution"]) + 1


# --- resources the SRD gives limited uses ----------------------------------------------------------

def _at(cls: str, level: int) -> Character:
    c = hero(cls)
    c.level, c.hit_dice = level, f"{level}d{HIT_DIE[cls]}"
    return c


def test_levelup_class_resources_cover_the_srd_tables():
    names = lambda cls, lv: {r["name"]: r["max"] for r in rules.class_resources(_at(cls, lv))}
    assert "Channel Divinity" not in names("paladin", 2) and names("paladin", 3)["Channel Divinity"] == 1
    assert names("paladin", 14)["Cleansing Touch"] == max(1, ability_mod(_at("paladin", 14).abilities["charisma"]))
    assert names("warlock", 10).keys() >= {"Dark One's Own Luck"} and not any("Arcanum" in k for k in names("warlock", 10))
    w = names("warlock", 17)
    assert [w[f"Mystic Arcanum ({o} level)"] for o in ("6th", "7th", "8th", "9th")] == [1, 1, 1, 1] and "Eldritch Master" not in w
    assert names("warlock", 20)["Eldritch Master"] == 1
    assert names("druid", 19)["Wild Shape"] == 2 and names("druid", 20)["Wild Shape"] == rules.UNLIMITED
    assert names("barbarian", 20)["Rage"] == rules.UNLIMITED and names("barbarian", 17)["Rage"] == 6
    assert names("monk", 9)["Ki"] == 9 and names("sorcerer", 9)["Sorcery Points"] == 9
    assert names("fighter", 17) == {"Second Wind": 1, "Action Surge": 2, "Indomitable": 3}
    assert names("rogue", 20) == {"Stroke of Luck": 1} and names("wizard", 20)["Signature Spells"] == 2
    assert names("cleric", 10)["Divine Intervention"] == 1
    assert names("cleric", 6)["Channel Divinity"] == 2 and names("cleric", 18)["Channel Divinity"] == 3


def test_levelup_new_slots_and_uses_arrive_full_and_spent_ones_stay_spent():
    c = level_to(hero("wizard"), 2)
    assert c.spell_slots[0].max == 3
    c.spell_slots[0].remaining = 1
    c2, notes = levelup.apply(c, legal(levelup.plan(c)))
    slots = {s.level: (s.remaining, s.max) for s in c2.spell_slots}
    assert slots[1] == (2, 4) and slots[2] == (2, 2)  # 1 left of 3 + the 1 new slot, and the new 2nd-level slots arrive full
    assert any("2nd-level" in n for n in notes)


# --- the DM's path: tags apply at once, the player settles the rest later --------------------------

def test_levelup_dm_tag_applies_defaults_and_records_what_is_open():
    c = level_to(hero("wizard"), 3)
    c, ch = state.apply_tags("[[level up]]", c)
    assert c.level == 4 and c.hit_dice == "4d6" and c.xp == 2700
    text = ch[0]["text"]
    assert text.startswith("Level 4!") and "average" in text and "Character tab" in text
    assert "Check your class features" not in text
    entry = c.pending_levelup[0]
    assert entry["level"] == 4 and {"hp", "asi", "cantrips", "spells"} <= set(entry["open"])
    assert len([x for x in levelup._sheet_spells(c) if x["level"] == 0]) == 3  # no cantrip yet (the 4th is still open)
    # the fixed average HP was applied
    assert entry["hp_gain"] == 3 + 1 + ability_mod(c.abilities["constitution"])


def test_levelup_dm_tag_with_nothing_to_choose_leaves_nothing_pending():
    f = hero("fighter")
    f, ch = state.apply_tags("[[level up]]", f)
    assert f.level == 2 and f.pending_levelup and set(f.pending_levelup[0]["open"]) == {"hp"}  # only the roll-instead-of-average
    assert "Level 2!" in ch[0]["text"] and "Action Surge" in ch[0]["text"]
    r, _ = levelup.resolve(f, {"hp": "average"})
    assert r.pending_levelup == []


def test_levelup_dm_xp_crossing_two_thresholds_records_two_levels_with_their_own_choices():
    c = hero("fighter")
    c, ch = state.apply_tags("[[xp 2700]]", c)
    assert c.level == 4 and [e["level"] for e in c.pending_levelup] == [2, 3, 4]
    assert "asi" in c.pending_levelup[2]["open"] and "asi" not in c.pending_levelup[1]["open"]
    assert ch[0]["text"].count("Level ") >= 3


def test_levelup_resolve_applies_open_choices_and_rolling_hp_replaces_the_average():
    c = level_to(hero("wizard"), 3)
    c, _ = state.apply_tags("[[level up]]", c)
    applied = c.pending_levelup[0]["hp_gain"]
    before_max = c.max_hp
    plan = {k: v for k, v in levelup._pending_view(c)[0]["choices"].items()}
    assert set(plan) == {"hp", "asi", "cantrips", "spells"}
    picks = {"hp": "roll", "asi": {"intelligence": 2}, "cantrips": [plan["cantrips"]["options"][0]["value"]],
             "spells": [o["value"] for o in plan["spells"]["options"][:2]]}
    c2, notes = levelup.resolve(c, picks, Scripted(6))  # d6 rolls a 6
    con = ability_mod(c.abilities["constitution"])
    # the INT +2 can change nothing about CON; the roll replaces the average
    assert c2.max_hp == before_max - applied + max(1, 6 + con)
    assert c2.abilities["intelligence"] == c.abilities["intelligence"] + 2
    assert c2.pending_levelup == []
    assert len([x for x in levelup._sheet_spells(c2) if x["level"] == 0]) == 4
    assert len([x for x in levelup._sheet_spells(c2) if x["level"] >= 1]) == progression.spellbook_size(4)
    assert "instead of the average" in " ".join(notes)
    # the Spellcasting line follows the new INT
    mod = ability_mod(c2.abilities["intelligence"])
    assert f"spell save DC {8 + 2 + mod}, spell attack {2 + mod:+d}" in next(f for f in c2.features if f.startswith("Spellcasting"))


def test_levelup_resolve_can_settle_part_of_a_level_and_refuses_bad_picks_without_changes():
    c = level_to(hero("wizard"), 3)
    c, _ = state.apply_tags("[[level up]]", c)
    snapshot = c.dump()
    with pytest.raises(levelup.LevelUpError, match="isn't open"):
        levelup.resolve(c, {"expertise": ["stealth"]})
    with pytest.raises(levelup.LevelUpError, match="would pass 20"):
        bad = Character.model_validate({**c.dump(), "abilities": {**c.abilities, "intelligence": 19}})
        levelup.resolve(bad, {"asi": {"intelligence": 2}})
    with pytest.raises(levelup.LevelUpError, match="no level-up choices|There are no"):
        levelup.resolve(hero("wizard"), {"hp": "roll"})
    with pytest.raises(levelup.LevelUpError, match="Level 9 has no choices"):
        levelup.resolve(c, {"hp": "roll", "level": 9})
    assert c.dump() == snapshot
    part, _ = levelup.resolve(c, {"asi": {"strength": 1, "dexterity": 1}})
    assert set(part.pending_levelup[0]["open"]) == {"hp", "cantrips", "spells"}
    assert part.abilities["strength"] == c.abilities["strength"] + 1


def test_levelup_the_tag_chip_says_what_was_gained_and_keeps_old_tag_behaviour():
    f = hero("fighter")
    f, ch = state.apply_tags("[[xp 300]]", f)
    assert f.level == 2 and "+300 XP" in ch[0]["text"] and "Level 2!" in ch[0]["text"]
    assert f.max_hp == hero("fighter").max_hp + 6 + 2 and f.hit_dice == "2d10"
    f, ch = state.apply_tags("[[level up]]", f)
    assert f.level == 3 and f.xp == 900 and f.subclass == "Champion" and "Improved Critical" in ch[0]["text"]
    assert f.pending_levelup and any(e["level"] == 3 for e in f.pending_levelup)
    done, _ = state.apply_tags("[[level up]]", Character.model_validate({**f.dump(), "level": 20}))
    assert done.level == 20


def test_levelup_dm_path_never_refuses_even_for_a_sheet_with_odd_data():
    odd = Character(name="Odd", char_class="Artificer", level=3, features=["Tinker: fix things"])
    odd, ch = state.apply_tags("[[level up]]", odd)
    assert odd.level == 4 and "Level 4!" in ch[0]["text"] and odd.features == ["Tinker: fix things"]


def test_levelup_subclass_option_carries_the_intro_summary():
    for cls, lvl in (("wizard", 1), ("barbarian", 2), ("cleric", 0), ("sorcerer", 0)):
        if lvl == 0:
            continue
        pl = levelup.plan(level_to(hero(cls), lvl))
        opt = pl["choices"]["subclass"]["options"][0]
        assert opt["summary"] and opt["summary"][0].isupper(), cls


def test_levelup_dm_tag_line_names_finish_level_up():
    c = level_to(hero("wizard"), 3)
    _, ch = state.apply_tags("[[level up]]", c)
    assert "use Finish level-up on the Character tab" in ch[0]["text"]
