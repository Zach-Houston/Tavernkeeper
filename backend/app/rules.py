"""Deterministic 5e (SRD 5.1) resource rules: spell slots, limited-use features, rests, death saves
and the effect of conditions on d20 rolls. Pure functions on a Character, so none of this needs a model.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from functools import lru_cache

from . import dice
from .character import Character, Resource, SpellSlots, ability_mod, find_attack, fmt_mod
from .content import SRD_DIR

# --- SRD tables ----------------------------------------------------------------------------

# Spell slots per class level (index 0 = level 1): slots of each spell level 1st, 2nd, 3rd...
FULL_CASTER_SLOTS = [
    [2], [3], [4, 2], [4, 3], [4, 3, 2], [4, 3, 3], [4, 3, 3, 1], [4, 3, 3, 2], [4, 3, 3, 3, 1],
    [4, 3, 3, 3, 2], [4, 3, 3, 3, 2, 1], [4, 3, 3, 3, 2, 1], [4, 3, 3, 3, 2, 1, 1], [4, 3, 3, 3, 2, 1, 1],
    [4, 3, 3, 3, 2, 1, 1, 1], [4, 3, 3, 3, 2, 1, 1, 1], [4, 3, 3, 3, 2, 1, 1, 1, 1],
    [4, 3, 3, 3, 3, 1, 1, 1, 1], [4, 3, 3, 3, 3, 2, 1, 1, 1], [4, 3, 3, 3, 3, 2, 2, 1, 1],
]
HALF_CASTER_SLOTS = [
    [], [2], [3], [3], [4, 2], [4, 2], [4, 3], [4, 3], [4, 3, 2], [4, 3, 2], [4, 3, 3], [4, 3, 3],
    [4, 3, 3, 1], [4, 3, 3, 1], [4, 3, 3, 2], [4, 3, 3, 2], [4, 3, 3, 3, 1], [4, 3, 3, 3, 1],
    [4, 3, 3, 3, 2], [4, 3, 3, 3, 2],
]
# Warlock Pact Magic per level: (slot count, slot level)
PACT_SLOTS = [
    (1, 1), (2, 1), (2, 2), (2, 2), (2, 3), (2, 3), (2, 4), (2, 4), (2, 5), (2, 5),
    (3, 5), (3, 5), (3, 5), (3, 5), (3, 5), (3, 5), (4, 5), (4, 5), (4, 5), (4, 5),
]
FULL_CASTERS = ("bard", "cleric", "druid", "sorcerer", "wizard")
HALF_CASTERS = ("paladin", "ranger")
UNLIMITED = 99  # a Barbarian's Rage at level 20

ORDINALS = {1: "1st", 2: "2nd", 3: "3rd"}


def ordinal(n: int) -> str:
    return ORDINALS.get(n, f"{n}th")


def _cha_mod(c: Character) -> int:
    return ability_mod(int(c.abilities.get("charisma", 10)))


SPELL_ABILITY = {"bard": "charisma", "cleric": "wisdom", "druid": "wisdom", "paladin": "charisma", "ranger": "wisdom",
                 "sorcerer": "charisma", "warlock": "charisma", "wizard": "intelligence"}


def spellcasting_mod(c: Character) -> int:
    """The class's spellcasting ability modifier (0 for a class that doesn't cast)."""
    ability = SPELL_ABILITY.get(c.char_class.strip().lower())
    return ability_mod(int(c.abilities.get(ability, 10))) if ability else 0


def follows_srd_subclass(c: Character) -> bool:
    """False when the sheet names a subclass other than the class's SRD one (a hand-written "The Archfey");
    a sheet with no subclass yet is taken to follow the SRD."""
    from . import progression  # local: keeps this module's imports light

    sub = (c.subclass or progression.infer_subclass(c.char_class, c.features)).strip().lower()
    srd = progression.subclass_for(c.char_class).strip().lower()
    return not sub or not srd or sub == srd


def class_resources(c: Character) -> list[dict]:
    """The limited-use features this class has at this level: dicts of name, max, recharge, pool."""
    cls, lvl = c.char_class.strip().lower(), c.level
    out: list[dict] = []
    srd_sub = follows_srd_subclass(c)  # subclass features only for the SRD subclass

    def add(name: str, mx: int, recharge: str, pool: bool = False, heal: str = "") -> None:
        # `heal`: what the feature restores when used on oneself: a dice expression, or "points" for a pool
        out.append({"name": name, "max": mx, "recharge": recharge, "pool": pool, "heal": heal})

    if cls == "barbarian":
        mx = 2 if lvl < 3 else 3 if lvl < 6 else 4 if lvl < 12 else 5 if lvl < 17 else 6 if lvl < 20 else UNLIMITED
        add("Rage", mx, "long")
    elif cls == "bard":
        add("Bardic Inspiration", max(1, _cha_mod(c)), "short" if lvl >= 5 else "long")
    elif cls == "cleric" and lvl >= 2:
        add("Channel Divinity", 1 if lvl < 6 else 2 if lvl < 18 else 3, "short")
        if lvl >= 10:
            add("Divine Intervention", 1, "long")  # once per 7 days in the SRD; the nearest recharge we track
    elif cls == "druid" and lvl >= 2:
        add("Wild Shape", UNLIMITED if lvl >= 20 else 2, "short")
        if srd_sub:
            add("Natural Recovery", 1, "long")  # Circle of the Land, the SRD circle (level 2)
    elif cls == "fighter":
        add("Second Wind", 1, "short", heal=f"1d10+{lvl}")
        if lvl >= 2:
            add("Action Surge", 2 if lvl >= 17 else 1, "short")
        if lvl >= 9:
            add("Indomitable", 3 if lvl >= 17 else 2 if lvl >= 13 else 1, "long")
    elif cls == "monk" and lvl >= 2:
        add("Ki", lvl, "short")
    elif cls == "paladin":
        add("Divine Sense", 1 + max(0, _cha_mod(c)), "long")
        add("Lay on Hands", 5 * lvl, "long", pool=True, heal="points")
        if lvl >= 3:
            add("Channel Divinity", 1, "short")
        if lvl >= 14:
            add("Cleansing Touch", max(1, _cha_mod(c)), "long")
    elif cls == "sorcerer" and lvl >= 2:
        add("Sorcery Points", lvl, "long")
    elif cls == "wizard":
        add("Arcane Recovery", 1, "long")
        if lvl >= 20:
            add("Signature Spells", 2, "short")
    elif cls == "warlock":
        for at, spell_level in sorted(((11, 6), (13, 7), (15, 8), (17, 9))):
            if lvl >= at:
                add(f"Mystic Arcanum ({ordinal(spell_level)} level)", 1, "long")
        if lvl >= 6 and srd_sub:
            add("Dark One's Own Luck", 1, "short")  # The Fiend, the SRD patron
        if lvl >= 14 and srd_sub:
            add("Hurl Through Hell", 1, "long")
        if lvl >= 20:
            add("Eldritch Master", 1, "long")
    elif cls == "rogue" and lvl >= 20:
        add("Stroke of Luck", 1, "short")
    return out


def attacks_per_action(c: Character) -> int:
    """How many attacks the Attack action gives (SRD 5.1 Extra Attack): fighters two at level 5, three at 11
    and four at 20; barbarians, monks, paladins and rangers two at level 5. A sheet that lists an Extra Attack
    feature (a subclass that grants it) gets at least two."""
    cls, lvl = c.char_class.strip().lower(), c.level
    if cls == "fighter":
        n = 4 if lvl >= 20 else 3 if lvl >= 11 else 2 if lvl >= 5 else 1
    elif cls in ("barbarian", "monk", "paladin", "ranger"):
        n = 2 if lvl >= 5 else 1
    else:
        n = 1
    if n == 1 and any(f.strip().lower().startswith("extra attack") for f in c.features):
        n = 2
    return n


def martial_die(level: int) -> str:
    """The Martial Arts die (SRD 5.1): d4 at levels 1-4, d6 at 5-10, d8 at 11-16, d10 at 17-20."""
    return "1d4" if level < 5 else "1d6" if level < 11 else "1d8" if level < 17 else "1d10"


# Monk weapons: shortswords and simple melee weapons without the two-handed or heavy property.
MONK_WEAPONS = ("shortsword", "club", "dagger", "handaxe", "javelin", "mace", "quarterstaff", "spear")


def is_unarmed_weapon(name: str) -> bool:
    key = name.strip().lower()
    return "unarmed" in key or key in ("fist", "fists", "punch", "kick", "headbutt", "")


def is_monk_weapon(c: Character, weapon: str) -> bool:
    """True when `weapon` (as the referee names it) is an unarmed strike or a monk weapon (not a spell attack)."""
    if not weapon.strip():
        return False  # no weapon named is no weapon to match (is_unarmed_weapon("") is true for the sheet's own use)
    if is_unarmed_weapon(weapon):
        return True
    key = weapon.strip().lower()
    row = find_attack(c, weapon)
    if row is not None and (key in row.name.lower() or row.name.lower() in key):
        if "spell attack" in row.notes.lower():
            return False
        key = row.name.lower()
    return any(re.search(rf"\b{w}s?\b", key) for w in MONK_WEAPONS)


def sync_martial_die(c: Character) -> None:
    """Put the Martial Arts die of the monk's level on the sheet's unarmed strike row, keeping its modifier."""
    for a in c.attacks:
        m = re.fullmatch(r"\s*\d+d\d+(\s*[+-]\s*\d+)?\s*", a.damage)
        if "unarmed" in a.name.lower() and m:
            a.damage = martial_die(c.level) + (m.group(1) or "").replace(" ", "")


def has_reckless_attack(c: Character) -> bool:
    return (c.char_class.strip().lower() == "barbarian" and c.level >= 2) or any(
        f.strip().lower().startswith("reckless attack") for f in c.features)


def reckless_applies(c: Character, weapon: str) -> bool:
    """Reckless Attack gives advantage on melee weapon attack rolls using Strength: not on a bow or a
    finesse weapon the hero swings with Dexterity."""
    attack = find_attack(c, weapon)  # the same sheet attack the app will roll
    if attack is None:  # no sheet attack: the app rolls an unarmed strike, a melee Strength attack
        return True
    notes = attack.notes.lower()
    if "ammunition" in notes or ("ranged" in notes and "melee" not in notes):
        return False
    strength, dexterity = int(c.abilities.get("strength", 10)), int(c.abilities.get("dexterity", 10))
    return not ("finesse" in notes and dexterity > strength)


# Monk Ki options that cost 1 ki point (SRD 5.1).
KI_OPTIONS = {
    "flurry of blows": "Flurry of Blows",
    "patient defense": "Patient Defense",
    "step of the wind": "Step of the Wind",
}


def ki_option(name: str) -> str:
    """The canonical Ki option a declared feature names, or ''."""
    return KI_OPTIONS.get(re.sub(r"\s+", " ", name.strip().lower()), "")


def class_slots(c: Character) -> tuple[list[tuple[int, int]], bool]:
    """([(slot level, count)], is_pact_magic) for this class and level."""
    cls, idx = c.char_class.strip().lower(), min(20, max(1, c.level)) - 1
    if cls in FULL_CASTERS:
        table = FULL_CASTER_SLOTS[idx]
    elif cls in HALF_CASTERS:
        table = HALF_CASTER_SLOTS[idx]
    elif cls == "warlock":
        count, level = PACT_SLOTS[idx]
        return [(level, count)], True
    else:
        return [], False
    return [(i + 1, n) for i, n in enumerate(table) if n], False


def ensure_resources(c: Character) -> None:
    """Fill in slots and class resources the sheet doesn't have yet (sheets from older versions, the
    sample fighter, generated campaigns). Never overwrites what's there; runs once per sheet."""
    slots, pact = class_slots(c)
    if not c.spell_slots and slots:
        c.spell_slots = [SpellSlots(level=lv, max=n, remaining=n) for lv, n in slots]
        c.pact_magic = pact
    have = {r.name.lower() for r in c.resources}
    for r in class_resources(c):
        if r["name"].lower() not in have:
            c.resources.append(Resource(name=r["name"], max=r["max"], remaining=r["max"],
                                        recharge=r["recharge"], pool=r["pool"]))
    c.rules_init = True


