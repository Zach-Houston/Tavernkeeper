"""The DM's [[map ...]] tags: parsing, validation and refusals, placement, moves, the keeper, rollback, the DM update."""

import asyncio
import copy
import random

import pytest

from app import combat, db, engine, maps, maptags, notebook, ollama, prompts, scene
from app.content import load_template
from tests.test_map_layout import tavern, with_


def run(gen):
    async def collect():
        return [e async for e in gen]
    return asyncio.run(collect())


def fight(text="[[spawn goblin x2]]", state=None):
    return combat.apply_tags(text, state, random.Random(1))[0]


def ctx(state=None, **kw):
    return {"hero": "Rowan", "combat": state, "present": kw.pop("present", []), "location": kw.pop("location", ""), **kw}


def bare() -> dict:
    """The tavern with only the hero on it."""
    layout = copy.deepcopy(tavern())
    layout["name"] = "The Crooked Lantern"
    layout["tokens"] = layout["tokens"][:1]
    return layout


def apply(text, layout=None, state=None, **kw):
    layout = bare() if layout is None else layout
    new, notes = maptags.apply(layout, text, ctx(state, **kw))
    return (new or layout), notes


def tok(layout, name):
    return maps.token(layout, name)


def refused(notes):
    return [n for n in notes if not n["ok"]]


# --- parsing --------------------------------------------------------------------------------

def test_map_tag_parsing_forms_and_sloppy_wording():
    got = maptags.parse_tags("Text [[map new The cellar]] more [[ Map  AREA  Kitchen 12,0 6x8 ]] [[MAP door x 1,1]] [[map]]")
    assert got == [("new", "The cellar"), ("area", "Kitchen 12,0 6x8"), ("door", "x 1,1"), ("", "")]
    assert maptags.parse_tags("[[mapping the room]] [[damage 3]]") == []
    assert maptags.strip_tags("a [[map new X]] b") == "a  b"
    assert maptags.has_tags("[[map open door]]") and not maptags.has_tags("[[spawn goblin]]")


def test_map_new_makes_a_named_map_and_places_the_hero():
    new, notes = maptags.apply(maps.empty(), "[[map new The cellar]] [[map area Cellar 0,0 10x8]]", ctx())
    assert new["name"] == "The cellar" and [a["name"] for a in new["areas"]] == ["Cellar"]
    hero = maps.hero(new, "Rowan")
    assert (hero["x"], hero["y"]) == (0, 0) and hero["kind"] == "hero"  # first free square of the first area
    texts = [n["text"] for n in notes]
    assert texts[0] == "Map: The cellar" and "Map sketched: Cellar" in texts and "Placed Rowan" in texts
    assert maps.validate(new) == []


def test_map_new_for_another_place_replaces_the_layout_and_keeps_where_the_hero_came_from():
    new, _ = apply("[[map new Cellar]] [[map area Cellar 0,0 8x6]] [[map stairs Stairs up 3,0 to The Crooked Lantern]]",
                   location="The Crooked Lantern, common room")
    assert new["came_from"] == "The Crooked Lantern" and not new["features"] and len(new["areas"]) == 1
    hero = maps.hero(new, "Rowan")
    assert (hero["x"], hero["y"]) == (2, 0)  # beside the stairs the hero came down, not on them
    same, notes = apply("[[map new cellar]]", new)
    assert same == new and notes == []  # the same place again changes nothing


def test_map_area_tag_variants_and_idempotence():
    for text in ("[[map area Kitchen 12,0 6x8]]", "[[map room Kitchen (12, 0) 6 x 8]]", "[[map area Kitchen 12,0 6 by 8 smoky]]"):
        layout = with_(areas=[maps.load(tavern())["areas"][0]], exits=[], features=[], tokens=[])
        layout["name"] = "x"
        new, notes = apply(text, layout)
        assert [a["name"] for a in new["areas"]] == ["Common room", "Kitchen"], text
        assert (new["areas"][1]["x"], new["areas"][1]["w"], new["areas"][1]["h"]) == (12, 6, 8)
    again, notes = apply("[[map area Kitchen 12,0 6x8]]", new)
    assert again == new and notes == []


def test_map_door_exit_and_feature_tags():
    layout = with_(exits=[], features=[], tokens=[maps.load(tavern())["tokens"][0]])
    layout["name"] = "Inn"
    new, notes = apply("[[map door Kitchen door 11,4 to Kitchen closed]] [[map exit Front door 5,7 to the village square]] "
                       "[[map archway Arch 11,6 -> Kitchen]] [[map feature Bar counter 8,1 3x1]] [[map feature Rug 2,2 2x2 walkable]]", layout)
    doors = {e["name"]: e for e in new["exits"]}
    assert doors["Kitchen door"]["to"] == "kitchen" and doors["Kitchen door"]["state"] == "closed" and doors["Kitchen door"]["kind"] == "door"
    assert doors["Front door"]["to"] is None and doors["Front door"]["to_name"] == "the village square"
    assert doors["Front door"]["from"] == "common-room" and doors["Front door"]["state"] == "closed"
    assert doors["Arch"]["kind"] == "archway" and doors["Arch"]["state"] == "open" and doors["Arch"]["to"] == "kitchen"
    feats = {f["name"]: f for f in new["features"]}
    assert (feats["Bar counter"]["w"], feats["Bar counter"]["h"], feats["Bar counter"]["blocks"]) == (3, 1, True)
    assert feats["Rug"]["blocks"] is False
    assert refused(notes) == [] and maps.validate(new) == []
    assert any(n["text"].startswith("Map sketched: Kitchen door") for n in notes)


