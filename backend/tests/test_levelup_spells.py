"""The SRD 5.1 spell list (level-up spell choices): ids, levels, class lists, flags and the old entries.

`spells.json` holds all 319 SRD 5.1 spells (cantrips to 9th level). The class lists follow the SRD's own class
spell lists; Hex and Witch Bolt are not SRD 5.1 spells, so they are not here. Run with `pytest -k levelup`.
"""

import hashlib
import json
import re
from pathlib import Path

import pytest

from app import builder, dice, rules
from app.character import Character
from app.content import SRD_DIR
from tests.test_table_features import _auto_choices

SPELLS = json.loads((SRD_DIR / "spells.json").read_text(encoding="utf-8"))
BY_ID = {s["id"]: s for s in SPELLS}
CLASSES = ["bard", "cleric", "druid", "paladin", "ranger", "sorcerer", "warlock", "wizard"]
FULL = {"bard", "cleric", "druid", "sorcerer", "wizard"}
# the spell levels each class can ever cast (warlock 6-9 are Mystic Arcanum picks)
LEVELS = {c: range(0, 10) for c in FULL} | {"paladin": range(1, 6), "ranger": range(1, 6), "warlock": range(0, 10)}

# The 55 spells the app had before level-up: everything but the one-line text, whose hash is kept.
OLD = {
    "acid-splash": ({'name': 'Acid Splash', 'level': 0, 'classes': ['sorcerer', 'wizard']}, "9c443af01816", False),
    "chill-touch": ({'name': 'Chill Touch', 'level': 0, 'classes': ['sorcerer', 'warlock', 'wizard'], 'attack': {'damage': '1d8', 'type': 'necrotic'}}, "e9eb8dcb6671", False),
    "dancing-lights": ({'name': 'Dancing Lights', 'level': 0, 'classes': ['bard', 'sorcerer', 'wizard'], 'concentration': True}, "788bdfe5e743", False),
    "druidcraft": ({'name': 'Druidcraft', 'level': 0, 'classes': ['druid']}, "4bf3aae332f3", False),
    "eldritch-blast": ({'name': 'Eldritch Blast', 'level': 0, 'classes': ['warlock'], 'attack': {'damage': '1d10', 'type': 'force'}}, "f9a894faa656", False),
    "fire-bolt": ({'name': 'Fire Bolt', 'level': 0, 'classes': ['sorcerer', 'wizard'], 'attack': {'damage': '1d10', 'type': 'fire'}}, "ccd97aeafe99", False),
    "guidance": ({'name': 'Guidance', 'level': 0, 'classes': ['cleric', 'druid'], 'concentration': True}, "5318f6673132", False),
    "light": ({'name': 'Light', 'level': 0, 'classes': ['bard', 'cleric', 'sorcerer', 'wizard']}, "73c28f9339c0", False),
    "mage-hand": ({'name': 'Mage Hand', 'level': 0, 'classes': ['bard', 'sorcerer', 'warlock', 'wizard']}, "5bcb60ee1df9", False),
    "mending": ({'name': 'Mending', 'level': 0, 'classes': ['bard', 'cleric', 'druid', 'sorcerer', 'wizard']}, "b03d5b8c0b5f", False),
    "message": ({'name': 'Message', 'level': 0, 'classes': ['bard', 'sorcerer', 'wizard']}, "71ee23aa2ca7", False),
    "minor-illusion": ({'name': 'Minor Illusion', 'level': 0, 'classes': ['bard', 'sorcerer', 'warlock', 'wizard']}, "9565a5df7bc5", False),
    "poison-spray": ({'name': 'Poison Spray', 'level': 0, 'classes': ['druid', 'sorcerer', 'warlock', 'wizard']}, "23f3c3a266b0", False),
    "prestidigitation": ({'name': 'Prestidigitation', 'level': 0, 'classes': ['bard', 'sorcerer', 'warlock', 'wizard']}, "4417bd2e6755", False),
    "produce-flame": ({'name': 'Produce Flame', 'level': 0, 'classes': ['druid'], 'attack': {'damage': '1d8', 'type': 'fire'}}, "9255bb5362f0", False),
    "ray-of-frost": ({'name': 'Ray of Frost', 'level': 0, 'classes': ['sorcerer', 'wizard'], 'attack': {'damage': '1d8', 'type': 'cold'}}, "5c29f0a2b1bb", False),
    "resistance": ({'name': 'Resistance', 'level': 0, 'classes': ['cleric', 'druid'], 'concentration': True}, "dedc41d555a4", False),
    "sacred-flame": ({'name': 'Sacred Flame', 'level': 0, 'classes': ['cleric']}, "23ea9f762c47", False),
    "shillelagh": ({'name': 'Shillelagh', 'level': 0, 'classes': ['druid']}, "1f8c4d2be078", False),
    "shocking-grasp": ({'name': 'Shocking Grasp', 'level': 0, 'classes': ['sorcerer', 'wizard'], 'attack': {'damage': '1d8', 'type': 'lightning'}}, "2b5358466805", False),
    "spare-the-dying": ({'name': 'Spare the Dying', 'level': 0, 'classes': ['cleric']}, "24d37a68387c", False),
    "thaumaturgy": ({'name': 'Thaumaturgy', 'level': 0, 'classes': ['cleric']}, "9931f4501394", False),
    "true-strike": ({'name': 'True Strike', 'level': 0, 'classes': ['bard', 'sorcerer', 'warlock', 'wizard'], 'concentration': True}, "1e53e2826241", False),
    "vicious-mockery": ({'name': 'Vicious Mockery', 'level': 0, 'classes': ['bard']}, "bcf44a2f3d28", False),
    "bless": ({'name': 'Bless', 'level': 1, 'classes': ['cleric', 'paladin'], 'concentration': True}, "91031ba667d9", False),
    "burning-hands": ({'name': 'Burning Hands', 'level': 1, 'classes': ['sorcerer', 'wizard']}, "db0dce5fcdac", False),
    "charm-person": ({'name': 'Charm Person', 'level': 1, 'classes': ['bard', 'druid', 'sorcerer', 'warlock', 'wizard']}, "47581525da38", False),
    "color-spray": ({'name': 'Color Spray', 'level': 1, 'classes': ['sorcerer', 'wizard']}, "d9d63411103f", False),
    "command": ({'name': 'Command', 'level': 1, 'classes': ['cleric', 'paladin']}, "3d94f06bd37b", False),
    "comprehend-languages": ({'name': 'Comprehend Languages', 'level': 1, 'classes': ['bard', 'sorcerer', 'warlock', 'wizard']}, "cbb1f2dda600", True),
    "cure-wounds": ({'name': 'Cure Wounds', 'level': 1, 'classes': ['bard', 'cleric', 'druid', 'paladin', 'ranger'], 'heal': {'dice': '1d8', 'per_level': 1, 'modifier': 'spellcasting'}}, "9e30abdf0b9d", False),
    "detect-magic": ({'name': 'Detect Magic', 'level': 1, 'classes': ['bard', 'cleric', 'druid', 'paladin', 'ranger', 'sorcerer', 'wizard'], 'concentration': True}, "0615452d34f3", True),
    "disguise-self": ({'name': 'Disguise Self', 'level': 1, 'classes': ['bard', 'sorcerer', 'wizard']}, "fe70d105e4e3", False),
    "entangle": ({'name': 'Entangle', 'level': 1, 'classes': ['druid'], 'concentration': True}, "e970c666380f", False),
    "expeditious-retreat": ({'name': 'Expeditious Retreat', 'level': 1, 'classes': ['sorcerer', 'warlock', 'wizard'], 'concentration': True}, "e25c467ca398", False),
    "faerie-fire": ({'name': 'Faerie Fire', 'level': 1, 'classes': ['bard', 'druid'], 'concentration': True}, "886f0cf6566a", False),
    "false-life": ({'name': 'False Life', 'level': 1, 'classes': ['sorcerer', 'wizard']}, "6414de630fa4", False),
    "feather-fall": ({'name': 'Feather Fall', 'level': 1, 'classes': ['bard', 'sorcerer', 'wizard']}, "2df7ef2e5eda", False),
    "fog-cloud": ({'name': 'Fog Cloud', 'level': 1, 'classes': ['druid', 'ranger', 'sorcerer', 'wizard'], 'concentration': True}, "be4ca898e583", False),
    "guiding-bolt": ({'name': 'Guiding Bolt', 'level': 1, 'classes': ['cleric'], 'attack': {'damage': '4d6', 'type': 'radiant'}}, "310912801520", False),
    "healing-word": ({'name': 'Healing Word', 'level': 1, 'classes': ['bard', 'cleric', 'druid'], 'heal': {'dice': '1d4', 'per_level': 1, 'modifier': 'spellcasting'}}, "62c205eb60c7", False),
    "hellish-rebuke": ({'name': 'Hellish Rebuke', 'level': 1, 'classes': ['warlock']}, "a1dbede9acb5", False),
    "heroism": ({'name': 'Heroism', 'level': 1, 'classes': ['bard', 'paladin'], 'concentration': True}, "921a9710fa8d", False),
    "hideous-laughter": ({'name': 'Hideous Laughter', 'level': 1, 'classes': ['bard', 'wizard'], 'concentration': True}, "03874fbb4ab0", False),
    "hunters-mark": ({'name': "Hunter's Mark", 'level': 1, 'classes': ['ranger'], 'concentration': True}, "4170ceb27b66", False),
    "inflict-wounds": ({'name': 'Inflict Wounds', 'level': 1, 'classes': ['cleric'], 'attack': {'damage': '3d10', 'type': 'necrotic'}}, "8751ec9d150d", False),
    "mage-armor": ({'name': 'Mage Armor', 'level': 1, 'classes': ['sorcerer', 'wizard']}, "ebbd1e7b1b78", False),
    "magic-missile": ({'name': 'Magic Missile', 'level': 1, 'classes': ['sorcerer', 'wizard']}, "b9047f95392b", False),
    "protection-from-evil-and-good": ({'name': 'Protection from Evil and Good', 'level': 1, 'classes': ['cleric', 'paladin', 'warlock', 'wizard'], 'concentration': True}, "2ff8eb7288f2", False),
    "shield": ({'name': 'Shield', 'level': 1, 'classes': ['sorcerer', 'wizard']}, "25bf92067f19", False),
    "shield-of-faith": ({'name': 'Shield of Faith', 'level': 1, 'classes': ['cleric', 'paladin'], 'concentration': True}, "604a82f2276b", False),
    "silent-image": ({'name': 'Silent Image', 'level': 1, 'classes': ['bard', 'sorcerer', 'wizard'], 'concentration': True}, "3d043eff343d", False),
    "sleep": ({'name': 'Sleep', 'level': 1, 'classes': ['bard', 'sorcerer', 'wizard']}, "44e6e3e70e0d", False),
    "thunderwave": ({'name': 'Thunderwave', 'level': 1, 'classes': ['bard', 'druid', 'sorcerer', 'wizard']}, "8f22c42d508a", False),
    "unseen-servant": ({'name': 'Unseen Servant', 'level': 1, 'classes': ['bard', 'warlock', 'wizard']}, "cbb41610c446", True),
}

