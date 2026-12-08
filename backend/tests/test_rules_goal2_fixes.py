"""Rules suite, goal 2 fixes: a monster's critical hit doubles its damage dice however the DM phrases or orders the
damage roll, and [[condition add Exhaustion N]] sets exhaustion to exactly N. The model is faked."""

import types

import pytest

from app import db, dice, dicefix, engine, state
from app.character import Character

from .rules_support import Scripted, fighter
from .test_rules_engine import game, hero, run, set_hero  # noqa: F401

MONSTERS = {"monsters": ["ogre", "orc", "goblin", "bandit-captain"], "combat": {"active": True, "hero_init": 12, "combatants": [
    {"name": "Ogre", "base": "Ogre", "monster": "ogre", "hp": 59, "max_hp": 59, "ac": 11, "init": 9},
    {"name": "Orc", "base": "Orc", "monster": "orc", "hp": 15, "max_hp": 15, "ac": 13, "init": 8},
    {"name": "Goblin", "base": "Goblin", "monster": "goblin", "hp": 7, "max_hp": 7, "ac": 15, "init": 7},
    {"name": "Bandit Captain", "base": "Bandit Captain", "monster": "bandit-captain", "hp": 65, "max_hp": 65, "ac": 15, "init": 6}]}}
ORC_ATTACK = "[[roll 1d20+5 | Orc greataxe attack vs AC 18]]"


def turn(cid, replies, monkeypatch, faces, reply, camp=None):
    """Run one DM turn whose first reply is `reply`, the dice scripted as `faces`; return the DM's roll messages."""
    set_hero(cid, fighter(hp=60, max_hp=60))
    db.update_campaign(cid, camp or MONSTERS)
    db.add_message(cid, "player", "I hold my ground.")
    rigged = Scripted(*faces)
    monkeypatch.setattr(dice, "random", types.SimpleNamespace(SystemRandom=lambda: rigged))
    replies += [reply, "It lands. What do you do?"]
    run(engine.run_dm(cid))
    return [m["data"] for m in db.list_messages(cid) if m["role"] == "roll" and m["data"].get("by") == "dm"]


def damage_exprs(rolled):
    return [r["roll"]["expression"] for r in rolled if r["roll"]["expression"] != "1d20+5" and "d20" not in r["roll"]["expression"]]


# --- monster critical hits, any phrasing or order ------------------------------------------------------------------

def test_rules_damage_rolled_before_the_attack_in_one_reply_still_doubles(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20] + [1] * 4,
                  f"The club falls. [[roll 2d8+4 | Ogre greatclub damage]] [[roll 1d20+6 | Ogre greatclub attack vs AC 18]]")
    assert damage_exprs(rolled) == ["4d8+4"]
    assert rolled[-1]["crit_damage"]


@pytest.mark.parametrize("label", ["Orc greataxe", "Orc greataxe hit", "Orc hits", "greataxe hit by the Orc"])
def test_rules_damage_roll_whose_label_does_not_say_damage_doubles(game, monkeypatch, label):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 1, 1], f"The axe swings. {ORC_ATTACK} [[roll 1d12+3 | {label}]]")
    assert damage_exprs(rolled) == ["2d12+3"]
    assert "damage" in rolled[-1]["label"].lower()  # the chat label says what the roll was


def test_rules_damage_with_an_unlabelled_name_before_the_attack_doubles(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 1, 1], f"[[roll 1d12+3 | Orc hits]] {ORC_ATTACK}")
    assert damage_exprs(rolled) == ["2d12+3"]


@pytest.mark.parametrize("dice_text", ["3+1d12", "1d12 + 3", "1D12+3", "3 + 1D12", "1d12+3"])
def test_rules_reordered_or_spaced_dice_still_double(game, monkeypatch, dice_text):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 1, 1], f"{ORC_ATTACK} [[roll {dice_text} | Orc greataxe damage]]")
    assert damage_exprs(rolled) == ["2d12+3"]