def test_map_exit_drawn_before_its_area_joins_it_when_the_area_arrives():
    layout = maps.empty()
    layout["name"] = "Inn"
    new, notes = apply("[[map area Common room 0,0 12x8]] [[map door Kitchen door 11,3 to Kitchen]] [[map area Kitchen 12,0 6x8]]", layout)
    assert refused(notes) == []
    assert new["exits"][0]["to"] == "kitchen"


def test_map_exit_state_tags():
    layout = with_()
    layout["tokens"] = layout["tokens"][:1]
    new, notes = apply("[[map close Kitchen door]] [[map lock the kitchen door]]", layout)
    assert tok_state(new, "kitchen-door") == "locked"
    assert [n["text"] for n in notes] == ["Kitchen door closed", "Kitchen door locked"]
    new, notes = apply("[[map unlock Kitchen door]]", new)
    assert tok_state(new, "kitchen-door") == "closed" and notes[0]["text"] == "Kitchen door unlocked"
    new, notes = apply("[[map open kitchen]]", new)  # a partial name is enough while it is unique
    assert tok_state(new, "kitchen-door") == "open" and notes[0]["text"] == "Kitchen door opened"
    same, notes = apply("[[map open Kitchen door]]", new)
    assert same == new and notes == []


def test_map_exit_state_verbs_never_cross_the_lock_wrongly():
    layout = with_()
    layout["tokens"] = layout["tokens"][:1]
    opened, _ = apply("[[map open Kitchen door]]", layout)
    same, notes = apply("[[map unlock Kitchen door]]", opened)  # not locked: nothing to unlock, no chip
    assert tok_state(same, "kitchen-door") == "open" and notes == []
    closed, _ = apply("[[map close Kitchen door]]", layout)
    same, notes = apply("[[map unlock Kitchen door]]", closed)
    assert tok_state(same, "kitchen-door") == "closed" and notes == []
    locked, _ = apply("[[map lock Kitchen door]]", opened)  # an open door is closed and locked
    assert tok_state(locked, "kitchen-door") == "locked"
    same, notes = apply("[[map close Kitchen door]]", locked)  # closing never unlocks
    assert tok_state(same, "kitchen-door") == "locked" and notes == []
    same, notes = apply("[[map open Kitchen door]]", locked)  # opening needs the unlock first
    assert tok_state(same, "kitchen-door") == "locked" and "unlock" in refused(notes)[0]["tell"]


def test_map_speed_prefers_the_walk_figure_and_never_a_fly_or_swim_one(monkeypatch):
    mons = {"a": {"speed": "swim 60 ft., 10 ft."}, "b": {"speed": "fly 60 ft., swim 30 ft."},
            "c": {"speed": "walk 25 ft., fly 50 ft."}, "d": {"speed": "30 ft., climb 30 ft."}, "e": {"speed": "fly 30 ft. (hover)"}}
    monkeypatch.setattr(maptags.content, "monsters", lambda: mons)
    assert [maptags._speed(k) for k in "abcde"] == [10, 0, 25, 30, 0]
    assert maptags._speed("nobody") == maptags.DEFAULT_SPEED


def test_map_move_refuses_a_creature_with_no_walking_speed(monkeypatch):
    layout, state = goblin_layout()
    monkeypatch.setattr(maptags.content, "monsters", lambda: {"goblin": {"speed": "fly 40 ft."}})
    new, notes = maptags.apply(layout, "[[map move Goblin to 6,7]]", ctx(state))
    assert new is None and "no walking speed" in refused(notes)[0]["tell"]


def tok_state(layout, exit_id):
    return next(e["state"] for e in layout["exits"] if e["id"] == exit_id)


# --- validation: refusals change nothing and tell the DM why --------------------------------

