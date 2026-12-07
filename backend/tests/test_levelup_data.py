"""Level-up data: SRD 5.1 class progression tables and feature reconciliation (`pytest -k levelup`)."""

import json

import pytest

from app import builder, progression, rules
from app.character import Character
from app.content import SRD_DIR

from .test_table_features import _auto_choices

CLASSES = progression.CLASS_IDS

SUBCLASS = {
    "barbarian": ("Path of the Berserker", 3), "bard": ("College of Lore", 3), "cleric": ("Life Domain", 1),
    "druid": ("Circle of the Land", 2), "fighter": ("Champion", 3), "monk": ("Way of the Open Hand", 3),
    "paladin": ("Oath of Devotion", 3), "ranger": ("Hunter", 3), "rogue": ("Thief", 3),
    "sorcerer": ("Draconic Bloodline", 1), "warlock": ("The Fiend", 1), "wizard": ("School of Evocation", 2),
}

# SRD 5.1 class tables, written out per level 1..20
CANTRIPS = {
    "bard": [2, 2, 2, 3, 3, 3, 3, 3, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4],
    "cleric": [3, 3, 3, 4, 4, 4, 4, 4, 4, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5],
    "druid": [2, 2, 2, 3, 3, 3, 3, 3, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4],
    "sorcerer": [4, 4, 4, 5, 5, 5, 5, 5, 5, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6],
    "warlock": [2, 2, 2, 3, 3, 3, 3, 3, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4],
    "wizard": [3, 3, 3, 4, 4, 4, 4, 4, 4, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5],
}
KNOWN = {
    "bard": [4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 15, 16, 18, 19, 19, 20, 22, 22, 22],
    "ranger": [0, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11],
    "sorcerer": [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 12, 13, 13, 14, 14, 15, 15, 15, 15],
    "warlock": [2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14, 15, 15],
}


def hero(class_id: str, race_id: str = "human") -> Character:
    return builder.build(builder.BuildIn.model_validate(_auto_choices(race_id, class_id)))


def at(c: Character, level: int, **fields) -> Character:
    c.level = level
    for k, v in fields.items():
        setattr(c, k, v)
    return c


def line(c: Character, name: str) -> str:
    found = [x for x in c.features if progression.feature_name(x) == name]
    assert len(found) == 1, (name, c.features)
    return found[0]


def test_levelup_data_covers_all_twelve_srd_classes():
    assert sorted(CLASSES) == sorted(builder.classes())
    assert sorted(progression.data()["classes"]) == sorted(CLASSES)
    for cls in CLASSES:
        assert progression.class_data(cls.upper())["name"] == cls.title()


@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_subclass_and_asi_levels(cls):
    name, level = SUBCLASS[cls]
    assert progression.subclass_for(cls) == name and progression.subclass_level(cls) == level
    expected = [4, 8, 12, 16, 19]
    if cls == "fighter":
        expected = [4, 6, 8, 12, 14, 16, 19]
    if cls == "rogue":
        expected = [4, 8, 10, 12, 16, 19]
    assert progression.asi_levels(cls) == expected


@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_spellcasting_tables_match_the_srd(cls):
    for lvl in range(1, 21):
        assert progression.cantrips_known(cls, lvl) == CANTRIPS.get(cls, [0] * 20)[lvl - 1], (cls, lvl)
        known = progression.spells_known(cls, lvl)
        assert known == (KNOWN[cls][lvl - 1] if cls in KNOWN else None), (cls, lvl)


@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_max_spell_level_agrees_with_the_slot_tables(cls):
    for lvl in range(1, 21):
        c = Character.model_validate({"class": cls, "level": lvl})
        slots, _ = rules.class_slots(c)
        assert progression.max_spell_level(cls, lvl) == max([lv for lv, _ in slots], default=0), (cls, lvl)