def class_resource_names() -> set[str]:
    """Lower-cased names of every limited-use resource any class can have at any level (what `class_resources`
    can produce). Used to tell class resources from ones a player added by hand: a resource whose name is
    on this list is a class's own, any other name is the player's and is never removed automatically."""
    from . import builder

    probe = Character()
    names: set[str] = set()
    for cls in builder.classes():
        for lvl in range(1, 21):
            names |= {r["name"].lower() for r in class_resources(probe.model_copy(update={"char_class": cls, "level": lvl}))}
    return names


def drop_stale_resources(c: Character) -> list[str]:
    """After a hand-edited class or level: remove the class resources the sheet's class no longer has at its
    level (Rage on a wizard, Action Surge below level 2). Resources with names no class uses stay."""
    wanted = {r["name"].lower() for r in class_resources(c)}
    ours = class_resource_names()
    gone = [r.name for r in c.resources if r.name.lower() in ours and r.name.lower() not in wanted]
    if gone:
        c.resources = [r for r in c.resources if r.name not in gone]
    return gone


def sync_level(c: Character) -> list[str]:
    """After a level-up: raise the maxima to the new level's. New slots and uses arrive full."""
    notes: list[str] = []
    m = re.fullmatch(r"\s*(\d+)d(\d+)\s*", c.hit_dice)
    if m and int(m.group(1)) != c.level:  # one hit die per level (keep the die size)
        c.hit_dice = f"{c.level}d{m.group(2)}"
        c.hit_dice_spent = min(c.hit_dice_spent, c.level)
    slots, pact = class_slots(c)
    if slots:
        c.pact_magic = pact
        old = {s.level: s for s in c.spell_slots}
        new: list[SpellSlots] = []
        for lv, n in slots:
            prev = old.get(lv)
            if prev is None:
                new.append(SpellSlots(level=lv, max=n, remaining=n))
                notes.append(f"{n} {ordinal(lv)}-level slot{'s' if n != 1 else ''}")
            else:
                new.append(SpellSlots(level=lv, max=n, remaining=min(n, prev.remaining + max(0, n - prev.max))))
        c.spell_slots = new
    by_name = {r.name.lower(): r for r in c.resources}
    for want in class_resources(c):
        have = by_name.get(want["name"].lower())
        if have is None:
            c.resources.append(Resource(name=want["name"], max=want["max"], remaining=want["max"],
                                        recharge=want["recharge"], pool=want["pool"]))
            notes.append(want["name"])
            continue
        gained = max(0, want["max"] - have.max)
        have.max, have.recharge = want["max"], want["recharge"]
        have.remaining = min(have.max, have.remaining + gained)
    c.rules_init = True
    return notes