@pytest.mark.parametrize("text,why", [
    ("[[map area Cellar 10,0 5x5]]", "overlaps"),                       # overlaps the common room
    ("[[map area Cellar 38,38 5x5]]", "grid"),                          # off the grid
    ("[[map area Cellar]]", "needs a name"),
    ("[[map area Common room 20,0 3x3]]", "duplicate"),
    ("[[map door Side door 3,3 to Kitchen]]", "not on the edge"),       # not on a wall
    ("[[map door Side door 30,30]]", "not inside any area"),
    ("[[map door Back door 0,3 to Kitchen]]", "across its edge"),    # on the west wall, kitchen is east
    ("[[map door Hole 11,6 to Kitchen from Kitchen]]", "leaves"),
    ("[[map door Kitchen door 11,4 to Kitchen]]", "already an exit"),   # same name, other square
    ("[[map feature Pillar 30,30]]", "single area"),
    ("[[map feature Statue 3,4]]", "blocked"),                          # the hero stands there
    ("[[map open Trapdoor]]", "no exit called"),
    ("[[map remove Dragon]]", "nothing called"),
    ("[[map explode everything]]", "unknown map tag"),
])
def test_map_invalid_tags_are_refused_and_change_nothing(text, why):
    layout = bare()
    new, notes = maptags.apply(layout, text, ctx())
    assert new is None, text
    bad = refused(notes)
    assert len(bad) == 1 and why in bad[0]["tell"], (text, notes)
    assert bad[0]["tell"].startswith("The app refused [[map") and "Nothing changed" in bad[0]["tell"]
    assert bad[0]["text"].startswith("Map refused: ")


def test_map_one_bad_tag_does_not_stop_the_good_ones():
    new, notes = apply("[[map area Cellar 10,0 5x5]] [[map feature Crate 1,1]] [[map close Kitchen door]]")
    assert [f["name"] for f in new["features"]] == ["Bar counter", "Crate"]
    assert len(refused(notes)) == 1 and "overlaps" in refused(notes)[0]["tell"]
    assert tok_state(new, "kitchen-door") == "closed"


def test_map_tag_validation_tightening_in_the_record():
    # an exit between two areas must sit on the wall they share
    layout = with_()
    layout["exits"][1].update(y=3, x=0)
    assert "across its edge" in " ".join(maps.validate(layout))
    # a token bigger than one square cannot straddle two areas except through an open exit as wide as it is
    layout = with_()
    layout["tokens"][1].update(x=11, y=0, size=2)
    assert "straddle" in " ".join(maps.validate(layout))
    layout["exits"] = [e for e in layout["exits"] if e["id"] != "kitchen-door"]
    assert "straddle" in " ".join(maps.validate(layout))


def test_map_large_token_may_straddle_through_a_wide_open_exit():
    layout = bare()
    layout["areas"][1].update(y=0)
    layout["exits"] = [{"id": f"gap-{i}", "name": f"Gap {i}", "kind": "opening", "x": 11, "y": 3 + i, "from": "common-room",
                        "to": "kitchen", "to_name": "", "state": "open"} for i in range(2)]
    layout["tokens"].append({"id": "ogre", "name": "Ogre", "kind": "monster", "x": 11, "y": 3, "size": 2, "combatant": ""})
    assert maps.validate(layout) == []
    layout["exits"][1]["state"] = "closed"
    assert "straddle" in " ".join(maps.validate(layout))


# --- tokens: the hero, spawns, explicit placement --------------------------------------------

def test_map_hero_is_placed_by_the_app_and_never_by_a_tag():
    layout = bare()
    layout["tokens"] = []
    new, notes = apply("", layout)
    assert maps.hero(new, "Rowan") is not None and notes[0]["text"] == "Placed Rowan"
    for text in ("[[map place Rowan at 2,2]]", "[[map move Rowan to 4,4]]", "[[map move Rowan to Bar counter]]", "[[map remove Rowan]]"):
        new2, notes = maptags.apply(new, text, ctx())
        assert new2 is None and len(refused(notes)) == 1, text
    assert "only when the player says so" in refused(maptags.apply(new, "[[map move Rowan to 4,4]]", ctx())[1])[0]["tell"]


def test_map_spawned_creatures_get_tokens_on_free_squares():
    state = fight("[[spawn goblin x3]]")
    new, notes = apply("", state=state)
    goblins = [t for t in new["tokens"] if t["kind"] == "monster"]
    assert [t["name"] for t in goblins] == ["Goblin 1", "Goblin 2", "Goblin 3"]
    assert all(t["combatant"] == t["name"] for t in goblins)
    squares = {(t["x"], t["y"]) for t in goblins}
    assert len(squares) == 3 and (3, 4) not in squares and maps.validate(new) == []
    assert notes[0]["text"] == "Placed Goblin 1, Goblin 2, Goblin 3"
    hero = maps.hero(new, "Rowan")
    assert all(maps.distance_ft(hero, t) >= 20 for t in goblins)  # they appear at a distance, not on top of the hero
    assert apply("", new, state)[0] == new  # nothing more to do the second time


def test_map_large_creature_gets_a_footprint_that_fits():
    new, _ = apply("", state=fight("[[spawn ogre]]"))
    ogre = tok(new, "Ogre")
    assert ogre["size"] == 2 and maps.validate(new) == []


