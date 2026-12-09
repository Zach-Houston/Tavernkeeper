"""Distances for movement, reach and ranged attacks come from the grid, not from the model.

With a map the app moves the hero (the referee only reports where), closes the distance for a melee attack
(or refuses it), measures ranged attacks against the weapon's range, and does the same for a monster's attack roll
on the hero. With no map nothing changes. The model is faked: the referee's answer and the DM's replies are scripted."""

import json
import types

import pytest

from app import combat, content, db, dice, declared, distances, engine, maps, maptags, referee, rolls
from app.character import Attack

from .rules_support import Scripted, fighter, wizard
from .test_map_layout import tavern
from .test_rules_declared import referee_says  # noqa: F401
from .test_rules_engine import game, hero, run, set_hero  # noqa: F401


# --- a map and a fight --------------------------------------------------------------------------

def hall(*foes, hero_at=(2, 5), width=30, extra=None) -> dict:
    """One open 30x12 room. foes: (name, x, y)."""
    tokens = [{"id": "rowan", "name": "Rowan", "kind": "hero", "x": hero_at[0], "y": hero_at[1], "size": 1, "combatant": ""}]
    for name, x, y in foes:
        tokens.append({"id": maps.slug(name), "name": name, "kind": "monster", "x": x, "y": y, "size": 1, "combatant": name})
    layout = {"version": 1, "name": "The hall", "areas": [{"id": "hall", "name": "Hall", "x": 0, "y": 0, "w": width, "h": 12, "note": ""}],
              "exits": [], "features": [], "tokens": tokens}
    layout.update(extra or {})
    assert maps.validate(layout) == []
    return layout


def stage(cid, layout, foes=(), char=None, fighting=True):
    """The hero, a combat tracker with these foes (name, bestiary id) and the layout."""
    set_hero(cid, char or fighter(hp=60, max_hp=60))
    known = content.monsters()
    fight = {"active": True, "hero_init": 12, "combatants": [
        {"name": n, "base": known[m]["name"], "monster": m, "hp": known[m]["hp"], "max_hp": known[m]["hp"],
         "ac": known[m]["ac"], "init": 9} for n, m in foes]} if fighting else None
    db.update_campaign(cid, {"monsters": sorted({m for _, m in foes})})
    db.add_snapshot("encounters", cid, 0, json.dumps(fight))  # null: no fight
    db.add_snapshot("layouts", cid, 0, maps.dumps(layout))


def where(cid, name="Rowan"):
    t = maps.token(db.get_campaign(cid)["layout"], name)
    return t["x"], t["y"]


def ft(cid, a="Rowan", b="Goblin 1") -> int:
    layout = db.get_campaign(cid)["layout"]
    return maps.distance_ft(maps.token(layout, a), maps.token(layout, b))


def hit(cid, weapon="Longsword", foe="Goblin 1", faces=(15, 4), suffix=""):
    """The hero's attack request on `foe`, rolled with scripted dice. Returns the roll message."""
    text = f"Strike. [[attack {weapon} vs {foe}{suffix}]]"
    msg = db.add_message(cid, "dm", text, {"requests": referee.pending_requests(text), "referee": {}})
    return engine.resolve_pending(db.get_campaign(cid), msg["id"], 0, Scripted(*faces))


def sheet_texts(cid):
    return [m["content"] for m in db.list_messages(cid) if m["role"] == "roll" and m["data"].get("kind") == "sheet"]


def ranged_hero(name, notes, to_hit=5, damage="1d8+3"):
    c = fighter(hp=60, max_hp=60)
    c.attacks = [Attack(name=name, to_hit=to_hit, damage=damage, damage_type="piercing", notes=notes)]
    return c


@pytest.fixture(autouse=True)
def _patcher(monkeypatch):
    PATCH["m"] = monkeypatch


PATCH: dict = {}


def monster_turn(cid, replies, reply, faces=()):
    """One DM reply with the dice scripted; returns the DM's roll messages."""
    monkeypatch = PATCH["m"]
    db.add_message(cid, "player", "I hold my ground.")
    scripted = Scripted(*faces)
    monkeypatch.setattr(dice, "random", types.SimpleNamespace(SystemRandom=lambda: scripted))
    replies += [reply, "It lands. What do you do?"]
    run(engine.run_dm(cid))
    return [m for m in db.list_messages(cid) if m["role"] == "roll" and m["data"].get("by") == "dm"]


