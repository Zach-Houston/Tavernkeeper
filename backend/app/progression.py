"""SRD 5.1 class progression: what each class and its SRD subclass grant at each level 1-20.

The data lives in `content/srd/progression.json` (condensed in our own words, CC BY 4.0). Spell slot
tables stay in `rules.py` (one source); this module only adds what rules.py doesn't know: features by
level, the subclass, ASI levels, cantrips and spells known, prepared formulas and the choice lists the
level-up flow offers.

Sheet feature lines stay plain strings: `Name: summary` or `Name (scaling value): summary`. A line is a
class feature when its *name* (the text before the first "(" or ":") matches a feature of any class or
subclass (`is_class_feature`). Names are case-sensitive, which is why the player's own choice lines
("Favored enemy: orcs", "Fighting Style (Dueling): ...") never get rewritten or confused with the
class's fixed "Favored Enemy" line.

Three kinds of feature line:
- fixed lines (`class_features`): derived from class, subclass and level; `reconcile_features` adds,
  rewrites (scaled values) and removes them;
- choice lines (Fighting Style, Favored enemy, Invocation, Pact Boon, Metamagic Option, Hunter's Prey,
  Circle Terrain, Dragon Ancestor...): written by the player's choice, never added or rewritten here, kept
  while the class still grants that choice, removed when it doesn't (class change or level lowered);
- the `Spellcasting (...)` line: left completely alone for now (neither added, rewritten nor removed);
  later work regenerates it from class, level and abilities.

The subclass is an explicit `Character.subclass`. A blank subclass means "the one SRD subclass" (SRD 5.1
has exactly one per class) unless the sheet has a subclass line naming something else; any other value
means a subclass we have no data for, so it gets no SRD subclass features and its sheet lines are left
alone. A subclass that belongs to another class (a stale one after a class change) is cleared and
re-derived for the new class.
"""

from __future__ import annotations

import copy
import json
import re
from functools import lru_cache
from typing import TYPE_CHECKING

from .content import SRD_DIR

if TYPE_CHECKING:  # pragma: no cover
    from .character import Character

CLASS_IDS = ["barbarian", "bard", "cleric", "druid", "fighter", "monk", "paladin", "ranger", "rogue",
             "sorcerer", "warlock", "wizard"]
SPELLCASTING_LINE = "Spellcasting"  # regenerated elsewhere; reconcile_features never touches it


@lru_cache
def data() -> dict:
    return json.loads((SRD_DIR / "progression.json").read_text(encoding="utf-8"))


def options() -> dict:
    """The choice lists: fighting styles, invocations, pact boons, metamagic, favored enemies, terrains...
    (a deep copy: callers can't corrupt the process-wide data)."""
    return copy.deepcopy(data()["options"])


def _key(cls: str) -> str:
    return cls.strip().lower()


def _cd(cls: str) -> dict | None:
    """The live (shared, read-only by convention) class data; internal use only."""
    return data()["classes"].get(_key(cls))


def class_data(cls: str) -> dict | None:
    """A deep copy of the class's progression data (None for an unknown class)."""
    return copy.deepcopy(_cd(cls))


def _at(table: dict[str, object], level: int):
    """Value of a scaling table at `level`: the entry with the highest key <= level (None if none)."""
    best, val = -1, None
    for k, v in table.items():
        if best < int(k) <= level:
            best, val = int(k), v
    return val


def _line(feat: dict, level: int, summary: str | None = None) -> str:
    values = {k: _at(t, level) for k, t in feat.get("scale", {}).items()}
    text = (summary if summary is not None else feat["summary"]).format(**{k: ("" if v is None else v) for k, v in values.items()})
    v = values.get("v")
    return f"{feat['name']} ({v}): {text}" if v else f"{feat['name']}: {text}"


# --- names -----------------------------------------------------------------------------------

def feature_name(line: str) -> str:
    """The text before the first "(" or ":", stripped."""
    return re.split(r"[(:]", line, maxsplit=1)[0].strip()