def test_map_spawn_at_and_explicit_place_with_fallback_to_the_nearest_free_square():
    state = fight("[[spawn goblin x2 at 6,3]]")
    assert state["combatants"][0]["at"] == [6, 3] and state["combatants"][0]["name"] == "Goblin 1"
    new, _ = apply("", state=state)
    assert (tok(new, "Goblin 1")["x"], tok(new, "Goblin 1")["y"]) == (6, 3)
    g2 = tok(new, "Goblin 2")
    assert max(abs(g2["x"] - 6), abs(g2["y"] - 3)) == 1  # the square was taken: the nearest free one

    state = fight("[[spawn goblin x2]]")
    new, notes = apply("[[map place Goblin 2 at 6,3]] [[map place Goblin 1 at 3,4]]", state=state)
    assert (tok(new, "Goblin 2")["x"], tok(new, "Goblin 2")["y"]) == (6, 3)
    g1 = tok(new, "Goblin 1")  # (3,4) is the hero's square, so the nearest free one
    assert (g1["x"], g1["y"]) != (3, 4) and max(abs(g1["x"] - 3), abs(g1["y"] - 4)) == 1
    new, notes = apply("[[map place Goblin 1 at 99,99]]", state=fight("[[spawn goblin]]"))  # invalid square: still placed
    assert tok(new, "Goblin") is not None and maps.validate(new) == [] and refused(notes) == []
    new, _ = apply("[[map place Goblin at 8,1]]", state=fight("[[spawn goblin]]"))  # the bar counter blocks: nearest free
    assert (tok(new, "Goblin")["x"], tok(new, "Goblin")["y"]) not in {(8, 1), (9, 1), (10, 1)}


def test_map_place_refusals():
    state = fight("[[spawn goblin]]")
    layout, _ = apply("", state=state)
    new, notes = maptags.apply(layout, "[[map place Goblin at 5,5]]", ctx(state))
    assert new is None and "already on the map" in refused(notes)[0]["tell"]
    new, notes = maptags.apply(layout, "[[map place Dragon at 5,5]]", ctx(state))
    assert new is None and "not in the scene" in refused(notes)[0]["tell"]
    new, notes = maptags.apply(layout, "[[map place Goblin]]", ctx(state))
    assert new is None and refused(notes)
    new, notes = maptags.apply(maps.empty(), "[[map place Marta at 1,1]]", ctx(present=["Marta Quell (behind the bar)"]))
    assert new is None and "no map yet" in refused(notes)[0]["tell"]


def test_map_npc_in_the_present_list_can_be_placed():
    new, notes = apply("[[map place Marta Quell at 9,2]]", present=["Marta Quell (behind the bar)", "a hooded stranger"])
    marta = tok(new, "Marta Quell")
    assert marta["kind"] == "npc" and (marta["x"], marta["y"]) == (9, 2) and marta["combatant"] == ""
    assert notes[0]["text"] == "Marta Quell placed at 9,2"
    new2, _ = apply("", new, present=[])  # an NPC stays on the map when the tracker has nothing to do with it
    assert tok(new2, "Marta Quell") is not None


def test_map_tracker_changes_update_tokens():
    state = fight("[[spawn goblin x3]]")
    layout, _ = apply("", state=state)
    down = copy.deepcopy(state)
    combat.damage(down, "Goblin 1", 99)
    new, notes = apply("", layout, down)
    assert tok(new, "Goblin 1")["down"] is True and "down" not in tok(new, "Goblin 2")  # a dead foe stays, marked down
    assert "DOWN" in maps.render_for_dm(new, "Rowan")
    removed = combat.apply_tags("[[remove Goblin 3]]", down)[0]
    new2, notes = apply("", new, removed)  # fled: leaves the map
    assert tok(new2, "Goblin 3") is None and tok(new2, "Goblin 1") is not None
    assert notes[0]["text"] == "Goblin 3 left the map"
    ended = combat.apply_tags("[[end combat]]", removed)[0]
    new3, _ = apply("", new2, ended)  # everyone leaves when the fight ends, the hero stays
    assert [t["name"] for t in new3["tokens"]] == ["Rowan"]


def test_map_remove_tag_for_features_exits_and_free_tokens_but_not_tracked_ones():
    state = fight("[[spawn goblin]]")
    layout, _ = apply("[[map place Marta at 9,2]]", state=state, present=["Marta"])
    new, notes = apply("[[map remove Bar counter]] [[map remove Front door]] [[map remove Marta]]", layout, state)
    assert not new["features"] and [e["name"] for e in new["exits"]] == ["Kitchen door"] and tok(new, "Marta") is None
    new, notes = maptags.apply(layout, "[[map remove Goblin]]", ctx(state))
    assert new is None and "tracker" in refused(notes)[0]["tell"]


# --- moves ----------------------------------------------------------------------------------

def goblin_layout(x=6, y=4, **kw):
    state = fight("[[spawn goblin]]")
    layout, _ = apply("", state=state)
    tok(layout, "Goblin").update(x=x, y=y)
    return layout, state


