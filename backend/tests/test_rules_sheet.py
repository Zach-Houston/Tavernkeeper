"""Rules suite: spell slots, limited-use features, concentration, hit points, death and rests.

All deterministic: no model calls, dice scripted where a roll matters."""

import pytest

from app import engine, rules, state
from app.character import Character, sheet_summary

from .rules_support import Scripted, at_level, fighter, wizard


def apply(text, c):
    return state.apply_tags(text, c)


def slots(c):
    return {s.level: (s.remaining, s.max) for s in c.spell_slots}


def res(c, name):
    return next(r for r in c.resources if r.name == name)


# --- the SRD tables ----------------------------------------------------------------------------

@pytest.mark.parametrize("cls, level, expected", [
    ("Wizard", 1, {1: 2}),
    ("Wizard", 5, {1: 4, 2: 3, 3: 2}),
    ("Cleric", 9, {1: 4, 2: 3, 3: 3, 4: 3, 5: 1}),
    ("Sorcerer", 20, {1: 4, 2: 3, 3: 3, 4: 3, 5: 3, 6: 2, 7: 2, 8: 1, 9: 1}),
    ("Paladin", 1, {}),
    ("Paladin", 2, {1: 2}),
    ("Ranger", 5, {1: 4, 2: 2}),
    ("Fighter", 5, {}),
    ("Warlock", 1, {1: 1}),
    ("Warlock", 3, {2: 2}),
    ("Warlock", 11, {5: 3}),
    ("Warlock", 17, {5: 4}),
])
def test_rules_slot_tables(cls, level, expected):
    c = at_level(fighter(), cls, level)
    assert {s.level: s.max for s in c.spell_slots} == expected
    assert all(s.remaining == s.max for s in c.spell_slots)
    assert c.pact_magic == (cls == "Warlock")


@pytest.mark.parametrize("cls, level, name, maximum, recharge", [
    ("Barbarian", 1, "Rage", 2, "long"),
    ("Barbarian", 3, "Rage", 3, "long"),
    ("Barbarian", 6, "Rage", 4, "long"),
    ("Barbarian", 12, "Rage", 5, "long"),
    ("Barbarian", 17, "Rage", 6, "long"),
    ("Barbarian", 20, "Rage", rules.UNLIMITED, "long"),
    ("Cleric", 2, "Channel Divinity", 1, "short"),
    ("Cleric", 6, "Channel Divinity", 2, "short"),
    ("Cleric", 18, "Channel Divinity", 3, "short"),
    ("Druid", 2, "Wild Shape", 2, "short"),
    ("Fighter", 1, "Second Wind", 1, "short"),
    ("Fighter", 2, "Action Surge", 1, "short"),
    ("Fighter", 17, "Action Surge", 2, "short"),
    ("Monk", 5, "Ki", 5, "short"),
    ("Paladin", 3, "Lay on Hands", 15, "long"),
    ("Sorcerer", 4, "Sorcery Points", 4, "long"),
    ("Wizard", 1, "Arcane Recovery", 1, "long"),
])
def test_rules_class_resources(cls, level, name, maximum, recharge):
    c = at_level(fighter(), cls, level)
    r = res(c, name)
    assert (r.max, r.remaining, r.recharge) == (maximum, maximum, recharge)
    assert r.pool == (name == "Lay on Hands")


def test_rules_no_features_before_their_level():
    assert not at_level(fighter(), "Monk", 1).resources
    assert not at_level(fighter(), "Cleric", 1).resources
    assert not any(r.name == "Action Surge" for r in fighter().resources)


def test_rules_bardic_inspiration_follows_charisma_and_recharges_on_short_rest_at_5():
    low = at_level(fighter(), "Bard", 1, charisma=8)
    assert (res(low, "Bardic Inspiration").max, res(low, "Bardic Inspiration").recharge) == (1, "long")
    high = at_level(fighter(), "Bard", 5, charisma=16)
    assert (res(high, "Bardic Inspiration").max, res(high, "Bardic Inspiration").recharge) == (3, "short")
    assert res(at_level(fighter(), "Paladin", 1, charisma=14), "Divine Sense").max == 3