KEYS = {"id", "name", "level", "classes", "summary", "attack", "heal", "concentration", "ritual"}
DICE = re.compile(r"\d+d\d+")


def _on(cls: str, level: int) -> list[str]:
    return [s["id"] for s in SPELLS if s["level"] == level and cls in s["classes"]]


def test_levelup_spell_list_is_the_whole_srd():
    assert len(SPELLS) == 319
    counts = {lvl: sum(1 for s in SPELLS if s["level"] == lvl) for lvl in range(10)}
    assert counts == {0: 24, 1: 49, 2: 54, 3: 42, 4: 31, 5: 37, 6: 31, 7: 20, 8: 16, 9: 15}


def test_levelup_spell_ids_are_unique_kebab_case():
    ids = [s["id"] for s in SPELLS]
    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"[a-z]+(-[a-z]+)*", i) for i in ids)
    names = [rules.spell_key(s["name"]) for s in SPELLS]
    assert len(names) == len(set(names)), "two spells share a name once spaces and punctuation are dropped"


def test_levelup_spell_entries_have_the_expected_shape():
    for s in SPELLS:
        assert set(s) <= KEYS and {"id", "name", "level", "classes", "summary"} <= set(s), s["id"]
        assert isinstance(s["level"], int) and 0 <= s["level"] <= 9, s["id"]
        assert s["classes"] and s["classes"] == sorted(set(s["classes"])) and set(s["classes"]) <= set(CLASSES), s["id"]
        assert s["name"].strip() == s["name"] and 20 <= len(s["summary"]) <= 400 and "\n" not in s["summary"], s["id"]
        for flag in ("concentration", "ritual"):
            assert s.get(flag, True) is True, (s["id"], flag)  # only ever present as true
        if "attack" in s:
            assert set(s["attack"]) == {"damage", "type"} and DICE.fullmatch(s["attack"]["damage"]), s["id"]
        if "heal" in s:
            h = s["heal"]
            assert set(h) == {"dice", "per_level", "modifier"} and DICE.fullmatch(h["dice"]), s["id"]
            assert isinstance(h["per_level"], int) and h["modifier"] == "spellcasting", s["id"]