def test_map_move_within_speed():
    layout, state = goblin_layout()
    new, notes = maptags.apply(layout, "[[map move Goblin to 6,7]]", ctx(state))
    assert (tok(new, "Goblin")["x"], tok(new, "Goblin")["y"]) == (6, 7)
    assert notes == [{"text": "Goblin moved 15 ft", "ok": True}]
    new, notes = maptags.apply(layout, "[[map move Goblin to 4,4]]", ctx(state))  # next to the hero (3,4)
    assert notes[0]["text"] == "Goblin moved 10 ft"
    assert maps.distance_ft(tok(new, "Goblin"), maps.hero(new, "Rowan")) == 5


def test_map_move_to_a_name_goes_next_to_it():
    layout, state = goblin_layout(9, 6)
    new, notes = maptags.apply(layout, "[[map move Goblin 1 to Rowan]]", ctx(state))
    g = tok(new, "Goblin")
    assert maps.distance_ft(g, maps.hero(new, "Rowan")) == 5 and notes[0]["text"].startswith("Goblin moved")
    again, notes = maptags.apply(new, "[[map move Goblin to Rowan]]", ctx(state))
    assert again is None and notes[0]["text"] == "Goblin is already next to Rowan"
    new, _ = maptags.apply(layout, "[[map move Goblin to Bar counter]]", ctx(state))
    assert tok(new, "Goblin")["y"] == 2 and 7 <= tok(new, "Goblin")["x"] <= 11  # touching the counter (8-10, 1)
    new, notes = maptags.apply(layout, "[[map move Goblin to the Kitchen door]]", ctx(state))
    assert abs(tok(new, "Goblin")["x"] - 11) <= 1 and abs(tok(new, "Goblin")["y"] - 3) <= 1
    new, notes = maptags.apply(layout, "[[map move Goblin to nowhere in particular]]", ctx(state))
    assert new is None and "nothing called" in refused(notes)[0]["tell"]


def test_map_move_beyond_speed_goes_as_far_as_it_can_and_says_where_it_stopped():
    layout, state = goblin_layout(0, 0)
    new, notes = maptags.apply(layout, "[[map move Goblin to 11,7]]", ctx(state))  # 11 squares away: 55 ft, speed 30
    g = tok(new, "Goblin")
    assert maps.distance_ft({"x": 0, "y": 0, "size": 1}, g) == 30 and maps.distance_ft(g, {"x": 11, "y": 7, "size": 1}) == 25
    assert notes[0]["text"] == "Goblin moved 30 ft (stopped short)"
    assert f"stopped at {g['x']},{g['y']}" in notes[0]["tell"] and "speed is 30 ft" in notes[0]["tell"]
    assert maps.validate(new) == []


def test_map_move_uses_the_stat_block_speed_and_shares_it_within_one_reply():
    state = fight("[[spawn wolf]]")  # speed 40 ft
    layout, _ = apply("", state=state)
    tok(layout, "Wolf").update(x=0, y=0)
    new, notes = maptags.apply(layout, "[[map move Wolf to 10,0]]", ctx(state))
    assert (tok(new, "Wolf")["x"], notes[0]["text"]) == (8, "Wolf moved 40 ft (stopped short)")
    new, notes = maptags.apply(layout, "[[map move Wolf to 4,0]] [[map move Wolf to 11,0]]", ctx(state))
    assert tok(new, "Wolf")["x"] == 8  # the second move only has what is left of the 40 ft
    assert [n["text"] for n in notes] == ["Wolf moved 20 ft", "Wolf moved 20 ft (stopped short)"]
    third, notes = maptags.apply(new, "[[map move Wolf to 0,0]]", ctx(state))  # a new reply is a new turn
    assert third is not None


def test_map_moves_happen_in_the_order_written():
    state = fight("[[spawn goblin x2]]")
    layout, _ = apply("", state=state)
    tok(layout, "Goblin 1").update(x=6, y=4)
    tok(layout, "Goblin 2").update(x=7, y=4)
    new, notes = maptags.apply(layout, "[[map move Goblin 1 to 6,6]] [[map move Goblin 2 to 6,6]]", ctx(state))
    assert (tok(new, "Goblin 1")["x"], tok(new, "Goblin 1")["y"]) == (6, 6)
    g2 = tok(new, "Goblin 2")
    assert (g2["x"], g2["y"]) != (6, 6) and max(abs(g2["x"] - 6), abs(g2["y"] - 6)) == 1  # the first one got there first
    assert [n["text"] for n in notes] == ["Goblin 1 moved 10 ft", "Goblin 2 moved 5 ft"]


