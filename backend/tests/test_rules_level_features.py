"""Rules suite: level-up features the app owns. Extra Attack (one attack request per attack of the Attack
action), Reckless Attack (advantage on melee Strength attacks, refused when it can't apply), a monk's Ki options
(Flurry of Blows spends 1 ki and adds two unarmed strikes; Patient Defense, Step of the Wind), and XP awards
(a `[[level up]]` after a levelling `[[xp]]` is ignored). The model is faked: the referee's answer is scripted."""

import json

import pytest

from app import db, engine, referee, rolls, rules, state
from app.character import Attack, Character

from .rules_support import Scripted, at_level, fighter
from .test_rules_declared import referee_says, sheet_lines, table  # noqa: F401
from .test_rules_engine import client, game, hero, last_dm, run, set_hero  # noqa: F401


def attack_tags(msg) -> list[str]:
    return [r["raw"] for r in msg["data"]["requests"] if r["kind"] == "attack"]


def swing(mp, **extra):
    referee_says(mp, kind="attack", weapon="Longsword", opponent="Goblin", creature="Goblin", reason="Attack the goblin", **extra)


def monk(level=2, **abilities) -> Character:
    c = at_level(fighter(), "Monk", level, dexterity=16, strength=10, **abilities)
    c.attacks = [Attack(name="Shortsword", to_hit=5, damage="1d6+3", damage_type="piercing", notes="finesse, light"),
                 Attack(name="Unarmed strike", to_hit=5, damage="1d4+3", damage_type="bludgeoning", notes="martial arts")]
    rules.ensure_resources(c)
    return c


def barbarian(level=2) -> Character:
    c = at_level(fighter(), "Barbarian", level, strength=17)
    return c


# --- the rule tables -------------------------------------------------------------------------------------

@pytest.mark.parametrize("cls,level,expected", [
    ("Fighter", 4, 1), ("Fighter", 5, 2), ("Fighter", 10, 2), ("Fighter", 11, 3), ("Fighter", 19, 3), ("Fighter", 20, 4),
    ("Barbarian", 4, 1), ("Barbarian", 5, 2), ("Monk", 5, 2), ("Paladin", 5, 2), ("Ranger", 5, 2), ("Ranger", 4, 1),
    ("Wizard", 20, 1), ("Rogue", 12, 1), ("Cleric", 9, 1),
])
def test_rules_extra_attack_counts_by_class_and_level(cls, level, expected):
    assert rules.attacks_per_action(at_level(fighter(), cls, level)) == expected


def test_rules_a_sheet_with_an_extra_attack_feature_gets_two_attacks():
    c = at_level(fighter(), "Bard", 6)
    c.features.append("Extra Attack: you can attack twice when you take the Attack action")
    assert rules.attacks_per_action(c) == 2


# --- Extra Attack ----------------------------------------------------------------------------------------

def test_rules_extra_attack_posts_one_attack_request_per_attack(table):
    cid, replies, sent, mp = table
    set_hero(cid, at_level(fighter(), "Fighter", 5))
    swing(mp)
    run(engine.player_turn(cid, "I take the Attack action against the goblin."))
    msg = last_dm(cid)
    assert attack_tags(msg) == ["[[attack Longsword vs Goblin]]"] * 2
    assert msg["content"].count("[[spawn") == 1  # the target goes on the tracker once


def test_rules_extra_attack_three_attacks_for_a_level_11_fighter(table):
    cid, replies, sent, mp = table
    set_hero(cid, at_level(fighter(), "Fighter", 11))
    swing(mp)
    run(engine.player_turn(cid, "I attack the goblin."))
    assert len(attack_tags(last_dm(cid))) == 3


def test_rules_a_level_4_fighter_still_gets_one_attack(table):
    cid, replies, sent, mp = table
    set_hero(cid, at_level(fighter(), "Fighter", 4))
    swing(mp)
    run(engine.player_turn(cid, "I attack the goblin."))
    assert len(attack_tags(last_dm(cid))) == 1


def test_rules_a_single_attack_that_is_not_the_attack_action_stays_single(table):
    cid, replies, sent, mp = table
    set_hero(cid, at_level(fighter(), "Fighter", 5))
    swing(mp, single_attack=True)  # an opportunity attack is one attack, not the Attack action
    run(engine.player_turn(cid, "As the goblin runs, I make an opportunity attack."))
    assert len(attack_tags(last_dm(cid))) == 1


