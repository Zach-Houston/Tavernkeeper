"""The layout record: serialisation, validation, geometry, rendering (pure, no database)."""

import copy

from app import maps


def tavern() -> dict:
    """A 12x8 common room with a bar, a kitchen to its east (door between) and a front door."""
    return {
        "version": 1,
        "areas": [
            {"id": "common-room", "name": "Common room", "x": 0, "y": 0, "w": 12, "h": 8, "note": "smoky"},
            {"id": "kitchen", "name": "Kitchen", "x": 12, "y": 0, "w": 6, "h": 8},
        ],
        "exits": [
            {"id": "front-door", "name": "Front door", "kind": "door", "x": 5, "y": 7,
             "from": "common-room", "to": None, "to_name": "the village square", "state": "closed"},
            {"id": "kitchen-door", "name": "Kitchen door", "kind": "door", "x": 11, "y": 3,
             "from": "common-room", "to": "kitchen", "to_name": "", "state": "open"},
        ],
        "features": [{"name": "Bar counter", "x": 8, "y": 1, "w": 3, "h": 1, "blocks": True}],
        "tokens": [
            {"id": "rowan", "name": "Rowan", "kind": "hero", "x": 3, "y": 4, "size": 1, "combatant": ""},
            {"id": "goblin-1", "name": "Goblin 1", "kind": "monster", "x": 6, "y": 4, "size": 1,
             "combatant": "Goblin 1"},
        ],
    }


def with_(**changes) -> dict:
    layout = copy.deepcopy(tavern())
    layout.update(changes)
    return layout


def errors_of(layout) -> str:
    return " | ".join(maps.validate(layout))


# --- serialisation -----------------------------------------------------------------

def test_map_valid_layout_round_trips():
    layout = tavern()
    assert maps.validate(layout) == []
    again = maps.load(maps.dumps(layout))
    assert again == maps.load(layout)
    assert maps.dumps(again) == maps.dumps(layout)


def test_map_no_layout_loads_empty():
    for raw in ("", None, "not json", "[1]", "null", {}, 5):
        got = maps.load(raw)
        assert got == maps.empty() and maps.is_empty(got)
    assert maps.validate(maps.empty()) == []
    assert maps.render_for_dm(maps.empty()) == ""
    assert maps.to_json(maps.empty())["distances"] == {}


def test_map_load_drops_junk_entries():
    got = maps.load({"areas": ["x", {"id": "a"}], "tokens": "nope"})
    assert got["areas"] == [{"id": "a"}] and got["tokens"] == []


def test_map_set_layout_returns_reasons_and_never_raises():
    layout, errors = maps.set_layout(tavern())
    assert layout is not None and errors == []
    bad, errors = maps.set_layout(with_(tokens=[{"id": "a"}]))
    assert bad is None and errors
    for junk in (None, 7, "x", [], {"areas": "no"}, {"areas": [1]}, {"areas": [{"id": 5, "x": "a"}]},
                 {"tokens": [{"id": "t", "name": "T", "kind": "hero", "x": None, "y": 1, "size": 1}]}):
        assert maps.set_layout(junk)[1]


# --- validation: areas -------------------------------------------------------------

def test_map_area_rules():
    layout = with_(areas=[{"id": "a", "name": "A", "x": 38, "y": 0, "w": 3, "h": 2}], exits=[], features=[], tokens=[])
    assert "inside the 40x40 grid" in errors_of(layout)
    layout["areas"][0].update(x=-1, w=2)
    assert "inside the 40x40 grid" in errors_of(layout)
    layout["areas"][0].update(x=0, w=0)
    assert "at least 1" in errors_of(layout)
    layout["areas"][0].update(x=36, w=4, h=4)  # touches the edge exactly: fine
    assert maps.validate(layout) == []


def test_map_areas_may_touch_but_not_overlap():
    layout = with_()
    assert maps.validate(layout) == []  # common room and kitchen touch
    layout["areas"][1]["x"] = 11
    assert "overlaps" in errors_of(layout)


