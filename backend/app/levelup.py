"""The level-up engine (SRD 5.1): what level N+1 brings, applying it, and keeping every derived value right.

Public functions
- `plan(c)`: everything the next level brings (HP, proficiency, features, slots, resources) and the choices
  the player has to make, each with its legal options.
- `apply(c, choices, rng=None, defer=False)`: validate EVERY choice first (a bad one raises `LevelUpError`
  and changes nothing), then apply them all at once. Returns `(new Character, notes)`. The input sheet is
  never mutated. With `defer=True` (the DM's `[[level up]]` / `[[xp]]` tags) a missing required choice is
  not an error: the level is applied with the fixed average HP and the SRD subclass (unless the player's library
  has subclasses for the class: the subclass is then left blank and open, see below), and what is still
  open goes on `Character.pending_levelup`.
- `resolve(c, choices, rng=None)`: apply open choices of a deferred level later (rolling HP replaces the
  applied average with the roll + CON mod, minimum 1). Any subset of the open kinds may be given.
- `refresh_derived(c, before=None)`: recompute everything that depends on level and ability scores (see
  below); also what a later hand edit should call.
- `overview(c)`: what the API's GET returns: the plan, the pending levels with their options, XP progress.
- `copy_into(c, new)`: copy a sheet's fields into `c` (the tag path mutates its character in place).

Choices (all keys optional in the JSON; a bare string is accepted where a list is expected)
    {"hp": "average" | "roll",                       default average
     "subclass": "Life Domain",                      the SRD option, or a guidebook subclass; blank means the SRD one
                                                     (a DM-granted level leaves it open while the library offers some;
                                                     `resolve` takes it while it is still open)
     "asi": {"strength": 2}  or  {"strength": 1, "dexterity": 1},
     "cantrips": ["fire-bolt"], "spells": ["magic-missile"],       spell ids or names
     "swap": {"drop": "id", "learn": "id"},          known-casters: replace one known spell (optional)
     "magical_secrets": [...], "mystic_arcanum": [...],
     "fighting_style": ["dueling"], "expertise": ["stealth", "perception"], "bonus_skills": [...],
     "invocation_swap": {"drop": "Name", "learn": "Name"},   warlock: replace one known invocation (optional)
     "invocations": [...], "pact_boon": [...], "metamagic": [...], "favored_enemy": [...],
     "natural_explorer": [...], "circle_terrain": [...], "dragon_ancestor": [...], "hunters_prey": [...],
     "defensive_tactics": [...], "hunter_multiattack": [...], "superior_hunters_defense": [...],
     "level": 5}                                     resolve only: which pending level (default the oldest)
Option lists come from `plan`: every option is {"value", "label", "summary"?...}; send the value (or label).
Prepared casters (cleric, druid, paladin) pick `spells` up to the number their new prepared count allows
(fewer is fine). Counts are computed with the ability scores after the ASI, so an ASI to the casting
ability can raise them; `plan` uses the current scores.

Choice lines written to the sheet use the names `progression.reconcile_features` keeps: `Fighting Style
(Dueling): ...`, `Invocation: Name: ...`, `Pact Boon (Pact of the Tome): ...`, `Metamagic Option: Name: ...`,
`Favored enemy: x`, `Favored terrain: x`, `Dragon Ancestor: Red (fire)`, `Circle Terrain: forest`,
`Hunter's Prey: Name: ...`, `Defensive Tactics: ...`, `Multiattack: ...`, `Superior Hunter's Defense: ...`.
Spell lines use the builder's format (`Name (level 2): summary`, `(cantrip)`, `, in spellbook`,
`, always prepared`) plus `, magical secrets` and `, mystic arcanum`.

`refresh_derived(c, before)` recomputes after any level or ability change: max HP retroactively (+1 per level
for each point of CON modifier gained, -1 if lowered); the `Spellcasting (...)` line (DC, attack, slots,
prepared count; removed for a non-caster); spell attack rows (to-hit; cantrip damage dice at 5/11/17, Eldritch
Blast beams); weapon rows (to-hit and damage modifier: STR melee, DEX ranged, finesse the better, Archery and
Dueling, martial arts die and unarmed strike); AC (armor + DEX, Unarmored Defense, Draconic Resilience, Defense
style, shield), from `Character.armor` / `Character.shield` stored by the builder; slots and resources via
`rules.sync_level` (Bardic Inspiration and Divine Sense uses follow CHA). With `before` (the sheet as it was)
AC, to-hit and damage are shifted by the change, so magic bonuses and hand edits survive; without it the
rows are recomputed from scratch and HP and AC are left alone. When the sheet has no `armor` record AC is
left alone and a note says so.
"""

from __future__ import annotations

import random
import re

from . import builder, dice, guidebook, progression, rules
from .character import (ABILITIES, SKILLS, Attack, Character, LibraryOption, ability_mod, proficiency_bonus,
                        resolve_ability, xp_for_next_level)

DEFAULT_HP = "average"


class LevelUpError(ValueError):
    """A level-up choice is not legal; nothing was changed."""


# --- small helpers ---------------------------------------------------------------------------