def test_levelup_prepared_spellbook_and_arcanum_formulas():
    assert progression.prepared_count("cleric", 5, 3) == 8 and progression.prepared_count("druid", 1, -1) == 1
    assert progression.prepared_count("wizard", 10, 4) == 14
    assert progression.prepared_count("paladin", 1, 3) == 0  # no spellcasting yet
    assert progression.prepared_count("paladin", 2, 3) == 4 and progression.prepared_count("paladin", 5, -2) == 1
    assert progression.prepared_count("paladin", 20, 5) == 15
    assert progression.prepared_count("bard", 5, 3) is None and progression.prepared_count("fighter", 5, 3) is None
    assert [progression.spellbook_size(n) for n in (1, 2, 5, 20)] == [6, 8, 14, 44]
    assert progression.mystic_arcanum_levels(10) == [] and progression.mystic_arcanum_levels(11) == [6]
    assert progression.mystic_arcanum_levels(17) == [6, 7, 8, 9]
    assert [progression.max_spell_level("paladin", n) for n in (1, 2, 4, 5, 9, 13, 17)] == [0, 1, 1, 2, 3, 4, 5]
    assert progression.max_spell_level("warlock", 20) == 5 and progression.max_spell_level("fighter", 20) == 0
    assert [progression.known_count("warlock", "invocations", n) for n in (1, 2, 4, 5, 7, 9, 12, 15, 18)] == [0, 2, 2, 3, 4, 5, 6, 7, 8]
    assert [progression.known_count("sorcerer", "metamagic", n) for n in (2, 3, 9, 10, 17)] == [0, 2, 2, 3, 4]


@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_feature_lines_are_sane_at_every_level(cls):
    prev: set[str] = set()
    for lvl in range(1, 21):
        lines = progression.class_features(cls, lvl)
        names = [progression.feature_name(x) for x in lines]
        assert len(names) == len(set(names)), (cls, lvl, names)  # one line per feature
        assert all(progression.is_class_feature(n) and "{" not in x and ": " in x for n, x in zip(names, lines))
        assert prev <= set(names) | {"Ability Score Improvement"}, (cls, lvl, prev - set(names))
        prev = set(names)
    assert len(prev) >= 6  # a level 20 sheet of any class carries real features
    # a subclass the data doesn't know gets no subclass lines
    assert progression.class_features(cls, 20, "Homebrew Thing") != progression.class_features(cls, 20)
    # exactly one subclass line from the subclass level on
    sub_line = progression.data()["classes"][cls]["subclass"]["line"]
    for lvl in (1, 2, 3, 20):
        has = sub_line in [progression.feature_name(x) for x in progression.class_features(cls, lvl)]
        assert has == (lvl >= SUBCLASS[cls][1]), (cls, lvl)


def test_levelup_scaling_values_follow_the_srd():
    f = progression.class_features
    rage = lambda lvl: next(x for x in f("barbarian", lvl) if x.startswith("Rage"))
    assert rage(1).startswith("Rage (2 per long rest)") and "+2 melee damage" in rage(1)
    assert rage(3).startswith("Rage (3 per long rest)") and rage(9).count("+3 melee") == 1
    assert rage(16).count("+4 melee") == 1 and rage(20).startswith("Rage (unlimited)")
    sneak = lambda lvl: next(x for x in f("rogue", lvl) if x.startswith("Sneak Attack"))
    assert [sneak(n).split("(")[1][:3] for n in (1, 2, 3, 5, 19, 20)] == ["1d6", "1d6", "2d6", "3d6", "10d", "10d"]
    arts = lambda lvl: next(x for x in f("monk", lvl) if x.startswith("Martial Arts"))
    assert [("1d4" in arts(n), "1d6" in arts(n), "1d8" in arts(n), "1d10" in arts(n)) for n in (4, 5, 11, 17)] == [
        (True, False, False, False), (False, True, False, False), (False, False, True, False), (False, False, False, True)]
    assert "Unarmored Movement (+10 ft.)" in " ".join(f("monk", 2)) and "(+30 ft.)" in " ".join(f("monk", 18))
    assert "(d8, Charisma" in line_of(f("bard", 5), "Bardic Inspiration") and "a d8 to add" in line_of(f("bard", 5), "Bardic Inspiration")
    assert "(d6)" not in line_of(f("bard", 20), "Bardic Inspiration") and "(d12," in line_of(f("bard", 20), "Bardic Inspiration")
    assert line_of(f("bard", 2), "Song of Rest").startswith("Song of Rest (d6)") and "(d12)" in line_of(f("bard", 17), "Song of Rest")
    assert [line_of(f("cleric", n), "Channel Divinity").startswith(f"Channel Divinity ({k} per short or long rest)")
            for n, k in ((2, 1), (6, 2), (18, 3))] == [True] * 3
    assert [("CR " + cr in line_of(f("cleric", n), "Destroy Undead")) for n, cr in ((5, "1/2"), (8, "1"), (11, "2"), (14, "3"), (17, "4"))] == [True] * 5
    assert "Extra Attack (2 attacks)" in " ".join(f("fighter", 5)) and "(3 attacks)" in " ".join(f("fighter", 11))
    assert "(4 attacks)" in " ".join(f("fighter", 20)) and "Action Surge (1 per" in " ".join(f("fighter", 2))
    assert "Indomitable (3 per long rest)" in " ".join(f("fighter", 17))
    assert "(2 sorcery points)" in " ".join(f("sorcerer", 2)) and "(12 sorcery points)" in " ".join(f("sorcerer", 12))
    assert "Eldritch Invocations (2 known)" in " ".join(f("warlock", 2)) and "(8 known)" in " ".join(f("warlock", 20))
    assert "6th- to 9th-level" in line_of(f("warlock", 17), "Mystic Arcanum")
    assert "Brutal Critical (3 extra dice)" in " ".join(f("barbarian", 17))
    assert "Wild Shape (CR 1/4, no swimming or flying, 1 hour)" in " ".join(f("druid", 2))
    assert "CR 1, 10 hours" in " ".join(f("druid", 20))
    assert "Aura of Protection (10 ft.)" in " ".join(f("paladin", 6)) and "(30 ft.)" in line_of(f("paladin", 18), "Aura of Protection")
    assert "Favored Enemy (2 types)" in " ".join(f("ranger", 6)) and "Natural Explorer (3 terrains)" in " ".join(f("ranger", 10))
    assert "Expertise: double proficiency bonus for four" in " ".join(f("rogue", 6))
    assert "Magical Secrets (6 spells)" in " ".join(f("bard", 18))