def test_map_blocked_moves_are_refused_with_the_reason():
    layout, state = goblin_layout(6, 4)
    layout["exits"][1]["state"] = "closed"
    tok(layout, "Goblin").update(x=10, y=5)
    new, notes = maptags.apply(layout, "[[map move Goblin to 14,3]]", ctx(state))  # the kitchen, behind a closed door
    assert new is None and "Kitchen door is closed" in refused(notes)[0]["tell"]
    new, notes = maptags.apply(layout, "[[map move Goblin to 40,40]]", ctx(state))
    assert new is None and "can stand on" in refused(notes)[0]["tell"]
    new, notes = maptags.apply(layout, "[[map move Goblin to 8,1]]", ctx(state))  # on the bar counter
    assert new is None and refused(notes)
    new, notes = maptags.apply(layout, "[[map move Ghost to 4,4]]", ctx(state))
    assert new is None and "not on the map" in refused(notes)[0]["tell"]
    new, notes = maptags.apply(layout, "[[map move Goblin]]", ctx(state))
    assert new is None and refused(notes)
    layout["exits"][1]["state"] = "locked"
    assert "locked" in refused(maptags.apply(layout, "[[map move Goblin to 14,3]]", ctx(state))[1])[0]["tell"]


def test_map_open_then_move_in_one_reply_walks_through_the_door():
    layout, state = goblin_layout(10, 3)
    layout["exits"][1]["state"] = "closed"
    new, notes = maptags.apply(layout, "[[map move Goblin to 13,3]] [[map open Kitchen door]]", ctx(state))
    assert (tok(new, "Goblin")["x"], tok(new, "Goblin")["y"]) == (13, 3)  # layout tags first, then moves
    assert [n["text"] for n in notes] == ["Kitchen door opened", "Goblin moved 15 ft"]


def test_map_a_large_creature_does_not_fit_through_a_one_square_door():
    state = fight("[[spawn ogre]]")
    layout, _ = apply("", state=state)
    tok(layout, "Ogre").update(x=9, y=2)
    new, notes = maptags.apply(layout, "[[map move Ogre to 14,4]]", ctx(state))
    assert new is None and refused(notes)


def test_map_creatures_cannot_walk_through_the_hero_and_down_foes_cannot_move():
    layout, state = goblin_layout(4, 4)
    tok(layout, "Goblin").update(x=2, y=4)
    new, notes = maptags.apply(layout, "[[map move Goblin to 4,4]]", ctx(state))  # round the hero, not through
    assert new is not None and notes[0]["text"] == "Goblin moved 10 ft"
    down = copy.deepcopy(state)
    combat.damage(down, "Goblin", 99)
    layout, _ = apply("", layout, down)
    new, notes = maptags.apply(layout, "[[map move Goblin to 6,4]]", ctx(down))
    assert new is None and "down" in refused(notes)[0]["tell"]


# --- the DM update and the notes the DM reads ------------------------------------------------

def test_map_dm_update_carries_only_changed_lines():
    layout, state = goblin_layout(6, 4)
    old = maps.render_for_dm(layout, "Rowan")
    moved, _ = maptags.apply(layout, "[[map move Goblin to 6,7]] [[map close Kitchen door]]", ctx(state))
    diff = maps.diff_for_dm(old, maps.render_for_dm(moved, "Rowan"))
    assert "Goblin (monster) at 6,7, 15 ft from Rowan" in diff
    assert "Exit Kitchen door (door, closed)" in diff
    assert "Bar counter" not in diff and "Area " not in diff and "Front door" not in diff and "Rowan (hero)" not in diff
    assert maps.diff_for_dm(old, old) == ""
    gone, _ = apply("[[map remove Bar counter]]", moved, state)
    assert "Feature Bar counter: (no longer on the map)" in maps.diff_for_dm(maps.render_for_dm(moved, "Rowan"), maps.render_for_dm(gone, "Rowan"))
    assert maps.diff_for_dm("", old) == old and "cleared" in maps.diff_for_dm(old, "")
    other, _ = apply("[[map new Cellar]] [[map area Cellar 0,0 5x5]]", moved, state)
    assert maps.diff_for_dm(old, maps.render_for_dm(other, "Rowan")) == maps.render_for_dm(other, "Rowan")  # another place: whole


def test_map_prompt_update_sends_changed_map_lines_not_the_whole_map(tmp_path):
    db.init(tmp_path / "t.sqlite3")
    c = db.create_campaign(load_template("briarhollow"))
    layout = bare()
    layout["tokens"][0]["name"] = c["character"]["name"]
    c["layout"] = layout
    name = c["character"]["name"]
    old = prompts.current_state(c, [])
    c2 = dict(c, layout=maptags.apply(layout, "[[map feature Crate 1,1]]", {**ctx(), "hero": name})[0])
    delta = prompts.state_delta(c2, old, prompts.current_state(c2, []), [])
    assert "Feature Crate" in delta and "Bar counter" not in delta and "Common room" not in delta