@pytest.mark.parametrize("cls", CLASSES)
def test_levelup_every_class_has_spells_at_every_level_it_can_cast(cls):
    for lvl in LEVELS[cls]:
        assert _on(cls, lvl), f"{cls} has no level {lvl} spell"
        if lvl:
            assert len(_on(cls, lvl)) >= 2, (cls, lvl)  # a level-up needs a real choice
    # and nothing above the highest level the class can reach
    assert not [s["id"] for s in SPELLS if cls in s["classes"] and s["level"] not in LEVELS[cls]]


@pytest.mark.parametrize("sid,classes", [
    ("fireball", {"sorcerer", "wizard"}),
    ("spiritual-weapon", {"cleric"}),
    ("hunters-mark", {"ranger"}),
    ("find-steed", {"paladin"}),
    ("revivify", {"cleric", "paladin"}),
    ("counterspell", {"sorcerer", "warlock", "wizard"}),
    ("mass-cure-wounds", {"bard", "cleric", "druid"}),
    ("true-resurrection", {"cleric", "druid"}),
    ("banishment", {"cleric", "paladin", "sorcerer", "warlock", "wizard"}),
    ("wish", {"sorcerer", "wizard"}),
    ("power-word-kill", {"bard", "sorcerer", "warlock", "wizard"}),
    ("meteor-swarm", {"sorcerer", "wizard"}),
    ("cloudkill", {"sorcerer", "wizard"}),
    ("conjure-animals", {"druid", "ranger"}),
    ("hold-person", {"bard", "cleric", "druid", "sorcerer", "warlock", "wizard"}),
    ("misty-step", {"sorcerer", "warlock", "wizard"}),
    ("lesser-restoration", {"bard", "cleric", "druid", "paladin", "ranger"}),
    ("spirit-guardians", {"cleric"}),
    ("vampiric-touch", {"warlock", "wizard"}),
    ("hellish-rebuke", {"warlock"}),
])
def test_levelup_class_lists_match_the_srd(sid, classes):
    assert set(BY_ID[sid]["classes"]) == classes