def _norm(text: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _cls(c: Character) -> str:
    return c.char_class.strip().lower()


def _as_char(c) -> Character:
    return c if isinstance(c, Character) else Character.model_validate(c)


def _copy(c: Character) -> Character:
    return c.model_copy(deep=True)


def copy_into(c: Character, new: Character) -> None:
    """Copy every field of `new` into `c` (the DM-tag path mutates its character in place)."""
    for name in Character.model_fields:
        setattr(c, name, getattr(new, name))


def _mod(c: Character, ability: str) -> int:
    return ability_mod(int(c.abilities.get(ability, 10)))


def _opt(value: str, label: str | None = None, summary: str = "", **extra) -> dict:
    out = {"value": value, "label": label or value}
    if summary:
        out["summary"] = summary
    out.update(extra)
    return out


def _tail(line: str) -> str:
    """Text after the first colon that follows the name (a choice line's summary)."""
    return line.split(":", 1)[1].strip() if ":" in line else ""


def _hit_die(c: Character) -> int:
    m = re.fullmatch(r"\s*(\d+)d(\d+)\s*", c.hit_dice)
    if m:
        return int(m.group(2))
    cd = builder.classes().get(_cls(c))
    return int(cd["hit_die"]) if cd else 8


def _race(c: Character) -> dict:
    return next((r for r in builder.races().values() if r["name"].lower() == c.race.strip().lower()), {})


def _hp_bonus_per_level(c: Character) -> int:
    """Extra hit points per level from race (Hill Dwarf Toughness) and class (Draconic Resilience)."""
    cd = builder.classes().get(_cls(c), {})
    return int(_race(c).get("hp_per_level", 0)) + int(cd.get("hp_per_level", 0))


def _hp_gain_average(c: Character) -> int:
    return max(1, _hit_die(c) // 2 + 1 + _mod(c, "constitution") + _hp_bonus_per_level(c))


# --- spells on the sheet -----------------------------------------------------------------------

def _spell_map() -> dict[str, dict]:
    """SRD spells by spell key, plus the library's (guidebook.spell_map, empty without a library)."""
    lib = guidebook.spell_map()
    return {**rules.srd_spells(), **lib} if lib else rules.srd_spells()


def _record_library(c: Character, entry: dict) -> None:
    """Keep a guidebook option on the sheet (once)."""
    if not any(o.kind == entry["kind"] and o.name.lower() == entry["name"].lower() for o in c.library_options):
        c.library_options.append(LibraryOption.model_validate(entry))


def _spell_label(s: dict) -> str:
    return "cantrip" if s["level"] == 0 else f"level {s['level']}"


def _spell_line(s: dict, note: str = "") -> str:
    return f"{s['name']} ({_spell_label(s)}{note}): {s['summary']}"


def _iter_sheet(c: Character):
    """The sheet's spell lines: name, key, level and the flags in the parentheses."""
    for line in c.spells:
        name = re.split(r"\s*[(:]", line, maxsplit=1)[0].strip()
        if not name:
            yield {"name": "", "key": "", "level": 1, "notes": "", "line": line, "racial": False, "always": False,
                   "secrets": False, "arcanum": False}
            continue
        m = re.match(r"[^(]*\(([^)]*)\)", line)
        notes = (m.group(1) if m else "").lower()
        lv = re.search(r"cantrip|level\s*(\d)", notes)
        if lv:
            level = 0 if lv.group(0) == "cantrip" else int(lv.group(1))
        else:
            level = int(_spell_map().get(rules.spell_key(name), {}).get("level", 1))
        yield {"name": name, "key": rules.spell_key(name), "level": level, "notes": notes, "line": line,
               "racial": "racial" in notes, "always": "always prepared" in notes,
               "secrets": "magical secrets" in notes, "arcanum": "mystic arcanum" in notes}


def _sheet_spells(c: Character) -> list[dict]:
    return [s for s in _iter_sheet(c) if s["name"]]


def _known_keys(c: Character) -> set[str]:
    return {s["key"] for s in _sheet_spells(c)}


def _regular(c: Character, level_min: int = 1) -> list[dict]:
    """Leveled spells the class itself taught or prepared: not racial, always-prepared, secrets or arcanum."""
    return [s for s in _sheet_spells(c) if s["level"] >= level_min and not (s["racial"] or s["always"] or s["secrets"] or s["arcanum"])]


def _class_spell_options(cls: str, lo: int, hi: int, exclude: set[str], extra_ids: set[str] = frozenset(), any_class: bool = False,
                         library: bool = False) -> list[dict]:
    """The spells of a level range a class may take. `library` adds the guidebook spells (any class: the app doesn't
    know their lists), each tagged with its source and `dm_adjudicates`; they are never in the any-class lists."""
    out = []
    for s in _spell_map().values():
        if not lo <= s["level"] <= hi or rules.spell_key(s["name"]) in exclude:
            continue
        if s.get("library"):
            if library:
                out.append(_opt(s["id"], s["name"], s.get("excerpt") or s["summary"], level=s["level"],
                                source=s["source"], dm_adjudicates=True))
        elif any_class or cls in s["classes"] or s["id"] in extra_ids:
            out.append(_opt(s["id"], s["name"], s["summary"], level=s["level"]))
    return sorted(out, key=lambda o: (o["level"], o["label"]))


def _spell_ability(c: Character, line_notes: str) -> str:
    if "racial" in line_notes:
        bc = _race(c).get("bonus_cantrip")
        return bc["ability"] if bc else "charisma"
    return progression.spellcasting_ability(_cls(c)) or "charisma"


def _cantrip_tier(level: int) -> int:
    return 1 + (level >= 5) + (level >= 11) + (level >= 17)


def _spell_row(c: Character, s: dict, ability: str) -> Attack | None:
    atk = s.get("attack")
    if not atk:
        return None
    to_hit = proficiency_bonus(c.level) + _mod(c, ability)
    damage, notes = atk["damage"], "spell attack" + ("" if s["level"] == 0 else "; uses a spell slot")
    if s["level"] == 0:
        damage, beams = _scaled_cantrip(s, c.level)
        damage = _fmt_damage(damage, _blast_bonus(c, s))
        if beams > 1:
            notes += f"; {beams} beams"
    return Attack(name=s["name"], to_hit=to_hit, damage=damage, damage_type=atk["type"], notes=notes)


def _blast_bonus(c: Character, s: dict) -> int:
    """Damage modifier of each Eldritch Blast beam: the Charisma modifier with Agonizing Blast."""
    return _mod(c, "charisma") if s["id"] == "eldritch-blast" and _has_invocation(c, "Agonizing Blast") else 0


def _scaled_cantrip(s: dict, level: int) -> tuple[str, int]:
    """(damage dice, beams) of a cantrip attack at character `level`: Eldritch Blast adds beams, others dice."""
    tier = _cantrip_tier(level)
    m = re.fullmatch(r"(\d+)d(\d+)", s["attack"]["damage"])
    if s["id"] == "eldritch-blast" or not m:
        return s["attack"]["damage"], tier if s["id"] == "eldritch-blast" else 1
    return f"{int(m.group(1)) * tier}d{m.group(2)}", 1


# --- choice options and specs -------------------------------------------------------------------

LABELS = {
    "fighting_style": "Fighting Style", "invocations": "Eldritch Invocations", "pact_boon": "Pact Boon",
    "metamagic": "Metamagic", "favored_enemy": "Favored Enemy", "natural_explorer": "Natural Explorer terrain",
    "circle_terrain": "Circle terrain", "dragon_ancestor": "Dragon ancestor", "hunters_prey": "Hunter's Prey",
    "defensive_tactics": "Defensive Tactics", "hunter_multiattack": "Multiattack", "magical_secrets": "Magical Secrets",
    "superior_hunters_defense": "Superior Hunter's Defense", "mystic_arcanum": "Mystic Arcanum",
    "invocation_swap": "Replace an invocation", "swap": "Replace a known spell", "cantrip_swap": "Replace a cantrip (optional rule)",
    "expertise": "Expertise", "bonus_skills": "Bonus proficiencies", "cantrips": "Cantrips", "spells": "Spells",
    "feat": "Feat",
}
LINE_NAMES = {"hunters_prey": "Hunter's Prey", "defensive_tactics": "Defensive Tactics", "hunter_multiattack": "Multiattack",
              "superior_hunters_defense": "Superior Hunter's Defense"}
OPTION_LISTS = {"hunters_prey", "defensive_tactics", "hunter_multiattack", "superior_hunters_defense"}
# the order choices are applied in (pact boon and cantrips before invocations: their prerequisites)
ORDER = ["cantrips", "spells", "swap", "cantrip_swap", "magical_secrets", "mystic_arcanum", "pact_boon", "fighting_style", "expertise",
         "bonus_skills", "invocations", "invocation_swap", "metamagic", "favored_enemy", "natural_explorer", "circle_terrain",
         "dragon_ancestor", "hunters_prey", "defensive_tactics", "hunter_multiattack", "superior_hunters_defense"]
SPECIAL = {"hp", "subclass", "asi", "level"}
KEEP = "keep"  # resolve only: close an open optional swap without changing anything
SWAP_KINDS = ("swap", "cantrip_swap", "invocation_swap")
CANTRIP_SWAP_NOTE = "Optional rule (beyond SRD 5.1): your DM may not use it"


def _feature_lines(c: Character, name: str) -> list[str]:
    return [f for f in c.features if progression.feature_name(f) == name]


def _chosen_styles(c: Character) -> set[str]:
    names = progression.options()["fighting_styles"]["names"]
    out = set()
    for line in _feature_lines(c, "Fighting Style"):
        for key, nm in names.items():
            if line.lower().startswith(f"fighting style ({nm.lower()})"):
                out.add(key)
    return out


def _pact(c: Character) -> str:
    for line in _feature_lines(c, "Pact Boon"):
        m = re.match(r"[^(]*\(([^)]*)\)", line)
        if m:
            return m.group(1).strip()
    return ""


def _invocation_options(c: Character, level: int, pact: str = "", cantrip_keys: set[str] = frozenset()) -> list[dict]:
    have = {_norm(progression.feature_name(_tail_name(x))) for x in _feature_lines(c, "Invocation")}
    pact = pact or _pact(c)
    keys = _known_keys(c) | set(cantrip_keys)
    out = []
    for inv in progression.options()["invocations"]:
        if _norm(inv["name"]) in have or inv.get("level", 0) > level:
            continue
        if inv.get("pact") and inv["pact"] != pact:
            continue
        if inv.get("cantrip") and rules.spell_key(inv["cantrip"].replace("-", " ")) not in keys:
            continue
        out.append(_opt(inv["name"], inv["name"], inv["summary"]))
    return out


def _tail_name(line: str) -> str:
    """'Invocation: Agonizing Blast: ...' -> 'Agonizing Blast'."""
    parts = line.split(":", 2)
    return parts[1].strip() if len(parts) > 1 else ""


def _named_options(items: list[dict]) -> list[dict]:
    return [_opt(i["name"], i["name"], i["summary"]) for i in items]


def _plain(values: list[str]) -> list[dict]:
    return [_opt(v, v.title() if v.islower() else v) for v in values]


def _choice_options(c: Character, kind: str, level: int) -> list[dict]:
    cls = _cls(c)
    o = progression.options()
    if kind == "fighting_style":
        fs = o["fighting_styles"]
        have = _chosen_styles(c)
        return [_opt(k, fs["names"][k], _tail(fs["text"][k])) for k in fs.get(cls, []) if k not in have]
    if kind == "invocations":
        return _invocation_options(c, level)
    if kind == "pact_boon":
        return _named_options(o["pact_boons"])
    if kind == "metamagic":
        have = {_norm(_tail_name(x)) for x in _feature_lines(c, "Metamagic Option")}
        return [x for x in _named_options(o["metamagic"]) if _norm(x["value"]) not in have]
    if kind == "favored_enemy":
        have = {_norm(x.split(":", 1)[1]) for x in _feature_lines(c, "Favored enemy") if ":" in x}
        return [x for x in _plain(o["favored_enemies"]) if _norm(x["value"]) not in have]
    if kind == "natural_explorer":
        have = {_norm(x.split(":", 1)[1]) for x in _feature_lines(c, "Favored terrain") if ":" in x}
        return [x for x in _plain(o["terrains"]) if _norm(x["value"]) not in have]
    if kind == "circle_terrain":
        return _plain(o["circle_terrains"])
    if kind == "dragon_ancestor":
        return [_opt(k, f"{k} ({t})") for k, t in o["dragon_ancestors"].items()]
    if kind == "hunters_prey":
        return _named_options(o["hunters_prey"])
    if kind == "defensive_tactics":
        return _named_options(o["defensive_tactics"])
    if kind == "hunter_multiattack":
        return _named_options(o["hunter_multiattack"])
    if kind == "superior_hunters_defense":
        return _named_options(o["superior_hunters_defense"])
    if kind == "expertise":
        return [_opt(s, s.title()) for s in c.skill_proficiencies if s not in c.skill_expertise]
    if kind == "bonus_skills":
        return [_opt(s, s.title()) for s in SKILLS if s not in c.skill_proficiencies]
    return []


def _core_secret_levels() -> list[int]:
    return [ch["level"] for ch in progression.class_data("bard")["choices"] if ch["kind"] == "magical_secrets" and "source" not in ch]


def _known_target(cls: str, level: int) -> int | None:
    """Spells a known-caster knows at `level`, not counting the bard's core Magical Secrets (the table includes them)."""
    n = progression.spells_known(cls, level)
    if n is None:
        return None
    if cls == "bard":
        n -= 2 * sum(1 for lv in _core_secret_levels() if lv <= level)
    return n


def _subclass_summary(cls: str) -> str:
    """The subclass's intro text (what the dialog shows under its name)."""
    sub = progression._sub(cls, "")
    intro = str(sub.get("intro", "")) if sub else ""
    return intro[:1].upper() + intro[1:]


def _specs(c: Character, level: int) -> dict[str, dict]:
    """Every choice the hero faces on reaching `level`, each with count, options and whether it is required.
    `c` is the sheet being levelled (its features and spells say what is already chosen)."""
    cls = _cls(c)
    out: dict[str, dict] = {}
    sub = c.subclass or (progression.subclass_for(cls) if level >= progression.subclass_level(cls) else "")
    sides = _hit_die(c)
    con = _mod(c, "constitution")
    out["hp"] = {"label": "Hit points", "required": False, "options": ["average", "roll"], "die": sides, "con_mod": con,
                 "bonus": _hp_bonus_per_level(c), "average": sides // 2 + 1, "gain_average": _hp_gain_average(c)}
    lib = guidebook.available()   # guidebook options may be offered: library subclasses, feats and spells
    if level == progression.subclass_level(cls) and not c.subclass and progression.subclass_for(cls):
        out["subclass"] = {"label": "Subclass", "required": False, "count": 1,
                           "options": [_opt(progression.subclass_for(cls), summary=_subclass_summary(cls))]}
        if lib:
            out["subclass"]["options"] += [
                _opt(o["name"], summary=o["summary"], source=o["source"], dm_adjudicates=True, library=guidebook.sheet_entry(o))
                for o in guidebook.list_options("subclass", cls)["options"]]
    if level in progression.asi_levels(cls):
        out["asi"] = {"label": "Ability Score Improvement", "required": True, "points": 2, "max_score": 20,
                      "abilities": {a: {"score": int(c.abilities.get(a, 10)), "plus1": int(c.abilities.get(a, 10)) <= 19,
                                        "plus2": int(c.abilities.get(a, 10)) <= 18} for a in ABILITIES}}
        taken = {o.name.lower() for o in c.library_options if o.kind == "feat"}
        feats = [o for o in (guidebook.list_options("feat")["options"] if lib else []) if o["name"].lower() not in taken]
        if feats:   # a guidebook feat instead of the ability score improvement
            out["feat"] = {"label": "Feat", "required": False, "count": 1, "exact": True, "options": [
                _opt(o["name"], summary=o["summary"], source=o["source"], dm_adjudicates=True, library=guidebook.sheet_entry(o))
                for o in feats]}
    known = _known_keys(c)
    maxlv = progression.max_spell_level(cls, level)
    # cantrips and spells
    cantrip_gain = progression.cantrips_known(cls, level) - progression.cantrips_known(cls, level - 1)
    if cantrip_gain > 0:
        opts = _class_spell_options(cls, 0, 0, known, library=lib)
        if opts:
            out["cantrips"] = {"label": "Cantrips", "required": True, "count": min(cantrip_gain, len(opts)), "exact": True, "options": opts}
    extra = set(progression.always_prepared_spells(cls, level, sub)) if cls == "warlock" else set()
    if cls == "wizard":
        opts = _class_spell_options("wizard", 1, maxlv, known, library=lib)
        out["spells"] = {"label": "Spellbook spells", "required": True, "count": min(2, len(opts)), "exact": True, "options": opts,
                         "kind": "spellbook"}
    elif progression.spells_known(cls, level) is not None:
        gain = (_known_target(cls, level) or 0) - (_known_target(cls, level - 1) or 0)
        opts = _class_spell_options(cls, 1, maxlv, known, extra, library=lib)
        if gain > 0 and opts:
            out["spells"] = {"label": "Spells known", "required": True, "count": min(gain, len(opts)), "exact": True,
                             "options": opts, "kind": "known"}
        drop = [_opt(s["key"], s["name"], level=s["level"]) for s in _regular(c)]
        if level > 1 and drop and opts:
            out["swap"] = {"label": "Replace a known spell", "required": False, "count": 1, "drop": drop, "learn": opts}
            if cls == "warlock":  # a DM-granted level keeps it open: SRD 5.1 lets the warlock swap on every level gained
                out["swap"]["defer_open"] = True
    else:
        prepared = progression.prepared_count(cls, level, rules.spellcasting_mod(c))
        if prepared:
            room = prepared - len(_regular(c))
            opts = _class_spell_options(cls, 1, maxlv, known, library=lib)
            if room > 0 and opts:
                out["spells"] = {"label": "Prepared spells", "required": False, "defer_open": True, "count": min(room, len(opts)),
                                 "exact": False, "options": opts, "kind": "prepared", "prepared_count": prepared}
    # class choices
    secrets_opts = None
    for req in progression.choice_requests(cls, level, sub):
        kind, count = req["kind"], int(req["count"])
        if kind == "magical_secrets":
            secrets_opts = secrets_opts or _class_spell_options("", 0, maxlv, known, any_class=True)
            out[kind] = {"label": LABELS[kind], "required": True, "count": count, "exact": True, "options": secrets_opts}
        elif kind == "mystic_arcanum":
            opts = _class_spell_options("warlock", req["spell_level"], req["spell_level"], known)
            out[kind] = {"label": f"{LABELS[kind]} ({rules.ordinal(req['spell_level'])} level)", "required": True, "count": 1,
                         "exact": True, "options": opts, "spell_level": req["spell_level"]}
        else:
            opts = _choice_options(c, kind, level)
            if opts:
                out[kind] = {"label": LABELS.get(kind, kind), "required": True, "count": min(count, len(opts)), "exact": True, "options": opts}
                if req.get("source") == "subclass":   # the SRD subclass's own pick: a guidebook subclass doesn't have it
                    out[kind]["srd_subclass"] = True
    if cls == "warlock" and level > 1:
        cs = _cantrip_swap_spec(c, known)
        if cs:
            out["cantrip_swap"] = cs
        known_inv = [_tail_name(x) for x in _feature_lines(c, "Invocation")]
        learn = _invocation_options(c, level)
        if known_inv and learn:
            out["invocation_swap"] = {"label": "Replace an invocation", "required": False, "defer_open": True, "count": 1,
                                      "drop": [_opt(n, n) for n in known_inv if n], "learn": learn}
    if (cls == "sorcerer" and "dragon_ancestor" not in out and not _feature_lines(c, "Dragon Ancestor")
            and sub == progression.subclass_for(cls) and level >= 1):
        out["dragon_ancestor"] = {"label": LABELS["dragon_ancestor"], "required": False, "count": 1, "exact": True,
                                  "options": _choice_options(c, "dragon_ancestor", level), "srd_subclass": True}
    return out


def _cantrip_swap_spec(c: Character, known: set[str]) -> dict | None:
    """The optional warlock cantrip swap (not SRD 5.1): one known warlock cantrip for another not yet known. A cantrip
    that a known invocation needs (Eldritch Blast for Agonizing Blast and the like) can't be dropped."""
    have = {_norm(_tail_name(x)) for x in _feature_lines(c, "Invocation")}
    needed = {rules.spell_key(i["cantrip"].replace("-", " ")) for i in progression.options()["invocations"]
              if i.get("cantrip") and _norm(i["name"]) in have}
    drop = [_opt(s["key"], s["name"], level=0) for s in _regular(c, 0)
            if s["level"] == 0 and "warlock" in (_spell_map().get(_norm(s["key"])) or {}).get("classes", ()) and s["key"] not in needed]
    learn = _class_spell_options("warlock", 0, 0, known)
    if not drop or not learn:
        return None
    return {"label": "Replace a cantrip", "note": CANTRIP_SWAP_NOTE, "required": False, "defer_open": True, "count": 1,
            "drop": drop, "learn": learn}


# --- validation ------------------------------------------------------------------------------

def _as_list(raw) -> list:
    if raw is None or raw == "":
        return []
    if isinstance(raw, (str, int)):
        return [raw]
    if isinstance(raw, (list, tuple)):
        return list(raw)
    raise LevelUpError(f"A choice must be a name or a list of names, not {raw!r}")


def _pick(kind: str, raw, spec: dict, options: list[dict] | None = None, explain=None) -> list[str]:
    options = spec["options"] if options is None else options
    vals = _as_list(raw)
    label = LABELS.get(kind, kind)
    out: list[str] = []
    for v in vals:
        key = _norm(v)
        opt = next((o for o in options if _norm(o["value"]) == key or _norm(o["label"]) == key), None)
        if opt is None:
            why = explain(v) if explain else ""
            raise LevelUpError(why or f"{v} is not a legal {label} choice")
        if opt["value"] in out:
            raise LevelUpError(f"{label}: {opt['label']} was picked twice")
        out.append(opt["value"])
    count = spec["count"]
    if spec.get("exact", True) and len(out) != count:
        raise LevelUpError(f"{label}: choose exactly {count}, got {len(out)}")
    if not spec.get("exact", True) and len(out) > count:
        raise LevelUpError(f"{label}: choose at most {count}, got {len(out)}")
    return out


def _explain_spell(c: Character, cls: str, maxlv: int, want_cantrip: bool, any_class: bool = False, lv: int | None = None):
    known = _known_keys(c)

    def explain(v) -> str:
        s = _spell_map().get(_norm(v))
        if s is None:
            return f"{v} is not an SRD spell"
        if s["name"] and rules.spell_key(s["name"]) in known:
            return f"{s['name']} is already known"
        if lv is not None and s["level"] != lv:
            return f"{s['name']} is level {s['level']}; choose a spell of level {lv}"
        if want_cantrip and s["level"] != 0:
            return f"{s['name']} isn't a cantrip"
        if not want_cantrip and s["level"] == 0 and not any_class:
            return f"{s['name']} is a cantrip, not a leveled spell"
        if s["level"] > maxlv:
            return f"{s['name']} is level {s['level']}; you can only learn spells up to level {maxlv}"
        if not any_class and cls not in s["classes"] and not s.get("library"):
            return f"{s['name']} is not on the {cls} spell list"
        if s.get("library") and any_class:
            return f"{s['name']} is a guidebook spell: pick it as a spell or cantrip, not here"
        return ""
    return explain


def _library_option(spec: dict | None, raw) -> dict | None:
    """The guidebook option in a spec's options that `raw` names (value or label), or None."""
    key = _norm(raw)
    return next((o for o in (spec or {}).get("options", []) if o.get("library") and key in (_norm(o["value"]), _norm(o["label"]))), None)


def _feat_choice(specs: dict, raw, level: int) -> dict:
    """The guidebook feat the player takes instead of an Ability Score Improvement (or a refusal)."""
    if isinstance(raw, (list, tuple)) and len(raw) == 1:
        raw = raw[0]
    if "feat" not in specs:
        raise LevelUpError(f"There is no feat choice at level {level}")
    opt = _library_option(specs["feat"], raw) if isinstance(raw, (str, int)) else None
    if opt is None:
        raise LevelUpError(f"{raw} is not a feat you can take")
    return opt


def _subclass_open(c: Character) -> bool:
    """Is a DM-granted level still waiting for the subclass (left blank because the library offers some)?"""
    return any("subclass" in (e.get("open") or {}) for e in c.pending_levelup)


def _subclass_pick(specs: dict, raw, cls: str, level: int) -> dict | None:
    """The guidebook subclass `raw` names, or None for the SRD one; refuses anything that isn't an option."""
    lib_sub = _library_option(specs.get("subclass"), raw)
    if lib_sub is None and ("subclass" not in specs or progression._sub(cls, str(raw)) is None or not str(raw).strip()):
        raise LevelUpError(f"{raw} isn't a subclass option at level {level}")
    return lib_sub


def _parse_asi(c: Character, raw) -> dict[str, int]:
    """{ability: points}; refuses anything but +2 to one or +1 to two different abilities, or a score above 20."""
    hint = "choose +2 to one ability or +1 to two different abilities"
    adds: dict[str, int] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            a = resolve_ability(str(k))
            if a is None:
                raise LevelUpError(f"Ability Score Improvement: unknown ability {k}")
            try:
                n = int(v)
            except (TypeError, ValueError):
                raise LevelUpError("Ability Score Improvement: points must be numbers")
            if n < 1:
                raise LevelUpError(f"Ability Score Improvement: {hint}")
            if a in adds:
                raise LevelUpError(f"Ability Score Improvement: {a.title()} is named twice ({hint})")
            adds[a] = n
    elif isinstance(raw, (list, tuple)):
        names = [resolve_ability(str(x)) for x in raw]
        if None in names:
            raise LevelUpError("Ability Score Improvement: unknown ability")
        if len(names) != 2 or len(set(names)) != 2:
            raise LevelUpError(f"Ability Score Improvement: {hint} (the same ability twice isn't allowed for +1/+1)")
        adds = {n: 1 for n in names}
    else:
        raise LevelUpError(f"Ability Score Improvement: {hint}")
    if sorted(adds.values()) not in ([2], [1, 1]):
        raise LevelUpError(f"Ability Score Improvement: {hint}")
    for a, n in adds.items():
        if int(c.abilities.get(a, 10)) + n > 20:
            raise LevelUpError(f"Ability Score Improvement: {a.title()} {c.abilities.get(a, 10)} + {n} would pass 20")
    return adds


# --- features --------------------------------------------------------------------------------

def _choice_line(kind: str, value: str) -> str:
    o = progression.options()
    if kind == "fighting_style":
        return o["fighting_styles"]["text"][value]
    summary_of = {"invocations": "invocations", "metamagic": "metamagic", "hunters_prey": "hunters_prey",
                  "defensive_tactics": "defensive_tactics", "hunter_multiattack": "hunter_multiattack",
                  "superior_hunters_defense": "superior_hunters_defense", "pact_boon": "pact_boons"}
    if kind in summary_of:
        item = next(i for i in o[summary_of[kind]] if i["name"] == value)
        if kind == "pact_boon":
            return f"Pact Boon ({value}): {item['summary']}"
        head = "Invocation" if kind == "invocations" else "Metamagic Option" if kind == "metamagic" else LINE_NAMES[kind]
        return f"{head}: {value}: {item['summary']}"
    if kind == "favored_enemy":
        return f"Favored enemy: {value}"
    if kind == "natural_explorer":
        return f"Favored terrain: {value}"
    if kind == "circle_terrain":
        return f"Circle Terrain: {value}"
    if kind == "dragon_ancestor":
        return f"Dragon Ancestor: {value} ({o['dragon_ancestors'][value]})"
    raise KeyError(kind)


def _insert_choice_line(c: Character, line: str) -> None:
    last = -1
    for i, f in enumerate(c.features):
        n = progression.feature_name(f)
        if progression.is_class_feature(n) and n != progression.SPELLCASTING_LINE:
            last = i
    if last >= 0:
        c.features.insert(last + 1, line)
        return
    at = next((i for i, f in enumerate(c.features) if progression.feature_name(f) == progression.SPELLCASTING_LINE), len(c.features))
    c.features.insert(at, line)


def _terrain(c: Character) -> str:
    for line in _feature_lines(c, "Circle Terrain"):
        if ":" in line:
            return line.split(":", 1)[1].strip()
    return ""


def _sync_always_prepared(c: Character) -> list[str]:
    """Add the subclass's always-prepared spells (domain, oath, circle) the sheet is missing."""
    cls, added = _cls(c), []
    if cls == "warlock":  # the patron's expanded list is a choice for the warlock, not automatic
        return added
    ids = list(progression.always_prepared_spells(cls, c.level, c.subclass))
    if cls == "druid":
        t = _terrain(c)
        if t:
            ids += progression.circle_spells(t, c.level)
    known = _known_keys(c)
    spells = builder.spells()
    for sid in ids:
        s = spells.get(sid)
        if s and rules.spell_key(s["name"]) not in known:
            c.spells.append(_spell_line(s, ", always prepared"))
            known.add(rules.spell_key(s["name"]))
            row = _spell_row(c, s, progression.spellcasting_ability(cls))
            if row and not any(a.name == row.name for a in c.attacks):
                c.attacks.append(row)
            added.append(s["name"])
    return added


def _add_spell(c: Character, sid_or_key: str, note: str = "") -> dict:
    s = _spell_map().get(_norm(sid_or_key))
    if s.get("library"):   # a guidebook spell: tagged on the line, recorded as a library option, no rules modelled
        note += f", {s['source']}, DM adjudicates"
        _record_library(c, s["library"])
    c.spells.append(_spell_line(s, note))
    row = _spell_row(c, s, progression.spellcasting_ability(_cls(c)) or "charisma")
    if row and not any(a.name == row.name for a in c.attacks):
        c.attacks.append(row)
    return s


# --- derived values --------------------------------------------------------------------------

def _styles(c: Character) -> set[str]:
    return _chosen_styles(c)


def _weapon_numbers(c: Character, wid: str) -> tuple[int, int, int]:
    """(to-hit, damage modifier, ability modifier) for a weapon, as the builder computes them."""
    w = builder.equipment()["weapons"][wid]
    cd = builder.classes().get(_cls(c), {})
    props = w["props"]
    str_mod, dex_mod = _mod(c, "strength"), _mod(c, "dexterity")
    ranged = "ranged" in props
    if ranged:
        mod = dex_mod
    elif "finesse" in props or (cd.get("martial_arts") and wid in ("shortsword", "dart")):
        mod = max(str_mod, dex_mod)
    else:
        mod = str_mod
    style = _styles(c)
    to_hit = mod + proficiency_bonus(c.level) + (2 if "archery" in style and ranged else 0)
    bonus = mod + (2 if "dueling" in style and not ranged and "two-handed" not in props else 0)
    return to_hit, bonus, mod


def _martial_die(level: int) -> str:
    return rules.martial_die(level)


def _split_damage(text: str) -> tuple[str, int] | None:
    m = re.fullmatch(r"\s*(\d+d\d+)\s*([+-]\s*\d+)?\s*", text)
    return (m.group(1), int((m.group(2) or "0").replace(" ", ""))) if m else None


def _fmt_damage(dice_part: str, mod: int) -> str:
    return dice_part + (f"{mod:+d}" if mod else "")


def _weapon_by_name(name: str) -> str | None:
    for wid, w in builder.equipment()["weapons"].items():
        if w["name"].lower() == name.strip().lower():
            return wid
    return None


def _magic_weapon(name: str) -> tuple[str | None, int]:
    """(weapon id, magic bonus) for a row named like a weapon: 'Longsword +1', '+2 Dagger', 'Dagger of Venom'."""
    wid = _weapon_by_name(name)
    if wid:
        return wid, 0
    base = re.sub(r"\s+of\s+.*$", "", name.strip(), flags=re.I)
    magic = 0
    m = re.search(r"(?:^|\s)\+(\d+)(?:\s|$)", base)
    if m:
        magic = int(m.group(1))
        base = re.sub(r"(?:^|\s)\+\d+(?=\s|$)", " ", base).strip()
    return (_weapon_by_name(base), magic) if base else (None, 0)


def _has_invocation(c: Character, name: str) -> bool:
    return any(_tail_name(f).lower() == name.lower() for f in c.features if f.startswith("Invocation:"))


def _refresh_attacks(c: Character, before: Character | None) -> list[str]:
    """Bring the weapon, cantrip and unarmed rows up to date. Returns notes for rows it could not match."""
    notes: list[str] = []
    cd = builder.classes().get(_cls(c), {})
    prof, old_prof = proficiency_bonus(c.level), proficiency_bonus(before.level) if before else 0
    changed = before is None or prof != old_prof or _styles(c) != _styles(before) or any(
        _mod(c, a) != _mod(before, a) for a in ("strength", "dexterity"))
    for row in c.attacks:
        wid, magic = _magic_weapon(row.name)
        notes_l = row.notes.lower()
        if "spell attack" in notes_l:
            s = _spell_map().get(rules.spell_key(row.name))
            if not s or not s.get("attack"):
                continue
            line = next((x for x in _sheet_spells(c) if x["key"] == rules.spell_key(row.name)), None)
            ability = _spell_ability(c, line["notes"] if line else "")
            new = prof + _mod(c, ability)
            old = old_prof + _mod(before, ability) if before else None
            row.to_hit = new if old is None else row.to_hit + new - old
            if s["level"] == 0:
                parts = _split_damage(row.damage)
                dmg, beams = _scaled_cantrip(s, c.level)
                row.damage = _fmt_damage(dmg, _blast_bonus(c, s) if s["id"] == "eldritch-blast" else (parts[1] if parts else 0))
                row.notes = re.sub(r";?\s*\d+ beams", "", row.notes)
                if beams > 1:
                    row.notes += f"; {beams} beams"
        elif wid:
            to_hit, bonus, mod = _weapon_numbers(c, wid)
            o_hit, o_bonus, o_mod = _weapon_numbers(before, wid) if before else (None, None, None)
            row.to_hit = to_hit + magic if o_hit is None else row.to_hit + to_hit - o_hit
            parts = _split_damage(row.damage)
            if parts:
                row.damage = _fmt_damage(parts[0], bonus + magic if o_bonus is None else parts[1] + bonus - o_bonus)
            shift = None if o_mod is None else mod - o_mod

            def vers(m: re.Match) -> str:
                return f"{m.group(1)}{(mod if shift is None else int(m.group(2)) + shift):+d} two-handed"
            row.notes = re.sub(r"(\d+d\d+)([+-]\d+) two-handed", vers, row.notes)
        elif "unarmed" in row.name.lower() and cd.get("martial_arts"):
            # Martial Arts: the unarmed strike uses Strength or Dexterity, whichever is higher
            dex = max(_mod(c, "dexterity"), _mod(c, "strength"))
            o_dex = max(_mod(before, "dexterity"), _mod(before, "strength")) if before else None
            row.to_hit = dex + prof if o_dex is None else row.to_hit + (dex + prof) - (o_dex + old_prof)
            parts = _split_damage(row.damage)
            mod = dex if o_dex is None or not parts else parts[1] + dex - o_dex
            row.damage = _fmt_damage(_martial_die(c.level), mod)
        elif changed and "unarmed" not in row.name.lower() and "spell attack" not in notes_l:
            notes.append(f"The attack row {row.name!r} wasn't refreshed: it doesn't match a weapon, so check its numbers")
    return notes


def _ac_formula(c: Character) -> int | None:
    """AC the builder would compute for this hero's armor, or None when the sheet has no armor record."""
    if not c.armor:
        return None
    cd = builder.classes().get(_cls(c), {})
    dex = _mod(c, "dexterity")
    if c.armor != "none":
        armor = builder.equipment()["armor"].get(c.armor)
        if armor is None:
            return None
        cap = armor["dex_cap"]
        ac = armor["base"] + (dex if cap is None else min(dex, cap)) + (1 if "defense" in _styles(c) else 0)
    elif cd.get("unarmored"):
        a1, a2 = cd["unarmored"]
        ac = 10 + _mod(c, a1) + _mod(c, a2)
    else:
        ac = cd.get("unarmored_base", 10) + dex
    return ac + (2 if c.shield else 0)


def spellcasting_line(c: Character) -> str | None:
    """The `Spellcasting (...)` feature line for the class, level and scores; None when the class can't cast yet."""
    cls = _cls(c)
    ability = progression.spellcasting_ability(cls)
    if not ability or progression.max_spell_level(cls, c.level) == 0:
        return None
    mod = _mod(c, ability)
    prof = proficiency_bonus(c.level)
    slots, pact = rules.class_slots(c)
    if pact:
        count, lv = slots[0][1], slots[0][0]
        slot_text = f"{rules.ordinal(lv)}-level pact slots: {count} (regain on a short or long rest)"
    else:
        slot_text = "slots: " + ", ".join(f"{rules.ordinal(lv)} {n}" for lv, n in slots) + " (regain on a long rest)"
    line = f"Spellcasting ({ability.title()}): spell save DC {8 + prof + mod}, spell attack {prof + mod:+d}; {slot_text}"
    prepared = progression.prepared_count(cls, c.level, mod)
    if cls == "wizard":
        line += f"; prepare {prepared} spells from your spellbook each day"
    elif prepared is not None:
        line += f"; prepare {prepared} spells from the {cls} list each day"
    return line


def _refresh_spellcasting_line(c: Character) -> None:
    if progression.class_data(_cls(c)) is None:
        return  # a class we have no data for: leave its hand-written line alone
    new = spellcasting_line(c)
    idx = next((i for i, f in enumerate(c.features) if progression.feature_name(f) == progression.SPELLCASTING_LINE), None)
    if new is None:
        if idx is not None:
            c.features.pop(idx)
    elif idx is None:
        c.features.append(new)
    else:
        c.features[idx] = new


def refresh_derived(c: Character, before: Character | None = None) -> list[str]:
    """Recompute everything that depends on level and ability scores (module docstring). Mutates `c`; `before`
    is the sheet as it was, so changes are shifted rather than overwritten. Returns notes worth telling the player."""
    notes: list[str] = []
    if before is not None:
        d = _mod(c, "constitution") - _mod(before, "constitution")
        if d:
            lv = min(before.level, c.level)
            c.max_hp = max(1, c.max_hp + d * lv)
            c.hp = max(1, min(c.max_hp, c.hp + d * lv)) if c.hp > 0 else c.hp
            for e in c.pending_levelup:  # an average still waiting to be rolled moves with the retroactive change
                if "hp" in e.get("open", {}) and int(e["level"]) <= lv and e.get("hp_gain") is not None:
                    e["hp_gain"] = int(e["hp_gain"]) + d
            notes.append(f"Constitution modifier {d:+d}: max HP {d * lv:+d} for {lv} earlier level{'s' if lv != 1 else ''}")
        if c.armor:
            new, old = _ac_formula(c), _ac_formula(before)
            if new is not None and old is not None and new != old:
                c.ac += new - old
                notes.append(f"AC {before.ac} -> {c.ac}")
        elif any(_mod(c, a) != _mod(before, a) for a in ("dexterity", "constitution", "wisdom")) or _styles(c) != _styles(before):
            notes.append("AC was not recalculated: this sheet has no record of its armor")
    notes += _refresh_attacks(c, before)
    _refresh_spellcasting_line(c)
    gained = rules.sync_level(c)
    if gained:
        notes.insert(0, "New: " + ", ".join(gained))
    return notes


# --- a hand-edited class or level ------------------------------------------------------------

def change_class_or_level(c: Character, before: Character) -> list[str]:
    """Make a sheet whose class and/or level was edited by hand consistent with the new ones (mutates `c`;
    `before` is the stored sheet). Class lines, choice lines and the subclass go through
    `progression.reconcile_features`; the old class's resources are dropped (hand-added ones kept, see
    `rules.class_resource_names`), slots follow the new class (a class change starts them full, a level
    change keeps what's left, capped), hit dice keep the count = level with the new die, class spell lines
    go on a class change when they aren't on the new class's list (magical secrets only stay for a bard, the old
    subclass's expanded list goes); a level change drops only spells above the new highest spell level; racial
    spells and lines that aren't spells always stay, and derived values refresh. Max HP and current HP are NOT recomputed: the player
    edits them by hand (AC does follow the new class's unarmored formula when the sheet records its armor).
    Returns the notes of what changed."""
    notes: list[str] = []
    cls = _cls(c)
    known = progression.class_data(cls) is not None
    class_changed = cls != _cls(before)
    if class_changed:
        c.pending_levelup = []
        c.spell_slots = []  # the new class's slots arrive full
        c.pact_magic = False
        die = builder.classes().get(cls, {}).get("hit_die")
        if die:
            c.hit_dice = f"{c.level}d{int(die)}"
            c.hit_dice_spent = min(c.hit_dice_spent, c.level)
            notes.append(f"Hit dice {c.hit_dice}")
        if c.subclass and known:
            c.subclass = ""  # the old class's subclass; reconcile re-derives the new one
    else:
        c.pending_levelup = [e for e in c.pending_levelup if int(e.get("level", 0)) <= c.level]
    if known and c.level < progression.subclass_level(cls):
        c.subclass = ""
    rec = progression.reconcile_features(c, fill_subclass=not _subclass_open(c))
    if known and c.level < progression.subclass_level(cls):
        c.subclass = ""  # reconcile may have inferred it from a line it then removed
    notes += [f"Feature added: {progression.feature_name(x)}" for x in rec["added"]]
    notes += [f"Feature changed: {progression.feature_name(x['new'])}" for x in rec["replaced"]]
    notes += [f"Feature removed: {progression.feature_name(x)}" for x in rec["removed"]]
    if c.subclass != before.subclass:
        notes.append(f"Subclass: {c.subclass or 'none'}")
    maxlv = progression.max_spell_level(cls, c.level)
    keep: list[str] = []
    dropped: list[str] = []
    old_sub_keys: set[str] = set()
    if class_changed:  # the old subclass's expanded list goes with it
        old_cls = _cls(before)
        ids = list(progression.always_prepared_spells(old_cls, before.level, before.subclass))
        if old_cls == "druid" and _terrain(before):
            ids += progression.circle_spells(_terrain(before), before.level)
        old_sub_keys = {rules.spell_key(builder.spells()[i]["name"]) for i in ids if i in builder.spells()}
    for s in _iter_sheet(c):
        spell = _spell_map().get(s["key"]) if s["name"] else None
        if spell is not None and spell.get("library") and not s["racial"]:
            # a guidebook spell has no class list we know, but the level and caster rules apply to it like any spell
            if s["level"] > maxlv or (class_changed and not progression.spellcasting_ability(cls)):
                dropped.append(s["name"])
            else:
                keep.append(s["line"])
        elif spell is None or s["racial"]:
            keep.append(s["line"])
        elif s["level"] > maxlv:
            dropped.append(s["name"])
        elif not class_changed:
            keep.append(s["line"])  # a level edit keeps secrets, patron/domain/circle/oath lists and the like
        elif s["secrets"]:
            if cls == "bard":
                keep.append(s["line"])
            else:
                dropped.append(s["name"])
        elif cls not in spell["classes"] or s["key"] in old_sub_keys:
            dropped.append(s["name"])
        else:
            keep.append(s["line"])
    if dropped:
        c.spells = keep
        gone = {rules.spell_key(n) for n in dropped}
        c.attacks = [a for a in c.attacks if not ("spell attack" in a.notes.lower() and rules.spell_key(a.name) in gone)]
        notes.append("Spells removed: " + ", ".join(dropped))
    for name in rules.drop_stale_resources(c):
        notes.append(f"Resource removed: {name}")
    old_slots = [(s.level, s.max) for s in c.spell_slots]
    # the player's other edits (scores, armor, HP) are theirs: compare against the same sheet with the old class and level
    base = c.model_copy(deep=True)
    base.char_class, base.level = before.char_class, before.level
    notes += refresh_derived(c, base)
    added_sp = _sync_always_prepared(c)
    if added_sp:
        notes.append("Always-prepared spells added: " + ", ".join(added_sp))
    if [(s.level, s.max) for s in c.spell_slots] != old_slots or class_changed:
        notes.append("Spell slots: " + (", ".join(f"{rules.ordinal(s.level)} {s.max}" for s in c.spell_slots) or "none"))
    if class_changed and progression.spellcasting_ability(cls):
        notes.append("No cantrips or spells were added for the new class: pick them on the sheet")
    return notes


# --- plan ------------------------------------------------------------------------------------

def _slot_list(c: Character) -> list[dict]:
    slots, pact = rules.class_slots(c)
    return [{"level": lv, "max": n, "pact": pact} for lv, n in slots]


def _res_list(c: Character) -> list[dict]:
    return [{"name": r["name"], "max": r["max"], "recharge": r["recharge"]} for r in rules.class_resources(c)]


def _features_diff(c: Character, level: int) -> dict:
    """What the level adds, changes and removes. `srd_subclass` lists the added lines that only the SRD subclass
    brings (a guidebook subclass has none of them: the level-up dialog hides them when one is picked)."""
    probe = _copy(c)
    probe.level = level
    rec = progression.reconcile_features(probe, fill_subclass=not _subclass_open(c))
    bare = _copy(c)
    bare.level = level
    plain = progression.reconcile_features(bare, fill_subclass=False)["added"]
    return {"added": rec["added"], "replaced": rec["replaced"], "removed": rec["removed"],
            "srd_subclass": [x for x in rec["added"] if x not in plain] if not c.subclass else []}


def plan(c: Character) -> dict:
    """What level N+1 brings and the choices it needs (see the module docstring for the choice shapes)."""
    c = _as_char(c)
    if c.level >= 20:
        return {"can_level": False, "reason": "Already level 20", "level": c.level}
    level = c.level + 1
    probe = _copy(c)
    probe.level = level
    specs = _specs(probe, level)
    hp = specs.pop("hp")
    after_slots = _slot_list(probe)
    return {
        "can_level": True, "level": level, "from_level": c.level, "class": c.char_class,
        "xp": {"xp": c.xp, "needed": xp_for_next_level(c.level), "reached": c.xp >= (xp_for_next_level(c.level) or 0)},
        "hp": {**hp, "roll": f"1d{hp['die']}{hp['con_mod'] + hp['bonus']:+d}" if hp["con_mod"] + hp["bonus"] else f"1d{hp['die']}"},
        "proficiency_bonus": {"before": proficiency_bonus(c.level), "after": proficiency_bonus(level)},
        "features": _features_diff(c, level),
        "slots": {"before": _slot_list(c), "after": after_slots},
        "resources": {"before": _res_list(c), "after": _res_list(probe)},
        "choices": specs,
    }


def _pending_view(c: Character) -> list[dict]:
    out = []
    for entry in c.pending_levelup:
        probe = _copy(c)
        specs = _specs(probe, entry["level"])
        open_ = entry.get("open", {})
        choices = {k: v for k, v in specs.items() if (k in open_ or (k == "feat" and "asi" in open_)) and k != "hp"}
        if "hp" in open_:
            choices["hp"] = {**specs["hp"], "applied": entry.get("hp_gain"), "options": ["roll", "average"]}
        out.append({"level": entry["level"], "hp_gain": entry.get("hp_gain"), "open": dict(open_), "choices": choices})
    return out


def overview(c: Character) -> dict:
    """What GET /level-up returns: the next level's plan (None at 20), the levels with open choices and XP."""
    c = _as_char(c)
    nxt = xp_for_next_level(c.level)
    return {"level": c.level, "xp": c.xp, "xp_needed": nxt, "xp_reached": nxt is not None and c.xp >= nxt,
            "plan": plan(c) if c.level < 20 else None, "pending": _pending_view(c)}


# --- apply -----------------------------------------------------------------------------------

def _roll_hp(c: Character, rng: random.Random | None) -> tuple[int, str]:
    con = _mod(c, "constitution") + _hp_bonus_per_level(c)
    r = dice.roll(f"1d{_hit_die(c)}", rng)
    gain = max(1, r.total + con)
    return gain, f"rolled d{_hit_die(c)} [{r.breakdown()}]{con:+d} = {gain}" if con else f"rolled d{_hit_die(c)} [{r.breakdown()}] = {gain}"


def _validate(after: Character, level: int, specs: dict, choices: dict, required: set[str] | None) -> dict:
    """Check every choice against the specs; returns the canonical picks. `required` is the set of kinds that
    must be present (None = all required ones; an empty set = none)."""
    cls = _cls(after)
    parsed: dict = {}
    for k in choices:
        if k not in SPECIAL and k not in specs:
            raise LevelUpError(f"There is no {LABELS.get(k, k)} choice at level {level}")
    maxlv = progression.max_spell_level(cls, level)
    taken: set[str] = set()  # spells picked so far under any kind: one spell can't be learned twice

    def once(kind: str, ids: list[str]) -> list[str]:
        for sid in ids:
            key = rules.spell_key(_spell_map()[_norm(sid)]["name"])
            if key in taken:
                raise LevelUpError(f"{LABELS.get(kind, kind)}: {_spell_map()[_norm(sid)]['name']} is already picked under another choice")
            taken.add(key)
        return ids

    for kind in ORDER:
        spec = specs.get(kind)
        raw = choices.get(kind)
        if spec is None:
            continue
        if raw in (None, "", [], {}):
            if spec.get("required") and (required is None or kind in required):
                raise LevelUpError(f"{spec['label']}: a choice is required (pick {spec['count']})")
            continue
        if kind == "swap":
            if not isinstance(raw, dict) or not raw.get("drop") or not raw.get("learn"):
                raise LevelUpError('Replace a known spell: give {"drop": spell, "learn": spell}')
            drop = _pick("swap", raw["drop"], {"count": 1, "options": spec["drop"]}, explain=lambda v: f"{v} isn't a spell you know")
            learn = _pick("swap", raw["learn"], {"count": 1, "options": spec["learn"]},
                          explain=_explain_spell(after, cls, maxlv, False))
            parsed[kind] = {"drop": drop[0], "learn": once(kind, learn)[0]}
            continue
        if kind == "cantrip_swap":
            if not isinstance(raw, dict) or not raw.get("drop") or not raw.get("learn"):
                raise LevelUpError('Replace a cantrip: give {"drop": cantrip, "learn": cantrip}')
            drop = _pick(kind, raw["drop"], {"count": 1, "options": spec["drop"]}, explain=lambda v: _why_cantrip_drop(after, v))
            learn = _pick(kind, raw["learn"], {"count": 1, "options": spec["learn"]},
                          explain=_explain_spell(after, cls, 0, True))
            if drop[0] == learn[0]:
                raise LevelUpError("Replace a cantrip: that is the same cantrip, keep it instead")
            parsed[kind] = {"drop": drop[0], "learn": once(kind, learn)[0]}
            continue
        if kind == "invocation_swap":
            if not isinstance(raw, dict) or not raw.get("drop") or not raw.get("learn"):
                raise LevelUpError('Replace an invocation: give {"drop": invocation, "learn": invocation}')
            drop = _pick(kind, raw["drop"], {"count": 1, "options": spec["drop"]}, explain=lambda v: f"{v} isn't an invocation you know")
            opts = _invocation_options(after, level, pact=(parsed.get("pact_boon") or [""])[0],
                                       cantrip_keys={rules.spell_key(_spell_map()[_norm(x)]["name"]) for x in parsed.get("cantrips", [])})
            opts = [o for o in opts if o["value"] not in parsed.get("invocations", [])]
            known = {_norm(_tail_name(x)) for x in _feature_lines(after, "Invocation")}

            def why(v) -> str:
                if _norm(v) in known:
                    return f"{v} is an invocation you already know"
                if any(_norm(i["name"]) == _norm(v) for i in progression.options()["invocations"]):
                    return f"{v} isn't available (needs a higher level, a different pact, a cantrip you lack, or it is picked as a new invocation)"
                return f"{v} is not an Eldritch Invocation"
            learn = _pick(kind, raw["learn"], {"count": 1, "options": opts}, explain=why)
            parsed[kind] = {"drop": drop[0], "learn": learn[0]}
            continue
        if kind in ("cantrips",):
            parsed[kind] = once(kind, _pick(kind, raw, spec, explain=_explain_spell(after, cls, 0, True)))
        elif kind == "spells":
            parsed[kind] = once(kind, _pick(kind, raw, spec, explain=_explain_spell(after, cls, maxlv, False)))
        elif kind == "magical_secrets":
            parsed[kind] = once(kind, _pick(kind, raw, spec, explain=_explain_spell(after, cls, maxlv, False, any_class=True)))
        elif kind == "mystic_arcanum":
            parsed[kind] = once(kind, _pick(kind, raw, spec, explain=_explain_spell(after, cls, 9, False, lv=spec["spell_level"])))
        elif kind == "invocations":
            opts = _invocation_options(after, level, pact=(parsed.get("pact_boon") or [""])[0],
                                       cantrip_keys={rules.spell_key(_spell_map()[_norm(x)]["name"]) for x in parsed.get("cantrips", [])})
            parsed[kind] = _pick(kind, raw, spec, options=opts,
                                 explain=lambda v: f"{v} isn't available (needs a higher level, a different pact or a cantrip you lack)"
                                 if any(_norm(i["name"]) == _norm(v) for i in progression.options()["invocations"]) else "")
        else:
            parsed[kind] = _pick(kind, raw, spec)
    return parsed


def _why_cantrip_drop(c: Character, v) -> str:
    s = _spell_map().get(_norm(v))
    if s is None:
        return f"{v} is not an SRD spell"
    if _norm(s["name"]) not in {_norm(x["name"]) for x in _sheet_spells(c)}:
        return f"{s['name']} isn't a cantrip you know"
    if s["level"] != 0:
        return f"{s['name']} isn't a cantrip"
    if "warlock" not in s["classes"]:
        return f"{s['name']} isn't a warlock cantrip"
    return f"{s['name']} can't be replaced: one of your invocations needs it"


SPELL_KINDS = ("cantrips", "spells", "swap", "cantrip_swap", "magical_secrets", "mystic_arcanum")


def _apply_picks(after: Character, parsed: dict, spells: bool) -> list[str]:
    """Write validated choices onto the sheet: the non-spell ones when `spells` is False (before the derived
    values are refreshed, since a fighting style changes them), the spell ones after (their attack rows are
    written with the final numbers). Returns the lines for the summary."""
    got: list[str] = []
    for kind in ORDER:
        if kind not in parsed or (kind in SPELL_KINDS) != spells:
            continue
        val = parsed[kind]
        if kind in ("cantrips", "spells", "magical_secrets", "mystic_arcanum"):
            note = {"magical_secrets": ", magical secrets", "mystic_arcanum": ", mystic arcanum"}.get(kind, "")
            if kind == "spells" and _cls(after) == "wizard":
                note = ", in spellbook"
            for sid in val:
                s = _add_spell(after, sid, note)
                got.append(f"{s['name']} ({_spell_label(s)}): {s['summary']}")
        elif kind == "swap":
            after.spells = [x for x in after.spells if rules.spell_key(re.split(r"\s*[(:]", x, maxsplit=1)[0]) != val["drop"]]
            after.attacks = [a for a in after.attacks if rules.spell_key(a.name) != val["drop"]]
            s = _add_spell(after, val["learn"])
            got.append(f"{s['name']} ({_spell_label(s)}) replaces {val['drop']}: {s['summary']}")
        elif kind == "cantrip_swap":
            after.spells = [x for x in after.spells if rules.spell_key(re.split(r"\s*[(:]", x, maxsplit=1)[0]) != val["drop"]]
            after.attacks = [a for a in after.attacks if rules.spell_key(a.name) != val["drop"]]
            s = _add_spell(after, val["learn"])
            got.append(f"{s['name']} (cantrip) replaces {val['drop']}: {s['summary']}")
        elif kind == "invocation_swap":
            after.features = [f for f in after.features
                              if not (progression.feature_name(f) == "Invocation" and _norm(_tail_name(f)) == _norm(val["drop"]))]
            line = _choice_line("invocations", val["learn"])
            _insert_choice_line(after, line)
            got.append(f"{line.rstrip('.')} (replaces {val['drop']})")
        elif kind == "expertise":
            after.skill_expertise += [s for s in val if s not in after.skill_expertise]
            got.append("Expertise: " + ", ".join(s.title() for s in val))
        elif kind == "bonus_skills":
            after.skill_proficiencies += [s for s in val if s not in after.skill_proficiencies]
            got.append("Proficiency: " + ", ".join(s.title() for s in val))
        else:
            for v in val:
                line = _choice_line(kind, v)
                _insert_choice_line(after, line)
                got.append(line)
    return got


def _kind_label(kind: str) -> str:
    return {"hp": "an HP roll instead of the average", "asi": "Ability Score Improvement"}.get(kind, LABELS.get(kind, kind))


def _check_level_free(c: Character) -> None:
    if c.level >= 20:
        raise LevelUpError("Already level 20")


def apply(c: Character, choices: dict | None = None, rng: random.Random | None = None, defer: bool = False) -> tuple[Character, list[str]]:
    """Level up. Validates every choice first (raising `LevelUpError`, changing nothing), then applies them all
    and returns (the new sheet, notes). `defer=True` is the DM's path: missing choices are left open."""
    c = _as_char(c)
    _check_level_free(c)
    choices = dict(choices or {})
    level = c.level + 1
    if not defer and choices.get("level") not in (None, ""):
        try:
            asked = int(choices["level"])
        except (TypeError, ValueError):
            raise LevelUpError("The level must be a number") from None
        if asked != level:
            raise LevelUpError(f"The sheet is at level {c.level} now, so the next level is {level}, not {asked}: "
                               "look over the new plan and confirm again")
    cls = _cls(c)
    before, after = _copy(c), _copy(c)

    asi_pts: dict[str, int] = {}
    if "asi" in choices and choices["asi"] not in (None, {}, []):
        if level not in progression.asi_levels(cls):
            raise LevelUpError(f"There is no Ability Score Improvement at level {level}")
        asi_pts = _parse_asi(after, choices["asi"])
    for a, n in asi_pts.items():
        after.abilities[a] = int(after.abilities.get(a, 10)) + n
    after.level = level
    specs = _specs(after, level)
    hp_mode = choices.get("hp") or DEFAULT_HP
    if str(hp_mode).lower() not in ("average", "roll"):
        raise LevelUpError('Hit points: choose "average" or "roll"')
    hp_mode = str(hp_mode).lower()
    lib_sub = None
    if "subclass" in choices and choices["subclass"] not in (None, ""):
        lib_sub = _subclass_pick(specs, choices["subclass"], cls, level)
    if lib_sub:   # a guidebook subclass is set first: the SRD subclass's own picks are not asked for
        after.subclass = lib_sub["value"]
        specs = _specs(after, level)
    # the DM's level-up leaves the subclass open while the library offers one for it (see the module docstring)
    hold = (defer and not lib_sub and not after.subclass and level >= progression.subclass_level(cls) > 0
            and (_subclass_open(after) or any(o.get("library") for o in specs.get("subclass", {}).get("options", []))))
    feat = None
    if choices.get("feat") not in (None, "", [], {}):
        if asi_pts:
            raise LevelUpError("Choose an Ability Score Improvement or a feat, not both")
        feat = _feat_choice(specs, choices["feat"], level)
    required = set() if defer else None
    parsed = _validate(after, level, specs, choices, required)
    if "asi" in specs and not asi_pts and not feat and not defer:
        raise LevelUpError("Ability Score Improvement: a choice is required (+2 to one ability or +1 to two)"
                           + (", or take a feat" if "feat" in specs else ""))

    # --- everything checked: apply ---
    if hp_mode == "roll":
        gain, how = _roll_hp(after, rng)
    else:
        gain, how = _hp_gain_average(after), "average"
    after.max_hp += gain
    if after.hp > 0:  # a dying or unconscious hero is not healed by a level
        after.hp += gain
    if lib_sub:   # a guidebook subclass: its name is recorded, its features are the DM's
        _record_library(after, lib_sub["library"])
    rec = progression.reconcile_features(after, fill_subclass=not hold)
    got = _apply_picks(after, parsed, spells=False)
    if feat:
        _record_library(after, feat["library"])
        got.append(f"Feat: {feat['label']} ({feat['source']}, DM adjudicates)")
    derived = refresh_derived(after, before)
    got += _apply_picks(after, parsed, spells=True)
    always = _sync_always_prepared(after)

    head = f"Level {level}! +{gain} max HP ({how})."
    lines = [head]
    if proficiency_bonus(level) != proficiency_bonus(c.level):
        lines.append(f"Proficiency bonus +{proficiency_bonus(c.level)} -> +{proficiency_bonus(level)}.")
    if asi_pts:
        parts = [f"{a.title()} {before.abilities[a]} -> {after.abilities[a]}" for a in asi_pts]
        lines.append("Ability Score Improvement: " + ", ".join(parts) + ".")
    if rec["subclass"]:
        lines.append(f"Subclass: {rec['subclass']}.")
    if lib_sub:
        lines.append(f"Subclass: {lib_sub['label']} ({lib_sub['source']}, DM adjudicates).")
    if rec["added"]:
        lines.append("New features: " + "; ".join(x.rstrip(".") for x in rec["added"]) + ".")
    if rec["replaced"]:
        lines.append("Changed features: " + "; ".join(x["new"].rstrip(".") for x in rec["replaced"]) + ".")
    if rec["removed"]:
        lines.append("Features no longer applying: " + "; ".join(progression.feature_name(x) for x in rec["removed"]) + ".")
    if got:
        lines.append("Chosen: " + "; ".join(x.rstrip(".") for x in got) + ".")
    if always:
        lines.append("Always prepared: " + ", ".join(always) + ".")
    lines += [d if d.endswith(".") else d + "." for d in derived]
    open_kinds = {k: v.get("count", 2) for k, v in specs.items()
                  if (v.get("required") or v.get("defer_open")) and k not in parsed and not (k == "asi" and (asi_pts or feat))}
    if hold and "subclass" in specs:
        open_kinds = {"subclass": 1, **open_kinds}
        lines.append("Subclass: not chosen yet (the SRD one or one from your guidebooks): use Finish level-up on the Character tab.")
    if defer:
        entry: dict = {"level": level, "hp_gain": gain, "open": dict(open_kinds)}
        if hp_mode == "average":
            entry["open"]["hp"] = True
        else:
            entry["hp_gain"] = gain
        if entry["open"]:
            after.pending_levelup = [*after.pending_levelup, entry]
            lines.append("Choices are waiting: " + ", ".join(_kind_label(k) for k in entry["open"]) + ": use Finish level-up on the Character tab.")
    return after, lines


# --- resolve ---------------------------------------------------------------------------------

def resolve(c: Character, choices: dict | None = None, rng: random.Random | None = None) -> tuple[Character, list[str]]:
    """Apply open choices of a level the DM already applied. Validates first and changes nothing on error."""
    c = _as_char(c)
    if not c.pending_levelup:
        raise LevelUpError("There are no level-up choices waiting")
    choices = dict(choices or {})
    want = choices.pop("level", None)
    idx = 0
    if want is not None:
        try:
            want_lv = int(want)
        except (TypeError, ValueError):
            raise LevelUpError(f"{want!r} is not a level number") from None
        idx = next((i for i, e in enumerate(c.pending_levelup) if e["level"] == want_lv), None)
        if idx is None:
            raise LevelUpError(f"Level {want} has no choices waiting")
    entry = dict(c.pending_levelup[idx])
    level = int(entry["level"])
    open_ = dict(entry.get("open", {}))
    for k in choices:
        if k not in open_ and k not in SPECIAL and not (k == "feat" and "asi" in open_):
            raise LevelUpError(f"{LABELS.get(k, k)} isn't open for level {level}")
    sub_raw = choices.pop("subclass", None)
    if sub_raw not in (None, "") and "subclass" not in open_:
        raise LevelUpError(f"The subclass was already set for level {level}")
    cls = _cls(c)
    before, after = _copy(c), _copy(c)
    asi_pts: dict[str, int] = {}
    if choices.get("asi") not in (None, {}, []):
        if "asi" not in open_:
            raise LevelUpError(f"Ability Score Improvement isn't open for level {level}")
        asi_pts = _parse_asi(after, choices["asi"])
    hp_mode = str(choices.get("hp") or "").lower()
    if hp_mode not in ("", "average", "roll"):
        raise LevelUpError('Hit points: choose "average" or "roll"')
    if hp_mode and "hp" not in open_:
        raise LevelUpError(f"Hit points were already settled for level {level}")
    for a, n in asi_pts.items():
        after.abilities[a] = int(after.abilities.get(a, 10)) + n
    specs = _specs(after, level)
    picked_sub, lib_sub = sub_raw not in (None, ""), None
    if picked_sub:   # the open subclass: the SRD one or a guidebook one (which has none of the SRD subclass's own picks)
        lib_sub = _subclass_pick(specs, sub_raw, cls, level)
        srd_only = {k for k, v in specs.items() if v.get("srd_subclass")}
        after.subclass = lib_sub["value"] if lib_sub else progression.subclass_for(cls)
        specs = _specs(after, level)
        if lib_sub:
            open_ = {k: v for k, v in open_.items() if k not in srd_only or k in specs}
    elif any(e["level"] < level and "subclass" in (e.get("open") or {}) for e in c.pending_levelup):
        if any(specs.get(k, {}).get("srd_subclass") for k in choices if k in specs):
            raise LevelUpError("Pick the subclass first: an earlier level is still waiting for it")
    feat = None
    if choices.get("feat") not in (None, "", [], {}):
        if asi_pts:
            raise LevelUpError("Choose an Ability Score Improvement or a feat, not both")
        feat = _feat_choice(specs, choices["feat"], level)
    specs = {k: v for k, v in specs.items() if k in open_ or k == "hp"}
    given = {k: v for k, v in choices.items() if k not in ("hp", "asi", "feat")}
    if not choices and open_ and all(k in SWAP_KINDS for k in open_):
        given = {k: KEEP for k in open_}  # nothing but optional swaps left: applying with nothing picked keeps them all
    kept = [k for k, v in given.items() if isinstance(v, str) and v.strip().lower() == KEEP]
    for k in kept:
        if k not in specs:
            raise LevelUpError(f"{LABELS.get(k, k)} isn't open for level {level}: it was already settled")
        if not specs[k].get("defer_open"):
            raise LevelUpError(f"{LABELS.get(k, k)} is not an optional choice: it can't be kept as it is")
        del given[k]
    parsed = _validate(after, level, specs, given, set())
    if not parsed and not asi_pts and not feat and not hp_mode and not kept and not picked_sub:
        raise LevelUpError("Nothing to apply: give at least one of the open choices")

    lines: list[str] = [f"Level {level} choices settled."]
    if hp_mode == "roll":
        applied = int(entry.get("hp_gain") or 0)
        # the level was taken with the CON modifier the sheet has now; a CON ASI in this same resolve is added
        # for every level (this one included) by refresh_derived, so the roll must not use the new modifier too
        gain, how = _roll_hp(before, rng)
        diff = gain - applied
        after.max_hp = max(1, after.max_hp + diff)
        after.hp = max(1, min(after.max_hp, after.hp + diff)) if after.hp > 0 else after.hp
        entry["hp_gain"] = gain
        lines.append(f"Level {level} HP: {how} instead of the average {applied} ({diff:+d} max HP).")
    if picked_sub:
        if lib_sub:
            _record_library(after, lib_sub["library"])
        rec = progression.reconcile_features(after)
        lines.append(f"Subclass: {lib_sub['label']} ({lib_sub['source']}, DM adjudicates)." if lib_sub
                     else f"Subclass: {after.subclass}.")
        if rec["added"]:
            lines.append("New features: " + "; ".join(x.rstrip(".") for x in rec["added"]) + ".")
    got = _apply_picks(after, parsed, spells=False)
    if feat:
        _record_library(after, feat["library"])
        got.append(f"Feat: {feat['label']} ({feat['source']}, DM adjudicates)")
    derived = refresh_derived(after, before)
    if hp_mode == "roll":
        entry["hp_gain"] = gain + _mod(after, "constitution") - _mod(before, "constitution")
    elif "hp" in open_ and entry.get("hp_gain") is not None:
        entry["hp_gain"] = int(entry["hp_gain"]) + _mod(after, "constitution") - _mod(before, "constitution")
    got += _apply_picks(after, parsed, spells=True)
    _sync_always_prepared(after)
    if asi_pts:
        lines.append("Ability Score Improvement: " + ", ".join(f"{a.title()} {before.abilities[a]} -> {after.abilities[a]}" for a in asi_pts) + ".")
    if got:
        lines.append("Chosen: " + "; ".join(x.rstrip(".") for x in got) + ".")
    lines += [d if d.endswith(".") else d + "." for d in derived]
    if kept:
        lines.append("Kept as they are: " + ", ".join(LABELS.get(k, k) for k in kept) + ".")
    for k in list(parsed) + kept + (["asi"] if asi_pts or feat else []) + (["hp"] if hp_mode else []) + (["subclass"] if picked_sub else []):
        open_.pop(k, None)
    entry["open"] = open_
    rest = [e for i, e in enumerate(after.pending_levelup) if i != idx]
    after.pending_levelup = rest if not open_ else [*rest[:idx], entry, *rest[idx:]]
    if open_:
        lines.append("Still waiting on the Character tab: " + ", ".join(_kind_label(k) for k in open_) + ".")
    return after, lines