@pytest.fixture
def table(game, monkeypatch):
    cid, replies, sent = game
    db.update_settings({"auto_checks": True, "agency_check": False})
    return cid, replies, monkeypatch


def say_move(mp, move_to, dash=False, **fields):
    referee_says(mp, move_to=move_to, dash=dash, **fields)


# --- the hero's movement is the app's ------------------------------------------------------------

def test_map_hero_moves_within_speed(table):
    cid, replies, mp = table
    stage(cid, hall(), fighting=True)
    say_move(mp, "7,5")
    replies.append("You cross the room.")
    events = run(engine.player_turn(cid, "I walk across the room."))
    assert where(cid) == (7, 5)
    assert "Rowan moved 25 ft to 7,5" in sheet_texts(cid)[0]
    chips = [c["text"] for e in events if e["type"] == "message" for c in e["message"]["data"].get("changes", [])]
    assert "Rowan moved 25 ft to 7,5" in chips
    assert any(e["type"] == "map" for e in events)  # the UI is told


def test_map_hero_move_beyond_speed_stops_where_it_runs_out_and_says_so(table):
    cid, replies, mp = table
    stage(cid, hall())
    say_move(mp, "12,5")
    replies.append("You run.")
    run(engine.player_turn(cid, "I run to the far wall."))
    assert where(cid) == (8, 5)  # 30 ft of speed
    text = sheet_texts(cid)[0]
    assert "stopped" in text and "did not reach" in text and "speed 30 ft" in text


def test_map_dash_doubles_the_distance(table):
    cid, replies, mp = table
    stage(cid, hall())
    say_move(mp, "14,5", dash=True)
    replies.append("You sprint.")
    run(engine.player_turn(cid, "I dash across the room."))
    assert where(cid) == (14, 5) and "moved 60 ft" in sheet_texts(cid)[0]


def test_map_no_distance_limit_out_of_combat(table):
    cid, replies, mp = table
    stage(cid, hall(), fighting=False)
    say_move(mp, "20,5")
    replies.append("You walk.")
    run(engine.player_turn(cid, "I walk to the far side."))
    assert where(cid) == (20, 5) and "moved 90 ft" in sheet_texts(cid)[0]


def test_map_hero_move_to_a_token_a_feature_or_an_exit_stops_next_to_it(table):
    cid, replies, mp = table
    layout = tavern()
    layout["tokens"] = layout["tokens"][:1]
    stage(cid, layout, fighting=False)
    say_move(mp, "Bar counter")
    replies.append("You step to the bar.")
    run(engine.player_turn(cid, "I step up to the bar."))
    x, y = where(cid)
    assert max(abs(x - 8), abs(y - 1)) <= 1 or max(abs(x - 10), abs(y - 1)) <= 1


def test_map_blocked_move_is_refused_with_the_reason(table):
    cid, replies, mp = table
    layout = tavern()
    layout["tokens"] = layout["tokens"][:1]
    layout["exits"][1]["state"] = "closed"
    stage(cid, layout, fighting=False)
    say_move(mp, "15,3")
    replies.append("The door is shut.")
    run(engine.player_turn(cid, "I walk into the kitchen."))
    assert where(cid) == (3, 4)
    text = sheet_texts(cid)[0]
    assert "did not move" in text and "closed" in text and "Don't narrate" in text


def test_map_speed_already_used_this_turn_is_not_given_twice(table):
    cid, replies, mp = table
    stage(cid, hall())
    db.add_message(cid, "player", "I move.")
    assert engine.apply_hero_move(cid, "6,5")  # 20 ft
    assert engine.apply_hero_move(cid, "14,5")  # only 10 ft left
    assert where(cid) == (8, 5)
    assert "only 10 ft of movement was left" in sheet_texts(cid)[1]
    assert engine.apply_hero_move(cid, "14,5") and "no movement left" in sheet_texts(cid)[-1]
    assert where(cid) == (8, 5)