def test_levelup_levels_of_known_spells():
    for sid, lvl in {"fireball": 3, "revivify": 3, "spiritual-weapon": 2, "find-steed": 2, "hunters-mark": 1,
                     "wish": 9, "power-word-kill": 9, "true-resurrection": 9, "mass-cure-wounds": 5, "fire-bolt": 0,
                     "banishment": 4, "heal": 6, "teleport": 7, "mind-blank": 8, "eldritch-blast": 0}.items():
        assert BY_ID[sid]["level"] == lvl, sid


def test_levelup_only_srd_spells_are_listed():
    # Not in SRD 5.1 (other books, or left out of the SRD): they must not be offered.
    for sid in ("hex", "witch-bolt", "armor-of-agathys", "chromatic-orb", "cloud-of-daggers", "dissonant-whispers",
                "find-greater-steed", "grasping-vine", "power-word-heal", "tsunami", "swift-quiver", "toll-the-dead"):
        assert sid not in BY_ID, sid


def test_levelup_concentration_flags():
    for sid in ("bless", "hold-person", "haste", "fly", "spirit-guardians", "banishment", "polymorph", "wall-of-fire",
                "hypnotic-pattern", "slow", "invisibility", "web", "moonbeam", "call-lightning", "dominate-person",
                "hold-monster", "wall-of-force", "gate", "true-polymorph", "weird", "shapechange",
                "storm-of-vengeance", "antimagic-field", "holy-aura", "sunbeam", "greater-invisibility", "stoneskin",
                "blur", "darkness", "silence", "flame-blade", "vampiric-touch", "beacon-of-hope"):
        assert BY_ID[sid].get("concentration") is True, sid
    for sid in ("fireball", "revivify", "counterspell", "misty-step", "spiritual-weapon", "magic-missile", "shatter",
                "lightning-bolt", "finger-of-death", "wish", "time-stop", "mass-heal", "heal", "aid", "mirror-image",
                "scorching-ray", "cone-of-cold", "teleport", "dimension-door", "death-ward", "foresight",
                "power-word-kill", "meteor-swarm", "raise-dead", "resurrection"):
        assert "concentration" not in BY_ID[sid], sid