def line_of(lines: list[str], name: str) -> str:
    return next(x for x in lines if progression.feature_name(x) == name)


def test_levelup_features_at_and_choice_requests():
    assert progression.features_at("barbarian", 3) == ["Rage", "Primal Path", "Frenzy"]
    assert progression.features_at("rogue", 3) == ["Sneak Attack", "Roguish Archetype", "Fast Hands", "Second-Story Work"]
    assert progression.features_at("cleric", 1) == ["Divine Domain", "Bonus Proficiency", "Disciple of Life"]
    kinds = lambda cls, lvl, sub="": [(r["kind"], r["count"]) for r in progression.choice_requests(cls, lvl, sub)]
    assert kinds("fighter", 1) == [("fighting_style", 1)] and kinds("fighter", 10) == [("fighting_style", 1)]
    assert kinds("fighter", 9) == [] and kinds("paladin", 2) == [("fighting_style", 1)] and kinds("ranger", 2) == [("fighting_style", 1)]
    assert kinds("rogue", 1) == [("expertise", 2)] and kinds("rogue", 6) == [("expertise", 2)]
    assert kinds("bard", 3) == [("expertise", 2), ("bonus_skills", 3)] and kinds("bard", 6) == [("magical_secrets", 2)]
    assert [kinds("bard", n) for n in (10, 14, 18)] == [[("expertise", 2), ("magical_secrets", 2)], [("magical_secrets", 2)], [("magical_secrets", 2)]]
    assert kinds("warlock", 2) == [("invocations", 2)] and ("pact_boon", 1) in kinds("warlock", 3)
    assert ("invocations", 1) in kinds("warlock", 5) and ("invocations", 1) not in kinds("warlock", 6)
    assert [("mystic_arcanum", 1)] == kinds("warlock", 11) and kinds("warlock", 10) == []
    assert kinds("sorcerer", 3) == [("metamagic", 2)] and kinds("sorcerer", 10) == [("metamagic", 1)] and kinds("sorcerer", 17) == [("metamagic", 1)]
    assert kinds("ranger", 6) == [("favored_enemy", 1), ("natural_explorer", 1)] and kinds("ranger", 14) == [("favored_enemy", 1)]
    assert kinds("ranger", 10) == [("natural_explorer", 1)] and ("hunters_prey", 1) in kinds("ranger", 3)
    assert kinds("druid", 3) == [("circle_terrain", 1)] and kinds("sorcerer", 1) == [("dragon_ancestor", 1)]
    assert kinds("ranger", 1) == [("favored_enemy", 1), ("natural_explorer", 1)]
    # a subclass we have no data for brings no subclass choices
    assert kinds("druid", 3, "Circle of Somewhere") == []