def test_map_plain_wording_moves_the_hero_when_the_referee_misses_it(table):
    cid, replies, mp = table
    layout = tavern()
    layout["tokens"] = layout["tokens"][:1]
    stage(cid, layout, fighting=False)
    referee_says(mp)  # the referee reports nothing
    replies.append("You walk.")
    run(engine.player_turn(cid, "I walk to the bar counter and order a drink."))
    assert where(cid) != (3, 4)
    referee_says(mp)
    replies.append("Fine.")
    before = where(cid)
    run(engine.player_turn(cid, "I walk to the moon."))  # nothing by that name: no move, no noise
    assert where(cid) == before and len(sheet_texts(cid)) == 1


def test_map_wants_move_reads_plain_wording_and_ignores_ooc():
    assert declared.wants_move("I walk to the bar counter and order.") == ("bar counter", False)
    assert declared.wants_move("I dash over to Goblin 2!") == ("Goblin 2", True)
    assert declared.wants_move("I move to 4,3.") == ("4,3", False)
    assert declared.wants_move("I approach the goblin.") == ("goblin", False)
    assert declared.wants_move("(can I walk to the door?)") is None
    assert declared.wants_move("I look around.") is None


def test_map_referee_move_fields_are_read_and_default_to_nothing():
    assert referee.parse_declared('{"move_to": "Front door", "dash": true}') == {"move_to": "Front door", "dash": True}
    assert referee.parse_declared('{"move_to": "", "dash": true}') == {}
    assert {"move_to", "dash"} <= set(referee.SCHEMA["properties"]) and {"move_to", "dash"} <= set(referee.SCHEMA["required"])


def test_map_with_no_map_a_reported_move_changes_nothing(table):
    cid, replies, mp = table
    set_hero(cid, fighter(hp=60, max_hp=60))
    say_move(mp, "7,5")
    replies.append("You walk.")
    run(engine.player_turn(cid, "I walk to the door."))
    assert sheet_texts(cid) == [] and db.get_campaign(cid)["layout"] == maps.empty()


# --- melee reach ---------------------------------------------------------------------------------

def test_map_melee_in_reach_is_rolled_as_usual(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 3, 5)), [("Goblin 1", "goblin")])
    roll = hit(cid)
    assert roll["data"]["roll"] and "distance_note" not in roll["data"]
    assert where(cid) == (2, 5) and sheet_texts(cid) == []


def test_map_melee_beyond_reach_closes_the_distance_first(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 6, 5)), [("Goblin 1", "goblin")])  # 20 ft
    roll = hit(cid)
    assert roll["data"]["roll"] and ft(cid) == 5
    assert "moved 15 ft next to Goblin 1" in sheet_texts(cid)[0]
    assert "20 ft away" in roll["content"] or "20 ft" in sheet_texts(cid)[0]


def test_map_melee_too_far_for_the_speed_is_refused_before_any_roll(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 12, 5)), [("Goblin 1", "goblin")])  # 50 ft, speed 30
    roll = hit(cid, faces=())  # no dice are scripted: rolling would fail
    assert roll["data"]["refused"] and "roll" not in roll["data"]
    assert "50 ft away" in roll["content"] and "out of reach" in roll["content"] and "30 ft" in roll["content"]
    assert where(cid) == (2, 5)  # the hero did not move for an attack that could not be made
    assert not [m for m in db.list_messages(cid) if m["data"].get("kind") == "attack" and m["data"].get("roll")]


def test_map_refusal_skips_the_rest_of_the_batch_on_that_foe(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 12, 5)), [("Goblin 1", "goblin")])
    text = "Strike. [[attack Longsword vs Goblin 1]] [[attack Longsword vs Goblin 1]]"
    msg = db.add_message(cid, "dm", text, {"requests": referee.pending_requests(text), "referee": {}})
    engine.resolve_pending(db.get_campaign(cid), msg["id"], 0, Scripted())
    assert not engine.awaiting_more_rolls(msg["id"])