# --- hit dice ------------------------------------------------------------------------------

def hit_dice_parts(c: Character) -> tuple[int, int]:
    """(number of hit dice, sides) from a string like '3d10'."""
    m = re.fullmatch(r"\s*(\d+)d(\d+)\s*", c.hit_dice)
    return (int(m.group(1)), int(m.group(2))) if m else (c.level, 8)


def hit_dice_remaining(c: Character) -> int:
    return max(0, hit_dice_parts(c)[0] - c.hit_dice_spent)


# --- summary for the DM ----------------------------------------------------------------------

def _res_text(r: Resource) -> str:
    mx = "unlimited" if r.max >= UNLIMITED else str(r.max)
    left = "unlimited" if r.max >= UNLIMITED else str(r.remaining)
    body = f"{r.name} {left}" if r.max >= UNLIMITED else f"{r.name} {left}/{mx}"
    return body + (" points" if r.pool else "") + f" ({r.recharge} rest)"


def summary_lines(c: Character) -> list[str]:
    parts: list[str] = []
    if c.spell_slots:
        label = "Pact slots" if c.pact_magic else "Spell slots"
        parts.append(f"{label}: " + " ".join(f"{ordinal(s.level)} {s.remaining}/{s.max}" for s in c.spell_slots))
    parts += [_res_text(r) for r in c.resources]
    if c.concentration:
        parts.append(f"Concentrating on {c.concentration}")
    total, sides = hit_dice_parts(c)
    parts.append(f"Hit dice {hit_dice_remaining(c)}/{total} d{sides}")
    if c.exhaustion:
        parts.append(f"Exhaustion {c.exhaustion}")
    lines = [" | ".join(parts)]
    if c.dead:
        lines.append("STATUS: DEAD")
    elif c.hp == 0:
        if c.stable:
            lines.append("STATUS: 0 HP, stable (unconscious, no longer dying)")
        else:
            ds = c.death_saves
            lines.append(f"STATUS: 0 HP and dying. Death saves: {ds.successes} success(es), {ds.failures} failure(s). "
                         "The app runs the death saves; don't narrate them.")
    return lines