@lru_cache
def _all_names() -> frozenset[str]:
    names = {SPELLCASTING_LINE}
    for c in data()["classes"].values():
        names.update(f["name"] for f in c["features"])
        names.update(x["name"] for x in c.get("choice_lines", []))
        sub = c["subclass"]
        names.add(sub["line"])
        names.update(f["name"] for f in sub["features"])
    return frozenset(names)


def is_class_feature(name: str) -> bool:
    """Is `name` (see `feature_name`) a feature, subclass line or choice line of any class or subclass?"""
    return name.strip() in _all_names()


# --- subclass --------------------------------------------------------------------------------

def subclass_for(cls: str) -> str:
    """The SRD 5.1 subclass of the class ("" for an unknown class)."""
    c = _cd(cls)
    return c["subclass"]["name"] if c else ""


def subclass_level(cls: str) -> int:
    """The level at which the class picks its subclass (0 for an unknown class)."""
    c = _cd(cls)
    return c["subclass"]["level"] if c else 0


def _sub_live(cls: str, subclass: str) -> dict | None:
    c = _cd(cls)
    if not c:
        return None
    sub = c["subclass"]
    if subclass.strip() and subclass.strip().lower() not in (sub["name"].lower(), sub["key"].lower().removeprefix("the ")):
        return None
    return sub


def _sub(cls: str, subclass: str) -> dict | None:
    """The class's SRD subclass data when `subclass` is blank or names it (a deep copy), else None."""
    return copy.deepcopy(_sub_live(cls, subclass))


def _owner(subclass: str) -> str:
    """The class id whose SRD subclass is `subclass` ("" when none is)."""
    for cid in CLASS_IDS:
        if subclass.strip() and _sub_live(cid, subclass):
            return cid
    return ""


def _is_foreign(cls: str, subclass: str) -> bool:
    """Is `subclass` a known SRD subclass of some other class (stale after a class change)?"""
    owner = _owner(subclass)
    return bool(owner) and owner != _key(cls)


def infer_subclass(cls: str, features: list[str]) -> str:
    """Read the subclass from a sheet's subclass line ("Divine Domain (Life)"): the SRD subclass name when the
    line names it, the line's own text for any other name ("Battle Master"), "" when there is no such line."""
    c = _cd(cls)
    if not c:
        return ""
    sub = c["subclass"]
    for line in features:
        if feature_name(line) == sub["line"]:
            m = re.match(r"[^(]*\(([^)]*)\)", line)
            name = m.group(1).strip() if m else ""
            if name.lower().removeprefix("the ") in (sub["key"].lower().removeprefix("the "), sub["name"].lower()):
                return sub["name"]
            return name
    return ""


# --- features --------------------------------------------------------------------------------

def _entries(cls: str, level: int, subclass: str) -> list[dict]:
    """Feature entries (dicts) granted up to `level`, class first, then subclass, with the subclass intro line."""
    c = _cd(cls)
    if not c:
        return []
    out = [f for f in c["features"] if f["level"] <= level]
    sub = _sub_live(cls, subclass)
    if sub and level >= sub["level"]:
        intro = {"name": sub["line"], "level": sub["level"], "summary": sub["intro"], "scale": {"v": {str(sub["level"]): sub["key"]}}}
        out.append(intro)
        out += [f for f in sub["features"] if f["level"] <= level]
    return out


def class_features(cls: str, level: int, subclass: str = "") -> list[str]:
    """The fixed feature lines this class and subclass grant at `level`, scaling values filled in.
    Choice lines (fighting style, invocations...) and the Spellcasting line are not included."""
    return [_line(f, level) for f in _entries(cls, level, subclass) if not f.get("choice")]


def features_at(cls: str, level: int, subclass: str = "") -> list[str]:
    """Names of the fixed features that first arrive, or whose scaled value changes, at exactly `level`."""
    names = []
    for f in _entries(cls, level, subclass):
        if f.get("choice"):
            continue
        scale = f.get("scale", {})
        if f["level"] == level or any(int(k) == level for t in scale.values() for k in t):
            names.append(f["name"])
    return names