def test_map_reach_weapon_hits_at_ten_feet(game):
    cid, _, _ = game
    c = fighter(hp=60, max_hp=60)
    c.attacks = [Attack(name="Glaive", to_hit=5, damage="1d10+3", damage_type="slashing", notes="heavy, reach, two-handed")]
    stage(cid, hall(("Goblin 1", 4, 5)), [("Goblin 1", "goblin")], char=c)  # 10 ft
    roll = hit(cid, weapon="Glaive")
    assert roll["data"]["roll"] and where(cid) == (2, 5) and sheet_texts(cid) == []
    stage(cid, hall(("Goblin 1", 4, 5)), [("Goblin 1", "goblin")])  # a longsword: reach 5 ft, so it steps up
    hit(cid)
    assert ft(cid) == 5


def test_map_diagonals_count_five_feet_a_square_for_reach(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 3, 6)), [("Goblin 1", "goblin")])  # diagonal neighbour
    assert hit(cid)["data"]["roll"] and sheet_texts(cid) == []


# --- ranged attacks ------------------------------------------------------------------------------

def test_map_ranged_within_normal_range_is_a_plain_roll(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 12, 5)), [("Goblin 1", "goblin")], char=ranged_hero("Shortbow", "two-handed, range 80/320 ft."))
    roll = hit(cid, weapon="Shortbow")  # 50 ft
    assert roll["data"]["mode"] == "normal" and where(cid) == (2, 5)


def test_map_ranged_beyond_normal_range_has_disadvantage(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 22, 5)), [("Goblin 1", "goblin")], char=ranged_hero("Shortbow", "two-handed, range 80/320 ft."))
    roll = hit(cid, weapon="Shortbow", faces=(15, 3, 4))  # 100 ft
    assert roll["data"]["mode"] == "disadvantage"
    assert "100 ft is beyond the normal range of 80 ft" in roll["data"]["distance_note"]
    assert roll["data"]["roll"]["expression"].startswith("2d20kl1")


def test_map_ranged_beyond_long_range_is_refused(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 20, 5), width=40), [("Goblin 1", "goblin")],
          char=ranged_hero("Dagger", "finesse, light, thrown, range 20/60 ft."))
    near = hit(cid, weapon="Dagger", faces=())  # 90 ft: beyond the 60 ft long range
    assert near["data"]["refused"] and "90 ft away, beyond its long range of 60 ft" in near["content"]


def test_map_thrown_weapon_is_a_melee_attack_in_reach_and_a_throw_beyond_it(game):
    cid, _, _ = game
    c = ranged_hero("Dagger", "finesse, light, thrown, range 20/60 ft.", damage="1d4+3")
    stage(cid, hall(("Goblin 1", 3, 5)), [("Goblin 1", "goblin")], char=c)
    assert hit(cid, weapon="Dagger")["data"]["mode"] == "normal"  # adjacent: stabbed, not thrown
    stage(cid, hall(("Goblin 1", 12, 5)), [("Goblin 1", "goblin")], char=c)  # 50 ft
    assert hit(cid, weapon="Dagger", faces=(15, 3, 4))["data"]["mode"] == "disadvantage"
    assert ft(cid) == 50  # a throw never walks up to the target


def test_map_a_hostile_within_five_feet_gives_a_ranged_attack_disadvantage(game):
    cid, _, _ = game
    bow = ranged_hero("Shortbow", "two-handed, range 80/320 ft.")
    stage(cid, hall(("Goblin 1", 12, 5), ("Goblin 2", 3, 5)), [("Goblin 1", "goblin"), ("Goblin 2", "goblin")], char=bow)
    roll = hit(cid, weapon="Shortbow", faces=(15, 3, 4))  # target 50 ft away, Goblin 2 next to the hero
    assert roll["data"]["mode"] == "disadvantage" and "hostile creature is within 5 ft" in roll["data"]["distance_note"]
    down = hall(("Goblin 1", 12, 5), ("Goblin 2", 3, 5))
    maps.token(down, "Goblin 2")["down"] = True  # a downed foe is not a threat
    stage(cid, down, [("Goblin 1", "goblin"), ("Goblin 2", "goblin")], char=bow)
    assert hit(cid, weapon="Shortbow")["data"]["mode"] == "normal"