# --- spells ----------------------------------------------------------------------------------

@lru_cache
def srd_spells() -> dict[str, dict]:
    data = json.loads((SRD_DIR / "spells.json").read_text(encoding="utf-8"))
    return {spell_key(s["name"]): s for s in data}


def names_a_spell(name: str) -> bool:
    """True when `name` is an SRD spell (a "weapon" like Fire Bolt is a spell attack)."""
    return bool(name.strip()) and spell_key(name) in srd_spells()


def spell_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


@dataclass
class SheetSpell:
    name: str
    level: int
    concentration: bool = False
    ritual: bool = False
    racial: bool = False
    arcanum: bool = False


_LEVEL_RE = re.compile(r"\(\s*(?:[^)]*?\b)?(cantrip|level\s*(\d))", re.IGNORECASE)


def sheet_spells(c: Character) -> list[SheetSpell]:
    out = []
    for line in c.spells:
        name = re.split(r"\s*[(:]", line, maxsplit=1)[0].strip()
        if not name:
            continue
        srd = srd_spells().get(spell_key(name), {})
        m = _LEVEL_RE.search(line)
        if m:
            level = 0 if m.group(1).lower() == "cantrip" else int(m.group(2))
        else:
            level = int(srd.get("level", 1))
        out.append(SheetSpell(
            name=name, level=level,
            concentration=bool(srd.get("concentration")) or "concentration" in line.lower(),
            ritual=bool(srd.get("ritual")), racial="racial" in line.lower(),
            arcanum="mystic arcanum" in line.lower()))
    return out