def test_levelup_option_lists_come_from_the_srd():
    o = progression.options()
    assert len(o["fighting_styles"]["fighter"]) == 6
    assert o["fighting_styles"]["paladin"] == ["defense", "dueling", "great-weapon", "protection"]
    assert o["fighting_styles"]["ranger"] == ["archery", "defense", "dueling", "two-weapon"]
    assert set(o["fighting_styles"]["fighter"]) == set(builder.classes()["fighter"]["fighting_styles"])
    assert len(o["invocations"]) == 32 and len(o["metamagic"]) == 8 and len(o["pact_boons"]) == 3
    by = {i["name"]: i for i in o["invocations"]}
    assert by["Agonizing Blast"]["cantrip"] == "eldritch-blast" and by["Lifedrinker"] == {**by["Lifedrinker"], "level": 12, "pact": "Pact of the Blade"}
    assert by["Chains of Carceri"]["level"] == 15 and by["Chains of Carceri"]["pact"] == "Pact of the Chain"
    assert by["Book of Ancient Secrets"]["pact"] == "Pact of the Tome" and "level" not in by["Devil's Sight"]
    assert {m["name"] for m in o["metamagic"]} >= {"Quickened Spell", "Twinned Spell", "Subtle Spell"}
    assert len(o["favored_enemies"]) == 14 and len(o["terrains"]) == 7 and o["circle_terrains"] == o["terrains"]
    assert o["dragon_ancestors"] == builder.ANCESTRIES
    assert progression.circle_spells("Forest", 5) == ["barkskin", "spider-climb", "call-lightning", "plant-growth"]
    assert progression.circle_spells("forest", 2) == []
    assert progression.always_prepared_spells("cleric", 1) == ["bless", "cure-wounds"]
    assert progression.always_prepared_spells("cleric", 5)[-2:] == ["beacon-of-hope", "revivify"]
    assert progression.always_prepared_spells("paladin", 2) == [] and len(progression.always_prepared_spells("paladin", 17)) == 10
    assert progression.always_prepared_spells("warlock", 3)[:4] == ["burning-hands", "command", "blindness-deafness", "scorching-ray"]
    spell_ids = {s["id"] for s in json.loads((SRD_DIR / "spells.json").read_text(encoding="utf-8"))}
    assert {"bless", "cure-wounds", "burning-hands", "command"} <= spell_ids  # ids use the same style as spells.json


def test_levelup_feature_names_do_not_collide_with_racial_traits():
    traits = {progression.feature_name(t) for r in builder.races().values() for t in r["traits"]}
    traits.add("Draconic Ancestry")
    assert not [n for n in traits if progression.is_class_feature(n)]


def test_levelup_feature_name_and_class_feature_recognition():
    assert progression.feature_name("Rage (2 per long rest): bonus action") == "Rage"
    assert progression.feature_name("Unarmored Defense: AC (10)") == "Unarmored Defense"
    assert progression.feature_name("  Darkvision ") == "Darkvision"
    assert progression.is_class_feature("Sneak Attack") and progression.is_class_feature("Divine Domain")
    assert progression.is_class_feature("Frenzy") and progression.is_class_feature("Spellcasting")
    assert progression.is_class_feature("Fighting Style") and progression.is_class_feature("Favored enemy")
    assert not progression.is_class_feature("Darkvision") and not progression.is_class_feature("Criminal Contact")
    assert not progression.is_class_feature("rage")  # names are case-sensitive


@pytest.mark.parametrize("race", ["human", "hill-dwarf", "dragonborn", "half-elf", "high-elf"])
@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_reconcile_leaves_builder_heroes_unchanged(cls, race):
    c = hero(cls, race)
    before = list(c.features)
    sub_expected = SUBCLASS[cls][0] if SUBCLASS[cls][1] == 1 else ""
    assert c.subclass == sub_expected  # inferred from the feature line (blank before the subclass level)
    result = progression.reconcile_features(c)
    assert c.features == before
    assert result == {"added": [], "replaced": [], "removed": [], "subclass": ""}


def test_levelup_old_sheets_load_and_infer_the_subclass():
    for cls, sub in (("cleric", "Life Domain"), ("sorcerer", "Draconic Bloodline"), ("warlock", "The Fiend")):
        data = hero(cls).dump()
        data.pop("subclass")
        assert Character.model_validate(data).subclass == sub
    assert hero("fighter").subclass == "" and hero("wizard").subclass == ""
    c = Character.model_validate({"class": "Cleric", "features": ["Divine Domain (War): something"]})
    assert c.subclass == "War"  # a domain we have no data for is kept as written, not replaced