def test_rules_old_saves_still_load_and_get_filled_in():
    old = fighter().dump()
    for key in ("spell_slots", "pact_magic", "resources", "concentration", "hit_dice_spent", "death_saves",
                "stable", "dead", "exhaustion", "rules_init"):
        old.pop(key)
    c = Character.model_validate(old)
    assert res(c, "Second Wind").remaining == 1 and c.rules_init
    assert c.death_saves.failures == 0 and not c.dead and c.concentration == ""
    # A sheet whose resources were edited by hand isn't refilled once it's been initialized.
    c.resources = []
    assert Character.model_validate(c.dump()).resources == []


def test_rules_sheet_summary_shows_slots_features_and_hit_dice():
    c = wizard()
    c, _ = apply("[[cast Magic Missile]] [[use Arcane Recovery]]", c)
    text = sheet_summary(c)
    assert "Spell slots: 1st 1/2 | Arcane Recovery 0/1 (long rest) | Hit dice 1/1 d6" in text
    c, _ = apply("[[cast Detect Magic]]", c)
    assert "Concentrating on Detect Magic" in sheet_summary(c)
    c.hp = 0
    assert "0 HP and dying" in sheet_summary(c)


def test_rules_level_up_raises_maxima_and_new_slots_arrive_full():
    c = wizard()
    c, _ = apply("[[cast Magic Missile]]", c)
    c, ch = apply("[[level up]]", c)
    assert c.level == 2 and slots(c) == {1: (2, 3)}  # one spent stays spent, the new slot arrives full
    c, ch = apply("[[level up]]", c)
    assert slots(c) == {1: (3, 4), 2: (2, 2)} and "2nd-level" in ch[0]["text"]
    f, _ = apply("[[use Second Wind]] [[level up]]", fighter())
    assert (res(f, "Second Wind").remaining, res(f, "Action Surge").remaining) == (0, 1)


# --- spell slots -----------------------------------------------------------------------------

def test_rules_cantrips_cost_nothing():
    c, ch = apply("[[cast Fire Bolt]] [[cast fire bolt]]", wizard())
    assert all(x["ok"] for x in ch) and slots(c) == {1: (2, 2)}


def test_rules_casting_spends_the_lowest_available_slot():
    c = wizard()
    c.spell_slots.append(rules.SpellSlots(level=2, max=1, remaining=1))
    c, ch = apply("[[cast Magic Missile]]", c)
    assert ch[0]["ok"] and slots(c) == {1: (1, 2), 2: (1, 1)}
    c, _ = apply("[[cast Magic Missile]] [[cast Shield]]", c)
    assert slots(c) == {1: (0, 2), 2: (0, 1)}  # the third cast fell back to the 2nd-level slot


def test_rules_upcasting_names_the_slot_level_in_several_forms():
    c = wizard()
    c.spell_slots += [rules.SpellSlots(level=2, max=3, remaining=3)]
    for tag in ("[[cast Burning Hands at 2nd level]]", "[[cast Burning Hands level 2]]", "[[cast Burning Hands 2nd]]"):
        c, ch = apply(tag, c)
        assert ch[0]["ok"], ch
    assert slots(c) == {1: (2, 2), 2: (0, 3)}


def test_rules_no_slot_left_is_refused_and_nothing_is_spent():
    c = wizard()
    c, _ = apply("[[cast Magic Missile]] [[cast Shield]]", c)
    before = c.model_copy(deep=True)
    c, ch = apply("[[cast Sleep]]", c)
    assert ch[0]["ok"] is False and ch[0]["refused"] is True
    assert "no 1st-level or higher spell slots left" in ch[0]["text"]
    assert c.model_dump() == before.model_dump() and c.concentration == ""
    c, ch = apply("[[cast Burning Hands at 3rd level]]", c)
    assert ch[0]["refused"] and "3rd-level spell slots" in ch[0]["text"]


