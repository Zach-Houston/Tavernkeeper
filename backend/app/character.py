"""5e player character model and modifier math."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, computed_field, model_validator

ABILITIES = ["strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"]

SKILLS = {
    "acrobatics": "dexterity",
    "animal handling": "wisdom",
    "arcana": "intelligence",
    "athletics": "strength",
    "deception": "charisma",
    "history": "intelligence",
    "insight": "wisdom",
    "intimidation": "charisma",
    "investigation": "intelligence",
    "medicine": "wisdom",
    "nature": "intelligence",
    "perception": "wisdom",
    "performance": "charisma",
    "persuasion": "charisma",
    "religion": "intelligence",
    "sleight of hand": "dexterity",
    "stealth": "dexterity",
    "survival": "wisdom",
}


class Attack(BaseModel):
    name: str
    to_hit: int = 0
    damage: str = "1d4"
    damage_type: str = ""
    notes: str = ""


class SpellSlots(BaseModel):
    level: int = Field(1, ge=1, le=9)
    max: int = Field(0, ge=0)
    remaining: int = Field(0, ge=0)


class Resource(BaseModel):
    """A limited-use feature (Rage, Second Wind, Lay on Hands...). A pool counts points, not uses."""
    name: str
    max: int = Field(1, ge=0)
    remaining: int = Field(1, ge=0)
    recharge: Literal["short", "long"] = "long"
    pool: bool = False


class DeathSaves(BaseModel):
    successes: int = Field(0, ge=0, le=3)
    failures: int = Field(0, ge=0, le=3)


class LibraryOption(BaseModel):
    """An option from the player's own guidebook (see guidebook.py): kept with its source, never with the book's
    text. The app applies none of its rules, so `dm_adjudicates` is true and the DM rules on it."""
    kind: Literal["race", "subclass", "spell", "feat"]
    name: str
    char_class: str = Field("", alias="class")   # a subclass's class
    level: int | None = None                      # a spell's level
    book_id: int | None = None
    book: str = ""
    source: str = ""                              # the book's initials
    page: int | None = None
    dm_adjudicates: bool = True

    model_config = {"populate_by_name": True}


def _pending_ok(entry) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("open", {}), dict):
        return False
    try:
        return 1 <= int(entry.get("level")) <= 20
    except (TypeError, ValueError):
        return False


class Character(BaseModel):
    name: str = "Adventurer"
    race: str = "Human"
    char_class: str = Field("Fighter", alias="class")
    level: int = Field(1, ge=1, le=20)
    subclass: str = ""  # the SRD subclass ("Life Domain"); inferred from the feature line for older sheets
    xp: int = 0
    background: str = ""
    alignment: str = ""
    abilities: dict[str, int] = Field(
        default_factory=lambda: {
            "strength": 15, "dexterity": 14, "constitution": 13,
            "intelligence": 10, "wisdom": 12, "charisma": 8,
        }
    )
    max_hp: int = 10
    hp: int = 10
    temp_hp: int = 0
    ac: int = 10
    speed: int = 30
    hit_dice: str = "1d10"
    skill_proficiencies: list[str] = Field(default_factory=list)
    skill_expertise: list[str] = Field(default_factory=list)
    save_proficiencies: list[str] = Field(default_factory=list)
    attacks: list[Attack] = Field(default_factory=list)
    features: list[str] = Field(default_factory=list)
    spells: list[str] = Field(default_factory=list)
    inventory: list[str] = Field(default_factory=list)
    gold: float = 0
    languages: list[str] = Field(default_factory=lambda: ["Common"])
    conditions: list[str] = Field(default_factory=list)
    backstory: str = ""
    # Rules state (SRD 5.1). All defaulted so sheets saved by older versions still load.
    spell_slots: list[SpellSlots] = Field(default_factory=list)
    pact_magic: bool = False  # warlock: slots come back on a short rest
    resources: list[Resource] = Field(default_factory=list)
    concentration: str = ""  # the spell being concentrated on
    hit_dice_spent: int = 0
    death_saves: DeathSaves = Field(default_factory=DeathSaves)
    stable: bool = False  # at 0 HP but no longer dying
    dead: bool = False
    exhaustion: int = Field(0, ge=0, le=6)
    rules_init: bool = False  # slots and class resources have been filled in from class and level
    # Level-up (see levelup.py). armor: the equipment id of the worn armor, "none" for no armor, "" when the
    # sheet has no record (AC is then never recomputed); pending_levelup: choices a level-up left open.
    armor: str = ""
    shield: bool = False
    pending_levelup: list[dict] = Field(default_factory=list)
    # Options taken from a guidebook in the player's library (race, subclass, spells, feats): recorded, not modelled.
    library_options: list[LibraryOption] = Field(default_factory=list)

    model_config = {"populate_by_name": True}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def arcane_budget(self) -> int:
        """Wizard Arcane Recovery: combined slot levels recoverable (half the level, rounded up)."""
        return (max(1, self.level) + 1) // 2

    @model_validator(mode="after")
    def _fill_rules_state(self) -> "Character":
        # Older sheets kept exhaustion as a condition ("Exhaustion" or "Exhaustion 2").
        legacy = [x for x in self.conditions if re.fullmatch(r"\s*exhaustion(?:\s+(\d))?\s*", x, re.IGNORECASE)]
        if legacy:
            levels = [int(m.group(1) or 1) for x in legacy if (m := re.fullmatch(r"\s*exhaustion(?:\s+(\d))?\s*", x, re.IGNORECASE))]
            self.exhaustion = min(6, max(self.exhaustion, *levels))
            self.conditions = [x for x in self.conditions if x not in legacy]
        # An open level-up entry needs a whole-number level and a dict of open choices; a hand-made one that
        # doesn't have them can't be settled, so it is dropped rather than break every read of the sheet.
        self.pending_levelup = [e for e in self.pending_levelup if _pending_ok(e)]
        if self.library_options:
            # An option that no longer matches the sheet is dropped (the DM sees only what the hero really has):
            # a spell whose line is gone, a race that isn't the sheet's race, a subclass that isn't its subclass
            # (or belongs to another class).
            names = {re.split(r"\s*[(:]", x, maxsplit=1)[0].strip().lower() for x in self.spells}
            race, sub, cls = self.race.strip().lower(), self.subclass.strip().lower(), self.char_class.strip().lower()
            self.library_options = [
                o for o in self.library_options
                if (o.kind != "spell" or o.name.lower() in names)
                and (o.kind != "race" or o.name.strip().lower() == race)
                and (o.kind != "subclass" or (o.name.strip().lower() == sub and (not o.char_class or o.char_class.lower() == cls)))]
        if not self.subclass and self.features:
            from . import progression  # local: progression imports this module for typing only

            self.subclass = progression.infer_subclass(self.char_class, self.features)
        if not self.rules_init:
            from . import rules  # local: rules imports this module

            rules.ensure_resources(self)
        return self

    def dump(self) -> dict:
        return self.model_dump(by_alias=True)


# XP needed to reach levels 2..20.
XP_THRESHOLDS = [
    300, 900, 2700, 6500, 14000, 23000, 34000, 48000, 64000, 85000,
    100000, 120000, 140000, 165000, 195000, 225000, 265000, 305000, 355000,
]


def xp_for_next_level(level: int) -> int | None:
    return XP_THRESHOLDS[level - 1] if level < 20 else None


def fmt_gold(gold: float) -> str:
    return f"{gold:g} gp"


def ability_mod(score: int) -> int:
    return (score - 10) // 2


def proficiency_bonus(level: int) -> int:
    return 2 + (max(1, level) - 1) // 4


def resolve_ability(name: str) -> str | None:
    key = name.strip().lower()
    if len(key) < 3:
        return None
    return next((a for a in ABILITIES if a.startswith(key)), None)


def resolve_skill(name: str) -> str | None:
    key = " ".join(name.strip().lower().split())
    if key in SKILLS:
        return key
    matches = [s for s in SKILLS if s.startswith(key)] if len(key) >= 3 else []
    return matches[0] if len(matches) == 1 else None


def score(c: Character, ability: str) -> int:
    return int(c.abilities.get(ability, 10))


def skill_modifier(c: Character, skill: str) -> int:
    mod = ability_mod(score(c, SKILLS[skill]))
    prof = proficiency_bonus(c.level)
    if skill in c.skill_expertise:
        return mod + 2 * prof
    if skill in c.skill_proficiencies:
        return mod + prof
    return mod


def save_modifier(c: Character, ability: str) -> int:
    mod = ability_mod(score(c, ability))
    return mod + (proficiency_bonus(c.level) if ability in c.save_proficiencies else 0)


def find_attack(c: Character, name: str) -> Attack | None:
    """The sheet attack matching `name`, the first attack as a fallback, or None for unarmed strikes."""
    key = name.strip().lower()
    if "unarmed" in key or key in ("fist", "fists", "punch", "kick", "headbutt"):
        return next((a for a in c.attacks if "unarmed" in a.name.lower()), None)
    for a in c.attacks:
        if a.name.lower() == key:
            return a
    for a in c.attacks:
        if key and (key in a.name.lower() or a.name.lower() in key):
            return a
    return c.attacks[0] if c.attacks else None


def fmt_mod(n: int) -> str:
    return f"{n:+d}"


def sheet_summary(c: Character) -> str:
    """Compact plain-text sheet for the DM prompt."""
    abil = " ".join(
        f"{a[:3].upper()} {score(c, a)} ({fmt_mod(ability_mod(score(c, a)))})" for a in ABILITIES
    )
    skills = ", ".join(
        f"{s.title()} {fmt_mod(skill_modifier(c, s))}"
        for s in SKILLS
        if s in c.skill_proficiencies or s in c.skill_expertise
    ) or "none"
    saves = ", ".join(f"{a.title()} {fmt_mod(save_modifier(c, a))}" for a in c.save_proficiencies) or "none"
    attacks = "; ".join(
        f"{a.name} {fmt_mod(a.to_hit)} to hit, {a.damage} {a.damage_type}".strip()
        + (f" ({a.notes})" if a.notes else "")
        for a in c.attacks
    ) or "none"
    lines = [
        f"{c.name}: level {c.level} {c.race} {c.char_class}"
        + (f", {c.background} background" if c.background else "")
        + f" | XP {c.xp}" + (f"/{xp_for_next_level(c.level)}" if xp_for_next_level(c.level) else ""),
        f"HP {c.hp}/{c.max_hp}" + (f" (+{c.temp_hp} temp)" if c.temp_hp else "")
        + f" | AC {c.ac} | Speed {c.speed} ft. | Proficiency bonus {fmt_mod(proficiency_bonus(c.level))}",
        abil,
        f"Passive Perception {10 + skill_modifier(c, 'perception')}",
        f"Proficient skills: {skills}",
        f"Proficient saves: {saves}",
        f"Attacks: {attacks}",
    ]
    if c.features:
        lines.append("Features: " + "; ".join(c.features))
    if c.spells:
        lines.append("Spells: " + "; ".join(c.spells))
    if c.inventory:
        lines.append("Inventory: " + ", ".join(c.inventory))
    lines.append(f"Money: {fmt_gold(c.gold)}")
    if c.conditions:
        lines.append("Current conditions: " + ", ".join(c.conditions))
    from . import rules  # local: rules imports this module

    lines += rules.summary_lines(c)
    if c.library_options:
        lines.append("Guidebook options (not SRD 5.1: the app applies none of their rules, you adjudicate them): "
                     + "; ".join(f"{o.kind.title()}: {o.name} ({o.source or 'guidebook'}, DM adjudicates)"
                                 for o in c.library_options))
    if c.backstory:
        lines.append("Backstory: " + c.backstory)
    return "\n".join(lines)