def test_levelup_reconcile_adds_the_right_features_at_levels_2_to_5():
    expected_new = {  # class -> level -> names that must be on the sheet after reconciling there
        "barbarian": {2: ["Reckless Attack", "Danger Sense"], 3: ["Primal Path", "Frenzy"], 5: ["Extra Attack", "Fast Movement"]},
        "bard": {2: ["Jack of All Trades", "Song of Rest"], 3: ["Bard College", "Expertise", "Cutting Words", "Bonus Proficiencies"], 5: ["Font of Inspiration"]},
        "cleric": {2: ["Channel Divinity", "Turn Undead", "Preserve Life"], 5: ["Destroy Undead"]},
        "druid": {2: ["Wild Shape", "Druid Circle", "Natural Recovery", "Bonus Cantrip"], 3: []},
        "fighter": {2: ["Action Surge"], 3: ["Martial Archetype", "Improved Critical"], 5: ["Extra Attack"]},
        "monk": {2: ["Ki", "Unarmored Movement"], 3: ["Deflect Missiles", "Monastic Tradition", "Open Hand Technique"], 4: ["Slow Fall"], 5: ["Extra Attack", "Stunning Strike"]},
        "paladin": {2: ["Divine Smite"], 3: ["Divine Health", "Sacred Oath", "Channel Divinity"], 5: ["Extra Attack"]},
        "ranger": {3: ["Ranger Archetype", "Primeval Awareness"], 5: ["Extra Attack"]},
        "rogue": {2: ["Cunning Action"], 3: ["Roguish Archetype", "Fast Hands"], 5: ["Uncanny Dodge"]},
        "sorcerer": {2: ["Font of Magic"], 3: ["Metamagic"]},
        "warlock": {2: ["Eldritch Invocations"], 3: []},
        "wizard": {2: ["Arcane Tradition", "Evocation Savant", "Sculpt Spells"]},
    }
    for cls, levels in expected_new.items():
        for lvl, names in levels.items():
            c = at(hero(cls), lvl)
            progression.reconcile_features(c)
            have = [progression.feature_name(x) for x in c.features]
            for n in names:
                assert n in have, (cls, lvl, n, have)
            assert len(have) == len(set(have))
            # exactly what the tables grant, plus nothing stale: all fixed lines equal the data
            for want in progression.class_features(cls, lvl, c.subclass):
                assert want in c.features, (cls, lvl, want)
            # and a second pass changes nothing
            again = progression.reconcile_features(c)
            assert again["added"] == again["replaced"] == again["removed"] == []


def test_levelup_reconcile_replaces_scaled_lines_and_reports_them():
    c = at(hero("barbarian"), 3)
    r = progression.reconcile_features(c)
    assert r["subclass"] == "Path of the Berserker" and c.subclass == "Path of the Berserker"
    assert [x["old"][:22] for x in r["replaced"]] == ["Rage (2 per long rest)"]
    assert line(c, "Rage").startswith("Rage (3 per long rest)")
    assert [progression.feature_name(x) for x in r["added"]] == ["Reckless Attack", "Danger Sense", "Primal Path", "Frenzy"]
    assert r["removed"] == []
    # Rage keeps its place among the lines (first), new lines come after the old class lines
    names = [progression.feature_name(x) for x in c.features]
    assert names.index("Rage") + 1 == names.index("Unarmored Defense") and names.index("Reckless Attack") == names.index("Unarmored Defense") + 1

    rogue = at(hero("rogue"), 3)
    r = progression.reconcile_features(rogue)
    assert line(rogue, "Sneak Attack").startswith("Sneak Attack (2d6)") and "extra 2d6 damage" in line(rogue, "Sneak Attack")
    assert r["replaced"][0]["old"].startswith("Sneak Attack (1d6)")
    rogue.level = 6
    progression.reconcile_features(rogue)
    assert "(3d6)" in line(rogue, "Sneak Attack") and "four of your proficient skills" in line(rogue, "Expertise")

    monk = at(hero("monk"), 5)
    progression.reconcile_features(monk)
    assert "unarmed strikes deal 1d6" in line(monk, "Martial Arts") and "1d4" not in line(monk, "Martial Arts")

    bard = at(hero("bard"), 5)
    progression.reconcile_features(bard)
    assert line(bard, "Bardic Inspiration").startswith("Bardic Inspiration (d8, Charisma modifier uses per short or long rest)")
    assert "give a creature a d8 to add" in line(bard, "Bardic Inspiration")

    cleric = at(hero("cleric"), 6)
    progression.reconcile_features(cleric)
    assert "(2 per short or long rest)" in line(cleric, "Channel Divinity") and "Destroy Undead (CR 1/2" in line(cleric, "Destroy Undead")