def find_sheet_spell(c: Character, name: str) -> SheetSpell | None:
    key = spell_key(name)
    if not key:
        return None
    spells = sheet_spells(c)
    for s in spells:
        if spell_key(s.name) == key:
            return s
    if len(key) >= 4:
        close = [s for s in spells if key in spell_key(s.name) or spell_key(s.name) in key]
        if len(close) == 1:
            return close[0]
    return None


def spell_heal_expression(c: Character, spell_name: str, slot_level: int) -> str | None:
    """The dice for a healing spell cast at `slot_level` (Cure Wounds 1d8 + the spellcasting modifier,
    +1d8 per slot level above 1st), from the spell's "heal" entry in the SRD data; None if it doesn't heal."""
    heal = srd_spells().get(spell_key(spell_name), {}).get("heal")
    if not heal:
        return None
    m = re.fullmatch(r"(\d+)d(\d+)", heal["dice"])
    if not m:
        return None
    base = int(srd_spells()[spell_key(spell_name)]["level"])
    extra = max(0, slot_level - base) if slot_level else 0
    count = int(m.group(1)) + extra * int(heal.get("per_level", 0))
    return dice.with_modifier(f"{count}d{m.group(2)}", spellcasting_mod(c) if heal.get("modifier") == "spellcasting" else 0)