def test_map_the_target_next_to_a_ranged_attacker_counts_as_the_hostile(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 3, 5)), [("Goblin 1", "goblin")], char=ranged_hero("Shortbow", "two-handed, range 80/320 ft."))
    assert hit(cid, weapon="Shortbow", faces=(15, 3, 4))["data"]["mode"] == "disadvantage"


def test_map_spell_attack_uses_the_spells_single_range(game):
    cid, _, _ = game
    c = wizard(hp=20, max_hp=20)
    stage(cid, hall(("Goblin 1", 24, 5), width=40), [("Goblin 1", "goblin")], char=c)  # 110 ft: inside Fire Bolt's 120
    assert hit(cid, weapon="Fire Bolt", faces=(15, 4))["data"]["roll"]
    stage(cid, hall(("Goblin 1", 27, 5), width=40), [("Goblin 1", "goblin")], char=c)  # 125 ft
    far = hit(cid, weapon="Fire Bolt", faces=())
    assert far["data"]["refused"] and "125 ft away, beyond its range of 120 ft" in far["content"]
    stage(cid, hall(("Goblin 1", 15, 5), width=40), [("Goblin 1", "goblin")], char=c)  # 65 ft: Ray of Frost has 60
    assert hit(cid, weapon="Ray of Frost", faces=())["data"]["refused"]


def test_map_advantage_and_grid_disadvantage_cancel(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 22, 5)), [("Goblin 1", "goblin")], char=ranged_hero("Shortbow", "two-handed, range 80/320 ft."))
    roll = hit(cid, weapon="Shortbow", suffix=" adv", faces=(15, 4))  # the referee's advantage + the grid's disadvantage
    assert roll["data"]["mode"] == "normal" and roll["data"]["roll"]["expression"].startswith("1d20")


def test_map_the_referees_disadvantage_survives_the_grid_for_a_ranged_attack(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 12, 5)), [("Goblin 1", "goblin")], char=ranged_hero("Shortbow", "two-handed, range 80/320 ft."))
    # in range, nobody near: the grid adds nothing, the referee's (a prone foe farther than 5 ft) stays
    assert hit(cid, weapon="Shortbow", suffix=" dis", faces=(15, 4))["data"]["mode"] == "disadvantage"
    # the referee's "both" still cancels (it used to turn into plain advantage)
    assert hit(cid, weapon="Shortbow", suffix=" adv dis", faces=(15, 4))["data"]["mode"] == "normal"
    stage(cid, hall(("Goblin 1", 3, 5)), [("Goblin 1", "goblin")])
    assert hit(cid, suffix=" dis", faces=(15, 3, 4))["data"]["mode"] == "disadvantage"  # melee keeps the referee's (a prone foe)


def test_map_with_no_map_attacks_are_exactly_as_before(game):
    cid, _, _ = game
    stage(cid, maps.empty(), [("Goblin 1", "goblin")])
    roll = hit(cid)
    assert roll["data"]["roll"] and "distance_note" not in roll["data"] and sheet_texts(cid) == []
    stage(cid, maps.empty(), [("Goblin 1", "goblin")], char=ranged_hero("Shortbow", "two-handed, range 80/320 ft."))
    assert hit(cid, weapon="Shortbow", suffix=" dis", faces=(15, 3, 4))["data"]["mode"] == "disadvantage"


def test_map_a_foe_that_is_not_on_the_map_is_not_judged(game):
    cid, _, _ = game
    stage(cid, hall(), [("Goblin 1", "goblin")])  # tracked, but no token yet
    assert hit(cid)["data"]["roll"]


# --- a monster's attack on the hero ----------------------------------------------------------------

SCIMITAR = "[[roll 1d20+4 | Goblin 1 scimitar attack vs AC 18]]"


def test_map_monster_melee_in_reach_is_rolled_as_usual(game):
    cid, replies, _ = game
    stage(cid, hall(("Goblin 1", 3, 5)), [("Goblin 1", "goblin")])
    rolled = monster_turn(cid, replies, f"It swings. {SCIMITAR}", faces=(10,))
    assert rolled[-1]["data"]["roll"] and not rolled[-1]["data"].get("distance_note")