def test_rules_dice_the_dm_already_doubled_are_not_doubled_again(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 1, 1], f"{ORC_ATTACK} [[roll 2d12+3 | Orc greataxe damage]]")
    assert damage_exprs(rolled) == ["2d12+3"]  # never 4d12+3


def test_rules_dice_the_dm_doubled_without_a_crit_go_back_to_the_stat_block(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [15, 1], f"{ORC_ATTACK} [[roll 2d12+3 | Orc greataxe damage]]")
    assert damage_exprs(rolled) == ["1d12+3"]
    assert not rolled[-1].get("crit_damage")


def test_rules_damage_dice_that_differ_from_the_stat_block_use_the_stat_block_dice(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 1, 1], f"{ORC_ATTACK} [[roll 1d8+1 | Orc greataxe damage]]")
    assert damage_exprs(rolled) == ["2d12+3"]


def test_rules_a_normal_hit_and_a_miss_do_not_double_however_phrased(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [15, 1], f"[[roll 3+1d12 | Orc hits]] {ORC_ATTACK}")
    assert damage_exprs(rolled) == ["1d12+3"]


def test_rules_multiattack_with_one_crit_doubles_only_that_hit(game, monkeypatch):
    cid, replies, _ = game
    atk = "[[roll 1d20+5 | Bandit Captain scimitar attack vs AC 18]]"
    dmg = "[[roll 1d6+3 | Bandit Captain scimitar damage]]"
    rolled = turn(cid, replies, monkeypatch, [15, 20, 1, 1, 1], f"Two blows. {atk} {dmg} {atk} {dmg}")
    assert damage_exprs(rolled) == ["1d6+3", "2d6+3"]


def test_rules_multiattack_damage_written_first_still_pairs_one_crit_with_one_hit(game, monkeypatch):
    cid, replies, _ = game
    atk = "[[roll 1d20+5 | Bandit Captain scimitar attack vs AC 18]]"
    dmg = "[[roll 3+1d6 | Bandit Captain scimitar hit]]"
    rolled = turn(cid, replies, monkeypatch, [20, 14, 1, 1, 1], f"Two blows. {dmg} {dmg} {atk} {atk}")
    assert damage_exprs(rolled) == ["2d6+3", "1d6+3"]


def test_rules_a_crit_on_another_target_is_not_paired_with_the_heros_damage(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 15, 1, 1],
                  "[[roll 2d8+4 | Ogre greatclub hits]] [[roll 1d20+6 | Ogre greatclub attack vs Bram]] "
                  "[[roll 1d20+6 | Ogre greatclub attack vs AC 18]]")
    assert damage_exprs(rolled) == ["2d8+4"]


def test_rules_a_crit_by_another_creature_is_not_paired_with_this_creatures_damage(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 15, 1, 1],
                  f"[[roll 1d6+2 | Goblin scimitar damage]] {ORC_ATTACK} [[roll 1d20+4 | Goblin scimitar attack vs AC 18]]")
    assert damage_exprs(rolled) == ["1d6+2"]


def test_rules_the_crit_damage_still_comes_off_the_heros_hp_once(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 3, 3, 3, 3],
                  "[[roll 2d8+4 | Ogre greatclub]] [[roll 1d20+6 | Ogre greatclub attack vs AC 18]]")
    assert rolled[-1]["total"] == 16  # 4d8 of 3s plus 4
    assert damage_exprs(rolled) == ["4d8+4"]


# --- classification: only a creature's own attacks and damage are rewritten -----------------------------------------

WOLF = {"monsters": ["wolf", "cult-fanatic", "goblin"], "combat": {"active": False, "combatants": []}}


@pytest.mark.parametrize("roll", [
    "[[roll 8d6 | Fireball damage vs Wolf]]",
    "[[roll 1d8 | Longsword damage vs Wolf]]",
    "[[roll 1d6 | Cult Fanatic Fire Bolt damage vs Bram]]",
    "[[roll 2d8+2 | Wolf hit points]]",
    "[[roll 2d8+2 | Wolf HP]]",
    "[[roll 1d10 | Cult Fanatic Fire Bolt attack vs Bram]]",
    "[[roll 1d6 | Wolf hit on the goblin]]",
])
def test_rules_rolls_that_are_not_a_creatures_own_attack_are_left_alone(roll):
    assert dicefix.fix_monster_rolls(roll, WOLF) == (roll, [])