def test_levelup_reconcile_keeps_non_class_lines_and_choices_in_order():
    c = hero("fighter", "hill-dwarf")
    c.features.insert(1, "Hand-written: my family sword is cursed")
    c.features.append("Noble Heritage: a stray background line")
    before = list(c.features)
    at(c, 3)
    r = progression.reconcile_features(c)
    for keep in before:  # every old line is still there, in the same relative order
        assert keep in c.features
    assert [x for x in c.features if x in before] == before
    assert any(x.startswith("Fighting Style (Defense)") for x in c.features)  # the choice survived
    assert [progression.feature_name(x) for x in r["added"]] == ["Action Surge", "Martial Archetype", "Improved Critical"]
    # new lines go with the class lines, not after the trailing hand-written background line
    assert c.features[-1] == "Noble Heritage: a stray background line"
    # a second Fighting Style (the Champion's, level 10) is kept as a choice line too
    c.level = 10
    c.features.append("Fighting Style (Dueling): +2 damage")
    progression.reconcile_features(c)
    assert sum(progression.feature_name(x) == "Fighting Style" for x in c.features) == 2
    assert "Additional Fighting Style" in " ".join(c.features)


def test_levelup_reconcile_keeps_class_choice_lines():
    ranger = hero("ranger")
    ranger.features += ["Favored enemy: orcs", "Favored terrain: forest"]
    at(ranger, 6)
    r = progression.reconcile_features(ranger)
    assert "Favored enemy: orcs" in ranger.features and "Favored terrain: forest" in ranger.features
    assert "Favored Enemy (2 types)" in " ".join(ranger.features) and r["removed"] == []
    warlock = hero("warlock")
    warlock.features += ["Invocation: Agonizing Blast: +CHA to eldritch blast", "Pact Boon (Pact of the Tome): a book"]
    at(warlock, 5)
    progression.reconcile_features(warlock)
    assert "Invocation: Agonizing Blast: +CHA to eldritch blast" in warlock.features
    assert "Pact Boon (Pact of the Tome): a book" in warlock.features
    sorc = at(hero("sorcerer"), 3)
    sorc.features += ["Metamagic Option: Quickened Spell: 2 points", "Dragon Ancestor: Red"]
    progression.reconcile_features(sorc)
    assert "Metamagic Option: Quickened Spell: 2 points" in sorc.features and "Dragon Ancestor: Red" in sorc.features
    # lowering the level removes lines that no longer apply, choices included
    warlock.level = 1
    r = progression.reconcile_features(warlock)
    assert not any(x.startswith(("Invocation", "Pact Boon", "Eldritch Invocations")) for x in warlock.features)
    assert len(r["removed"]) == 3


def test_levelup_reconcile_class_change_removes_the_old_class():
    c = hero("barbarian", "half-orc")
    c.features.append("Hand-written: owes a debt to the Blue Lanterns")
    racial = [x for x in c.features if not progression.is_class_feature(progression.feature_name(x)) and x.split(":")[0] != "Hand-written"]
    assert racial  # Half-Orc traits
    c.char_class = "Wizard"
    c.subclass = ""
    r = progression.reconcile_features(c)
    names = [progression.feature_name(x) for x in c.features]
    assert "Rage" not in names and "Unarmored Defense" not in names
    assert "Arcane Recovery" in names
    assert [progression.feature_name(x) for x in r["removed"]] == ["Rage", "Unarmored Defense"]
    assert [progression.feature_name(x) for x in r["added"]] == ["Arcane Recovery"]
    for keep in racial + ["Hand-written: owes a debt to the Blue Lanterns"]:
        assert keep in c.features
    assert c.features.index(racial[0]) < names.index("Arcane Recovery")

    # a wizard turned barbarian at level 5 gets the level 5 barbarian, subclass included, and loses its tradition
    w = at(hero("wizard"), 3)
    progression.reconcile_features(w)
    assert w.subclass == "School of Evocation" and line(w, "Arcane Tradition")
    w.char_class, w.subclass, w.level = "Barbarian", "", 5
    progression.reconcile_features(w)
    names = [progression.feature_name(x) for x in w.features]
    assert w.subclass == "Path of the Berserker"
    assert "Arcane Tradition" not in names and "Sculpt Spells" not in names and "Arcane Recovery" not in names
    assert {"Rage", "Extra Attack", "Primal Path", "Frenzy"} <= set(names)
    # choice lines of the old class go too
    f = hero("fighter")
    f.char_class = "Wizard"
    progression.reconcile_features(f)
    assert not any(progression.feature_name(x) == "Fighting Style" for x in f.features)