def test_rules_a_spell_not_on_the_sheet_is_flagged_not_cast():
    c, ch = apply("[[cast Fireball]] [[cast Bless]]", wizard())
    assert [x["ok"] for x in ch] == [False, False] and all(x["refused"] for x in ch)
    assert slots(c) == {1: (2, 2)}


def test_rules_ritual_casting_costs_no_slot_but_only_for_rituals():
    c, ch = apply("[[cast Detect Magic ritual]] [[cast Comprehend Languages as a ritual]] [[cast Magic Missile ritual]]", wizard())
    assert [x["ok"] for x in ch] == [True, True, False]
    assert slots(c) == {1: (2, 2)}


def test_rules_warlock_pact_slots_cast_at_slot_level():
    c = at_level(wizard(), "Warlock", 3)
    c.spells = ["Charm Person (level 1, ): x"]
    c, ch = apply("[[cast Charm Person]]", c)
    assert ch[0]["ok"] and "2nd level" in ch[0]["text"] and slots(c) == {2: (1, 2)}


# --- concentration -----------------------------------------------------------------------------

def test_rules_new_concentration_spell_ends_the_old_one():
    c = wizard()
    c.spells.append("Bless (level 1): x")
    c, ch = apply("[[cast Detect Magic]]", c)
    assert c.concentration == "Detect Magic"
    c, ch = apply("[[cast Bless]]", c)
    assert c.concentration == "Bless" and "Concentration on Detect Magic ends" in ch[0]["text"]
    c, ch = apply("[[cast Magic Missile]]", c)  # not a concentration spell: keeps Bless
    assert c.concentration == "Bless"
    c, ch = apply("[[concentration end]] [[concentration end]]", c)
    assert c.concentration == "" and [x["ok"] for x in ch] == [True, False]


@pytest.mark.parametrize("damage, dc", [(1, 10), (9, 10), (20, 10), (22, 11), (30, 15), (41, 20)])
def test_rules_damage_while_concentrating_queues_a_con_save(damage, dc):
    c = fighter(concentration="Bless", hp=60, max_hp=60)
    c, ch = apply(f"[[damage {damage} fire]]", c)
    assert ch[0]["concentration_save"] == {"dc": dc, "spell": "Bless"}
    assert c.concentration == "Bless"  # only a failed save ends it


def test_rules_no_save_without_concentration_or_damage():
    c, ch = apply("[[damage 5]] [[damage 0]]", fighter())
    assert not any("concentration_save" in x for x in ch)


def test_rules_temp_hp_absorbing_the_damage_still_means_a_save():
    c = fighter(concentration="Bless", temp_hp=10)
    c, ch = apply("[[damage 8]]", c)
    assert c.hp == 12 and ch[0]["concentration_save"]["dc"] == 10


def test_rules_dropping_to_zero_ends_concentration_with_no_save():
    c = fighter(concentration="Bless")
    c, ch = apply("[[damage 12]]", c)
    assert c.concentration == "" and "concentration_save" not in ch[0]
    assert "Concentration on Bless ends" in ch[0]["text"]


# --- hit points, death -------------------------------------------------------------------------

def test_rules_zero_hp_makes_the_hero_unconscious_and_dying():
    c = fighter()
    c.death_saves.failures = 2  # leftovers from earlier
    c, ch = apply("[[damage 14 slashing]]", c)
    assert (c.hp, c.stable, c.dead) == (0, False, False)
    assert "Unconscious" in c.conditions and c.death_saves.failures == 0 and "unconscious" in ch[0]["text"]


def test_rules_massive_damage_kills_outright():
    c, ch = apply("[[damage 24]]", fighter())  # 12 to reach 0, 12 left over = max HP
    assert c.dead and "Massive damage" in ch[0]["text"]
    c, ch = apply("[[damage 23]]", fighter())  # one short
    assert not c.dead and c.hp == 0


def test_rules_damage_at_zero_hp_is_a_failed_death_save():
    c, _ = apply("[[damage 12]]", fighter())
    c, ch = apply("[[damage 3]]", c)
    assert c.death_saves.failures == 1 and not c.dead
    c, ch = apply("[[damage 3 slashing crit]]", c)
    assert c.death_saves.failures == 3 and c.dead and "Dead" in ch[0]["text"]