def test_map_unique_ids_and_names():
    layout = with_()
    layout["areas"][1].update(id="common-room")
    assert "duplicate area id" in errors_of(layout)
    layout = with_()
    layout["areas"][1].update(name="common ROOM")
    assert "duplicate area name" in errors_of(layout)
    layout = with_()
    layout["tokens"][1].update(id="rowan")
    assert "duplicate token id" in errors_of(layout)
    layout = with_()
    layout["tokens"][1].update(name="rowan")
    assert "duplicate token name" in errors_of(layout)
    layout = with_()
    layout["exits"][1].update(id="front-door")
    assert "duplicate exit id" in errors_of(layout)
    layout = with_(features=[{"name": "Bar", "x": 1, "y": 1, "w": 1, "h": 1},
                             {"name": "bar", "x": 2, "y": 2, "w": 1, "h": 1}])
    assert "duplicate feature name" in errors_of(layout)


def test_map_bad_ids_and_types_are_reasons_not_crashes():
    layout = with_()
    layout["areas"][0]["id"] = "Not A Slug"
    assert "slug" in errors_of(layout)
    layout = with_()
    layout["areas"][0]["w"] = "wide"
    assert "'w' must be a whole number" in errors_of(layout)
    layout = with_()
    layout["areas"][0]["w"] = True
    assert "'w' must be a whole number" in errors_of(layout)


# --- validation: exits -------------------------------------------------------------

def test_map_exit_must_be_on_area_edge():
    layout = with_()
    layout["exits"][0].update(x=5, y=4)  # middle of the room
    assert "not on the edge" in errors_of(layout)
    layout["exits"][0].update(x=5, y=8)  # outside the room
    assert "not on the edge" in errors_of(layout)
    layout["exits"][0].update(x=0, y=0)  # a corner is on the edge
    assert maps.validate(layout) == []


def test_map_exit_references_and_vocabulary():
    layout = with_()
    layout["exits"][0]["from"] = "nowhere"
    assert "'from' must be the id of an area" in errors_of(layout)
    layout = with_()
    layout["exits"][1]["to"] = "cellar"
    assert "'to' must be null" in errors_of(layout)
    layout = with_()
    layout["exits"][1]["to"] = "common-room"
    assert "different area" in errors_of(layout)
    layout = with_()
    layout["exits"][0]["state"] = "ajar"
    assert "open, closed or locked" in errors_of(layout)
    layout = with_()
    layout["exits"][0]["kind"] = "trapdoor"
    assert "kind must be one of" in errors_of(layout)
    layout = with_()
    layout["exits"][1].update(x=5, y=7)
    assert "already on" in errors_of(layout)


# --- validation: features ----------------------------------------------------------

def test_map_feature_must_sit_inside_one_area():
    layout = with_()
    layout["features"][0].update(x=10, w=4)  # straddles the common room and kitchen
    assert "inside a single area" in errors_of(layout)
    layout["features"][0].update(x=30, w=1)
    assert "inside a single area" in errors_of(layout)
    layout["features"][0].update(x=8, w=3)
    assert maps.validate(layout) == []


# --- validation: tokens ------------------------------------------------------------

def test_map_token_must_be_inside_an_area():
    layout = with_()
    layout["tokens"][0].update(x=30, y=30)
    assert "not inside any area" in errors_of(layout)


def test_map_token_not_on_blocking_feature_but_may_stand_on_open_ground_feature():
    layout = with_()
    layout["tokens"][0].update(x=9, y=1)
    assert "blocked by a feature" in errors_of(layout)
    layout["features"][0]["blocks"] = False
    assert maps.validate(layout) == []


def test_map_token_may_stand_on_an_exit_square():
    layout = with_()
    layout["tokens"][0].update(x=5, y=7)
    assert maps.validate(layout) == []


