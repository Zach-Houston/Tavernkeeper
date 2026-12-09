"""The DM's `[[map ...]]` tags: how the model changes the layout, and how the app validates and applies them.

The grammar is documented in the maps.py docstring. The rules here:

- Every tag is checked against the current layout with `maps.validate`. A tag that would make the layout
  invalid (an area overlapping another, an exit not on a wall, a feature off the map...) is refused: nothing
  changes and the DM is told why next turn, like any other refusal.
- Order: layout tags (new, area, exits, features, exit states, remove) in the order written, then `place`
  tags, then the app puts tracked creatures on the map and takes departed ones off, then moves in the order
  written (so a creature spawned in the same reply can be moved at once).
- The hero is never moved or placed by a tag: the app puts the hero token on a new map (at the exit the hero
  came in by, else the first free square) and the hero moves only when the player says so.
- A creature on the combat tracker is on the map: spawned ones are placed on free squares automatically,
  a foe at 0 HP stays as a token marked down, one removed from the tracker (and everyone when the fight
  ends) leaves the map.
- A move follows `maps.shortest_path` for the creature's whole footprint and goes at most its walking speed
  (stat block, default 30 ft); a longer move stops where the speed runs out and the DM is told where.

Everything here is pure: `apply` takes the layout, the DM's text and a small context, and returns the new
layout (or None if nothing changed) with notes for the chips and for the DM's next update.
"""

from __future__ import annotations

import copy
import re

from . import combat, content, maps

TAG_RE = re.compile(r"\[\[\s*map\b\s*(.*?)\]\]", re.IGNORECASE | re.DOTALL)
_XY = re.compile(r"\(?\s*(\d+)\s*,\s*(\d+)\s*\)?")
_DIMS = re.compile(r"(\d+)\s*(?:x|×|\*|by)\s*(\d+)", re.IGNORECASE)
_ARROW = re.compile(r"\s*(?:-+>|=+>|→|➔|➜|⇒)\s*")
_STATE_WORD = re.compile(r"\b(open|closed|shut|locked)\b", re.IGNORECASE)

NEW_VERBS = {"new", "start", "sketch", "create", "begin"}
AREA_VERBS = {"area", "room", "region", "zone"}
EXIT_VERBS = set(maps.EXIT_KINDS) | {"exit", "exits"}
FEATURE_VERBS = {"feature", "fixture", "furniture", "obstacle", "object"}
STATE_VERBS = {"open": "open", "close": "closed", "shut": "closed", "lock": "locked", "unlock": "closed"}
PLACE_VERBS = {"place", "put", "token"}
MOVE_VERBS = {"move", "moves", "walk", "go"}
REMOVE_VERBS = {"remove", "delete", "clear"}
_DOORS_CLOSED = ("door", "gate", "hatch", "window")
_SIZES = {"tiny": 1, "small": 1, "medium": 1, "large": 2, "huge": 3, "gargantuan": 4}
DEFAULT_SPEED = 30
SPAWN_DISTANCE = 6  # squares (30 ft) from the hero: where foes appear when no square is given


def parse_tags(text: str) -> list[tuple[str, str]]:
    """(verb, rest) for every `[[map ...]]` tag, in order. The verb is lowercase; an empty one stays empty."""
    out = []
    for m in TAG_RE.finditer(text or ""):
        body = " ".join(m.group(1).split())
        verb, _, rest = body.partition(" ")
        out.append((verb.lower().strip(":,"), rest.strip()))
    return out


def strip_tags(text: str) -> str:
    return TAG_RE.sub("", text)


def has_tags(text: str) -> bool:
    return bool(TAG_RE.search(text or ""))


def _norm(name: str) -> str:
    n = re.sub(r"[^a-z0-9 ']+", " ", str(name).lower())
    n = re.sub(r"^(the|a|an|that|this)\s+", "", " ".join(n.split()))
    return n


def _find(items: list[dict], ref: str, keys: tuple[str, ...] = ("name",)) -> dict | None:
    """An item by name: exact (ignoring case and a leading 'the'), else a unique partial match."""
    key = _norm(ref)
    if not key:
        return None
    for i in items:
        if any(_norm(i.get(k) or "") == key for k in keys):
            return i
    if len(key) >= 3:
        part = [i for i in items if any(_norm(i.get(k) or "") and (key in _norm(i[k]) or _norm(i[k]) in key) for k in keys)]
        if len(part) == 1:
            return part[0]
    return None


def _clean_name(text: str) -> str:
    return text.strip(" ,:;-\"'*()")