def test_rules_the_dm_waits_until_every_attack_of_the_batch_is_rolled(table):
    cid, replies, sent, mp = table
    set_hero(cid, at_level(fighter(), "Fighter", 5))
    swing(mp)
    run(engine.player_turn(cid, "I attack the goblin."))
    msg = last_dm(cid)
    fight = db.get_campaign(cid)["combat"]
    for foe in fight["combatants"]:
        foe["hp"] = foe["max_hp"] = 200  # the first hit can't drop it
    db.add_snapshot("encounters", cid, msg["id"], json.dumps(fight))
    replies.append("The goblin staggers. What do you do?")
    first = run(engine.player_turn(cid, None, {"message_id": msg["id"], "index": 0}))
    assert replies, "the DM narrated before the second attack was rolled"
    assert not [e for e in first if e["type"] == "token"]
    run(engine.player_turn(cid, None, {"message_id": msg["id"], "index": 1}))
    assert not replies  # now the DM answered
    assert all(r.get("resolved") for r in db.get_message(msg["id"])["data"]["requests"])



def test_rules_the_rest_of_the_batch_is_skipped_when_the_foe_drops(table):
    cid, replies, sent, mp = table
    set_hero(cid, at_level(fighter(), "Fighter", 5))
    swing(mp)
    run(engine.player_turn(cid, "I attack the goblin."))
    msg = last_dm(cid)
    assert db.get_campaign(cid)["combat"]["combatants"], "the referee put the goblin on the tracker"
    mp.setattr(rolls, "resolve_player", lambda req, c, rng=None: {
        "kind": "attack", "label": "Longsword attack", "summary": "Longsword hits for 12", "damage": {"total": 12}})
    replies.append("The goblin falls. What next?")
    run(engine.player_turn(cid, None, {"message_id": msg["id"], "index": 0}))
    assert not replies, "the DM answered: no second attack against a downed goblin"
    second = db.get_message(msg["id"])["data"]["requests"][1]
    assert second.get("skipped") and second.get("resolved")
    engine.rewind(cid, second["resolved"])  # rewinding the hit offers both attacks again
    assert not any(r.get("resolved") or r.get("skipped") for r in db.get_message(msg["id"])["data"]["requests"])


# --- Reckless Attack -------------------------------------------------------------------------------------

def test_rules_reckless_attack_gives_the_strength_melee_attack_advantage(table):
    cid, replies, sent, mp = table
    set_hero(cid, barbarian(2))
    swing(mp, reckless_attack=True)
    run(engine.player_turn(cid, "I use Reckless Attack and chop at the goblin with my longsword."))
    assert attack_tags(last_dm(cid)) == ["[[attack Longsword vs Goblin adv]]"]
    (line,) = sheet_lines(cid)
    assert line["data"]["changes"][0]["ok"] and "Reckless" in line["content"]
    assert "advantage" in line["data"]["summary"] and "against" in line["data"]["summary"]  # the DM is told enemies get it too
    req = rolls.RollRequest.from_dict(last_dm(cid)["data"]["requests"][0])
    assert rolls.resolve_player(req, hero(cid), Scripted(3, 17, 4))["mode"] == "advantage"


def test_rules_reckless_attack_and_situational_disadvantage_cancel(table):
    cid, replies, sent, mp = table
    set_hero(cid, barbarian(2))
    swing(mp, reckless_attack=True, attack_disadvantage=True)
    run(engine.player_turn(cid, "Reckless Attack, throwing myself at the goblin."))
    (tag,) = attack_tags(last_dm(cid))
    assert tag.endswith("adv dis]]")
    req = rolls.parse_tags(tag)[0]
    assert rolls.resolve_player(req, hero(cid), Scripted(15, 3, 4))["mode"] == "normal"


def test_rules_reckless_attack_is_refused_without_the_feature(table):
    cid, replies, sent, mp = table
    set_hero(cid, at_level(fighter(), "Fighter", 2))
    swing(mp, reckless_attack=True)
    run(engine.player_turn(cid, "I use Reckless Attack on the goblin."))
    assert attack_tags(last_dm(cid)) == ["[[attack Longsword vs Goblin]]"]
    assert sheet_lines(cid)[0]["data"]["changes"][0]["refused"]
    assert "doesn't have Reckless Attack" in sheet_lines(cid)[0]["data"]["summary"]


def test_rules_reckless_attack_is_refused_for_a_barbarian_of_level_1(table):
    cid, replies, sent, mp = table
    set_hero(cid, barbarian(1))
    swing(mp, reckless_attack=True)
    run(engine.player_turn(cid, "I use Reckless Attack on the goblin."))
    assert attack_tags(last_dm(cid)) == ["[[attack Longsword vs Goblin]]"]


def test_rules_reckless_attack_does_not_help_a_bow():
    c = barbarian(2)
    c.attacks.append(Attack(name="Longbow", to_hit=3, damage="1d8+1", damage_type="piercing", notes="ammunition, range 150/600"))
    assert rules.reckless_applies(c, "Longsword") and not rules.reckless_applies(c, "Longbow")
    # The weapon is matched the way the roll matches it: "bow" is the Longbow, "sword" the Longsword.
    assert not rules.reckless_applies(c, "bow") and rules.reckless_applies(c, "sword")
    assert rules.reckless_applies(c, "unarmed strike")
    assert rules.has_reckless_attack(c) and not rules.has_reckless_attack(at_level(fighter(), "Barbarian", 1))