def test_rules_single_attack_creatures_still_have_their_own_rolls_corrected():
    fix = lambda t: dicefix.fix_monster_rolls(t, WOLF)[0]  # noqa: E731
    assert fix("[[roll 2d4+2 | Wolf damage]]") == "[[roll 2d4+2 | Wolf damage Bite]]"
    assert "2d4+2" in fix("[[roll 2d4 + 2 | wolf bite]]")
    assert "2d4+2" in fix("[[roll 1d4 | Wolf bite]]")
    assert "2d4+2" in fix("[[roll 1d6 | Wolf damage]]")  # a bare "Wolf damage" with the wrong dice
    assert fix("[[roll 1d20+4 | Wolf attack vs AC 12]]").startswith("[[roll 1d20+4 ")


def test_rules_single_attack_damage_before_its_attack_still_doubles_on_a_crit(game, monkeypatch):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 1, 1, 1, 1],
                  "[[roll 2d4+2 | Wolf damage]] [[roll 1d20+4 | Wolf bite attack vs AC 18]]", camp=WOLF)
    assert damage_exprs(rolled) == ["4d4+2"]
    assert rolled[-1]["crit_damage"]


GOBLINS = {"monsters": ["goblin"], "combat": {"active": True, "hero_init": 12, "combatants": [
    {"name": "Goblin 1", "base": "Goblin", "monster": "goblin", "hp": 7, "max_hp": 7, "ac": 15, "init": 7},
    {"name": "Goblin 2", "base": "Goblin", "monster": "goblin", "hp": 7, "max_hp": 7, "ac": 15, "init": 6}]}}
G1A, G2A = "[[roll 1d20+4 | Goblin 1 scimitar attack vs AC 18]]", "[[roll 1d20+4 | Goblin 2 scimitar attack vs AC 18]]"
G1D, G2D = "[[roll 1d6+2 | Goblin 1 scimitar damage]]", "[[roll 1d6+2 | Goblin 2 scimitar damage]]"


@pytest.mark.parametrize("order", ["{g1a} {g2a} {g1d} {g2d}", "{g1a} {g2a} {g2d} {g1d}", "{g1d} {g2d} {g1a} {g2a}",
                                   "{g2d} {g1d} {g2a} {g1a}"])
def test_rules_one_goblins_crit_doubles_only_its_own_damage(game, monkeypatch, order):
    cid, replies, _ = game
    first_attack_is_g1 = order.index("{g1a}") < order.index("{g2a}")
    faces = [15, 20, 1, 1, 1] if first_attack_is_g1 else [20, 15, 1, 1, 1]  # Goblin 2 is the crit either way
    rolled = turn(cid, replies, monkeypatch, faces, order.format(g1a=G1A, g2a=G2A, g1d=G1D, g2d=G2D),
                  camp=GOBLINS)
    by_label = {r["label"]: r for r in rolled if "damage" in r["label"].lower()}
    assert by_label["Goblin 1 scimitar damage"]["roll"]["expression"] == "1d6+2"
    assert by_label["Goblin 2 scimitar damage"]["roll"]["expression"] == "2d6+2"


# --- exhaustion -------------------------------------------------------------------------------------------------------

def tag(text, **fields):
    c = fighter(**fields) if fields else fighter()
    c, changes = state.apply_tags(text, c)
    return c, changes


def test_rules_exhaustion_add_n_from_zero_sets_exactly_n():
    c, _ = tag("[[condition add Exhaustion 3]]")
    assert c.exhaustion == 3 and "Exhaustion 3" not in c.conditions


def test_rules_exhaustion_add_n_lower_than_current_sets_it_lower():
    c = fighter()
    c.exhaustion = 4
    c, _ = state.apply_tags("[[condition add Exhaustion 2]]", c)
    assert c.exhaustion == 2