def test_map_monster_out_of_reach_walks_up_within_its_speed(game):
    cid, replies, _ = game
    stage(cid, hall(("Goblin 1", 8, 5)), [("Goblin 1", "goblin")])  # 30 ft: it needs 25 ft of its 30
    rolled = monster_turn(cid, replies, f"It lunges. {SCIMITAR}", faces=(10,))
    assert ft(cid) == 5 and rolled[-1]["data"]["roll"]
    assert "moved 25 ft next to Rowan Hale" in rolled[-1]["data"]["distance_note"]
    notes = [m for m in db.list_messages(cid) if m["role"] == "dm"][0]["data"]["map_notes"]
    assert any("Goblin 1 moved 25 ft next to Rowan Hale" == n["text"] for n in notes)


def test_map_monster_too_far_is_refused_and_so_is_its_damage(game):
    cid, replies, _ = game
    stage(cid, hall(("Goblin 1", 14, 5)), [("Goblin 1", "goblin")])  # 60 ft
    rolled = monster_turn(cid, replies, f"It lunges. {SCIMITAR} [[roll 1d6+2 | Goblin 1 scimitar damage]]", faces=())
    assert [r["data"].get("refused") for r in rolled] == [True, True]
    assert "60 ft from Rowan Hale" in rolled[0]["content"] and "reach" in rolled[0]["content"]
    assert ft(cid) == 60
    dm = [m for m in db.list_messages(cid) if m["role"] == "dm"][0]
    tell = [n["tell"] for n in dm["data"]["map_notes"] if n.get("tell")]
    assert tell and "did not roll" in tell[0] and "60 ft" in tell[0]


def test_map_monster_that_used_its_speed_on_a_map_move_cannot_close_the_gap_again(game):
    cid, replies, _ = game
    stage(cid, hall(("Goblin 1", 12, 5)), [("Goblin 1", "goblin")])  # 50 ft
    rolled = monster_turn(cid, replies, f"It rushes. [[map move Goblin 1 to Rowan]] {SCIMITAR}", faces=())
    assert ft(cid) == 20  # 30 ft walked by the tag, then none left
    assert rolled[-1]["data"]["refused"]


def test_map_monster_ranged_beyond_normal_range_rolls_with_disadvantage(game):
    cid, replies, _ = game
    stage(cid, hall(("Goblin 1", 22, 5)), [("Goblin 1", "goblin")])  # 100 ft, shortbow 80/320
    rolled = monster_turn(cid, replies, "It shoots. [[roll 1d20+4 | Goblin 1 shortbow attack vs AC 18]]", faces=(15, 3))
    data = rolled[-1]["data"]
    assert data["roll"]["expression"].startswith("2d20kl1") and data["mode"] == "disadvantage"
    assert "100 ft is beyond the normal range of 80 ft" in data["distance_note"] and ft(cid) == 100


def test_map_monster_ranged_in_range_is_normal_and_with_the_hero_next_to_it_is_disadvantage(game):
    cid, replies, _ = game
    stage(cid, hall(("Goblin 1", 12, 5)), [("Goblin 1", "goblin")])
    rolled = monster_turn(cid, replies, "It shoots. [[roll 1d20+4 | Goblin 1 shortbow attack vs AC 18]]", faces=(15,))
    assert rolled[-1]["data"]["roll"]["expression"].startswith("1d20") and not rolled[-1]["data"].get("mode")
    stage(cid, hall(("Goblin 1", 3, 5)), [("Goblin 1", "goblin")])
    rolled = monster_turn(cid, replies, "It shoots point blank. [[roll 1d20+4 | Goblin 1 shortbow attack vs AC 18]]", faces=(15, 3))
    assert rolled[-1]["data"]["mode"] == "disadvantage" and "within 5 ft" in rolled[-1]["data"]["distance_note"]


def test_map_monster_ranged_beyond_long_range_is_refused(game):
    cid, replies, _ = game
    stage(cid, hall(("Kobold 1", 34, 5), width=40), [("Kobold 1", "kobold")])  # 160 ft, sling 30/120
    rolled = monster_turn(cid, replies, "It slings. [[roll 1d20+4 | Kobold 1 sling attack vs AC 18]]", faces=())
    assert rolled[-1]["data"]["refused"] and "beyond its long range of 120 ft" in rolled[-1]["content"]