def test_levelup_ritual_flags():
    rituals = {s["id"] for s in SPELLS if s.get("ritual")}
    for sid in ("alarm", "identify", "find-familiar", "detect-magic", "comprehend-languages", "unseen-servant", "silence",
                "augury", "commune", "tiny-hut", "gentle-repose", "speak-with-animals", "water-breathing", "water-walk",
                "phantom-steed", "meld-into-stone", "contact-other-plane", "forbiddance", "instant-summons",
                "telepathic-bond", "floating-disk", "illusory-script", "purify-food-and-drink", "divination",
                "locate-animals-or-plants", "magic-mouth", "animal-messenger", "commune-with-nature",
                "detect-poison-and-disease"):
        assert sid in rituals, sid
    for sid in ("fireball", "bless", "cure-wounds", "revivify", "hold-person", "mage-armor", "legend-lore"):
        assert sid not in rituals, sid


def test_levelup_attack_and_heal_entries():
    attacks = {s["id"]: s["attack"] for s in SPELLS if "attack" in s}
    for sid in ("chill-touch", "eldritch-blast", "fire-bolt", "guiding-bolt", "inflict-wounds", "produce-flame",
                "ray-of-frost", "shocking-grasp"):
        assert sid in attacks  # unchanged from before
    assert attacks["scorching-ray"] == {"damage": "2d6", "type": "fire"}
    assert attacks["spiritual-weapon"] == {"damage": "1d8", "type": "force"}
    assert attacks["vampiric-touch"] == {"damage": "3d6", "type": "necrotic"}
    heals = {s["id"]: s["heal"] for s in SPELLS if "heal" in s}
    assert set(heals) == {"cure-wounds", "healing-word", "prayer-of-healing", "mass-healing-word", "mass-cure-wounds"}
    assert heals["mass-cure-wounds"]["dice"] == "3d8"