def test_map_tokens_never_share_a_square():
    layout = with_()
    layout["tokens"][1].update(x=3, y=4)
    assert "already taken by Rowan" in errors_of(layout)


def test_map_large_token_footprint_counts():
    layout = with_()
    layout["tokens"][1].update(x=2, y=3, size=2)  # covers 2-3 x 3-4, which includes Rowan at 3,4
    assert "already taken" in errors_of(layout)
    layout["tokens"][1].update(x=4, y=4)  # covers 4-5 x 4-5
    assert maps.validate(layout) == []
    layout["tokens"][1].update(x=11, y=0)  # straddles the wall into the kitchen: only an open exit as wide as it is allows that
    assert "straddle" in errors_of(layout)
    layout["tokens"][1].update(x=17, y=7)  # runs off the map
    assert "not inside any area" in errors_of(layout)
    layout["tokens"][1].update(x=4, y=4, size=5)
    assert "size must be 1 to 4" in errors_of(layout)
    layout["tokens"][1].update(size=0)
    assert "size must be 1 to 4" in errors_of(layout)


def test_map_token_kind_checked():
    layout = with_()
    layout["tokens"][1]["kind"] = "dragon"
    assert "kind must be one of" in errors_of(layout)


def test_map_invalid_input_leaves_original_untouched():
    layout = tavern()
    before = copy.deepcopy(layout)
    bad = copy.deepcopy(layout)
    bad["tokens"][0].update(x=99)
    assert maps.set_layout(bad)[0] is None
    assert layout == before


# --- distance ----------------------------------------------------------------------

def tok(x, y, size=1, id="t"):
    return {"id": id, "name": id, "kind": "monster", "x": x, "y": y, "size": size}


def test_map_distance_straight_and_diagonal():
    assert maps.distance_ft(tok(0, 0), tok(0, 1)) == 5
    assert maps.distance_ft(tok(0, 0), tok(6, 0)) == 30
    assert maps.distance_ft(tok(0, 0), tok(3, 3)) == 15  # diagonals cost 5 each
    assert maps.distance_ft(tok(0, 0), tok(2, 5)) == 25  # Chebyshev
    assert maps.distance_ft(tok(4, 4), tok(0, 0)) == 20


def test_map_distance_with_large_creature_uses_nearest_square():
    ogre = tok(5, 5, size=2)  # occupies 5-6 x 5-6
    assert maps.distance_ft(tok(4, 5), ogre) == 5   # adjacent
    assert maps.distance_ft(tok(4, 4), ogre) == 5   # diagonal-adjacent
    assert maps.distance_ft(tok(7, 7), ogre) == 5
    assert maps.distance_ft(tok(0, 5), ogre) == 25
    assert maps.distance_ft(ogre, tok(10, 6)) == 20
    assert maps.distance_ft(tok(0, 0, 3), tok(5, 0, 2)) == 15  # squares 0-2 and 5-6: nearest are 2 and 5


def test_map_creatures_within_and_hero_distances():
    layout = tavern()
    layout["tokens"].append({"id": "goblin-2", "name": "Goblin 2", "kind": "monster", "x": 3, "y": 6, "size": 1})
    found = maps.creatures_within(layout, "rowan", 15)
    assert [(t["id"], d) for t, d in found] == [("goblin-2", 10), ("goblin-1", 15)]
    assert [t["id"] for t, _ in maps.creatures_within(layout, "Rowan", 10)] == ["goblin-2"]
    assert maps.creatures_within(layout, "rowan", 15, kinds=("hero",)) == []
    assert maps.creatures_within(layout, "ghost", 30) == []
    assert maps.token(layout, "goblin 1")["id"] == "goblin-1"  # by name or combatant
    assert maps.to_json(layout, "Rowan")["distances"] == {"goblin-1": 15, "goblin-2": 10}


# --- walking -----------------------------------------------------------------------

