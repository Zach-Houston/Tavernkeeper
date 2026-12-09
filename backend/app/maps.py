"""The layout: a simple grid map of the current place, kept as part of the scene record.

Positions and distances are facts the app owns, not things the model can drift on. The layout is
JSON, stored as a versioned snapshot beside the scene (table `layouts`, see db.py), so Rewind and
Regenerate roll it back exactly like the scene. A campaign with no layout loads an empty one.

Every square is 5 ft. Coordinates are whole squares: x grows east, y grows south, (0, 0) is the
top-left square, and the grid is at most GRID_MAX x GRID_MAX squares.

    {
      "version": 1,
      "areas":    [{"id": "common-room", "name": "Common room", "x": 0, "y": 0, "w": 12, "h": 8, "note": ""}],
      "exits":    [{"id": "front-door", "name": "Front door", "kind": "door", "x": 5, "y": 7,
                    "from": "common-room", "to": null, "to_name": "the village square", "state": "closed"}],
      "features": [{"name": "Bar counter", "x": 8, "y": 1, "w": 3, "h": 1, "blocks": true}],
      "tokens":   [{"id": "rowan", "name": "Rowan", "kind": "hero", "x": 3, "y": 4, "size": 1, "combatant": ""}]
    }

Rules (see validate): areas lie inside the grid and never overlap; an exit is a square on the edge
of its `from` area (`to` is another area's id, or null when it leads off the map); a feature lies
inside one area; a token's squares (size x size, origin top-left) all lie inside areas, off blocking
features, and never share a square with another token. Ids and names are unique.

Movement: squares move orthogonally or diagonally at 5 ft each (SRD 5.1 default grid rule). Inside
an area anything not blocked is walkable; between two areas only through an open exit whose `to` is
the neighbouring area (the squares must touch across the exit). Closed or locked exits, windows and
blocking features are impassable. A path is for the mover's whole footprint: every square a Large
(2x2) or bigger creature would cover, at each step and at the goal, must be walkable and the step must
be allowed for each of those squares, so it cannot fit through a 1-square door or gap (it needs its full
footprint and cannot squeeze). Path squares are the mover's origin (top-left) square.

Optional extras: the layout may carry "name" (the place it draws, set by `[[map new ...]]`) and
"came_from" (the place the hero left, used to put the hero at the exit they came through); a token may
carry "down": true (a foe at 0 HP, which stays on the map until the fight ends).

Everything here is pure: functions take and return plain dicts and never touch the database.

The DM's `[[map ...]]` tags (maptags.py) are the only way the model changes the layout. The app validates
each one with `validate` against the current layout; an invalid tag is refused, nothing changes and the DM
is told why next turn. Layout tags come first, then placements, then moves in the order written.

    [[map new The cellar]]                          a new place: replaces the layout (the hero and tracked creatures
                                                    are put on it by the app)
    [[map area Kitchen 12,0 6x8]]                   area: name, top-left x,y, width x height in squares
    [[map door Kitchen door 11,4 to Kitchen closed]]   exit on an area's edge. Kinds: door, opening, archway, stairs, window,
    [[map exit Front door 5,7 to the village square]]  passage, gate, hatch ("exit" = door). `to` is an area on the map (the
                                                    square across the edge must belong to it) or a place off the map;
                                                    optional `from <area>`, and open / closed / locked (doors and gates
                                                    default to closed, other exits to open)
    [[map feature Bar counter 8,1 3x1]]             a fixture (w x h defaults to 1x1); add "walkable" for a rug or a
                                                    puddle: anything else blocks movement
    [[map open Kitchen door]]  [[map close ...]]  [[map lock ...]]  [[map unlock ...]]   an exit's state
    [[map place Goblin 2 at 6,3]]                   put a creature on the map (a tracked creature, an NPC in the scene's
                                                    present list); a taken or invalid square falls back to the nearest
                                                    free one. [[spawn goblin at 6,3]] says the same. The hero is placed
                                                    by the app, never by a tag
    [[map move Goblin 2 to 4,3]]  [[map move Goblin 2 to Rowan]]   walks the creature along the shortest path, at most its
                                                    walking speed (stat block, default 30 ft) and stops where that runs out
                                                    (the DM is told where); no path = refused. The hero is never moved by a tag
                                                    ("->" or an arrow can stand for "to"; the hero is moved by the app:
                                                    see distances.py and engine.apply_hero_move)
    [[map remove Bar counter]]                      takes a feature, an exit or a creature off the map

Creatures on the combat tracker are on the map automatically (a foe at 0 HP stays as a token marked down; a foe that
is removed from the tracker, and every creature when the fight ends, leaves the map).
"""