def test_map_monster_with_no_map_is_exactly_as_before(game):
    cid, replies, _ = game
    stage(cid, maps.empty(), [("Goblin 1", "goblin")])
    rolled = monster_turn(cid, replies, f"It lunges. {SCIMITAR}", faces=(10,))
    assert rolled[-1]["data"]["roll"] and not rolled[-1]["data"].get("distance_note")


# --- the pure rules -----------------------------------------------------------------------------------

def test_map_assess_melee_ranged_and_the_two_range_bands():
    melee = distances.monster_profile("Melee +4, reach 5 ft. Hit: 5 (1d6+2) slashing.")
    assert distances.assess(melee, 5)["status"] == "ok" and distances.assess(melee, 10)["status"] == "close"
    bow = distances.monster_profile("Ranged +4, range 80/320 ft. Hit: 5 (1d6+2) piercing.")
    assert distances.assess(bow, 80)["disadvantage"] is False
    assert distances.assess(bow, 85)["disadvantage"] is True
    assert distances.assess(bow, 320)["status"] == "ok" and distances.assess(bow, 325)["status"] == "refused"
    assert distances.assess(bow, 30, adjacent_hostile=True)["disadvantage"] is True
    spear = distances.monster_profile("Melee or ranged +3, reach 5 ft. or range 20/60 ft. Hit: 4 (1d6+1) piercing.")
    assert distances.assess(spear, 5)["ranged"] is False and distances.assess(spear, 30)["disadvantage"] is True
    assert distances.monster_profile("The creature is hungry.") is None


def test_map_every_srd_monster_attack_has_a_reach_or_a_range():
    for m in content.monsters().values():
        for a in m.get("actions", []):
            if "Hit:" in a["text"]:
                assert distances.monster_profile(a["text"]) is not None, (m["name"], a["name"])


def test_map_hero_speed_is_zero_when_held_in_place():
    assert distances.hero_speed(fighter(speed=30)) == 30
    assert distances.hero_speed(fighter(speed=30, conditions=["Grappled"])) == 0
    assert distances.hero_speed(fighter(speed=25, hp=0)) == 0


def test_map_with_disadvantage_rewrites_a_d20_expression():
    assert distances.with_disadvantage("1d20+4") == "2d20kl1+4"
    assert distances.with_disadvantage("2d20kh1+4") == "1d20+4"  # an advantage cancels
    assert distances.with_disadvantage("2d20kl1+4") == "2d20kl1+4"


# --- sloppy [[map move]] targets -----------------------------------------------------------------------

@pytest.mark.parametrize("arrow", ["→", "->", " -> ", "=>", "-->", "➔"])
def test_map_move_accepts_an_arrow_before_a_token_name(arrow):
    layout = hall(("Goblin 1", 12, 5))
    state = combat.apply_tags("[[spawn goblin as Goblin 1]]", None, __import__("random").Random(1))[0]
    new, notes = maptags.apply(layout, f"[[map move Goblin 1 {arrow} Rowan]]", {"hero": "Rowan", "combat": state, "present": []})
    assert not [n for n in notes if not n["ok"]], notes
    assert maps.distance_ft(maps.token(new, "Goblin 1"), maps.token(new, "Rowan")) == 20  # 30 ft of its speed toward the hero, 50 ft away


def test_map_move_with_an_arrow_and_coordinates_still_works():
    layout = hall(("Goblin 1", 12, 5))
    state = combat.apply_tags("[[spawn goblin as Goblin 1]]", None, __import__("random").Random(1))[0]
    new, notes = maptags.apply(layout, "[[map move Goblin 1 → 10,5]]", {"hero": "Rowan", "combat": state, "present": []})
    assert (maps.token(new, "Goblin 1")["x"], maps.token(new, "Goblin 1")["y"]) == (10, 5)


def test_map_the_dm_map_section_states_the_rules_the_app_enforces():
    text = maps.render_for_dm(hall(("Goblin 1", 6, 5)), "Rowan")
    assert "20 ft from Rowan" in text and "closes the distance" in text and "long range" in text