def test_rules_reckless_extra_attacks_all_have_advantage(table):
    cid, replies, sent, mp = table
    set_hero(cid, barbarian(5))
    swing(mp, reckless_attack=True)
    run(engine.player_turn(cid, "Reckless Attack on the goblin."))
    assert attack_tags(last_dm(cid)) == ["[[attack Longsword vs Goblin adv]]"] * 2


# --- Monk Ki options -------------------------------------------------------------------------------------

def ki(cid) -> int:
    return next(r for r in hero(cid).resources if r.name == "Ki").remaining


def test_rules_flurry_of_blows_spends_one_ki_and_requests_two_unarmed_strikes(table):
    cid, replies, sent, mp = table
    set_hero(cid, monk(2))
    referee_says(mp, kind="attack", weapon="Shortsword", opponent="Goblin", creature="Goblin", feature="Flurry of Blows",
                 reason="Attack, then flurry")
    run(engine.player_turn(cid, "I attack with my shortsword, then spend a ki point for Flurry of Blows."))
    assert ki(cid) == 1
    assert attack_tags(last_dm(cid)) == ["[[attack Shortsword vs Goblin]]", "[[attack Unarmed strike vs Goblin]]",
                                         "[[attack Unarmed strike vs Goblin]]"]
    assert "Flurry of Blows" in sheet_lines(cid)[0]["content"]


def test_rules_flurry_of_blows_with_no_ki_is_refused_and_no_strikes_are_added(table):
    cid, replies, sent, mp = table
    c = monk(2)
    next(r for r in c.resources if r.name == "Ki").remaining = 0
    set_hero(cid, c)
    referee_says(mp, kind="attack", weapon="Shortsword", opponent="Goblin", creature="Goblin", feature="Flurry of Blows", reason="x")
    run(engine.player_turn(cid, "I attack, then Flurry of Blows."))
    assert ki(cid) == 0
    assert attack_tags(last_dm(cid)) == ["[[attack Shortsword vs Goblin]]"]
    assert sheet_lines(cid)[0]["data"]["changes"][0]["refused"]
    assert "The app refused Flurry of Blows" in sheet_lines(cid)[0]["data"]["summary"]


def test_rules_flurry_of_blows_needs_an_attack(table):
    cid, replies, sent, mp = table
    set_hero(cid, monk(2))
    referee_says(mp, feature="Flurry of Blows")
    replies.append("You flex your fingers. What do you do?")
    run(engine.player_turn(cid, "I use Flurry of Blows."))
    assert ki(cid) == 2  # nothing was spent


def test_rules_a_monk_below_level_2_has_no_ki_to_flurry_with(table):
    cid, replies, sent, mp = table
    set_hero(cid, monk(1))
    referee_says(mp, kind="attack", weapon="Unarmed strike", opponent="Goblin", creature="Goblin", feature="Flurry of Blows", reason="x")
    run(engine.player_turn(cid, "Flurry of Blows!"))
    assert attack_tags(last_dm(cid)) == ["[[attack Unarmed strike vs Goblin]]"]
    assert sheet_lines(cid)[0]["data"]["changes"][0]["refused"]


def test_rules_flurry_and_extra_attack_stack_for_a_level_5_monk(table):
    cid, replies, sent, mp = table
    set_hero(cid, monk(5))
    referee_says(mp, kind="attack", weapon="Shortsword", opponent="Goblin", creature="Goblin", feature="Flurry of Blows", reason="x")
    run(engine.player_turn(cid, "I attack and then use Flurry of Blows."))
    assert len(attack_tags(last_dm(cid))) == 4  # two attacks of the Attack action, two Flurry strikes
    assert ki(cid) == 4


@pytest.mark.parametrize("option", ["Patient Defense", "Step of the Wind"])
def test_rules_other_ki_options_spend_one_ki(table, option):
    cid, replies, sent, mp = table
    set_hero(cid, monk(3))
    referee_says(mp, feature=option)
    replies.append("Done. What do you do?")
    run(engine.player_turn(cid, f"I spend a ki point on {option}."))
    assert ki(cid) == 2
    assert option in sheet_lines(cid)[0]["content"]


def test_rules_the_dms_own_use_tag_for_a_declared_ki_option_is_ignored(table):
    cid, replies, sent, mp = table
    set_hero(cid, monk(3))
    referee_says(mp, feature="Patient Defense")
    replies.append("You sink into a guarded stance. [[use Ki]] What do you do?")
    run(engine.player_turn(cid, "Patient Defense."))
    assert ki(cid) == 2  # spent once