def test_map_refusals_reach_the_dm_next_turn():
    notes = [{"text": "Map refused: x", "ok": False, "tell": "The app refused [[map area X]]: no. Nothing changed."},
             {"text": "Goblin moved 30 ft (stopped short)", "ok": True, "tell": "Goblin moved 30 ft and stopped at 6,6."},
             {"text": "Goblin moved 5 ft", "ok": True}]
    got = prompts.refusals([{"role": "dm", "data": {"map_notes": notes}}])
    assert got == ["- The app refused [[map area X]]: no. Nothing changed.", "- Goblin moved 30 ft and stopped at 6,6."]


def test_map_the_dm_prompt_teaches_the_tags():
    system = prompts.system_prompt(db.create_campaign(load_template("briarhollow")))
    for needle in ("[[map new", "[[map move", "[[map place", "Never move", "never narrate"):
        assert needle in system, needle


# --- no map for a new place: the app does not guess ------------------------------------------

def test_map_gap_when_the_scene_moves_on_without_map_tags():
    layout = bare()
    assert maps.place_gap(layout, "The Crooked Lantern, common room") == ""
    assert maps.place_gap(layout, "Kitchen") == ""  # an area of the map
    assert maps.place_gap(layout, "The cellar beneath the inn") == "The cellar beneath the inn"
    assert maps.place_gap(maps.empty(), "The cellar") == ""  # no map at all: nothing to be stale
    unnamed = copy.deepcopy(layout)
    unnamed.pop("name")
    assert maps.place_gap(unnamed, "Roadside shrine") == ""  # a layout with no name can't be compared: the app doesn't guess
    assert maps.place_gap(layout, "") == ""


def test_map_gap_note_goes_to_the_dm_once(tmp_path):
    db.init(tmp_path / "t.sqlite3")
    c = db.create_campaign(load_template("briarhollow"))
    c["layout"] = bare()
    c["atlas"] = "Scene: The Crooked Lantern, common room"
    old = prompts.current_state(c, [])
    assert old["map_gap"] == ""
    c["atlas"] = "Scene: The flooded cellar"
    new = prompts.current_state(c, [])
    assert new["map_gap"] == "The flooded cellar"
    delta = prompts.state_delta(c, old, new, [])
    assert "[[map new" in delta and "flooded cellar" in delta
    assert "[[map new" not in prompts.state_delta(c, new, new, [])  # said once, not every turn
    section = dict(prompts.snapshot_sections(c, new, [], []))["Map"]
    assert "[[map new" in section


# --- the keeper never moves a token ---------------------------------------------------------

def test_map_keeper_prompt_leaves_positions_to_the_app():
    assert "Positions are the app's" in scene.KEEPER_RULES
    assert "coordinates" in scene.KEEPER_RULES


@pytest.fixture
def game(tmp_path):
    db.init(tmp_path / "t.sqlite3")
    return db.create_campaign(load_template("briarhollow"))


@pytest.fixture
def model(monkeypatch):
    replies: list[str] = []
    chats: list[str] = []
    calls: list[list[dict]] = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        calls.append(messages)
        yield replies.pop(0)

    async def chat(settings, messages, temperature=None, schema=None):
        return chats.pop(0) if chats else "{}"

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    return replies, chats, calls


def test_map_keeper_update_does_not_write_the_layout(game, model):
    replies, chats, _ = model
    cid = game["id"]
    hero = game["character"]["name"]
    layout = bare()
    layout["tokens"][0]["name"] = hero
    db.add_snapshot("layouts", cid, 0, maps.dumps(layout))
    replies.append("You step into the cellar.")
    run(engine.run_dm(cid))
    before = db.get_campaign(cid)["layout"]
    layouts_before = len(_layout_rows(cid))
    chats.append('{"scene": {"location": "The cellar", "description": "Damp.", "present": ["a goblin"], "exits": "stairs up"}, '
                 '"locations": [{"name": "The cellar", "text": "Stone steps at the north end."}], "npcs_in_scene": [], "minds": [], '
                 '"upserts": [], "removals": [], "codex": [], "sheet_tags": []}')
    asyncio.run(notebook.update(cid, 0))
    after = db.get_campaign(cid)
    assert "The cellar" in after["atlas"]  # the keeper did its job on the scene...
    assert after["layout"] == before and len(_layout_rows(cid)) == layouts_before  # ...and wrote nothing to the layout
    assert maps.place_gap(after["layout"], "The cellar") == "The cellar"  # but the DM will be told the new place has no map


def _layout_rows(cid):
    with db.connect() as conn:
        return conn.execute("SELECT id FROM layouts WHERE campaign_id = ?", (cid,)).fetchall()


# --- through the engine: applied while the DM streams, chips, refusals, rollback --------------

def seed_map(cid, hero):
    layout = bare()
    layout["tokens"][0]["name"] = hero
    layout["tokens"][0]["id"] = maps.slug(hero)
    db.add_snapshot("layouts", cid, 0, maps.dumps(layout))
    return layout