def test_rules_critical_damage_at_zero_hp_is_two_failures():
    c, _ = apply("[[damage 12]]", fighter())
    c, ch = apply("[[damage 4 critical]]", c)
    assert c.death_saves.failures == 2 and ch[0]["text"].startswith("-4 HP")


def test_rules_damage_equal_to_max_hp_at_zero_is_instant_death():
    c, _ = apply("[[damage 12]]", fighter())
    c, _ = apply("[[damage 12]]", c)
    assert c.dead


def test_rules_damage_breaks_stability():
    c, _ = apply("[[damage 12]]", fighter())
    c.stable = True
    c, _ = apply("[[damage 2]]", c)
    assert not c.stable and c.death_saves.failures == 1


def test_rules_healing_at_zero_hp_brings_the_hero_back():
    c, _ = apply("[[damage 12]]", fighter())
    c.death_saves.successes, c.death_saves.failures, c.stable = 1, 2, True
    c, ch = apply("[[heal 4]]", c)
    assert c.hp == 4 and "Unconscious" not in c.conditions and not c.stable
    assert (c.death_saves.successes, c.death_saves.failures) == (0, 0) and "conscious again" in ch[0]["text"]


def test_rules_the_dead_cannot_be_healed_by_a_tag():
    c, _ = apply("[[damage 30]]", fighter())
    c, ch = apply("[[heal 10]]", c)
    assert c.hp == 0 and c.dead and ch[0]["ok"] is False and ch[0]["refused"]


# --- limited-use features ------------------------------------------------------------------------

def test_rules_using_a_feature_spends_it_and_a_second_use_is_refused():
    c, ch = apply("[[use Second Wind]]", fighter())
    assert ch[0]["ok"] and res(c, "Second Wind").remaining == 0
    c, ch = apply("[[use Second Wind]]", c)
    assert ch[0]["ok"] is False and ch[0]["refused"] and "only 0 uses left" in ch[0]["text"]
    assert res(c, "Second Wind").remaining == 0


def test_rules_pool_features_spend_points():
    c = at_level(fighter(), "Paladin", 2)
    c, ch = apply("[[use Lay on Hands 4]]", c)
    assert res(c, "Lay on Hands").remaining == 6 and "4 points" in ch[0]["text"]
    c, ch = apply("[[use Lay on Hands 7]]", c)
    assert ch[0]["refused"] and res(c, "Lay on Hands").remaining == 6
    c, ch = apply("[[use Lay on Hands]]", c)  # no amount: not guessed
    assert ch[0]["ok"] is False and res(c, "Lay on Hands").remaining == 6


def test_rules_features_the_sheet_lacks_are_refused():
    c, ch = apply("[[use Rage]] [[use Wild Shape]]", fighter())
    assert [x["ok"] for x in ch] == [False, False] and all(x["refused"] for x in ch)


def test_rules_multi_use_features_count_down():
    c = at_level(fighter(), "Barbarian", 1)
    c, ch = apply("[[use Rage]] [[use Rage]] [[use Rage]]", c)
    assert [x["ok"] for x in ch] == [True, True, False] and res(c, "Rage").remaining == 0


# --- rests ----------------------------------------------------------------------------------------

def spent_up(c):
    c.hp, c.hit_dice_spent = 3, 1
    for r in c.resources:
        r.remaining = 0
    for s in c.spell_slots:
        s.remaining = 0
    return c


def test_rules_short_rest_refills_short_features_only():
    c = at_level(fighter(), "Fighter", 2)
    c = spent_up(c)
    c.resources.append(rules.Resource(name="Rage", max=2, remaining=0, recharge="long"))
    c.concentration = "Bless"
    c, ch = apply("[[rest short]]", c)
    assert res(c, "Second Wind").remaining == 1 and res(c, "Action Surge").remaining == 1
    assert res(c, "Rage").remaining == 0
    assert c.hp == 3 and c.hit_dice_spent == 1  # hit dice are spent by the player, not the rest
    assert c.concentration == ""


