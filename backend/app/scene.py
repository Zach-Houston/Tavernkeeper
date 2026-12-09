"""The atlas: where the hero is right now, and the physical facts of every place visited.

Without it, a room's layout drifts between turns (the bar moves walls, a second door appears).
The post-turn keeper call records the current scene as the hero perceives it, and merges any
physical facts the DM established about a place into that place's entry. The DM sees both every
turn and is told never to contradict a recorded layout; the player sees the scene as a card.

Stored as plain text so people can read and edit it:

    Scene: The Crooked Lantern, common room
    Description: Low smoke-blackened beams, a hearth on the north wall, the bar along the east wall.
    Present: Marta Quell (behind the bar); a hooded stranger (corner booth)
    Exits: front door to the square; stairs up to the rooms; kitchen door behind the bar
    ## Locations
    - The Crooked Lantern: Two-story timber inn with a leaning lantern-post out front...
"""

from __future__ import annotations

from typing import Callable

SCENE_FIELDS = ("location", "description", "present", "exits")
_LABELS = {"location": "Scene", "description": "Description", "present": "Present", "exits": "Exits"}

SCHEMA_PROPS = {
    "scene": {
        "type": "object",
        "properties": {
            "location": {"type": "string"},
            "description": {"type": "string"},
            "present": {"type": "array", "items": {"type": "string"}},
            "exits": {"type": "string"},
        },
        "required": list(SCENE_FIELDS),
    },
    "locations": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "text": {"type": "string"}},
            "required": ["name", "text"],
        },
    },
}

KEEPER_RULES = """\
Scene and locations (the "scene" and "locations" fields):
- scene: where {name} is at the end of the exchange, as {name} perceives it. location: a short name \
(e.g. "The Crooked Lantern, common room"). description: two to four sentences on size and shape, \
architecture and materials, light, sounds and smells, and notable fixtures. present: everyone and \
everything notable in view, named only if {name} knows the name, otherwise described (e.g. "a hooded \
stranger in the corner booth"). exits: the ways out and where they lead, if known. If {name} is still \
in the same place and nothing about it changed, return the current scene unchanged.
- locations: physical facts the DM established about any place in this exchange (layout, architecture, \
materials, rooms, doors, exits, fixtures). Merge into the existing entry: keep every earlier fact and \
add the new ones. Never contradict an existing entry. Return [] if no new facts were established.
- Positions are the app's: it keeps the map of who stands where from the DM's tags. Describe places in words only; never place or move anyone, and never write coordinates or distances."""


def parse(text: str) -> dict:
    doc: dict = {"scene": {k: "" for k in SCENE_FIELDS}, "locations": {}}
    doc["scene"]["present"] = []
    in_locations = False
    last = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            in_locations = "location" in line.lower()
            last = None
            continue
        if not in_locations:
            label, sep, rest = line.partition(":")
            key = next((k for k, v in _LABELS.items() if v.lower() == label.strip().lower()), None)
            if sep and key:
                rest = rest.strip()
                doc["scene"][key] = [p.strip() for p in rest.split(";") if p.strip()] if key == "present" else rest
            continue
        if line.startswith(("-", "*")):
            name, sep, rest = line[1:].strip().partition(":")
            last = name.strip()
            doc["locations"][last] = rest.strip() if sep else ""
        elif last:
            doc["locations"][last] = (doc["locations"][last] + " " + line).strip()
    return doc


def render(doc: dict) -> str:
    scene = doc.get("scene") or {}
    lines = []
    if scene.get("location"):
        lines.append(f"Scene: {scene['location']}")
        if scene.get("description"):
            lines.append(f"Description: {scene['description']}")
        if scene.get("present"):
            lines.append("Present: " + "; ".join(scene["present"]))
        if scene.get("exits"):
            lines.append(f"Exits: {scene['exits']}")
    if doc.get("locations"):
        lines.append("## Locations")
        lines += [f"- {n}: {t}" if t else f"- {n}" for n, t in doc["locations"].items()]
    return "\n".join(lines)


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


def apply(doc: dict, updates: dict) -> bool:
    """Apply the keeper's scene and locations fields in place. Returns True if anything changed."""
    changed = False
    scene = updates.get("scene")
    if isinstance(scene, dict) and _clean(scene.get("location")):
        new = {
            "location": _clean(scene.get("location")),
            "description": _clean(scene.get("description")),
            "present": [_clean(p) for p in scene.get("present") or [] if _clean(p)],
            "exits": _clean(scene.get("exits")),
        }
        if new != doc["scene"]:
            doc["scene"] = new
            changed = True
    for loc in updates.get("locations") or []:
        if not isinstance(loc, dict):
            continue
        name, text = _clean(loc.get("name")), _clean(loc.get("text"))
        if not name or not text:
            continue
        existing = next((n for n in doc["locations"] if n.lower() == name.lower()), name)
        if doc["locations"].get(existing) != text:
            doc["locations"][existing] = text
            changed = True
    return changed


def view(text: str, is_mentioned: Callable[[str], bool] | None = None, limit_chars: int = 2500) -> str:
    """The atlas for the DM: the scene, the current place's entry, and other places (all of them
    when small, otherwise only ones mentioned recently, plus a list of the rest's names)."""
    doc = parse(text)
    if len(text) <= limit_chars or is_mentioned is None:
        return render(doc)
    here = doc["scene"].get("location", "").lower()
    keep = {n: t for n, t in doc["locations"].items()
            if n.lower() in here or is_mentioned(n)}
    rest = [n for n in doc["locations"] if n not in keep]
    out = render({"scene": doc["scene"], "locations": keep})
    if rest:
        out += "\n(Other known locations: " + ", ".join(rest) + ")"
    return out