def test_map_rewind_undoes_the_apps_move_of_the_hero(table):
    cid, replies, mp = table
    stage(cid, hall(), fighting=False)
    say_move(mp, "7,5")
    replies.append("You cross the room.")
    run(engine.player_turn(cid, "I walk across the room."))
    assert where(cid) == (7, 5)
    move_msg = next(m for m in db.list_messages(cid) if m["data"].get("moved_ft"))
    engine.rewind(cid, move_msg["id"])
    assert where(cid) == (2, 5)


# --- a reach weapon closes only to its reach -----------------------------------------------------

def glaive_hero():
    c = fighter(hp=60, max_hp=60)
    c.attacks = [Attack(name="Glaive", to_hit=5, damage="1d10+3", damage_type="slashing", notes="heavy, reach, two-handed")]
    return c


def test_map_reach_weapon_at_fifteen_feet_moves_five_to_ten(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 5, 5)), [("Goblin 1", "goblin")], char=glaive_hero())  # 15 ft
    roll = hit(cid, weapon="Glaive")
    assert roll["data"]["roll"] and ft(cid) == 10 and where(cid) == (3, 5)
    assert "moved 5 ft within reach of Goblin 1" in sheet_texts(cid)[0]


def test_map_reach_weapon_far_away_stops_at_ten_feet_not_adjacent(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 9, 5)), [("Goblin 1", "goblin")], char=glaive_hero())  # 35 ft
    roll = hit(cid, weapon="Glaive")
    assert roll["data"]["roll"] and ft(cid) == 10


def test_map_monster_with_reach_ten_stops_at_ten_feet(game):
    cid, replies, _ = game
    real = distances.monster_profile
    PATCH["m"].setattr(distances, "monster_profile", lambda text, name="": {**real(text, name), "melee": 10})
    stage(cid, hall(("Goblin 1", 8, 5)), [("Goblin 1", "goblin")])  # 30 ft
    rolled = monster_turn(cid, replies, f"It lunges. {SCIMITAR}", faces=(10,))
    assert ft(cid) == 10 and rolled[-1]["data"]["roll"]
    assert "moved 20 ft within reach of Rowan Hale" in rolled[-1]["data"]["distance_note"]


# --- an attack on a foe that is already down -----------------------------------------------------

def down_goblin(cid, name="Goblin 2"):
    fight = db.get_campaign(cid)["combat"]
    for f in fight["combatants"]:
        if f["name"] == name:
            f["hp"] = 0
    db.add_snapshot("encounters", cid, 0, json.dumps(fight))


def test_map_attack_on_a_downed_foe_is_refused_before_any_roll(game):
    cid, _, _ = game
    stage(cid, hall(("Goblin 1", 3, 5), ("Goblin 2", 3, 6)), [("Goblin 1", "goblin"), ("Goblin 2", "goblin")])
    down_goblin(cid)
    roll = hit(cid, foe="Goblin 2", faces=())  # no dice are scripted: rolling would fail
    assert roll["data"]["refused"] and "roll" not in roll["data"]
    assert "Goblin 2 is already down" in roll["content"]
    assert db.get_campaign(cid)["combat"]["combatants"][1]["hp"] == 0
    assert hit(cid, foe="Goblin 1")["data"]["roll"]  # the living one is attacked as usual


def test_map_attack_on_a_token_marked_down_is_refused(game):
    cid, _, _ = game
    layout = hall(("Goblin 1", 3, 5))
    layout["tokens"][1]["down"] = True
    stage(cid, layout, [("Goblin 1", "goblin")])
    roll = hit(cid, faces=())
    assert roll["data"]["refused"] and "Goblin 1 is already down" in roll["content"]


def test_attack_on_a_downed_foe_is_refused_without_a_map_too(game):
    cid, _, _ = game
    stage(cid, hall(), [("Goblin 1", "goblin")])
    db.add_snapshot("layouts", cid, 0, "null")
    down_goblin(cid, "Goblin 1")
    roll = hit(cid, faces=())
    assert roll["data"]["refused"] and "already down" in roll["content"]