# --- XP awards -------------------------------------------------------------------------------------------

def hero_at_xp(level, xp):
    c = at_level(fighter(), "Fighter", level)
    c.xp = xp
    return c


def test_rules_xp_is_an_amount_gained_and_levels_the_hero_at_the_threshold():
    c, changes = state.apply_tags("[[xp 50]]", hero_at_xp(3, 2680))
    assert (c.xp, c.level) == (2730, 4)
    assert changes[0]["ok"]


def test_rules_a_level_up_tag_after_a_levelling_xp_tag_is_ignored():
    c, changes = state.apply_tags("The fight earned 50 XP. [[xp 50]] You reach level 4. [[level up]]", hero_at_xp(3, 2680))
    assert (c.xp, c.level) == (2730, 4)  # not level 5 with 6,500 XP
    assert [ch.get("duplicate", False) for ch in changes] == [False, True]


def test_rules_a_level_up_tag_after_xp_that_did_not_level_is_a_milestone():
    c, changes = state.apply_tags("[[xp 50]] [[level up]]", hero_at_xp(3, 2000))
    assert c.level == 4 and all(ch["ok"] for ch in changes)


def test_rules_a_bare_level_up_tag_still_levels_the_hero():
    c, changes = state.apply_tags("[[level up]]", hero_at_xp(3, 2000))
    assert c.level == 4 and changes[0]["ok"]


def test_rules_the_dm_is_told_when_its_level_up_tag_was_ignored(table):
    cid, replies, sent, mp = table
    set_hero(cid, hero_at_xp(3, 2680))
    replies.append("A good fight. [[xp 50]] You reach level 4! [[level up]] What do you do?")
    run(engine.player_turn(cid, "I count the experience."))
    assert hero(cid).level == 4
    assert any("ignored your [[level up]]" in n for n in reply_corrections(cid))


def reply_corrections(cid):
    return [m for m in db.list_messages(cid) if m["role"] == "dm"][-1]["data"].get("corrections", [])


@pytest.mark.parametrize("text", ["[[xp 300]] [[level up]]", "[[level up]] [[xp 300]]"])
def test_rules_xp_and_level_up_in_either_order_give_one_level_and_the_awarded_xp(text):
    c, _ = state.apply_tags(text, at_level(fighter(), "Fighter", 1))
    assert (c.level, c.xp) == (2, 300)


@pytest.mark.parametrize("text", ["[[xp 700]] [[level up]]", "[[level up]] [[xp 700]]"])
def test_rules_xp_enough_for_two_levels_gives_two_in_either_order(text):
    hero = at_level(fighter(), "Fighter", 1)
    hero.xp = 250
    c, _ = state.apply_tags(text, hero)
    assert (c.level, c.xp) == (3, 950)


# --- final review fixes ----------------------------------------------------------------------------------

def test_rules_a_spell_attack_is_one_attack_even_with_extra_attack():
    c = at_level(fighter(), "Fighter", 5)
    assert referee.plan_attacks({"kind": "attack", "weapon": "Fire Bolt"}, c)["count"] == 1
    assert referee.plan_attacks({"kind": "attack", "weapon": "Longsword", "spell": "Shocking Grasp"}, c)["count"] == 1
    assert referee.plan_attacks({"kind": "attack", "weapon": "Longsword"}, c)["count"] == 2


def test_rules_fiend_resources_only_for_the_fiend():
    from app import progression
    fiend = at_level(fighter(), "Warlock", 6, charisma=16)
    fiend.subclass = progression.subclass_for("Warlock")
    other = at_level(fighter(), "Warlock", 6, charisma=16)
    other.subclass = "The Archfey"
    assert "Dark One's Own Luck" in [r["name"] for r in rules.class_resources(fiend)]
    assert "Dark One's Own Luck" not in [r["name"] for r in rules.class_resources(other)]
    assert "Mystic Arcanum (6th level)" not in [r["name"] for r in rules.class_resources(other)]  # level 11, not 6


def test_rules_a_dm_level_up_the_engine_refuses_keeps_the_rest_of_the_reply(monkeypatch):
    from app import levelup

    def refuse(*a, **k):
        raise levelup.LevelUpError("this sheet can't level up")
    monkeypatch.setattr(levelup, "apply", refuse)
    c, changes = state.apply_tags("[[xp 500]] [[gold +10]]", at_level(fighter(), "Fighter", 1))
    assert c.level == 1 and c.xp == 500 and c.gold == fighter().gold + 10
    c, changes = state.apply_tags("[[level up]]", at_level(fighter(), "Fighter", 1))
    assert c.level == 1 and c.xp == 0 and changes[0]["ok"] is False and "refused" in changes[0]["text"]
