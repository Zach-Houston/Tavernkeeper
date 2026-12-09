"""The combat tracker: who is fighting, in what initiative order, and with how many hit points.

The DM puts enemies on the tracker with tags and the app does the bookkeeping:
    [[spawn goblin x3]]                    bestiary creatures, numbered Goblin 1..3
    [[spawn bandit as Varga]]              a named one
    [[spawn Cult Leader hp 30 ac 14]]      a creature that isn't in the bestiary
    [[spawn goblin x2 at 6,3]]             optional: where on the map (maps.py); else the app picks free squares
    [[hurt Goblin 2 5]]                    damage from anything but the hero's own attacks
    [[remove Goblin 3]]                    fled or surrendered
    [[end combat]]
The hero's attacks name their target ([[attack Longsword vs Goblin 2]]): the app uses the target's
AC and applies the damage itself. The hero's Initiative check sets the hero's place in the order.

State is a JSON document versioned in the "encounters" snapshot table, so Rewind undoes it.
"""

from __future__ import annotations

import copy
import random
import re

from . import content, dice

COMBAT_TAG_RE = re.compile(r"\[\[\s*(spawn|hurt|remove|end\s+combat)\b\s*(.*?)\]\]", re.IGNORECASE | re.DOTALL)
_HP_RE = re.compile(r"\bhp\s*(\d+)", re.IGNORECASE)
_AC_RE = re.compile(r"\bac\s*(\d+)", re.IGNORECASE)
_COUNT_RE = re.compile(r"(?:\bx\s*(\d+)\b|^(\d+)\s+)", re.IGNORECASE)
_ALIAS_RE = re.compile(r"\bas\s+(.+)$", re.IGNORECASE)
_AT_RE = re.compile(r"\bat\s*\(?\s*(\d+)\s*,\s*(\d+)\s*\)?", re.IGNORECASE)


def parse_tags(text: str) -> list[tuple[str, str]]:
    return [(" ".join(m.group(1).lower().split()), " ".join(m.group(2).split())) for m in COMBAT_TAG_RE.finditer(text)]


def strip_tags(text: str) -> str:
    return COMBAT_TAG_RE.sub("", text)


def is_active(state: dict | None) -> bool:
    return bool(state and state.get("active"))


def _monster(key: str) -> dict | None:
    known = content.monsters()
    k = key.strip().lower()
    candidates = [k, k.replace(" ", "-"), k.rstrip("s"), k.rstrip("s").replace(" ", "-")]
    if k.endswith("es"):
        candidates.append(k[:-2])
    for c in candidates:
        if c in known:
            return known[c]
    return next((m for m in known.values() if m["name"].lower() in candidates), None)


def find(state: dict | None, name: str) -> dict | None:
    """A combatant by name: exact (case-insensitive) first, then a unique partial match."""
    if not state:
        return None
    key = " ".join(name.lower().split())
    fighters = state.get("combatants") or []
    for c in fighters:
        if c["name"].lower() == key:
            return c
    partial = [c for c in fighters if key and (key in c["name"].lower() or c["name"].lower() in key)]
    return partial[0] if len(partial) == 1 else None