from __future__ import annotations

import json
import re
from collections import deque

GRID_MAX = 40
FEET = 5
VERSION = 1
EXIT_KINDS = ("door", "opening", "archway", "stairs", "window", "passage", "gate", "hatch")
EXIT_STATES = ("open", "closed", "locked")
TOKEN_KINDS = ("hero", "monster", "npc", "object")
MAX_TOKEN_SIZE = 4
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_DIRS = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]


def empty() -> dict:
    return {"version": VERSION, "areas": [], "exits": [], "features": [], "tokens": []}


def is_empty(layout: dict | None) -> bool:
    return not layout or not any(layout.get(k) for k in ("areas", "exits", "features", "tokens"))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:40]


def load(raw: object) -> dict:
    """A stored layout (JSON text or dict) as a layout dict; anything missing or unreadable is empty."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else None
        except json.JSONDecodeError:
            raw = None
    if not isinstance(raw, dict):
        return empty()
    out = empty()
    for key in ("name", "came_from"):
        if isinstance(raw.get(key), str) and raw[key].strip():
            out[key] = raw[key].strip()
    for key in ("areas", "exits", "features", "tokens"):
        items = raw.get(key)
        out[key] = [dict(i) for i in items if isinstance(i, dict)] if isinstance(items, list) else []
    return out


def dumps(layout: dict) -> str:
    return json.dumps(load(layout), separators=(",", ":"), sort_keys=True)


# --- validation --------------------------------------------------------------------

def _int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _text(v: object) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _cells(x: int, y: int, w: int, h: int):
    return ((cx, cy) for cx in range(x, x + w) for cy in range(y, y + h))


def validate(layout: object) -> list[str]:
    """Every reason this layout is unacceptable; an empty list means valid. Never raises."""
    if not isinstance(layout, dict):
        return ["The layout must be an object."]
    errors: list[str] = []
    for key in ("areas", "exits", "features", "tokens"):
        if key in layout and not isinstance(layout[key], list):
            errors.append(f"'{key}' must be a list.")
    if errors:
        return errors
    for key in ("name", "came_from"):
        if key in layout and not isinstance(layout[key], str):
            errors.append(f"'{key}' must be text.")
    if errors:
        return errors
    lists = {k: layout.get(k) or [] for k in ("areas", "exits", "features", "tokens")}
    for key, items in lists.items():
        if any(not isinstance(i, dict) for i in items):
            errors.append(f"Every entry in '{key}' must be an object.")
    if errors:
        return errors

    def need(kind: str, item: dict, fields: tuple[str, ...]) -> bool:
        label = f"{kind} {item.get('name') or item.get('id') or '?'!r}"
        ok = True
        for f in fields:
            if not _int(item.get(f)):
                errors.append(f"{label}: '{f}' must be a whole number.")
                ok = False
        return ok

    area_ids: set[str] = set()
    names: set[str] = set()
    good_areas: dict[str, tuple[int, int, int, int]] = {}  # id -> (x, y, w, h), valid ones only
    for a in lists["areas"]:
        label = f"Area {a.get('name') or a.get('id') or '?'!r}"
        if not (isinstance(a.get("id"), str) and _SLUG.match(a["id"])):
            errors.append(f"{label}: 'id' must be a short lowercase slug (letters, digits, hyphens).")
        elif a["id"] in area_ids:
            errors.append(f"{label}: duplicate area id {a['id']!r}.")
        else:
            area_ids.add(a["id"])
        if not _text(a.get("name")):
            errors.append(f"{label}: needs a name.")
        elif a["name"].strip().lower() in names:
            errors.append(f"{label}: duplicate area name.")
        else:
            names.add(a["name"].strip().lower())
        if not need("Area", a, ("x", "y", "w", "h")):
            continue
        x, y, w, h = a["x"], a["y"], a["w"], a["h"]
        if w < 1 or h < 1:
            errors.append(f"{label}: width and height must be at least 1 square.")
        elif x < 0 or y < 0 or x + w > GRID_MAX or y + h > GRID_MAX:
            errors.append(f"{label}: must lie inside the {GRID_MAX}x{GRID_MAX} grid (x/y from 0).")
        else:
            for oid, (ox, oy, ow, oh) in good_areas.items():
                if x < ox + ow and ox < x + w and y < oy + oh and oy < y + h:
                    errors.append(f"{label}: overlaps area {oid!r}.")
            if isinstance(a.get("id"), str) and a["id"] not in good_areas:
                good_areas[a["id"]] = (x, y, w, h)

    def area_of(px: int, py: int) -> str | None:
        return next((i for i, (x, y, w, h) in good_areas.items() if x <= px < x + w and y <= py < y + h), None)

    exit_ids: set[str] = set()
    exit_squares: set[tuple[int, int]] = set()
    for e in lists["exits"]:
        label = f"Exit {e.get('name') or e.get('id') or '?'!r}"
        if not (isinstance(e.get("id"), str) and _SLUG.match(e["id"])):
            errors.append(f"{label}: 'id' must be a short lowercase slug.")
        elif e["id"] in exit_ids:
            errors.append(f"{label}: duplicate exit id {e['id']!r}.")
        else:
            exit_ids.add(e["id"])
        if not _text(e.get("name")):
            errors.append(f"{label}: needs a name.")
        if e.get("kind") not in EXIT_KINDS:
            errors.append(f"{label}: kind must be one of {', '.join(EXIT_KINDS)}.")
        if e.get("state") not in EXIT_STATES:
            errors.append(f"{label}: state must be open, closed or locked.")
        if not need("Exit", e, ("x", "y")):
            continue
        src = e.get("from")
        if src not in area_ids:
            errors.append(f"{label}: 'from' must be the id of an area on the map.")
        elif src in good_areas:
            x, y, w, h = good_areas[src]
            inside = x <= e["x"] < x + w and y <= e["y"] < y + h
            if not (inside and (e["x"] in (x, x + w - 1) or e["y"] in (y, y + h - 1))):
                errors.append(f"{label}: ({e['x']},{e['y']}) is not on the edge of area {src!r}.")
        to = e.get("to")
        if to is not None and (to not in area_ids or to == src):
            errors.append(f"{label}: 'to' must be null or the id of a different area on the map.")
        elif to is not None and to in good_areas:
            tx, ty, tw, th = good_areas[to]
            if not any(tx <= e["x"] + dx < tx + tw and ty <= e["y"] + dy < ty + th
                       for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))):
                errors.append(f"{label}: it leads to area {to!r}, but the square across its edge is not in that area "
                              "(an exit between two areas must sit on the wall they share).")
        if e.get("to_name") is not None and not isinstance(e["to_name"], str):
            errors.append(f"{label}: 'to_name' must be text.")
        if (e["x"], e["y"]) in exit_squares:
            errors.append(f"{label}: another exit is already on ({e['x']},{e['y']}).")
        exit_squares.add((e["x"], e["y"]))

    blocked: set[tuple[int, int]] = set()
    feature_names: set[str] = set()
    for f in lists["features"]:
        label = f"Feature {f.get('name') or '?'!r}"
        if not _text(f.get("name")):
            errors.append(f"{label}: needs a name.")
        elif f["name"].strip().lower() in feature_names:
            errors.append(f"{label}: duplicate feature name.")
        else:
            feature_names.add(f["name"].strip().lower())
        if "blocks" in f and not isinstance(f["blocks"], bool):
            errors.append(f"{label}: 'blocks' must be true or false.")
        if not need("Feature", f, ("x", "y", "w", "h")):
            continue
        x, y, w, h = f["x"], f["y"], f["w"], f["h"]
        cells = list(_cells(x, y, w, h)) if 1 <= w <= GRID_MAX and 1 <= h <= GRID_MAX else []
        if not cells:
            errors.append(f"{label}: width and height must be 1 or more squares.")
        elif area_of(x, y) is None or any(area_of(cx, cy) != area_of(x, y) for cx, cy in cells):
            errors.append(f"{label}: must lie inside a single area.")
        elif f.get("blocks", True):
            blocked.update(cells)

    taken: dict[tuple[int, int], str] = {}
    token_ids: set[str] = set()
    token_names: set[str] = set()
    for t in lists["tokens"]:
        label = f"Token {t.get('name') or t.get('id') or '?'!r}"
        if not (isinstance(t.get("id"), str) and _SLUG.match(t["id"])):
            errors.append(f"{label}: 'id' must be a short lowercase slug.")
        elif t["id"] in token_ids:
            errors.append(f"{label}: duplicate token id {t['id']!r}.")
        else:
            token_ids.add(t["id"])
        if not _text(t.get("name")):
            errors.append(f"{label}: needs a name.")
        elif t["name"].strip().lower() in token_names:
            errors.append(f"{label}: duplicate token name.")
        else:
            token_names.add(t["name"].strip().lower())
        if t.get("kind") not in TOKEN_KINDS:
            errors.append(f"{label}: kind must be one of {', '.join(TOKEN_KINDS)}.")
        if t.get("combatant") is not None and not isinstance(t["combatant"], str):
            errors.append(f"{label}: 'combatant' must be text.")
        if "down" in t and not isinstance(t["down"], bool):
            errors.append(f"{label}: 'down' must be true or false.")
        if not need("Token", t, ("x", "y", "size")):
            continue
        if not 1 <= t["size"] <= MAX_TOKEN_SIZE:
            errors.append(f"{label}: size must be 1 to {MAX_TOKEN_SIZE} squares.")
            continue
        mine = list(_cells(t["x"], t["y"], t["size"], t["size"]))
        for cx, cy in mine:
            if area_of(cx, cy) is None:
                errors.append(f"{label}: square ({cx},{cy}) is not inside any area.")
                break
            if (cx, cy) in blocked:
                errors.append(f"{label}: square ({cx},{cy}) is blocked by a feature.")
                break
            if (cx, cy) in taken:
                errors.append(f"{label}: square ({cx},{cy}) is already taken by {taken[(cx, cy)]}.")
                break
        else:
            taken.update({sq: t.get("name") or t.get("id") for sq in mine})
    if not errors:
        whole = load(layout)
        for t in whole["tokens"]:
            if t["size"] > 1 and len({area_of(*sq) for sq in squares(t)}) > 1 and not walkable(whole, t["x"], t["y"], t["size"]):
                errors.append(f"Token {t['name']!r}: it is {t['size']}x{t['size']} squares and would straddle two areas; "
                              "a creature that big can only stand across a boundary where an open exit joins them "
                              "and the exit is as wide as it is.")
    return errors


def set_layout(raw: object) -> tuple[dict | None, list[str]]:
    """Validate a proposed layout. Returns (normalised layout, []) or (None, reasons)."""
    errors = validate(raw)
    return (None, errors) if errors else (load(raw), [])


# --- geometry ----------------------------------------------------------------------

def token(layout: dict, ref: str) -> dict | None:
    """A token by id, or by name or combatant name (case-insensitive)."""
    tokens = layout.get("tokens") or []
    found = next((t for t in tokens if t.get("id") == ref), None)
    if found:
        return found
    low = str(ref).strip().lower()
    return next((t for t in tokens if str(t.get("name", "")).lower() == low
                 or str(t.get("combatant") or "").lower() == low), None)


def hero(layout: dict, name: str = "") -> dict | None:
    heroes = [t for t in layout.get("tokens") or [] if t.get("kind") == "hero"]
    return next((t for t in heroes if name and t.get("name", "").lower() == name.lower()),
                heroes[0] if heroes else None)


def squares(t: dict) -> list[tuple[int, int]]:
    s = t.get("size") or 1
    return list(_cells(t["x"], t["y"], s, s))


def distance_ft(a: dict, b: dict) -> int:
    """Feet between two tokens: every square costs 5 ft, diagonals included (Chebyshev), measured
    between the nearest squares each occupies. Adjacent creatures are 5 ft apart."""
    sa, sb = a.get("size") or 1, b.get("size") or 1
    dx = max(a["x"] - (b["x"] + sb - 1), b["x"] - (a["x"] + sa - 1), 0)
    dy = max(a["y"] - (b["y"] + sb - 1), b["y"] - (a["y"] + sa - 1), 0)
    return max(dx, dy) * FEET


def creatures_within(layout: dict, ref: str, feet: int,
                     kinds: tuple[str, ...] | None = None) -> list[tuple[dict, int]]:
    """Other tokens within `feet` of the given token, nearest first."""
    me = token(layout, ref)
    if me is None:
        return []
    found = [(t, distance_ft(me, t)) for t in layout.get("tokens") or []
             if t is not me and (not kinds or t.get("kind") in kinds)]
    return sorted([p for p in found if p[1] <= feet], key=lambda p: (p[1], p[0].get("name", "")))


def area_at(layout: dict, x: int, y: int) -> dict | None:
    return next((a for a in layout.get("areas") or []
                 if a["x"] <= x < a["x"] + a["w"] and a["y"] <= y < a["y"] + a["h"]), None)


def exit_at(layout: dict, x: int, y: int) -> dict | None:
    return next((e for e in layout.get("exits") or [] if e["x"] == x and e["y"] == y), None)


def _blocked(layout: dict, x: int, y: int) -> bool:
    return any(f.get("blocks", True) and f["x"] <= x < f["x"] + f["w"] and f["y"] <= y < f["y"] + f["h"]
               for f in layout.get("features") or [])


def walkable(layout: dict, x: int, y: int, size: int = 1) -> bool:
    """A square someone can stand on or walk through: inside an area, not covered by a blocking
    feature, and not a closed or locked exit or a window. With `size` > 1 every square of the
    size x size footprint whose top-left is (x, y) must be walkable."""
    if size > 1:
        if not all(walkable(layout, cx, cy) for cx, cy in _cells(x, y, size, size)):
            return False
        # a footprint straddling two areas must be joined across the exit, not across a wall
        return all(_step_ok(layout, (x + i, y + j), (x + i + di, y + j + dj))
                   for i in range(size) for j in range(size) for di, dj in ((1, 0), (0, 1))
                   if i + di < size and j + dj < size)
    if area_at(layout, x, y) is None or _blocked(layout, x, y):
        return False
    e = exit_at(layout, x, y)
    return e is None or (e.get("state") == "open" and e.get("kind") != "window")


def _step_ok(layout: dict, a: tuple[int, int], b: tuple[int, int]) -> bool:
    area_a, area_b = area_at(layout, *a), area_at(layout, *b)
    if area_a is None or area_b is None:
        return False
    if area_a["id"] == area_b["id"]:
        return True
    if a[0] != b[0] and a[1] != b[1]:
        return False  # no cutting a corner between areas
    for here, area_there in ((a, area_b), (b, area_a)):
        e = exit_at(layout, *here)
        if e is not None and e.get("to") == area_there["id"]:
            return True
    return False


def shortest_path(layout: dict, start: tuple[int, int], goal: tuple[int, int], mover: str | None = None,
                  hostile: tuple[str, ...] | list[str] = ()) -> list[tuple[int, int]] | None:
    """Origin squares from start to goal inclusive (BFS, diagonals allowed), or None. The mover (a token
    id) can walk through other creatures' squares but not end on one; creatures whose id is in
    `hostile` are impassable. The start square is always allowed. A mover of size 2+ (its token's
    size) must have its whole footprint walkable at every step and at the goal, and each of its
    squares must make a legal step (a Large creature does not fit through a 1-square door)."""
    start, goal = (start[0], start[1]), (goal[0], goal[1])
    me = token(layout, mover) if mover else None
    size = (me.get("size") or 1) if me else 1
    occupied: dict[tuple[int, int], str] = {}
    for t in layout.get("tokens") or []:
        if t is not me and t.get("id") != mover:
            occupied.update({sq: t.get("id") for sq in squares(t)})

    def feet(origin: tuple[int, int]) -> list[tuple[int, int]]:
        return list(_cells(origin[0], origin[1], size, size))

    if not walkable(layout, goal[0], goal[1], size) or any(sq in occupied for sq in feet(goal)):
        return None
    if start == goal:
        return [start]
    if area_at(layout, *start) is None:
        return None
    prev: dict[tuple[int, int], tuple[int, int]] = {}
    seen = {start}
    queue = deque([start])
    while queue:
        cur = queue.popleft()
        for dx, dy in _DIRS:
            nxt = (cur[0] + dx, cur[1] + dy)
            if nxt in seen or not walkable(layout, nxt[0], nxt[1], size):
                continue
            if not all(_step_ok(layout, (c[0], c[1]), (c[0] + dx, c[1] + dy)) for c in feet(cur)):
                continue
            if any(occupied.get(sq) in hostile for sq in feet(nxt) if sq in occupied):
                continue
            seen.add(nxt)
            prev[nxt] = cur
            if nxt == goal:
                path = [nxt]
                while path[-1] != start:
                    path.append(prev[path[-1]])
                return path[::-1]
            queue.append(nxt)
    return None


def path_feet(layout: dict, start: tuple[int, int], goal: tuple[int, int], mover: str | None = None,
              hostile: tuple[str, ...] | list[str] = ()) -> int | None:
    path = shortest_path(layout, start, goal, mover, hostile)
    return None if path is None else (len(path) - 1) * FEET


# --- rendering ---------------------------------------------------------------------

def distances_from(layout: dict, ref: str) -> dict[str, int]:
    me = token(layout, ref)
    return {} if me is None else {t["id"]: distance_ft(me, t) for t in layout.get("tokens") or [] if t is not me}


def to_json(layout: dict, hero_name: str = "") -> dict:
    """The layout for the UI and API, with the hero's distance in feet to every other token."""
    layout = load(layout)
    h = hero(layout, hero_name)
    return {**layout, "grid_max": GRID_MAX, "feet_per_square": FEET,
            "hero": h["id"] if h else None, "distances": distances_from(layout, h["id"]) if h else {}}