def feature_heal(c: Character, resource_name: str) -> str:
    """What a limited-use feature restores to the hero who uses it: a dice expression (Second Wind is
    1d10 + fighter level), "points" for a pool such as Lay on Hands (the points spent), or ""."""
    want = re.sub(r"[^a-z0-9]", "", resource_name.lower())
    for r in class_resources(c):
        if re.sub(r"[^a-z0-9]", "", r["name"].lower()) == want:
            return r.get("heal", "")
    return ""


# --- resources -------------------------------------------------------------------------------

def find_resource(c: Character, name: str) -> Resource | None:
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    if not key:
        return None
    for r in c.resources:
        if re.sub(r"[^a-z0-9]", "", r.name.lower()) == key:
            return r
    close = [r for r in c.resources if key in re.sub(r"[^a-z0-9]", "", r.name.lower())]
    return close[0] if len(close) == 1 else None


# --- rests -----------------------------------------------------------------------------------

def short_rest(c: Character) -> list[str]:
    """Features that recharge on a short rest refill, pact slots refill, concentration ends."""
    notes = []
    for r in c.resources:
        if r.recharge == "short" and r.remaining < r.max:
            r.remaining = r.max
            notes.append(r.name)
    if c.pact_magic:
        for s in c.spell_slots:
            if s.remaining < s.max:
                s.remaining = s.max
                notes.append(f"{ordinal(s.level)}-level pact slots")
    ended = end_concentration(c)
    if ended:
        notes.append(f"concentration on {ended} ended")
    return notes


def arcane_recovery_budget(c: Character) -> int:
    """Wizard Arcane Recovery: combined slot levels you can recover, half your wizard level rounded up."""
    return (max(1, c.level) + 1) // 2


def arcane_recovery(c: Character, levels: list[int]) -> tuple[bool, str]:
    """Wizard Arcane Recovery (SRD 5.1): once per day, when finishing a short rest, recover expended
    spell slots whose combined level is at most half the wizard level rounded up, none 6th level or
    higher. `levels` lists the slot levels to recover (one entry per slot). Changes nothing unless ok."""
    if c.char_class.strip().lower() != "wizard":
        return False, "Only a wizard has Arcane Recovery"
    res = find_resource(c, "Arcane Recovery")
    if res is None or res.remaining < 1:
        return False, "Arcane Recovery is already used (it comes back after a long rest)"
    if c.pact_magic:
        return False, "Arcane Recovery doesn't restore pact magic slots"
    picked = [int(n) for n in levels]
    if not picked:
        return False, "Choose which spell slots to recover"
    if any(n < 1 or n > 5 for n in picked):
        return False, "Arcane Recovery can't restore slots of 6th level or higher"
    budget = arcane_recovery_budget(c)
    if sum(picked) > budget:
        return False, f"Those slots add up to level {sum(picked)}; Arcane Recovery allows at most {budget}"
    by_level = {s.level: s for s in c.spell_slots}
    for lv in sorted(set(picked)):
        slot = by_level.get(lv)
        want = picked.count(lv)
        if slot is None or slot.max - slot.remaining < want:
            return False, f"Not enough expended {ordinal(lv)}-level slots to recover {want}"
    for lv in picked:
        by_level[lv].remaining += 1
    res.remaining -= 1
    parts = [f"{picked.count(lv)} {ordinal(lv)}-level" for lv in sorted(set(picked))]
    return True, "Arcane Recovery: recovered " + ", ".join(parts) + f" slot{'s' if len(picked) != 1 else ''}"


