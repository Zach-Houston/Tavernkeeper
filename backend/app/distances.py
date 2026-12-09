"""Distances for reach and ranged attacks: facts the grid owns, not things the model can drift on.

When a map has the attacker's and the target's tokens, the app measures the distance (maps.distance_ft: 5 ft a
square, diagonals included) and rules, before any dice are rolled:

- a melee attack needs the target within reach (5 ft; 10 ft with the reach property). A creature out of reach is
  moved next to the target first when its speed allows (the hero: the speed left this turn, no limit out of
  combat; a monster: its walking speed if it has not used it this reply), else the attack is refused;
- a ranged attack (a ranged weapon, a thrown weapon beyond reach, a spell attack, a monster's ranged action) has
  disadvantage beyond its normal range and cannot be made beyond its long range (a spell has one range: beyond it
  the attack is refused). A hostile, conscious creature within 5 ft of the attacker gives disadvantage too.

The referee's guess for those two situations is replaced by these facts; every other advantage and disadvantage is
the referee's, and advantage and disadvantage still cancel. Everything here is pure: no database, no dice.
"""

from __future__ import annotations

import re

from . import maps, rules
from .character import Attack, Character, find_attack

REACH_WEAPONS = ("glaive", "halberd", "pike", "whip", "lance")  # the SRD weapons with the reach property
_RANGE_RE = re.compile(r"\brange\s+(\d+)(?:\s*/\s*(\d+))?\s*(?:ft|feet)", re.IGNORECASE)
_REACH_RE = re.compile(r"\breach\s+(\d+)\s*(?:ft|feet)", re.IGNORECASE)
_LEAD_RE = re.compile(r"^\s*(Melee or ranged|Melee|Ranged)\b", re.IGNORECASE)
_SPELL_FT_RE = re.compile(r"(\d+)\s*ft")
NO_SPEED_CONDITIONS = ("grappled", "restrained", "paralyzed", "stunned", "petrified", "unconscious", "incapacitated")


def hero_speed(c: Character) -> int:
    """The hero's walking speed in feet this turn: 0 when a condition holds them in place."""
    held = {x.strip().lower() for x in c.conditions}
    return 0 if held & set(NO_SPEED_CONDITIONS) or c.dead or c.hp <= 0 else max(0, int(c.speed))


# --- what an attack can reach --------------------------------------------------------

def _profile(melee: int | None, normal: int | None, long: int | None, spell: bool = False, name: str = "") -> dict:
    """melee: reach in ft (None: no melee attack); normal/long: ranged distances in ft (None: no ranged attack)."""
    return {"melee": melee, "normal": normal, "long": long, "spell": spell, "name": name}


def hero_profile(c: Character, weapon: str) -> dict:
    """How the hero's attack named `weapon` reaches: a spell attack (its single range), a sheet attack (reach and
    range from its notes: "range 80/320 ft.", "reach"), or an unarmed strike (5 ft)."""
    name = (weapon or "").strip()
    if name and rules.names_a_spell(name):
        spell = rules.srd_spells().get(rules.spell_key(name), {})
        summary = str(spell.get("summary", ""))
        feet = _SPELL_FT_RE.search(summary)
        if re.match(r"\s*Melee spell attack", summary, re.IGNORECASE) or not feet:
            return _profile(maps.FEET, None, None, True, name)  # touch (or no stated range): within 5 ft
        return _profile(None, int(feet.group(1)), None, True, name)
    attack: Attack | None = find_attack(c, name) if name else None
    if attack is None:
        return _profile(maps.FEET, None, None, False, "Unarmed strike")
    notes = attack.notes.lower()
    reach = 10 if re.search(r"\breach\b", notes) or attack.name.lower() in REACH_WEAPONS else maps.FEET
    found = _RANGE_RE.search(attack.notes)
    if not found:
        return _profile(reach, None, None, False, attack.name)
    normal, long = int(found.group(1)), int(found.group(2) or found.group(1))
    thrown = "thrown" in notes
    return _profile(reach if thrown else None, normal, long, False, attack.name)