def render_for_dm(layout: dict | None, hero_name: str = "") -> str:
    """Compact text for the DM's scene snapshot. Empty when there is no layout."""
    layout = load(layout)
    if is_empty(layout):
        return ""
    of = f" of {layout['name']}" if layout.get("name") else ""
    lines = [f"## Map{of} (5-ft squares; x east, y south, from the top-left square 0,0). The app owns positions and "
             "distances: use them as written, never move anyone yourself. The app moves the hero by their speed, closes the "
             "distance for a melee attack within the speed, refuses an attack out of reach or beyond a ranged "
             "attack's long range, and gives disadvantage beyond normal range or with a hostile creature within 5 ft; "
             "narrate what the app reports."]
    for a in layout["areas"]:
        note = f" - {a['note']}" if a.get("note") else ""
        lines.append(f"Area {a['name']}: x {a['x']}-{a['x'] + a['w'] - 1}, y {a['y']}-{a['y'] + a['h'] - 1} "
                     f"({a['w'] * FEET}x{a['h'] * FEET} ft){note}")
    names = {a["id"]: a["name"] for a in layout["areas"]}
    for e in layout["exits"]:
        dest = names.get(e.get("to")) or e.get("to_name") or "off the map"
        lines.append(f"Exit {e['name']} ({e['kind']}, {e['state']}) at {e['x']},{e['y']} in "
                     f"{names.get(e.get('from'), '?')}, leads to {dest}")
    for f in layout["features"]:
        lines.append(f"Feature {f['name']}: x {f['x']}-{f['x'] + f['w'] - 1}, y {f['y']}-{f['y'] + f['h'] - 1}"
                     + ("" if f.get("blocks", True) else " (can be walked over)"))
    h = hero(layout, hero_name)
    for t in layout["tokens"]:
        size = f", {t['size']}x{t['size']} squares" if t.get("size", 1) > 1 else ""
        dist = f", {distance_ft(h, t)} ft from {h['name']}" if h is not None and t is not h else ""
        down = ", DOWN" if t.get("down") else ""
        lines.append(f"{t['name']} ({t['kind']}{size}{down}) at {t['x']},{t['y']}{dist}")
    return "\n".join(lines)