def long_rest(c: Character) -> list[str]:
    """Full HP, half the hit dice back, all slots and features, death saves and concentration reset."""
    notes = []
    if c.hp < c.max_hp:
        notes.append(f"HP {c.hp} -> {c.max_hp}")
    c.hp, c.temp_hp = c.max_hp, 0
    total, _ = hit_dice_parts(c)
    regain = min(c.hit_dice_spent, max(1, total // 2))
    if regain:
        c.hit_dice_spent -= regain
        notes.append(f"{regain} hit dice back")
    refilled = [r.name for r in c.resources if r.remaining < r.max]
    for r in c.resources:
        r.remaining = r.max
    if any(s.remaining < s.max for s in c.spell_slots):
        notes.append("spell slots restored")
    for s in c.spell_slots:
        s.remaining = s.max
    if refilled:
        notes.append(", ".join(refilled) + " restored")
    c.death_saves.successes = c.death_saves.failures = 0
    c.stable = False
    if "Unconscious" in c.conditions:
        c.conditions.remove("Unconscious")
    ended = end_concentration(c)
    if ended:
        notes.append(f"concentration on {ended} ended")
    if c.exhaustion:
        c.exhaustion -= 1
        notes.append(f"exhaustion now {c.exhaustion}")
    return notes


def spend_hit_die(c: Character, rng: random.Random | None = None) -> tuple[bool, str, int]:
    """Roll one hit die plus the CON modifier (minimum 0) and heal. Returns (ok, text, healed)."""
    if c.dead:
        return False, "Can't spend a hit die: dead", 0
    if hit_dice_remaining(c) <= 0:
        return False, "No hit dice left to spend", 0
    if c.hp <= 0:
        return False, "Can't spend a hit die while at 0 HP", 0
    if c.hp >= c.max_hp:
        return False, "Already at full HP", 0
    _, sides = hit_dice_parts(c)
    con = ability_mod(int(c.abilities.get("constitution", 10)))
    r = dice.roll(dice.with_modifier(f"1d{sides}", con), rng)
    healed = min(c.max_hp - c.hp, max(0, r.total))
    c.hp += healed
    c.hit_dice_spent += 1
    return True, f"Spent a hit die: d{sides}{fmt_mod(con)} = {max(0, r.total)} [{r.breakdown()}], +{healed} HP", healed


# --- concentration, damage and death --------------------------------------------------------

def end_concentration(c: Character) -> str:
    ended, c.concentration = c.concentration, ""
    return ended


def concentration_dc(damage: int) -> int:
    return max(10, damage // 2)


def go_unconscious(c: Character) -> None:
    c.hp = 0
    c.death_saves.successes = c.death_saves.failures = 0
    c.stable = False
    if "Unconscious" not in c.conditions:
        c.conditions.append("Unconscious")


def die(c: Character) -> None:
    c.hp = 0
    c.dead = True
    c.stable = False
    c.concentration = ""
    if "Unconscious" not in c.conditions:
        c.conditions.append("Unconscious")


def regain_consciousness(c: Character) -> None:
    c.death_saves.successes = c.death_saves.failures = 0
    c.stable = False
    if "Unconscious" in c.conditions:
        c.conditions.remove("Unconscious")


def add_death_failures(c: Character, n: int) -> bool:
    """Record failed death saves; returns True if that killed the character."""
    c.death_saves.failures = min(3, c.death_saves.failures + n)
    if c.death_saves.failures >= 3:
        die(c)
        return True
    return False


INCAPACITATING = ("incapacitated", "paralyzed", "stunned", "petrified", "unconscious")


def cannot_act(c: Character) -> str:
    """Why the hero can't take actions or reactions right now ("" if they can)."""
    if c.dead:
        return "dead"
    if c.hp <= 0:
        return "unconscious at 0 HP"
    for cond in c.conditions:
        if cond.strip().lower() in INCAPACITATING:
            return cond.strip().lower()
    return ""


def is_dying(c: Character) -> bool:
    return c.hp <= 0 and not c.stable and not c.dead


def death_save_note(c: Character) -> str:
    ds = c.death_saves
    return (f"{ds.successes} success{'es' if ds.successes != 1 else ''}, "
            f"{ds.failures} failure{'s' if ds.failures != 1 else ''}")


def apply_death_save(c: Character, natural: int, total: int) -> tuple[str, str]:
    """Update the sheet for a death saving throw. Returns (outcome, text); the outcome is one of
    pending, stable, dead, revived or none (the hero wasn't dying)."""
    if not is_dying(c):
        return "none", "Not dying, so the death save changes nothing"
    if natural == 20:
        c.hp = 1
        regain_consciousness(c)
        return "revived", "Natural 20: regains 1 hit point and is conscious again"
    if natural == 1:
        died = add_death_failures(c, 2)
        text = "Natural 1: two failures"
    elif total >= 10:
        c.death_saves.successes += 1
        died, text = False, "Success"
    else:
        died = add_death_failures(c, 1)
        text = "Failure"
    if died:
        return "dead", f"{text}. Three failures: dead"
    if c.death_saves.successes >= 3:
        c.death_saves.successes = c.death_saves.failures = 0
        c.stable = True
        return "stable", f"{text}. Three successes: stable at 0 HP"
    return "pending", f"{text} ({death_save_note(c)})"


# --- conditions and roll modes --------------------------------------------------------------

@dataclass
class RollEffects:
    advantage: list[str] = field(default_factory=list)
    disadvantage: list[str] = field(default_factory=list)
    auto_fail: str = ""

    def mode(self) -> str:
        """Any number of advantage sources and any number of disadvantage sources cancel out."""
        if self.advantage and self.disadvantage:
            return "normal"
        return "advantage" if self.advantage else "disadvantage" if self.disadvantage else "normal"

    def notes(self) -> str:
        parts = []
        if self.advantage:
            parts.append("advantage from " + ", ".join(self.advantage))
        if self.disadvantage:
            parts.append("disadvantage from " + ", ".join(self.disadvantage))
        if self.advantage and self.disadvantage:
            parts.append("they cancel out")
        if self.auto_fail:
            parts.append(self.auto_fail)
        return "; ".join(parts)


AUTO_FAIL_STR_DEX = ("paralyzed", "stunned", "petrified", "unconscious")


def roll_effects(c: Character, kind: str, ability: str | None = None, request_mode: str = "normal") -> RollEffects:
    """What the hero's conditions (and the request's own advantage or disadvantage) do to a d20 roll.
    `kind` is check, attack or save; `ability` matters for saves."""
    have = {x.strip().lower() for x in c.conditions}
    fx = RollEffects()
    if request_mode in ("advantage", "both"):
        fx.advantage.append("the request")
    if request_mode in ("disadvantage", "both"):
        fx.disadvantage.append("the request")

    def dis(cond: str, what: str) -> None:
        if cond in have:
            fx.disadvantage.append(f"{cond.title()} ({what})")

    if kind == "attack":
        for cond in ("poisoned", "blinded", "prone", "restrained", "frightened"):
            dis(cond, "attack rolls")
        if "invisible" in have:
            fx.advantage.append("Invisible (attack rolls)")
    elif kind == "check":
        dis("poisoned", "ability checks")
        dis("frightened", "ability checks")
    elif kind == "save":
        if ability == "dexterity":
            dis("restrained", "Dexterity saves")
        if ability in ("strength", "dexterity"):
            for cond in AUTO_FAIL_STR_DEX:
                if cond in have:
                    fx.auto_fail = f"{cond.title()}: automatically fails Strength and Dexterity saves"
                    break
    if c.exhaustion >= 1 and kind == "check":
        fx.disadvantage.append(f"Exhaustion {c.exhaustion} (ability checks)")
    if c.exhaustion >= 3 and kind in ("attack", "save"):
        fx.disadvantage.append(f"Exhaustion {c.exhaustion} ({'attack rolls' if kind == 'attack' else 'saving throws'})")
    return fx