def _speed(monster_id: str | None) -> int:
    m = content.monsters().get(monster_id or "")
    if not m:
        return DEFAULT_SPEED
    figures = re.findall(r"(?:(\w+)\s+)?(\d+)\s*ft", str(m.get("speed", "")), re.IGNORECASE)
    if not figures:
        return DEFAULT_SPEED
    for mode, feet in figures:  # the bare or "walk" figure; fly/swim/climb/burrow are not ground speed
        if mode.lower() in ("", "walk"):
            return int(feet)
    return 0  # only other modes listed: it cannot walk


def _size(monster_id: str | None) -> int:
    m = content.monsters().get(monster_id or "")
    return _SIZES.get(str(m.get("size", "")).lower(), 1) if m else 1


class _Run:
    def __init__(self, layout: dict, ctx: dict):
        self.layout = copy.deepcopy(maps.load(layout))
        self.ctx = ctx
        self.hero_name = str(ctx.get("hero") or "")
        fight = ctx.get("combat")
        self.fighters = list(fight.get("combatants") or []) if combat.is_active(fight) else []
        self.notes: list[dict] = []
        self.moved: dict[str, int] = {k: int(v) for k, v in (ctx.get("moved") or {}).items()}  # feet already walked
        self.sketched: list[str] = []
        self.hero_speed = DEFAULT_SPEED
        self.last_feet = 0  # feet of the last move made
        self.hero_mode = False  # the app is moving the hero (move_hero / approach), not a [[map move]] tag
        self.unlimited = False  # a hero out of combat has no distance limit
        self.reach = maps.FEET  # an approach to a token stops at the first square within this many feet of it

    # --- notes -------------------------------------------------------------------
    def chip(self, text: str, tell: str = "", **extra) -> None:
        self.notes.append({"text": text, "ok": True, **({"tell": tell} if tell else {}), **extra})

    def refuse(self, verb: str, body: str, reason: str) -> None:
        short = reason if len(reason) <= 90 else reason[:87] + "..."
        if self.hero_mode:
            self.notes.append({"text": f"Move refused: {short}", "ok": False,
                               "tell": f"The app did not move {self.hero_name or 'the hero'}: {reason} "
                                       "Don't narrate the move as having happened."})
            return
        tag = f"[[map {verb} {body}]]".replace(" ]]", "]]")
        self.notes.append({"text": f"Map refused: {short}", "ok": False,
                           "tell": f"The app refused {tag}: {reason} Nothing changed; don't narrate it as having happened."})

    def commit(self, candidate: dict, verb: str, body: str) -> bool:
        errors = maps.validate(candidate)
        if errors:
            self.refuse(verb, body, " ".join(errors[:2]))
            return False
        self.layout = maps.load(candidate)
        return True

    def _uid(self, kind: str, base: str) -> str:
        taken = {i.get("id") for i in self.layout[kind]}
        base = maps.slug(base) or kind[:-1]
        out, n = base, 2
        while out in taken:
            out, n = f"{base[:36]}-{n}", n + 1
        return out

    # --- lookups -----------------------------------------------------------------
    def token(self, ref: str) -> dict | None:
        found = maps.token(self.layout, ref)
        return found or _find(self.layout["tokens"], ref, ("name", "combatant"))

    def fighter(self, ref: str) -> dict | None:
        return combat.find({"combatants": self.fighters}, ref) if self.fighters else None

    def area_name(self, area_id: str | None) -> str:
        return next((a["name"] for a in self.layout["areas"] if a["id"] == area_id), "")

    def occupied(self, ignore: str | None = None) -> dict[tuple[int, int], str]:
        return {sq: t["id"] for t in self.layout["tokens"] if t["id"] != ignore for sq in maps.squares(t)}

    def standable(self, x: int, y: int, size: int, ignore: str | None = None) -> bool:
        if not maps.walkable(self.layout, x, y, size):
            return False
        taken = self.occupied(ignore)
        return not any(sq in taken for sq in maps._cells(x, y, size, size))

    def free_squares(self, size: int) -> list[tuple[int, int]]:
        taken = self.occupied()
        out = []
        for a in self.layout["areas"]:
            for y in range(a["y"], a["y"] + a["h"]):
                for x in range(a["x"], a["x"] + a["w"]):
                    if maps.exit_at(self.layout, x, y) is None and maps.walkable(self.layout, x, y, size) \
                            and not any(sq in taken for sq in maps._cells(x, y, size, size)):
                        out.append((x, y))
        return out

    def nearest_free(self, x: int, y: int, size: int) -> tuple[int, int] | None:
        here = maps.area_at(self.layout, x, y)
        free = self.free_squares(size)
        if not free:
            return None
        return min(free, key=lambda s: (0 if here and maps.area_at(self.layout, *s) is here else 1,
                                        max(abs(s[0] - x), abs(s[1] - y)), s[1], s[0]))

    # --- layout tags -------------------------------------------------------------
    def new(self, body: str) -> None:
        name = _clean_name(body)
        if not name:
            return self.refuse("new", body, "give the place a name, e.g. [[map new The cellar]].")
        if _norm(self.layout.get("name", "")) == _norm(name):
            return  # sketching the same place again changes nothing
        came = self.layout.get("name") or str(self.ctx.get("location") or "")
        fresh = maps.empty()
        fresh["name"] = name
        if came:
            fresh["came_from"] = came
        self.layout = fresh
        self.chip(f"Map: {name}")

    def area(self, body: str) -> None:
        m = _XY.search(body)
        dims = _DIMS.search(body[m.end():]) if m else None
        name = _clean_name(body[:m.start()]) if m else ""
        if not (m and dims and name):
            return self.refuse("area", body, "an area needs a name, its top-left square and its size, e.g. [[map area Kitchen 12,0 6x8]].")
        x, y, w, h = int(m.group(1)), int(m.group(2)), int(dims.group(1)), int(dims.group(2))
        note = _clean_name(body[m.end():][dims.end():])
        existing = next((a for a in self.layout["areas"] if _norm(a["name"]) == _norm(name)), None)
        if existing and (existing["x"], existing["y"], existing["w"], existing["h"]) == (x, y, w, h):
            return
        cand = copy.deepcopy(self.layout)
        cand["areas"].append({"id": self._uid("areas", name), "name": name, "x": x, "y": y, "w": w, "h": h, "note": note})
        new_id = cand["areas"][-1]["id"]
        for e in cand["exits"]:  # an exit drawn before the area it leads to now joins it
            if e.get("to") is None and e.get("to_name") and _norm(e["to_name"]) == _norm(name) and e.get("from") != new_id:
                e["to"] = new_id
                if maps.validate(cand):
                    e["to"] = None
        if self.commit(cand, "area", body):
            self.sketched.append(name)

    def exit(self, verb: str, body: str) -> None:
        m = _XY.search(body)
        name = _clean_name(body[:m.start()]) if m else ""
        if not (m and name):
            return self.refuse(verb, body, "an exit needs a name and the square it is on, e.g. [[map door Kitchen door 11,4 to Kitchen closed]].")
        x, y = int(m.group(1)), int(m.group(2))
        rest = body[m.end():].replace("->", " to ").replace("→", " to ")
        rest = re.sub(r"\bleads\b", " ", rest, flags=re.IGNORECASE)
        sm = _STATE_WORD.search(rest)
        state = {"shut": "closed"}.get(sm.group(1).lower(), sm.group(1).lower()) if sm else None
        rest = _STATE_WORD.sub(" ", rest)
        fm = re.search(r"\bfrom\s+(.+?)(?=\s+to\b|$)", rest, re.IGNORECASE)
        src_ref = _clean_name(fm.group(1)) if fm else ""
        if fm:
            rest = rest[:fm.start()] + rest[fm.end():]
        tm = re.search(r"\bto\s+(.+)$", rest, re.IGNORECASE)
        dest = _clean_name(tm.group(1)) if tm else ""
        kind = "door" if verb == "exit" or verb == "exits" else verb
        state = state or ("closed" if kind in _DOORS_CLOSED else "open")
        here = maps.area_at(self.layout, x, y)
        src = _find(self.layout["areas"], src_ref) if src_ref else here
        if here is None:
            return self.refuse(verb, body, f"({x},{y}) is not inside any area; sketch the area first.")
        if src is None or src is not here:
            return self.refuse(verb, body, f"({x},{y}) is in {here['name']}, so the exit leaves {here['name']}"
                               + (f", not {src_ref}" if src_ref else "") + ".")
        target = _find(self.layout["areas"], dest) if dest else None
        if target is not None and target is here:
            return self.refuse(verb, body, f"({x},{y}) is inside {here['name']} itself; an exit sits on the edge square of the "
                               "area it leaves, against the area it leads to.")
        entry = {"id": "", "name": name, "kind": kind, "x": x, "y": y, "from": here["id"],
                 "to": target["id"] if target else None, "to_name": "" if target else dest, "state": state}
        cand = copy.deepcopy(self.layout)
        same = next((e for e in cand["exits"] if _norm(e["name"]) == _norm(name)), None)
        if same is not None:
            if (same["x"], same["y"]) != (x, y):
                return self.refuse(verb, body, f"there is already an exit called {same['name']} at {same['x']},{same['y']}.")
            entry["id"] = same["id"]
            if same == entry:
                return
            cand["exits"][cand["exits"].index(same)] = entry
        else:
            entry["id"] = self._uid("exits", name)
            cand["exits"].append(entry)
        if self.commit(cand, verb, body):
            self.sketched.append(name)

    def feature(self, body: str) -> None:
        m = _XY.search(body)
        name = _clean_name(body[:m.start()]) if m else ""
        if not (m and name):
            return self.refuse("feature", body, "a feature needs a name and its top-left square, e.g. [[map feature Bar counter 8,1 3x1]].")
        rest = body[m.end():]
        dims = _DIMS.search(rest)
        w, h = (int(dims.group(1)), int(dims.group(2))) if dims else (1, 1)
        blocks = not re.search(r"\b(walkable|passable|rug|puddle|no block|does not block)\b", rest, re.IGNORECASE)
        item = {"name": name, "x": int(m.group(1)), "y": int(m.group(2)), "w": w, "h": h, "blocks": blocks}
        cand = copy.deepcopy(self.layout)
        same = next((f for f in cand["features"] if _norm(f["name"]) == _norm(name)), None)
        if same is not None:
            if {k: same.get(k, True if k == "blocks" else None) for k in item} == item:
                return
            cand["features"][cand["features"].index(same)] = item
        else:
            cand["features"].append(item)
        if self.commit(cand, "feature", body):
            self.sketched.append(name)

    def exit_state(self, verb: str, body: str) -> None:
        want = STATE_VERBS[verb]
        e = _find(self.layout["exits"], body)
        if e is None:
            names = ", ".join(x["name"] for x in self.layout["exits"]) or "none yet"
            return self.refuse(verb, body, f"there is no exit called {body or '?'} (exits: {names}).")
        if e["state"] == want:
            return
        if verb == "unlock" and e["state"] != "locked":
            return  # nothing to unlock: an open or closed exit stays as it is
        if verb in ("close", "shut") and e["state"] == "locked":
            return  # already shut; closing never changes a lock
        if verb == "open" and e["state"] == "locked":
            return self.refuse(verb, body, f"the {e['name']} is locked; [[map unlock {e['name']}]] first.")
        if want != "open" and any((e["x"], e["y"]) in maps.squares(t) for t in self.layout["tokens"]):
            return self.refuse(verb, body, f"someone is standing in the {e['name']}.")
        e["state"] = want
        past = {"open": "opened", "closed": "closed", "locked": "locked"}[want]
        self.chip(f"{e['name']} {'unlocked' if verb == 'unlock' else past}")

    def remove(self, body: str) -> None:
        layout = self.layout
        for key, label in (("features", "feature"), ("exits", "exit")):
            item = _find(layout[key], body)
            if item is not None:
                layout[key].remove(item)
                return self.chip(f"Removed {item['name']}")
        t = self.token(body)
        if t is None:
            return self.refuse("remove", body, f"nothing called {body or '?'} is on the map.")
        if t["kind"] == "hero":
            return self.refuse("remove", body, "the hero's token is the app's.")
        if t.get("combatant"):
            return self.refuse("remove", body, f"{t['name']} is on the combat tracker; [[remove {t['combatant']}]] "
                               "(the tracker tag) takes it off the map too.")
        layout["tokens"].remove(t)
        self.chip(f"Removed {t['name']}")

    # --- tokens ------------------------------------------------------------------
    def place(self, body: str) -> None:
        m = _XY.search(body)
        name = re.sub(r"\s+(?:at|to|on|in|near)$", "", _clean_name(body[:m.start()]), flags=re.IGNORECASE) if m else ""
        if not (m and name):
            return self.refuse("place", body, "say who and where, e.g. [[map place Goblin 2 at 6,3]].")
        x, y = int(m.group(1)), int(m.group(2))
        if not self.layout["areas"]:
            return self.refuse("place", body, "there is no map yet; sketch the place first.")
        if name.lower() == self.hero_name.lower() or (self.token(name) or {}).get("kind") == "hero":
            return self.refuse("place", body, "the hero's token is the app's; it is placed when the map is made "
                               "and moves only when the player says so.")
        have = self.token(name)
        if have is not None:
            return self.refuse("place", body, f"{have['name']} is already on the map at {have['x']},{have['y']}; "
                               "use [[map move]] to move it.")
        fighter = self.fighter(name)
        if fighter is not None:
            tok_name, kind, size, combatant = fighter["name"], "monster", _size(fighter.get("monster")), fighter["name"]
        else:
            present = next((p for p in self.ctx.get("present") or [] if maps.words(name) and maps.words(name) <= maps.words(p)), None)
            if present is None:
                return self.refuse("place", body, f"{name} is not in the scene (only creatures on the combat tracker "
                                   "and people in the scene's present list can be placed).")
            tok_name, kind, size, combatant = name.strip().title() if name.islower() else name.strip(), "npc", 1, ""
        sq = (x, y) if self.standable(x, y, size) and maps.exit_at(self.layout, x, y) is None else self.nearest_free(x, y, size)
        if sq is None:
            return self.refuse("place", body, f"there is no free room for {tok_name} on the map.")
        self._add_token(tok_name, kind, size, sq, combatant)
        self.chip(f"{tok_name} placed at {sq[0]},{sq[1]}")

    def _add_token(self, name: str, kind: str, size: int, sq: tuple[int, int], combatant: str = "") -> dict:
        tok = {"id": self._uid("tokens", name), "name": name, "kind": kind, "x": sq[0], "y": sq[1], "size": size,
               "combatant": combatant}
        self.layout["tokens"].append(tok)
        return tok

    def sync(self) -> None:
        """Hero and tracked creatures: place the ones with no token, take off the ones that left the tracker,
        mark the ones at 0 HP."""
        L = self.layout
        if not L["areas"]:
            return
        names = {c["name"].lower(): c for c in self.fighters}
        left = []
        for t in list(L["tokens"]):
            if t.get("combatant") and t["combatant"].lower() not in names:
                L["tokens"].remove(t)
                left.append(t["name"])
        for t in L["tokens"]:
            c = names.get(str(t.get("combatant") or "").lower()) or (
                names.get(t["name"].lower()) if t["kind"] != "hero" else None)
            if c is None:
                continue
            t["combatant"], t["kind"] = c["name"], "monster" if t["kind"] == "npc" else t["kind"]
            if c["hp"] <= 0:
                t["down"] = True
            else:
                t.pop("down", None)
        placed = []
        if self.hero_name and not any(t["kind"] == "hero" for t in L["tokens"]):
            sq = self._hero_square()
            if sq is not None:
                self._add_token(self.hero_name, "hero", 1, sq)
                placed.append(self.hero_name)
        anchor = None
        for c in self.fighters:
            if any(str(t.get("combatant") or "").lower() == c["name"].lower() for t in L["tokens"]):
                continue
            size = _size(c.get("monster"))
            if c.get("at"):
                sq = self.nearest_free(c["at"][0], c["at"][1], size)
            else:
                anchor = anchor or self._spawn_anchor(size)
                sq = self.nearest_free(anchor[0], anchor[1], size) if anchor else None
                anchor = sq or anchor
            if sq is None:
                self.notes.append({"text": f"No room on the map for {c['name']}", "ok": False,
                                   "tell": f"The map has no free room for {c['name']}; it is on the tracker but not on the map."})
                continue
            tok = self._add_token(c["name"], "monster", size, sq, c["name"])
            if c["hp"] <= 0:
                tok["down"] = True
            placed.append(c["name"])
        if placed:
            self.chip("Placed " + ", ".join(placed))
        for name in left:
            self.chip(f"{name} left the map")

    def _hero_square(self) -> tuple[int, int] | None:
        came = maps.words(self.layout.get("came_from", ""))
        free = self.free_squares(1)
        if not free:
            return None
        if came:
            for e in self.layout["exits"]:
                dest = e.get("to_name") or self.area_name(e.get("to"))
                if came & maps.words(dest):
                    near = [s for s in free if max(abs(s[0] - e["x"]), abs(s[1] - e["y"])) == 1
                            and maps.area_at(self.layout, *s)["id"] == e["from"]]
                    if near:
                        return min(near, key=lambda s: (s[1], s[0]))
        first = self.layout["areas"][0]
        inside = [s for s in free if maps.area_at(self.layout, *s) is first]
        return (inside or free)[0]

    def _spawn_anchor(self, size: int) -> tuple[int, int] | None:
        hero = maps.hero(self.layout, self.hero_name)
        free = self.free_squares(size)
        if not free:
            return None
        if hero is None:
            return free[0]
        area = maps.area_at(self.layout, hero["x"], hero["y"])
        pool = [s for s in free if area is not None and maps.area_at(self.layout, *s) is area] or free
        return min(pool, key=lambda s: (abs(max(abs(s[0] - hero["x"]), abs(s[1] - hero["y"])) - SPAWN_DISTANCE), s[1], s[0]))

    # --- moves -------------------------------------------------------------------
    def speed_of(self, tok: dict) -> int:
        c = self.fighter(tok.get("combatant") or "") if tok.get("combatant") else None
        return _speed(c.get("monster")) if c else DEFAULT_SPEED

    def move(self, body: str) -> None:
        self.last_feet = 0
        body = _ARROW.sub(" to ", body)  # "Goblin 2 -> Rowan" and "Goblin 2 → Rowan" say "to"
        m = _XY.search(body)
        if m:
            ref, dest = re.sub(r"\s+(?:to|at|toward|towards)$", "", _clean_name(body[:m.start()]), flags=re.IGNORECASE), None
            goal_xy = (int(m.group(1)), int(m.group(2)))
        else:
            parts = re.split(r"\s+(?:to|towards|toward)\s+", body, maxsplit=1, flags=re.IGNORECASE)
            if len(parts) != 2:
                return self.refuse("move", body, "say who and where to, e.g. [[map move Goblin 2 to 4,3]] or [[map move Goblin 2 to Rowan]].")
            ref, dest, goal_xy = _clean_name(parts[0]), _clean_name(parts[1]), None
        tok = self.token(ref)
        if not self.hero_mode and (ref.lower() == self.hero_name.lower() or (tok or {}).get("kind") == "hero"):
            return self.refuse("move", body, f"{self.hero_name or 'the hero'} moves only when the player says so; "
                               "never move the hero with a map tag, and don't narrate the hero moving unless the player said so.")
        if tok is None:
            return self.refuse("move", body, f"{ref or '?'} is not on the map (place it first with [[map place]] if it is in the scene).")
        if tok.get("down"):
            return self.refuse("move", body, f"{tok['name']} is down and can't move.")
        size = tok["size"]
        speed = self.hero_speed if self.hero_mode else self.speed_of(tok)
        left = speed - self.moved.get(tok["id"], 0)
        if self.unlimited and speed >= maps.FEET:
            left = 10_000
        if speed < maps.FEET:
            return self.refuse("move", body, f"{tok['name']} has no walking speed, so it can't move along the ground.")
        if left < maps.FEET:
            return self.refuse("move", body, f"{tok['name']} has no movement left this turn (speed {speed} ft).")
        start = (tok["x"], tok["y"])
        hostile = [t["id"] for t in self.layout["tokens"] if t["id"] != tok["id"] and (
            (t["kind"] in ("hero", "npc")) if tok["kind"] == "monster" else (t["kind"] == "monster" and not t.get("down")))]
        what = dest or f"{goal_xy[0]},{goal_xy[1]}"

        if goal_xy is not None:
            x, y = goal_xy
            if not maps.walkable(self.layout, x, y, size):
                return self.refuse("move", body, f"({x},{y}) is not a square {tok['name']} can stand on "
                                   "(outside the map, blocked, or a closed door).")
            rings = self._rings(x, y, size, tok)
        else:
            rings, already = self._target_rings(dest, tok)
            if rings is None:
                return self.refuse("move", body, f"there is nothing called {dest} on the map to move to.")
            if already:
                return self.chip(f"{tok['name']} is already next to {dest}")
        rings = [r for r in rings if r]
        if not rings or (goal_xy and (x, y) == start):
            return self.chip(f"{tok['name']} stays at {start[0]},{start[1]}") if goal_xy else self.refuse(
                "move", body, f"there is no free square next to {dest}.")
        path = None
        for ring in rings:
            found = [p for p in (maps.shortest_path(self.layout, start, sq, tok["id"], hostile) for sq in ring) if p]
            if found:
                path = min(found, key=len)
                break
        if path is None:
            return self.refuse("move", body, self._blocked_reason(tok, what, rings, hostile))
        goal_tok = self.token(dest) if dest and goal_xy is None else None
        if goal_tok is not None and self.reach > maps.FEET:  # a reach weapon closes only to its reach
            for i, (px, py) in enumerate(path):
                if maps.distance_ft({**tok, "x": px, "y": py}, goal_tok) <= self.reach:
                    path = path[:i + 1]
                    break
        steps = left // maps.FEET
        partial = len(path) - 1 > steps
        if partial:
            path = path[:steps + 1]
            taken = self.occupied(tok["id"])
            while len(path) > 1 and any(sq in taken for sq in maps._cells(path[-1][0], path[-1][1], size, size)):
                path.pop()
        feet = (len(path) - 1) * maps.FEET
        if feet == 0:
            return self.refuse("move", body, f"{tok['name']} can't get anywhere: the squares on its way are taken.")
        before = dict(tok)
        tok["x"], tok["y"] = path[-1]
        if maps.validate(self.layout):
            tok.update(x=before["x"], y=before["y"])
            return self.refuse("move", body, f"{tok['name']} can't end there.")
        self.moved[tok["id"]] = self.moved.get(tok["id"], 0) + feet
        self.last_feet = feet
        if self.hero_mode:
            where = f"{tok['x']},{tok['y']}"
            if partial:
                self.chip(f"{tok['name']} moved {feet} ft to {where} (stopped short)",
                          f"The app moved {tok['name']} {feet} ft and {tok['name']} stopped at {where}: only {left} ft of movement "
                          f"was left (speed {speed} ft), so {tok['name']} did not reach {what}. Narrate falling short and ending there.")
            else:
                self.chip(f"{tok['name']} moved {feet} ft to {where}",
                          f"{tok['name']} moved {feet} ft to {where} ({what}); the app made the move. Narrate it.")
        elif partial:
            self.chip(f"{tok['name']} moved {feet} ft (stopped short)",
                      f"{tok['name']} moved {feet} ft and stopped at {tok['x']},{tok['y']}: its speed is {speed} ft, so it did not "
                      f"reach {what}. Narrate it falling short and ending there.")
        else:
            self.chip(f"{tok['name']} moved {feet} ft")

    def _rings(self, x: int, y: int, size: int, tok: dict) -> list[list[tuple[int, int]]]:
        """Squares to stand on, nearest the wanted square first (the square itself if it is free)."""
        if self.standable(x, y, size, tok["id"]):
            return [[(x, y)]]
        by_ring: dict[int, list[tuple[int, int]]] = {}
        for a in self.layout["areas"]:
            for yy in range(a["y"], a["y"] + a["h"]):
                for xx in range(a["x"], a["x"] + a["w"]):
                    ring = max(abs(xx - x), abs(yy - y))
                    if ring and ring <= 6 and self.standable(xx, yy, size, tok["id"]):
                        by_ring.setdefault(ring, []).append((xx, yy))
        return [by_ring[r] for r in sorted(by_ring)]

    def _target_rings(self, dest: str, tok: dict) -> tuple[list[list[tuple[int, int]]] | None, bool]:
        """Where to stand for 'move to <name>': free squares next to a token, exit or feature, or inside an area.
        Returns (rings, already there)."""
        L = self.layout
        others = [t for t in L["tokens"] if t["id"] != tok["id"]]
        squares: list[tuple[int, int]] | None = None
        item = _find(others, dest, ("name", "combatant"))
        inside = None
        if item is not None:
            squares = maps.squares(item)
        elif (item := _find(L["exits"], dest)) is not None:
            squares = [(item["x"], item["y"])]
        elif (item := _find(L["features"], dest)) is not None:
            squares = list(maps._cells(item["x"], item["y"], item["w"], item["h"]))
        elif (item := _find(L["areas"], dest)) is not None:
            inside = item
        else:
            return None, False
        mine = set(maps.squares(tok))
        if inside is not None:
            if all(maps.area_at(L, *sq) is inside for sq in mine):
                return [], True
            cands = [(xx, yy) for yy in range(inside["y"], inside["y"] + inside["h"])
                     for xx in range(inside["x"], inside["x"] + inside["w"]) if self.standable(xx, yy, tok["size"], tok["id"])]
            return [cands], False
        if any(max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= 1 for a in mine for b in squares):
            return [], True
        adj = {(sx + dx, sy + dy) for sx, sy in squares for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
        size = tok["size"]
        cands = set()
        for ax, ay in adj:  # origins whose footprint touches the target
            for ox in range(ax - size + 1, ax + 1):
                for oy in range(ay - size + 1, ay + 1):
                    if self.standable(ox, oy, size, tok["id"]) and not any(sq in squares for sq in maps._cells(ox, oy, size, size)):
                        cands.add((ox, oy))
        return [sorted(cands, key=lambda s: (s[1], s[0]))], False

    def _blocked_reason(self, tok: dict, what: str, rings: list, hostile: list[str]) -> str:
        L = self.layout
        start = (tok["x"], tok["y"])
        goals = [sq for ring in rings for sq in ring][:12]
        closed = [e for e in L["exits"] if e["state"] != "open" and e["kind"] != "window"]
        helpful = []
        for e in closed:
            trial = copy.deepcopy(L)
            next(x for x in trial["exits"] if x["id"] == e["id"])["state"] = "open"
            if any(maps.shortest_path(trial, start, sq, tok["id"], hostile) for sq in goals):
                helpful.append(f"the {e['name']} is {e['state']}")
        why = " and ".join(helpful[:2]) if helpful else "there is no open route"
        return f"{tok['name']} can't reach {what}: {why}."


def _apply_state_and_layout(run: _Run, tags: list[tuple[str, str]]) -> None:
    for verb, body in tags:
        if verb in NEW_VERBS:
            run.new(body)
        elif verb in AREA_VERBS:
            run.area(body)
        elif verb in EXIT_VERBS:
            run.exit(verb, body)
        elif verb in FEATURE_VERBS:
            run.feature(body)
        elif verb in STATE_VERBS:
            run.exit_state(verb, body)
        elif verb in REMOVE_VERBS:
            run.remove(body)
        elif verb not in PLACE_VERBS | MOVE_VERBS:
            run.refuse(verb, body, "unknown map tag (use new, area, door/exit, feature, open/close/lock, place, move or remove).")


def move_hero(layout: dict | None, ctx: dict, dest: str, speed: int, dash: bool = False,
              limit: bool = True) -> tuple[dict | None, list[dict], int]:
    """The app moves the hero toward `dest` (a token, exit, feature, area or "x,y") along the shortest path, at
    most `speed` ft (doubled by Dash) less what the hero already walked this turn (`ctx["moved"]`); `limit` False
    (out of combat) lifts the distance limit. Returns (the new layout or None, notes, feet walked)."""
    run = _Run(layout, ctx)
    hero = maps.hero(run.layout, run.hero_name)
    if hero is None:
        return None, [], 0
    run.hero_mode, run.hero_speed, run.unlimited = True, speed * (2 if dash else 1), not limit
    run.move(f"{hero['name']} to {dest}")
    return (run.layout if run.last_feet else None), run.notes, run.last_feet


def approach(layout: dict | None, ctx: dict, mover: str, target: str, hero_speed: int | None = None,
             limit: bool = True, reach: int = maps.FEET) -> tuple[dict, list[dict], int | None, int]:
    """Try to walk `mover` (a token id) next to `target` (a token name). Returns (the layout it would have,
    notes, the feet between them afterwards or None, the feet walked); the caller keeps it only if that is
    enough. `ctx["moved"]` is what the mover already walked. `hero_speed` is given when the mover is the hero
    (`limit` False then lifts the distance limit, out of combat). `reach` is the mover's reach in feet: it stops at
    the first square from which the target is that close, not necessarily adjacent."""
    run = _Run(layout, ctx)
    run.reach = max(maps.FEET, int(reach))
    tok, goal = maps.token(run.layout, mover), maps.token(run.layout, target)
    if tok is None or goal is None:
        return run.layout, [], None, 0
    if hero_speed is not None:
        run.hero_mode, run.hero_speed, run.unlimited = True, hero_speed, not limit
    run.move(f"{tok['name']} to {goal['name']}")
    return run.layout, run.notes, maps.distance_ft(maps.token(run.layout, mover), goal), run.last_feet


def apply(layout: dict | None, text: str, ctx: dict | None = None) -> tuple[dict | None, list[dict]]:
    """Apply every `[[map ...]]` tag in `text` and bring tracked creatures onto the map (see apply_moves)."""
    new, notes, _ = apply_moves(layout, text, ctx)
    return new, notes


def apply_moves(layout: dict | None, text: str, ctx: dict | None = None) -> tuple[dict | None, list[dict], dict[str, int]]:
    """`apply`, and also the feet each token walked (token id -> feet), so a creature that used its speed on a
    [[map move]] has none left to close the distance for an attack in the same reply.

    `ctx`: {"hero": hero name, "combat": tracker state or None, "present": the scene's present list,
    "location": the scene's location}. Returns (the new layout, or None if nothing changed, notes, moved); a note is
    {"text": chip text, "ok": bool, "tell": what to tell the DM next turn (optional)}.
    """
    before = maps.load(layout)
    run = _Run(before, ctx or {})
    tags = parse_tags(text)
    _apply_state_and_layout(run, tags)
    if run.sketched:
        shown = ", ".join(run.sketched[:5]) + ("..." if len(run.sketched) > 5 else "")
        run.notes.insert(next((i + 1 for i, n in enumerate(run.notes) if n["text"].startswith("Map: ")), 0),
                         {"text": f"Map sketched: {shown}", "ok": True})
    for verb, body in tags:
        if verb in PLACE_VERBS:
            run.place(body)
    run.sync()
    for verb, body in tags:
        if verb in MOVE_VERBS:
            run.move(body)
    return (None if run.layout == before else run.layout), run.notes, run.moved