def test_levelup_reconcile_leaves_the_spellcasting_line_alone():
    w = hero("wizard")
    spell_line = next(x for x in w.features if x.startswith("Spellcasting"))
    at(w, 5)
    progression.reconcile_features(w)
    assert spell_line in w.features
    w.char_class = "Fighter"
    progression.reconcile_features(w)
    assert spell_line in w.features  # regenerated or dropped by later work, not by reconcile
    # a Paladin hero doesn't gain a Spellcasting line here either
    p = at(hero("paladin"), 2)
    progression.reconcile_features(p)
    assert not any(x.startswith("Spellcasting") for x in p.features)


def test_levelup_reconcile_handles_unknown_classes_and_a_foreign_subclass():
    c = Character.model_validate({"class": "Artificer", "level": 3, "features": ["Tinker: gadgets"]})
    assert progression.reconcile_features(c) == {"added": [], "replaced": [], "removed": [], "subclass": ""}
    assert c.features == ["Tinker: gadgets"]
    f = at(hero("fighter"), 3, subclass="Battle Master")  # not SRD: no subclass lines, none invented
    progression.reconcile_features(f)
    assert f.subclass == "Battle Master"
    assert "Martial Archetype" not in " ".join(x.split(":")[0] for x in f.features)
    assert "Action Surge (1 per short or long rest): take one additional action on your turn" in f.features


def test_levelup_reconcile_every_class_at_every_level_is_stable():
    for cls in CLASSES:
        c = hero(cls)
        for lvl in range(1, 21):
            c.level = lvl
            progression.reconcile_features(c)
            fixed = progression.class_features(cls, lvl, c.subclass)
            assert all(x in c.features for x in fixed)
            names = [progression.feature_name(x) for x in c.features if progression.is_class_feature(progression.feature_name(x))
                     and progression.feature_name(x) != "Spellcasting"]
            allowed = {progression.feature_name(x) for x in fixed} | progression.granted_choice_names(cls, lvl, c.subclass)
            assert set(names) <= allowed, (cls, lvl, set(names) - allowed)
        c.level = 1  # all the way back down: no stale lines of any level survive
        progression.reconcile_features(c)
        assert [x for x in c.features if progression.is_class_feature(progression.feature_name(x))] == [
            x for x in hero(cls).features if progression.is_class_feature(progression.feature_name(x))]


def _fighter_with_line(line, level=3):
    c = hero("fighter")
    c.level = level
    c.features.append(line)
    c.subclass = ""
    return c


def test_levelup_unrecognised_subclass_line_is_kept_not_rewritten():
    assert progression.infer_subclass("Fighter", ["Martial Archetype (Battle Master): maneuvers"]) == "Battle Master"
    assert progression.infer_subclass("Fighter", ["Martial Archetype (Champion): crits"]) == "Champion"
    assert progression.infer_subclass("Fighter", ["Second Wind: heal"]) == ""
    line = "Martial Archetype (Battle Master): hand-written maneuvers"
    c = _fighter_with_line(line)
    c.subclass = progression.infer_subclass(c.char_class, c.features)
    result = progression.reconcile_features(c)
    assert c.subclass == "Battle Master" and result["subclass"] == ""
    assert line in c.features
    assert not any(progression.feature_name(x) == "Improved Critical" for x in c.features)
    # blank subclass with such a line on the sheet: reconcile reads it rather than defaulting to Champion
    c2 = _fighter_with_line(line)
    progression.reconcile_features(c2)
    assert c2.subclass == "Battle Master" and line in c2.features
    # no subclass line at all: the SRD subclass is the default
    c3 = _fighter_with_line("Hand-written: x")
    assert progression.reconcile_features(c3)["subclass"] == "Champion"