def room(w=7, h=5, feature=None, tokens=()):
    layout = {"areas": [{"id": "r", "name": "R", "x": 0, "y": 0, "w": w, "h": h}], "exits": [],
              "features": feature or [], "tokens": list(tokens)}
    assert maps.validate(layout) == []
    return layout


def test_map_walkable():
    layout = tavern()
    assert maps.walkable(layout, 3, 4)
    assert not maps.walkable(layout, 9, 1)    # bar counter
    assert not maps.walkable(layout, 30, 30)  # outside
    assert not maps.walkable(layout, 5, 7)    # closed front door
    assert maps.walkable(layout, 11, 3)       # open kitchen door


def test_map_path_straight_and_diagonal():
    layout = room()
    assert maps.path_feet(layout, (0, 0), (6, 0)) == 30
    assert maps.path_feet(layout, (0, 0), (4, 4)) == 20
    assert maps.path_feet(layout, (0, 0), (0, 0)) == 0


def test_map_path_goes_around_a_wall():
    wall = [{"name": "Wall", "x": 3, "y": 0, "w": 1, "h": 4, "blocks": True}]
    layout = room(feature=wall)
    assert maps.distance_ft(tok(2, 1), tok(4, 1)) == 10
    assert maps.path_feet(layout, (2, 1), (4, 1)) == 30  # down to the gap at row 4 and back up
    assert maps.path_feet(layout, (0, 4), (6, 4)) == 30  # the gap row itself is open
    full = room(feature=[{"name": "Wall", "x": 3, "y": 0, "w": 1, "h": 5, "blocks": True}])
    assert maps.path_feet(full, (0, 1), (6, 1)) is None


def test_map_path_through_open_vs_closed_door():
    layout = tavern()
    layout["tokens"] = []
    assert maps.path_feet(layout, (10, 3), (13, 3)) == 15  # 11,3 door then 12,3 then 13,3
    layout["exits"][1]["state"] = "closed"
    assert maps.path_feet(layout, (10, 3), (13, 3)) is None
    layout["exits"][1]["state"] = "locked"
    assert maps.path_feet(layout, (10, 3), (13, 3)) is None
    layout["exits"][1]["state"] = "open"
    layout["exits"][1]["kind"] = "window"
    assert maps.path_feet(layout, (10, 3), (13, 3)) is None


def test_map_path_cannot_cut_between_areas_off_the_door():
    layout = tavern()
    layout["tokens"] = []
    # (11,2) and (12,2) touch across the wall but there is no exit there: go via the door at 11,3
    assert maps.path_feet(layout, (11, 2), (12, 2)) == 15  # 11,3 (door), 12,3, then 12,2: no diagonal across areas
    layout["exits"][1]["state"] = "closed"
    assert maps.path_feet(layout, (11, 2), (12, 2)) is None


def test_map_path_cannot_end_on_a_creature_or_pass_a_hostile():
    corridor = {"areas": [{"id": "c", "name": "C", "x": 0, "y": 0, "w": 5, "h": 1}], "exits": [], "features": [],
                "tokens": [{"id": "me", "name": "Me", "kind": "hero", "x": 0, "y": 0, "size": 1},
                           {"id": "ally", "name": "Ally", "kind": "npc", "x": 2, "y": 0, "size": 1},
                           {"id": "orc", "name": "Orc", "kind": "monster", "x": 3, "y": 0, "size": 1}]}
    assert maps.validate(corridor) == []
    assert maps.path_feet(corridor, (0, 0), (2, 0), mover="me") is None   # can't end on the ally
    assert maps.path_feet(corridor, (0, 0), (4, 0), mover="me") == 20     # walks through both
    assert maps.path_feet(corridor, (0, 0), (4, 0), mover="me", hostile=["orc"]) is None
    assert maps.path_feet(corridor, (0, 0), (1, 0), mover="me", hostile=["orc"]) == 5
    assert maps.path_feet(corridor, (0, 0), (9, 9), mover="me") is None   # off the map