def monster_profile(action_text: str, name: str = "") -> dict | None:
    """How a stat block action reaches ("Melee +4, reach 5 ft.", "Ranged +4, range 80/320 ft."), or None when it
    is not an attack roll with a stated reach or range."""
    lead = _LEAD_RE.match(action_text or "")
    if not lead:
        return None
    kind = lead.group(1).lower()
    reach = _REACH_RE.search(action_text)
    rng = _RANGE_RE.search(action_text)
    melee = int(reach.group(1)) if reach and kind != "ranged" else (maps.FEET if kind == "melee" else None)
    normal = long = None
    if rng and kind != "melee":
        normal, long = int(rng.group(1)), int(rng.group(2) or rng.group(1))
    if melee is None and normal is None:
        return None
    return _profile(melee, normal, long, False, name)


# --- the ruling ----------------------------------------------------------------------

def assess(profile: dict, dist: int, adjacent_hostile: bool = False) -> dict:
    """What the grid says about one attack at `dist` ft. Returns
    {"status": "ok" | "close" | "refused", "ranged": bool, "disadvantage": bool, "reasons": [..], "why": text}:
    ok: it can be made (disadvantage says whether the grid gives it); close: a melee attack beyond reach, so the
    attacker has to close the distance; refused: beyond long range (a spell: beyond its range)."""
    melee, normal, long = profile["melee"], profile["normal"], profile["long"]
    if melee is not None and dist <= melee:
        return {"status": "ok", "ranged": False, "disadvantage": False, "reasons": [], "why": f"{dist} ft away, within reach ({melee} ft)"}
    if normal is None:
        return {"status": "close", "ranged": False, "disadvantage": False, "reasons": [],
                "why": f"{dist} ft away, beyond reach ({melee} ft)", "reach": melee}
    far = long if long is not None else normal
    if dist > far:
        what = "range" if profile.get("spell") or far == normal else "long range"
        return {"status": "refused", "ranged": True, "disadvantage": False, "reasons": [],
                "why": f"{dist} ft away, beyond its {what} of {far} ft"}
    reasons = []
    if dist > normal:
        reasons.append(f"{dist} ft is beyond the normal range of {normal} ft")
    if adjacent_hostile:
        reasons.append("a hostile creature is within 5 ft of the attacker")
    return {"status": "ok", "ranged": True, "disadvantage": bool(reasons), "reasons": reasons,
            "why": f"{dist} ft away, " + ("; ".join(reasons) if reasons else f"within range ({normal} ft)")}


def hostile_within_5(layout: dict, attacker: dict, hostile_kinds: tuple[str, ...]) -> list[dict]:
    """Conscious creatures of `hostile_kinds` within 5 ft of the attacker's token (a token marked down is not)."""
    out = []
    for t in layout.get("tokens") or []:
        if t.get("id") == attacker.get("id") or t.get("kind") not in hostile_kinds or t.get("down"):
            continue
        if maps.distance_ft(attacker, t) <= maps.FEET:
            out.append(t)
    return out


def with_disadvantage(expression: str) -> str:
    """A monster's d20 attack expression rolled with disadvantage (an advantage cancels to a plain d20)."""
    low = expression.lower().replace(" ", "")
    if low.startswith("2d20kh1"):
        return "1d20" + expression.replace(" ", "")[7:]
    if low.startswith("1d20"):
        return "2d20kl1" + expression.replace(" ", "")[4:]
    return expression


def spell_range_ft(name: str) -> int | None:
    """A spell's single range in feet from the SRD summary, or None (touch and self count as 5 ft elsewhere)."""
    spell = rules.srd_spells().get(rules.spell_key(name), {})
    found = _SPELL_FT_RE.search(str(spell.get("summary", "")))
    return int(found.group(1)) if found else None