def test_levelup_stale_subclass_is_cleared_on_class_change():
    c = at(hero("cleric"), 5)
    progression.reconcile_features(c)
    assert c.subclass == "Life Domain" and line(c, "Disciple of Life")
    c.char_class = "Fighter"
    r = progression.reconcile_features(c)
    names = [progression.feature_name(x) for x in c.features]
    assert c.subclass == "Champion" and r["subclass"] == "Champion"
    assert {"Martial Archetype", "Improved Critical", "Extra Attack"} <= set(names)
    assert not {"Divine Domain", "Disciple of Life", "Bonus Proficiency", "Preserve Life"} & set(names)
    # below the new class's subclass level the subclass stays blank
    d = at(hero("cleric"), 2)
    d.char_class = "Fighter"
    progression.reconcile_features(d)
    assert d.subclass == "" and "Divine Domain" not in " ".join(d.features)


def test_levelup_fiend_gets_dark_ones_blessing_as_its_own_line():
    w = hero("warlock")
    assert "Dark One's Blessing" in progression.features_at("warlock", 1, "The Fiend")
    blessing = line(w, "Dark One's Blessing")
    assert "temporary hit points equal to your Charisma modifier + warlock level" in blessing
    assert blessing in progression.class_features("warlock", 1)
    before = list(w.features)
    assert progression.reconcile_features(w) == {"added": [], "replaced": [], "removed": [], "subclass": ""}
    assert w.features == before
    # an old sheet whose patron line carried the text still gets the blessing line added
    old = hero("warlock")
    old.features = [x for x in old.features if progression.feature_name(x) != "Dark One's Blessing"]
    assert [progression.feature_name(x) for x in progression.reconcile_features(old)["added"]] == ["Dark One's Blessing"]


def test_levelup_divine_intervention_improvement_and_unarmored_movement_improvement():
    assert "Divine Intervention Improvement" not in " ".join(progression.class_features("cleric", 19))
    assert "automatically" in line_of(progression.class_features("cleric", 20), "Divine Intervention Improvement")
    assert "Divine Intervention Improvement" in progression.features_at("cleric", 20)
    assert "Unarmored Movement Improvement" not in " ".join(progression.class_features("monk", 8))
    imp = line_of(progression.class_features("monk", 9), "Unarmored Movement Improvement")
    assert "vertical surfaces" in imp and "liquids" in imp
    assert "Unarmored Movement Improvement" in progression.features_at("monk", 9)
    m = at(hero("monk"), 9)
    progression.reconcile_features(m)
    assert line(m, "Unarmored Movement Improvement") == imp
    assert progression.is_class_feature("Divine Intervention Improvement")


def test_levelup_life_domain_bonus_proficiency_is_its_own_line():
    c = hero("cleric")
    assert line(c, "Bonus Proficiency") == "Bonus Proficiency: proficiency with heavy armor"
    assert "heavy armor" not in line(c, "Divine Domain")
    assert line_of(progression.class_features("cleric", 1), "Bonus Proficiency") == line(c, "Bonus Proficiency")
    before = list(c.features)
    assert progression.reconcile_features(c) == {"added": [], "replaced": [], "removed": [], "subclass": ""}
    assert c.features == before


def test_levelup_choice_requests_outside_levels_1_to_20_is_empty():
    for cls in ("warlock", "sorcerer", "fighter"):
        assert progression.choice_requests(cls, 0) == []
        assert progression.choice_requests(cls, 21) == []
        assert progression.choice_requests(cls, -3) == []
    assert progression.choice_requests("warlock", 2) and progression.choice_requests("warlock", 20) is not None


def test_levelup_data_accessors_return_copies():
    opts = progression.options()
    key = next(iter(opts))
    snapshot = json.dumps(progression.options(), sort_keys=True)
    opts.pop(key)
    opts["junk"] = 1
    assert json.dumps(progression.options(), sort_keys=True) == snapshot
    cd = progression.class_data("fighter")
    cd["features"].clear()
    cd["subclass"]["name"] = "Hacked"
    assert progression.class_data("fighter")["features"] and progression.subclass_for("fighter") == "Champion"
    sub = progression._sub("fighter", "")
    sub["features"].clear()
    assert progression._sub("fighter", "")["features"]
    assert progression.class_features("fighter", 3, "")