def _line_key(line: str) -> str:
    """What a rendered map line is about (its kind and name), so a changed line replaces the old one."""
    return re.split(r"\s\(|:\s", line, maxsplit=1)[0]


def diff_for_dm(old: str, new: str) -> str:
    """The map part of a <dm-update>: only the lines that changed since `old` (both are `render_for_dm` text).
    A map that appears, is cleared, or is for another place is sent whole; otherwise a moved token (with its
    new distance), an added or removed area, exit or feature, and an exit's new state are one line each."""
    if not new:
        return "## Map\nThe map is cleared." if old else ""
    if not old or new.splitlines()[0] != old.splitlines()[0]:
        return new
    before, after = old.splitlines()[1:], new.splitlines()[1:]
    old_set, new_keys = set(before), {_line_key(line) for line in after}
    lines = [line for line in after if line not in old_set]
    lines += [f"{_line_key(line)}: (no longer on the map)" for line in before if _line_key(line) not in new_keys]
    return ("## Map changes (the app moved or changed these; everything else on the map is as before)\n"
            + "\n".join(lines)) if lines else ""


_STOP = {"the", "a", "an", "of", "at", "in", "on", "to", "and", "near", "by", "from", "inside", "outside"}


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(text).lower()) if w not in _STOP}


def place_gap(layout: dict | None, location: str) -> str:
    """The scene's location when it no longer matches the place the layout draws (the hero walked on and the
    DM wrote no `[[map new]]`), else "". A layout with no name, or no layout at all, never has a gap: the app
    does not guess where the hero is."""
    layout = load(layout)
    if is_empty(layout) or not layout.get("name") or not str(location or "").strip():
        return ""
    drawn = words(layout["name"]).union(*(words(a.get("name", "")) for a in layout["areas"]))
    return "" if drawn & words(location) else str(location).strip()