def test_map_large_mover_needs_its_whole_footprint():
    def room(exits, extra=()):
        ex = [{"id": f"d{i}", "name": f"D{i}", "kind": "opening", "x": 4, "y": y, "from": "a", "to": "b",
               "to_name": "", "state": "open"} for i, y in enumerate(exits)]
        return {"areas": [{"id": "a", "name": "A", "x": 0, "y": 0, "w": 5, "h": 6},
                          {"id": "b", "name": "B", "x": 5, "y": 0, "w": 5, "h": 6}],
                "exits": ex, "features": [{"name": "Pillar", "x": 1, "y": 1, "w": 1, "h": 1, "blocks": True}],
                "tokens": [{"id": "ogre", "name": "Ogre", "kind": "monster", "x": 2, "y": 3, "size": 2}, *extra]}
    one_wide, two_wide = room([3]), room([3, 4])
    assert maps.validate(one_wide) == [] and maps.validate(two_wide) == []
    # a wall: the 2x2 footprint must fit inside the area
    assert maps.walkable(one_wide, 3, 4, 2) and not maps.walkable(one_wide, 4, 0, 2)
    assert maps.path_feet(one_wide, (2, 3), (3, 4), mover="ogre") == 5
    assert maps.path_feet(one_wide, (2, 3), (4, 0), mover="ogre") is None      # would overlap the east wall
    assert maps.path_feet(one_wide, (2, 3), (1, 0), mover="ogre") is None      # its footprint covers the pillar
    assert maps.path_feet(one_wide, (3, 3), (3, 0), mover="ogre") == 15
    # a 1-square door: a Large creature cannot squeeze through (a Medium one walks it)
    assert maps.path_feet(one_wide, (2, 3), (6, 3), mover="ogre") is None
    one_wide["tokens"].append({"id": "me", "name": "Me", "kind": "hero", "x": 3, "y": 3, "size": 1})
    assert maps.path_feet(one_wide, (3, 3), (6, 3), mover="me") == 15
    # a door two squares wide lets it through
    assert maps.path_feet(two_wide, (2, 3), (6, 3), mover="ogre") == 20
    # other creatures: not on the goal footprint, and a hostile one blocks every square of the footprint
    guard = {"id": "g", "name": "G", "kind": "npc", "x": 7, "y": 4, "size": 1}
    blocked = room([3, 4], [guard])
    assert maps.path_feet(blocked, (2, 3), (6, 3), mover="ogre") is None       # goal footprint holds the guard
    assert maps.path_feet(blocked, (2, 3), (6, 1), mover="ogre") == 25
    assert maps.path_feet(blocked, (2, 3), (6, 1), mover="ogre", hostile=["g"]) == 25
    wall_guard = {"id": "g", "name": "G", "kind": "npc", "x": 5, "y": 4, "size": 1}
    assert maps.path_feet(room([3, 4], [wall_guard]), (2, 3), (6, 3), mover="ogre", hostile=["g"]) is None


# --- rendering ---------------------------------------------------------------------

def test_map_render_for_dm_lists_areas_exits_and_distances():
    text = maps.render_for_dm(tavern(), "Rowan")
    assert "Area Common room: x 0-11, y 0-7 (60x40 ft) - smoky" in text
    assert "Exit Front door (door, closed) at 5,7 in Common room, leads to the village square" in text
    assert "Exit Kitchen door (door, open) at 11,3 in Common room, leads to Kitchen" in text
    assert "Feature Bar counter: x 8-10, y 1-1" in text
    assert "Rowan (hero) at 3,4" in text and "Goblin 1 (monster) at 6,4, 15 ft from Rowan" in text
    assert maps.render_for_dm(tavern(), "Rowan") == text  # deterministic


def test_map_render_marks_large_tokens():
    layout = tavern()
    layout["tokens"][1].update(size=2, x=5, y=4)
    assert "Goblin 1 (monster, 2x2 squares) at 5,4, 10 ft from Rowan" in maps.render_for_dm(layout, "Rowan")