def granted_choice_names(cls: str, level: int, subclass: str = "") -> set[str]:
    """Names of choice lines the class and subclass allow at `level` (choice features and choice lines)."""
    c = _cd(cls)
    if not c:
        return set()
    names = {f["name"] for f in _entries(cls, level, subclass) if f.get("choice")}
    names.update(x["name"] for x in c.get("choice_lines", []) if x["level"] <= level)
    return names


def choice_requests(cls: str, level: int, subclass: str = "") -> list[dict]:
    """The choices gained at exactly `level`: dicts with `kind`, `count`, and for subclass ones `source`.
    Invocations and Metamagic counts are the increase over the previous level (from the known-tables)."""
    c = _cd(cls)
    if not c or not 1 <= level <= 20:
        return []
    tables = c.get("known_tables", {})
    sub_ok = _sub_live(cls, subclass) is not None
    out = []
    for ch in c["choices"]:
        if ch["level"] != level or ch["kind"] in tables:
            continue
        if ch.get("source") == "subclass" and (not sub_ok or level < subclass_level(cls)):
            continue
        out.append(dict(ch))
    for kind, table in tables.items():
        gain = table[level - 1] - (table[level - 2] if level > 1 else 0)
        if gain > 0:
            out.append({"kind": kind, "level": level, "count": gain})
    return out


def known_count(cls: str, kind: str, level: int) -> int:
    """How many Eldritch Invocations ("invocations") or Metamagic options ("metamagic") the class knows at `level`."""
    c = _cd(cls)
    table = (c or {}).get("known_tables", {}).get(kind)
    return table[min(20, max(1, level)) - 1] if table else 0


def always_prepared_spells(cls: str, level: int, subclass: str = "") -> list[str]:
    """Spell ids the subclass always prepares at `level` (domain, oath, patron expanded list, circle spells
    excluded: those depend on the chosen terrain, see `circle_spells`)."""
    sub = _sub_live(cls, subclass)
    if not sub or level < sub["level"]:
        return []
    return [s for lv, ids in sub.get("spells", {}).items() if int(lv) <= level for s in ids]


def circle_spells(terrain: str, level: int) -> list[str]:
    """Circle of the Land spell ids for the terrain at druid `level` (3, 5, 7, 9)."""
    t = data()["classes"]["druid"]["subclass"]["terrain_spells"].get(terrain.strip().lower(), {})
    return [s for lv, ids in t.items() if int(lv) <= level for s in ids]


def asi_levels(cls: str) -> list[int]:
    c = _cd(cls)
    return list(c["asi_levels"]) if c else []


# --- spellcasting tables ---------------------------------------------------------------------

def _sc(cls: str) -> dict | None:
    c = _cd(cls)
    return c["spellcasting"] if c else None


def _idx(level: int) -> int:
    return min(20, max(1, level)) - 1


def cantrips_known(cls: str, level: int) -> int:
    sc = _sc(cls)
    return sc["cantrips"][_idx(level)] if sc else 0


def spells_known(cls: str, level: int) -> int | None:
    """Spells known (bard, ranger, sorcerer, warlock); None for classes that prepare spells or don't cast."""
    sc = _sc(cls)
    return sc["spells_known"][_idx(level)] if sc and sc["spells_known"] else None


def max_spell_level(cls: str, level: int) -> int:
    """Highest spell level castable (the pact slot level for a warlock; 0 for a non-caster or a half
    caster at level 1). Warlock Mystic Arcanum is separate: see `mystic_arcanum_levels`."""
    sc = _sc(cls)
    return sc["max_spell_level"][_idx(level)] if sc else 0


def mystic_arcanum_levels(level: int) -> list[int]:
    """Spell levels of the warlock's Mystic Arcanum picks at `level` (6th at 11, 7th at 13, 8th at 15, 9th at 17)."""
    arc = _sc("warlock")["mystic_arcanum"]
    return [lv for at, lv in sorted(arc.items(), key=lambda kv: int(kv[0])) if int(at) <= level]


def spellbook_size(level: int) -> int:
    """Spells in a wizard's spellbook if every level-up spell is copied in: 6 at 1st, +2 per level."""
    sb = _sc("wizard")["spellbook"]
    return sb["start"] + sb["per_level"] * (max(1, level) - 1)