def test_map_engine_applies_tags_with_chips_and_rewinds(game, model):
    replies, _, _ = model
    cid, hero = game["id"], game["character"]["name"]
    seed_map(cid, hero)
    replies.append("Two goblins burst in. [[spawn goblin x2]] [[map close Kitchen door]] [[map area Cellar 39,0 3x3]] Roll initiative. [[check Initiative]]")
    events = run(engine.run_dm(cid))
    dm = db.list_messages(cid)[-1]
    layout = db.get_campaign(cid)["layout"]
    assert [t["name"] for t in layout["tokens"]] == [hero, "Goblin 1", "Goblin 2"]
    texts = [n["text"] for n in dm["data"]["map_notes"]]
    assert "Placed Goblin 1, Goblin 2" in texts and "Kitchen door closed" in texts
    assert any(t.startswith("Map refused:") for t in texts)
    assert any(e["type"] == "map" for e in events)
    # the refusal is told to the DM on its next turn; the placement is in the changed lines
    replies.append("The goblins snarl.")
    run(engine.player_turn(cid, text="I draw my sword"))
    update = _last_update(db.list_messages(cid))
    assert "The app refused [[map area Cellar 39,0 3x3]]" in update and "Goblin 1 (monster)" in update
    # rewinding the DM message takes the tokens and the tag changes back
    engine.rewind(cid, dm["id"])
    layout = db.get_campaign(cid)["layout"]
    assert [t["name"] for t in layout["tokens"]] == [hero]
    assert next(e["state"] for e in layout["exits"] if e["id"] == "kitchen-door") == "open" and db.get_campaign(cid)["combat"] is None


def _last_update(messages):
    player = [m for m in messages if m["role"] == "player"][-1]
    return player["data"]["ctx"]["delta"]


def test_map_engine_regenerate_rolls_back_the_dm_turns_map_changes(game, model):
    replies, _, _ = model
    cid, hero = game["id"], game["character"]["name"]
    seed_map(cid, hero)
    replies.append("You find a crate. [[map feature Crate 1,1]]")
    run(engine.player_turn(cid, text="I look around"))
    assert [f["name"] for f in db.get_campaign(cid)["layout"]["features"]] == ["Bar counter", "Crate"]
    engine.rewind_for_regenerate(cid)  # what Regenerate does before asking again
    assert [f["name"] for f in db.get_campaign(cid)["layout"]["features"]] == ["Bar counter"]
    replies.append("You find a barrel. [[map feature Barrel 2,2]]")
    run(engine.run_dm(cid))
    assert [f["name"] for f in db.get_campaign(cid)["layout"]["features"]] == ["Bar counter", "Barrel"]


def test_map_engine_moves_are_applied_and_the_dm_update_lists_the_move(game, model):
    replies, _, _ = model
    cid, hero = game["id"], game["character"]["name"]
    seed_map(cid, hero)
    replies.append("A goblin leaps out. [[spawn goblin at 9,6]] [[check Initiative]]")
    run(engine.run_dm(cid))
    replies.append("It rushes you. [[map move Goblin to 4,4]] [[map move Rowan to 9,6]]")
    run(engine.player_turn(cid, text="I wait"))
    layout = db.get_campaign(cid)["layout"]
    g, h = maps.token(layout, "Goblin"), maps.hero(layout, hero)
    assert maps.distance_ft(g, h) == 5 and (h["x"], h["y"]) == (3, 4)  # the hero never moved
    dm = [m for m in db.list_messages(cid) if m["role"] == "dm"][-1]
    texts = [n["text"] for n in dm["data"]["map_notes"]]
    assert any(t.startswith("Goblin moved") for t in texts) and any("Map refused" in t for t in texts)
    replies.append("Steel meets steel.")
    run(engine.player_turn(cid, text="I strike"))
    update = _last_update(db.list_messages(cid))
    assert "only when the player says so" in update and "5 ft from" in update and "Bar counter" not in update


def test_map_engine_foe_dropping_to_zero_hp_stays_on_the_map_marked_down(game, model, monkeypatch):
    replies, _, _ = model
    cid, hero = game["id"], game["character"]["name"]
    seed_map(cid, hero)
    replies.append("A goblin! [[spawn goblin]] [[hurt Goblin 99]]")
    run(engine.run_dm(cid))
    layout = db.get_campaign(cid)["layout"]
    assert maps.token(layout, "Goblin")["down"] is True
    replies.append("Done. [[end combat]]")
    run(engine.run_dm(cid))
    assert maps.token(db.get_campaign(cid)["layout"], "Goblin") is None


def test_map_redefining_a_feature_or_exit_by_name_replaces_it():
    new, notes = apply("[[map feature Bar counter 0,0 2x1]] [[map door Kitchen door 11,3 to Kitchen locked]]")
    bar = next(f for f in new["features"] if f["name"] == "Bar counter")
    assert (bar["x"], bar["w"]) == (0, 2) and len([f for f in new["features"]]) == 1
    assert tok_state(new, "kitchen-door") == "locked" and len(new["exits"]) == 2 and refused(notes) == []