def test_rules_exhaustion_add_without_n_adds_one():
    c, _ = tag("[[condition add Exhaustion]] [[condition add Exhaustion]]")
    assert c.exhaustion == 2


def test_rules_exhaustion_remove_lowers_by_one_and_remove_n_by_n():
    c = fighter()
    c.exhaustion = 5
    c, _ = state.apply_tags("[[condition remove Exhaustion]]", c)
    assert c.exhaustion == 4
    c, changes = state.apply_tags("[[condition remove Exhaustion 3]]", c)
    assert c.exhaustion == 1 and changes[0]["verb"] == "remove"


def test_rules_exhaustion_is_clamped_to_zero_through_six():
    c, _ = tag("[[condition add Exhaustion 9]]")
    assert c.exhaustion == 6
    c, _ = state.apply_tags("[[condition add Exhaustion]]", c)
    assert c.exhaustion == 6
    c, changes = state.apply_tags("[[condition remove Exhaustion 10]]", c)
    assert c.exhaustion == 0 and changes[0]["text"] == "No longer exhausted"
    c, _ = state.apply_tags("[[condition remove Exhaustion]]", c)
    assert c.exhaustion == 0
    c, _ = state.apply_tags("[[condition add Exhaustion 0]]", c)
    assert c.exhaustion == 0



# --- a crit the DM splits into its damage and a "crit damage" roll ---------------------------------------------------

def dm_dice(rolled):
    return [(r["roll"]["expression"] if r.get("roll") else "not rolled") for r in rolled if "d20" not in str(r.get("roll", {}).get("expression", ""))]


@pytest.mark.parametrize("split", [
    "[[roll 1d12+3 | Orc greataxe damage]] [[roll 1d12+3 | Orc greataxe crit damage]]",
    "[[roll 1d12+3 | Orc greataxe critical damage]] [[roll 1d12+3 | Orc greataxe damage]]",
    "[[roll 1d12+3 | Orc greataxe damage]] [[roll 1d12 | Orc greataxe extra crit dice]]",
])
def test_rules_a_crit_split_into_two_damage_rolls_is_rolled_once_with_doubled_dice(game, monkeypatch, split):
    cid, replies, _ = game
    rolled = turn(cid, replies, monkeypatch, [20, 5, 5, 5, 5], f"The axe falls. {ORC_ATTACK} {split}")
    assert dm_dice(rolled) == ["2d12+3", "not rolled"]
    assert rolled[-1]["total"] == 0 and rolled[-1]["crit_repeat"]


def test_rules_a_crit_damage_label_does_not_drop_the_next_hit_of_a_multiattack(game, monkeypatch):
    cid, replies, _ = game
    atk = "[[roll 1d20+5 | Bandit Captain scimitar attack vs AC 18]]"
    reply = (f"Two blows. {atk} [[roll 1d6+3 | Bandit Captain scimitar crit damage]] "
             f"{atk} [[roll 1d6+3 | Bandit Captain scimitar damage]]")
    rolled = turn(cid, replies, monkeypatch, [20, 15, 1, 1, 1], reply)
    assert dm_dice(rolled) == ["2d6+3", "1d6+3"]


def test_rules_other_dice_after_a_crit_are_not_taken_for_its_repeat():
    from app import rolls
    doubled = [(("Orc", "Greataxe", ""), "Orc greataxe crit damage")]
    hero_sheet = fighter()
    same = rolls.RollRequest(kind="roll", raw="", expression="1d12+3", label="Orc greataxe crit damage")
    other = rolls.RollRequest(kind="roll", raw="", expression="2d8", label="Orc greataxe crit fire damage")
    assert dicefix.repeats_doubled_crit(same, MONSTERS, doubled, [], hero_sheet) == "Orc greataxe crit damage"
    assert dicefix.repeats_doubled_crit(other, MONSTERS, doubled, [], hero_sheet) is None
    assert dicefix.repeats_doubled_crit(same, MONSTERS, [], [], hero_sheet) is None  # nothing was doubled