def prepared_count(cls: str, level: int, ability_mod: int) -> int | None:
    """Spells a prepared caster has ready: cleric/druid/wizard level + mod, paladin half level (rounded
    down) + mod, minimum 1; None for known-casters and non-casters; 0 for a paladin before level 2."""
    sc = _sc(cls)
    if not sc or not sc["prepared"]:
        return None
    if max_spell_level(cls, level) == 0:
        return 0
    base = level if sc["prepared"] == "level" else level // 2
    return max(1, base + ability_mod)


def spellcasting_ability(cls: str) -> str:
    sc = _sc(cls)
    return sc["ability"] if sc else ""


# --- reconcile -------------------------------------------------------------------------------

NO_SUBCLASS_YET = "\x00no subclass yet"   # a name no subclass has: asks for the class's lines without any subclass's


def reconcile_features(c: "Character", fill_subclass: bool = True) -> dict:
    """Make the sheet's class features exactly what its class, subclass and level grant. Mutates `c.features`
    (and sets a blank `c.subclass` to the sheet's subclass line, else to the SRD subclass once the class
    reaches its subclass level; a subclass of another class is cleared first).

    - fixed class lines that are missing are added (after the last class line already there, before the
      Spellcasting line otherwise, else at the end);
    - lines whose name matches a current feature but whose text differs (scaled values: Rage uses, Sneak
      Attack dice, Martial Arts die...) are rewritten in place;
    - class lines that no longer apply (level lowered, another class's after a class change) are removed;
    - choice lines (see module docstring) are kept while the class grants them and removed otherwise;
    - every other line (racial, background, hand-written) and the Spellcasting line stay put, in order.

    With `fill_subclass=False` a blank subclass stays blank (and no SRD subclass lines are added): the player
    still has to pick it (a library subclass or the SRD one).

    Returns {"added": [lines], "replaced": [{"old", "new"}], "removed": [lines], "subclass": name or ""}
    where `subclass` is only set when this call filled in the blank subclass."""
    cls, level = c.char_class, c.level
    result: dict = {"added": [], "replaced": [], "removed": [], "subclass": ""}
    cd = _cd(cls)
    if not cd:
        return result
    if c.subclass and _is_foreign(cls, c.subclass):  # stale after a class change: re-derive for the new class
        c.subclass = ""
    if not c.subclass:
        c.subclass = infer_subclass(cls, c.features)  # a hand-written subclass line wins over the SRD default
    waiting = False
    if not c.subclass and level >= subclass_level(cls):
        if fill_subclass:
            c.subclass = subclass_for(cls)
            result["subclass"] = c.subclass
        else:
            waiting = True
    named = NO_SUBCLASS_YET if waiting else c.subclass
    want = class_features(cls, level, named)
    want_by_name = {feature_name(w): w for w in want}
    choices = granted_choice_names(cls, level, named)
    if c.subclass and _sub_live(cls, c.subclass) is None:  # a subclass we have no data for: leave its lines alone
        sub = cd["subclass"]
        choices = choices | {sub["line"]} | {f["name"] for f in sub["features"]}

    out: list[str] = []
    seen: set[str] = set()
    last_class = -1
    for line in c.features:
        name = feature_name(line)
        if not is_class_feature(name) or name == SPELLCASTING_LINE:
            out.append(line)
            continue
        if name in want_by_name:
            if name in seen:  # a duplicate of a fixed line
                result["removed"].append(line)
                continue
            seen.add(name)
            new = want_by_name[name]
            if new != line:
                result["replaced"].append({"old": line, "new": new})
            out.append(new)
            last_class = len(out) - 1
        elif name in choices:
            out.append(line)
            last_class = len(out) - 1
        else:
            result["removed"].append(line)
    missing = [w for w in want if feature_name(w) not in seen]
    if missing:
        if last_class >= 0:
            at = last_class + 1
        else:
            at = next((i for i, x in enumerate(out) if feature_name(x) == SPELLCASTING_LINE), len(out))
        out[at:at] = missing
        result["added"] = missing
    c.features = out
    return result