def _spawn(state: dict, body: str, rng: random.Random | None) -> str:
    at_m = _AT_RE.search(body)  # "at 6,3": where the map puts them (the app falls back to the nearest free square)
    body = _AT_RE.sub(" ", body)
    hp_m, ac_m = _HP_RE.search(body), _AC_RE.search(body)
    rest = _AC_RE.sub("", _HP_RE.sub("", body))
    alias_m = _ALIAS_RE.search(rest)
    rest = _ALIAS_RE.sub("", rest)
    count_m = _COUNT_RE.search(rest)
    count = int(count_m.group(1) or count_m.group(2)) if count_m else 1
    count = max(1, min(count, 12))
    key = _COUNT_RE.sub(" ", rest).strip(" ,")
    monster = _monster(key)
    base = monster["name"] if monster else key.title() or "Foe"
    hp = int(hp_m.group(1)) if hp_m else (monster["hp"] if monster else 10)
    ac = int(ac_m.group(1)) if ac_m else (monster["ac"] if monster else 12)
    dex = monster["abilities"].get("dex", 10) if monster else 10

    fighters = state["combatants"]
    existing = sum(1 for c in fighters if c.get("base") == base)
    names = []
    for i in range(count):
        if alias_m and count == 1:
            name = alias_m.group(1).strip()
        elif count == 1 and existing == 0:
            name = base
        else:
            name = f"{base} {existing + i + 1}"
        init = dice.roll(dice.with_modifier("1d20", (dex - 10) // 2), rng).total
        fighters.append({"name": name, "base": base, "monster": monster["id"] if monster else None,
                         "hp": hp, "max_hp": hp, "ac": ac, "init": init,
                         **({"at": [int(at_m.group(1)), int(at_m.group(2))]} if at_m else {})})
        names.append(f"{name} (initiative {init})")
    return "Joined the fight: " + ", ".join(names)


def damage(state: dict, name: str, amount: int) -> str | None:
    """Apply damage to a combatant; returns a short summary, or None if no such combatant."""
    target = find(state, name)
    if target is None:
        return None
    before = target["hp"]
    target["hp"] = max(0, before - max(0, amount))
    note = f"{target['name']}: {before} → {target['hp']}/{target['max_hp']} HP"
    return note + (" (down)" if target["hp"] == 0 else "")


def apply_tags(text: str, state: dict | None, rng: random.Random | None = None,
               already_applied: list[tuple[str, int]] | None = None) -> tuple[dict | None, list[str]]:
    """Apply every combat tag in the DM's text. Returns (new state or None if unchanged, notes).

    `already_applied` lists (combatant name, damage) the app applied itself from the hero's attack
    rolls since the DM last spoke: the DM often repeats them as [[hurt]] tags, which must not count twice.
    """
    skip = [(n.lower(), d) for n, d in (already_applied or [])]
    tags = parse_tags(text)
    if not tags:
        return None, []
    new = copy.deepcopy(state) if is_active(state) else {"active": True, "combatants": [], "hero_init": None}
    notes: list[str] = []
    for kind, body in tags:
        if kind == "spawn":
            notes.append(_spawn(new, body, rng))
        elif kind == "hurt":
            m = re.match(r"^(.*?)\s+(\d+)\s*(?:damage|dmg|hp)?$", body, re.IGNORECASE)
            target = find(new, m.group(1)) if m else None
            if target is not None and (target["name"].lower(), int(m.group(2))) in skip:
                skip.remove((target["name"].lower(), int(m.group(2))))
                continue  # the app already applied this hit from the hero's attack roll
            note = damage(new, m.group(1), int(m.group(2))) if m else None
            notes.append(note or f"Couldn't apply: hurt {body}")
        elif kind == "remove":
            target = find(new, body)
            if target is not None:
                new["combatants"].remove(target)
                notes.append(f"{target['name']} left the fight")
        elif kind == "end combat":
            new = {"active": False, "combatants": [], "hero_init": None}
            notes.append("Combat ended")
    return new, notes


def set_hero_initiative(state: dict, total: int) -> dict:
    new = copy.deepcopy(state)
    new["hero_init"] = total
    return new


def order(state: dict, hero_name: str) -> list[dict]:
    """Everyone in initiative order; the hero is included once they've rolled."""
    rows = [dict(c, hero=False) for c in state.get("combatants") or []]
    if state.get("hero_init") is not None:
        rows.append({"name": hero_name, "init": state["hero_init"], "hero": True})
    return sorted(rows, key=lambda r: (-r["init"], not r["hero"]))


def render_for_dm(state: dict | None, hero_name: str) -> str:
    if not is_active(state):
        return ""
    lines = ["## Combat tracker (initiative order)"]
    for r in order(state, hero_name):
        if r["hero"]:
            lines.append(f"- {r['init']}: {hero_name} (the hero; HP on the sheet)")
        else:
            hp = "DOWN (0 HP)" if r["hp"] == 0 else f"{r['hp']}/{r['max_hp']} HP"
            lines.append(f"- {r['init']}: {r['name']}, {hp}, AC {r['ac']}")
    if state.get("hero_init") is None:
        lines.append(f"({hero_name} hasn't rolled initiative yet: ask for [[check Initiative]].)")
    return "\n".join(lines)