def test_rules_short_rest_refills_warlock_pact_slots_but_not_a_wizards():
    lock = spent_up(at_level(wizard(), "Warlock", 5))
    lock, _ = apply("[[rest short]]", lock)
    assert slots(lock) == {3: (2, 2)}
    wiz = spent_up(wizard())
    wiz, _ = apply("[[rest short]]", wiz)
    assert slots(wiz) == {1: (0, 2)}


def test_rules_long_rest_restores_everything_per_5e():
    c = spent_up(at_level(fighter(), "Wizard", 4))
    c.hit_dice_spent, c.temp_hp, c.exhaustion, c.concentration = 4, 5, 2, "Bless"
    c, ch = apply("[[rest long]]", c)
    assert c.hp == c.max_hp and c.temp_hp == 0
    assert c.hit_dice_spent == 2  # regains half of 4 total dice
    assert all(s.remaining == s.max for s in c.spell_slots) and all(r.remaining == r.max for r in c.resources)
    assert c.exhaustion == 1 and c.concentration == ""


def test_rules_long_rest_regains_at_least_one_hit_die():
    c = fighter(hit_dice_spent=1, hp=5)
    c, _ = apply("[[rest long]]", c)
    assert c.hit_dice_spent == 0 and c.hp == c.max_hp


def test_rules_long_rest_resets_death_saves_and_needs_a_hit_point():
    down, _ = apply("[[damage 12]]", fighter())
    down, ch = apply("[[rest long]]", down)
    assert ch[0]["ok"] is False and ch[0]["refused"] and down.hp == 0
    c = fighter(hp=4)
    c.death_saves.successes = 2
    c, _ = apply("[[rest long]]", c)
    assert c.death_saves.successes == 0


def test_rules_spending_hit_dice_heals_and_runs_out():
    c = at_level(fighter(), "Fighter", 2, constitution=14)  # CON +2, d10
    c.max_hp, c.hp = 30, 5
    ok, text, healed = rules.spend_hit_die(c, Scripted(7))
    assert (ok, healed, c.hp, c.hit_dice_spent) == (True, 9, 14, 1)
    ok, text, healed = rules.spend_hit_die(c, Scripted(3))
    assert (ok, healed, c.hp, c.hit_dice_spent) == (True, 5, 19, 2)
    ok, text, _ = rules.spend_hit_die(c, Scripted())
    assert not ok and "No hit dice" in text


def test_rules_hit_die_minimum_zero_and_refusals():
    c = fighter(hp=5, abilities={**fighter().abilities, "constitution": 3})  # CON -4
    ok, text, healed = rules.spend_hit_die(c, Scripted(2))
    assert ok and healed == 0 and c.hp == 5 and c.hit_dice_spent == 1
    assert rules.spend_hit_die(c, Scripted())[0] is False  # none left
    assert rules.spend_hit_die(fighter(), Scripted())[0] is False  # full HP
    assert rules.spend_hit_die(fighter(hp=0), Scripted())[0] is False  # unconscious


def test_rules_sheet_actions_record_a_message_and_refusals_record_nothing(tmp_path):
    from app import db
    from app.content import load_template
    db.init(tmp_path / "t.sqlite3")
    camp = db.create_campaign(load_template("briarhollow"))
    camp["character"]["hp"] = 6
    db.update_campaign(camp["id"], {"character": camp["character"]})
    camp = db.get_campaign(camp["id"])
    out = engine.sheet_action(camp, "spend_hit_die", rng=Scripted(5))
    assert out["ok"] and out["character"]["hp"] == 12 and out["character"]["hit_dice_spent"] == 1
    msgs = db.list_messages(camp["id"])
    assert len(msgs) == 1 and msgs[0]["role"] == "roll" and "hit die" in msgs[0]["content"]
    out = engine.sheet_action(db.get_campaign(camp["id"]), "spend_hit_die")
    assert out["ok"] is False and len(db.list_messages(camp["id"])) == 1
    # Rewinding the message undoes the sheet change.
    engine.rewind(camp["id"], msgs[0]["id"])
    assert db.get_campaign(camp["id"])["character"]["hp"] == 6