def test_levelup_heal_entries_work_with_the_rules():
    cleric = builder.build(builder.BuildIn.model_validate(_auto_choices("human", "cleric")))
    mod = rules.spellcasting_mod(cleric)
    assert rules.spell_heal_expression(cleric, "Mass Cure Wounds", 6) == dice.with_modifier("4d8", mod)
    assert rules.spell_heal_expression(cleric, "Fireball", 3) is None
    assert rules.spell_heal_expression(cleric, "Cure Wounds", 2) == dice.with_modifier("2d8", mod)


def test_levelup_existing_entries_are_unchanged():
    assert len(OLD) == 55
    for sid, (body, text_hash, ritual) in OLD.items():
        s = BY_ID[sid]
        assert hashlib.sha256(s["summary"].encode()).hexdigest()[:12] == text_hash, sid
        assert bool(s.get("ritual")) == ritual, sid
        assert {k: v for k, v in s.items() if k not in ("id", "summary", "ritual")} == body, sid
        assert body["level"] in (0, 1)


def test_levelup_existing_lookups_still_find_their_spells():
    for name, level in (("Cure Wounds", 1), ("Fire Bolt", 0), ("Detect Magic", 1), ("Hunter's Mark", 1)):
        assert int(rules.srd_spells()[rules.spell_key(name)]["level"]) == level
    wiz = Character(name="W", spells=["Fire Bolt (cantrip)", "Shield (level 1)", "Fireball", "Wish"])
    got = {s.name: s.level for s in rules.sheet_spells(wiz)}
    assert got == {"Fire Bolt": 0, "Shield": 1, "Fireball": 3, "Wish": 9}


def test_levelup_wizard_data_carries_the_list_and_every_caster_has_level_0_and_1_options():
    data = builder.creation_data()
    assert len(data["spells"]) == 319
    for cls in builder.classes().values():
        sc = cls.get("spellcasting")
        if sc:  # the wizard's spellList(level, list) filters on level: a 1st-level hero is only offered 0 and 1
            assert _on(sc["list"], 0) and _on(sc["list"], 1)


def test_levelup_builder_refuses_higher_level_spells_at_creation():
    choices = _auto_choices("human", "wizard")
    assert builder.build(builder.BuildIn.model_validate(choices)).spells
    for bad in ("fireball", "misty-step", "wish"):
        picks = list(choices["spells"])
        picks[0] = bad
        with pytest.raises(builder.BuildError):
            builder.build(builder.BuildIn.model_validate(choices | {"spells": picks}))
    with pytest.raises(builder.BuildError):  # a cantrip slot can't take a 1st-level spell either
        builder.build(builder.BuildIn.model_validate(
            choices | {"cantrips": [choices["spells"][0]] + choices["cantrips"][1:]}))


@pytest.mark.parametrize("class_id", list(builder.classes()))
def test_levelup_builder_still_builds_every_class(class_id):
    for race_id in ("human", "high-elf", "tiefling"):
        c = builder.build(builder.BuildIn.model_validate(_auto_choices(race_id, class_id)))
        assert c.level == 1 and c.max_hp >= 1
        assert all("(level 1" in s or "(cantrip" in s for s in c.spells)


def test_levelup_dm_prompt_code_never_reads_the_spell_list():
    """Only the hero's own sheet spells reach the DM; the full list goes to the wizard's data and nowhere else."""
    for module in ("prompts", "referee", "engine", "context"):
        path = Path(__file__).parent.parent / "app" / f"{module}.py"
        if path.exists():
            src = path.read_text(encoding="utf-8")
            assert "srd_spells" not in src and "spells.json" not in src and "creation_data" not in src, module
