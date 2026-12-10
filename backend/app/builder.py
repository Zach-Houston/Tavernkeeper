"""Character creation: turn wizard choices into a complete level 1 character sheet (SRD 5.1).

The wizard (frontend) collects choices; build() validates them against the SRD rules and computes
everything else: final ability scores, hit points, AC from the starting kit, attack bonuses and
damage, skills and saves, features, spells with their attack entries, inventory and languages.
"""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import BaseModel, Field

from . import guidebook, progression
from .character import ABILITIES, SKILLS, Attack, Character, ability_mod, fmt_mod
from .content import SRD_DIR

STANDARD_ARRAY = [15, 14, 13, 12, 10, 8]
POINT_BUY_COST = {8: 0, 9: 1, 10: 2, 11: 3, 12: 4, 13: 5, 14: 7, 15: 9}
POINT_BUY_BUDGET = 27
ANCESTRIES = {
    "Black": "acid", "Blue": "lightning", "Brass": "fire", "Bronze": "lightning", "Copper": "acid",
    "Gold": "fire", "Green": "poison", "Red": "fire", "Silver": "cold", "White": "cold",
}
VERSATILE_DIE = {"quarterstaff": "1d8", "spear": "1d8", "longsword": "1d10", "battleaxe": "1d10", "warhammer": "1d10"}


@lru_cache
def races() -> dict[str, dict]:
    return {r["id"]: r for r in json.loads((SRD_DIR / "races.json").read_text(encoding="utf-8"))}


@lru_cache
def classes() -> dict[str, dict]:
    return {c["id"]: c for c in json.loads((SRD_DIR / "classes.json").read_text(encoding="utf-8"))}


@lru_cache
def spells() -> dict[str, dict]:
    return {s["id"]: s for s in json.loads((SRD_DIR / "spells.json").read_text(encoding="utf-8"))}


@lru_cache
def equipment() -> dict:
    return json.loads((SRD_DIR / "equipment.json").read_text(encoding="utf-8"))


def creation_data() -> dict:
    """Everything the wizard needs to present the choices."""
    return {
        "races": list(races().values()),
        "classes": [{**c, "subclass_level": progression.subclass_level(c["id"])} for c in classes().values()],
        "spells": list(spells().values()),
        "skills": {s: a for s, a in SKILLS.items()},
        "abilities": ABILITIES,
        "standard_array": STANDARD_ARRAY,
        "point_buy": {"costs": POINT_BUY_COST, "budget": POINT_BUY_BUDGET},
        "ancestries": ANCESTRIES,
    }


class BuildIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    race: str
    char_class: str = Field(alias="class")
    ability_method: str = "standard"  # standard | pointbuy | roll
    abilities: dict[str, int]  # before racial bonuses
    bonus_choices: list[str] = []  # Half-Elf: two abilities other than Charisma
    skills: list[str] = []  # class skill choices
    extra_skills: list[str] = []  # Half-Elf Skill Versatility
    background: str = ""
    background_skills: list[str] = []
    expertise: list[str] = []  # Rogue
    fighting_style: str = ""  # Fighter
    ancestry: str = ""  # Dragonborn, e.g. "Red"
    race_cantrip: str = ""  # High Elf
    cantrips: list[str] = []
    spells: list[str] = []
    languages: list[str] = []  # extra languages from race
    favored_enemy: str = ""  # Ranger
    favored_terrain: str = ""  # Ranger
    alignment: str = ""
    backstory: str = Field("", max_length=2000)
    # Options from a guidebook in the player's library (ids from /api/library/options). The app models none of their
    # rules: a library race gets the ability increases and speed the player picks, library spells join the known list.
    library_race: int | None = None
    library_bonuses: dict[str, int] = {}  # +2/+1 to two abilities or +1 to three
    library_speed: int = 30
    library_spells: list[int] = []
    library_subclass: int | None = None   # only for a class that picks its subclass at level 1 (cleric, sorcerer, warlock)

    model_config = {"populate_by_name": True}


class BuildError(ValueError):
    pass


def _check(cond: bool, message: str) -> None:
    if not cond:
        raise BuildError(message)


def _norm_skills(names: list[str]) -> list[str]:
    out = []
    for n in names:
        key = " ".join(n.lower().split())
        _check(key in SKILLS, f"Unknown skill: {n}")
        out.append(key)
    return out


def _validate_abilities(b: BuildIn) -> dict[str, int]:
    _check(set(b.abilities) == set(ABILITIES), "Give a score for all six abilities")
    scores = {a: int(b.abilities[a]) for a in ABILITIES}
    if b.ability_method == "standard":
        _check(sorted(scores.values(), reverse=True) == STANDARD_ARRAY,
               "Standard array: use 15, 14, 13, 12, 10 and 8 once each")
    elif b.ability_method == "pointbuy":
        _check(all(8 <= v <= 15 for v in scores.values()), "Point buy scores must be between 8 and 15")
        cost = sum(POINT_BUY_COST[v] for v in scores.values())
        _check(cost <= POINT_BUY_BUDGET, f"Point buy spends {cost} of {POINT_BUY_BUDGET} points")
    else:
        _check(all(3 <= v <= 18 for v in scores.values()), "Rolled scores must be between 3 and 18")
    return scores


def _library_race(b: BuildIn, opt: dict) -> dict:
    """A guidebook race as a race record: the player's own ability increases (+2/+1 or +1/+1/+1, any abilities) and
    speed; nothing else is modelled."""
    picks = {a.lower(): int(v) for a, v in b.library_bonuses.items()}
    _check(all(a in ABILITIES for a in picks) and sorted(picks.values()) in ([1, 2], [1, 1, 1]),
           "Choose +2 to one ability and +1 to another, or +1 to three different abilities")
    _check(15 <= b.library_speed <= 60 and b.library_speed % 5 == 0, "Speed must be 15 to 60 ft., in steps of 5")
    return {"id": "library", "name": opt["name"], "bonuses": picks, "speed": b.library_speed, "size": "Medium",
            "languages": ["Common"], "extra_languages": 1, "traits": [], "library": opt}


def _library_subclass(b: BuildIn) -> dict | None:
    """The guidebook subclass for a class that picks one at level 1, or None. It replaces the SRD subclass: the
    sheet names it and the DM adjudicates its features."""
    if b.library_subclass is None:
        return None
    opt = guidebook.get_option(b.library_subclass, "subclass")
    _check(opt is not None, "That guidebook subclass isn't available (is the library on and indexed?)")
    _check(progression.subclass_level(b.char_class) == 1,
           f"{b.char_class.title()}s pick their subclass at a later level: take it when you level up")
    _check(opt["class"] == b.char_class, f"{opt['name']} is not a {b.char_class} subclass")
    return opt


def _srd_subclass_lines(cid: str) -> set[str]:
    """Names of the level 1 class lines that only the SRD subclass brings (a guidebook subclass has none of them)."""
    with_sub = {progression.feature_name(x) for x in progression.class_features(cid, 1, "")}
    without = {progression.feature_name(x) for x in progression.class_features(cid, 1, progression.NO_SUBCLASS_YET)}
    return with_sub - without


def _library_spells(b: BuildIn) -> list[dict]:
    out, seen = [], set()
    for i in b.library_spells:
        opt = guidebook.get_option(i, "spell")
        _check(opt is not None and i not in seen, "A guidebook spell isn't available (is the library on and indexed?)")
        _check(opt["level"] in (0, 1), f"{opt['name']} is level {opt['level']}: only cantrips and 1st-level spells at level 1")
        seen.add(i)
        out.append(opt)
    return out


def _spellcasting(b: BuildIn, cls: dict, final: dict[str, int], prof: int, race: dict,
                  lib: list[dict] = ()) -> tuple[list[str], list[Attack], list[str]]:
    """(spell lines, spell attacks, feature lines)"""
    sc = cls.get("spellcasting")
    lines: list[str] = []
    attacks: list[Attack] = []
    features: list[str] = []
    known = spells()

    def add(spell_id: str, ability: str, note: str = "") -> None:
        s = known[spell_id]
        level = "cantrip" if s["level"] == 0 else f"level {s['level']}"
        lines.append(f"{s['name']} ({level}{note}): {s['summary']}")
        if s.get("attack"):
            to_hit = prof + ability_mod(final[ability])
            slot = "" if s["level"] == 0 else "; uses a spell slot"
            attacks.append(Attack(name=s["name"], to_hit=to_hit, damage=s["attack"]["damage"],
                                  damage_type=s["attack"]["type"], notes=f"spell attack{slot}"))

    if race.get("bonus_cantrip"):
        cid = b.race_cantrip
        _check(cid in known and known[cid]["level"] == 0 and race["bonus_cantrip"]["from"] in known[cid]["classes"],
               "Choose one wizard cantrip for your High Elf")
        add(cid, race["bonus_cantrip"]["ability"], ", racial")
    for sid in race.get("granted_spells", []):
        add(sid, "charisma", ", racial")

    if not sc:
        _check(not b.cantrips and not b.spells and not lib, f"{cls['name']}s don't cast spells at 1st level")
        return lines, attacks, features

    ability = sc["ability"]
    mod = ability_mod(final[ability])
    on_list = lambda sid, lvl: sid in known and known[sid]["level"] == lvl and sc["list"] in known[sid]["classes"]
    lib_c, lib_1 = [o for o in lib if o["level"] == 0], [o for o in lib if o["level"] == 1]
    _check(len(set(b.cantrips)) + len(lib_c) == sc["cantrips"] and all(on_list(s, 0) for s in b.cantrips),
           f"Choose {sc['cantrips']} {cls['name'].lower()} cantrips")
    if sc.get("spellbook"):
        want, what = sc["spellbook"], "spells for your spellbook"
    elif sc.get("prepared"):
        want, what = max(1, mod + 1), "prepared spells"
    else:
        want, what = sc["known"], "spells known"
    _check(len(set(b.spells)) + len(lib_1) == want and all(on_list(s, 1) for s in b.spells),
           f"Choose {want} 1st-level {what}")

    for sid in b.cantrips:
        add(sid, ability)
    always = sc.get("always", [])
    for sid in always:
        add(sid, ability, ", always prepared")
    for sid in b.spells:
        if sid not in always:
            add(sid, ability, ", in spellbook" if sc.get("spellbook") else "")
    for o in lib:  # guidebook spells: listed with their level, cast with a normal slot, their effect left to the DM
        note = ", in spellbook" if sc.get("spellbook") and o["level"] else ""
        lines.append(f"{o['name']} ({'cantrip' if o['level'] == 0 else 'level 1'}{note}, {o['source']}, DM adjudicates): "
                     "guidebook spell, the DM rules on its effect")

    dc = 8 + prof + mod
    recharge = "short or long rest" if sc.get("pact") else "long rest"
    line = (f"Spellcasting ({ability.title()}): spell save DC {dc}, spell attack {fmt_mod(prof + mod)}; "
            f"1st-level slots: {sc['slots']} (regain on a {recharge})")
    if sc.get("spellbook"):
        line += f"; prepare {max(1, mod + 1)} spells from your spellbook each day"
    elif sc.get("prepared"):
        line += f"; prepare {max(1, mod + 1)} spells from the {sc['list']} list each day"
    features.append(line)
    return lines, attacks, features


def _weapon_attack(wid: str, cls: dict, final: dict[str, int], prof: int, style: str) -> Attack:
    w = equipment()["weapons"][wid]
    props = w["props"]
    str_mod, dex_mod = ability_mod(final["strength"]), ability_mod(final["dexterity"])
    ranged = "ranged" in props
    if ranged:
        mod = dex_mod
    elif "finesse" in props or (cls.get("martial_arts") and wid in ("shortsword", "dart")):
        mod = max(str_mod, dex_mod)
    else:
        mod = str_mod
    to_hit = mod + prof + (2 if style == "archery" and ranged else 0)
    bonus = mod + (2 if style == "dueling" and not ranged and "two-handed" not in props else 0)
    notes = [p for p in props if p not in ("ranged",)]
    if w.get("range"):
        notes.append(f"range {w['range']} ft.")
    if wid in VERSATILE_DIE:  # Dueling doesn't apply when wielding it two-handed
        notes.append(f"{VERSATILE_DIE[wid]}{mod:+d} two-handed")
    damage = w["damage"] + (f"{bonus:+d}" if bonus else "")
    return Attack(name=w["name"], to_hit=to_hit, damage=damage, damage_type=w["type"], notes=", ".join(notes))


def build(b: BuildIn) -> Character:
    lib_race = None
    if b.library_race is not None:
        lib_race = guidebook.get_option(b.library_race, "race")
        _check(lib_race is not None, "That guidebook race isn't available (is the library on and indexed?)")
        race = _library_race(b, lib_race)
    else:
        _check(b.race in races(), "Choose a race")
        race = races()[b.race]
    _check(b.char_class in classes(), "Choose a class")
    cls = classes()[b.char_class]
    lib_spells = _library_spells(b)
    lib_sub = _library_subclass(b)
    if lib_sub:    # nothing of the SRD subclass is kept: its hit points, armor formula, language and domain spells
        cls = {k: v for k, v in cls.items() if k not in ("hp_per_level", "unarmored_base", "languages")}
        if cls.get("spellcasting"):
            cls["spellcasting"] = {**cls["spellcasting"], "always": []}
    prof = 2

    base = _validate_abilities(b)
    final = dict(base)
    for a, v in race["bonuses"].items():
        final[a] += v
    if race.get("choose_bonuses"):
        picks = [p.lower() for p in b.bonus_choices]
        _check(len(set(picks)) == race["choose_bonuses"] and all(p in ABILITIES and p != "charisma" for p in picks),
               f"Choose {race['choose_bonuses']} different abilities (not Charisma) for +1")
        for p in picks:
            final[p] += 1
    final = {a: min(20, v) for a, v in final.items()}

    # Skills
    race_skills = list(race.get("skills", []))
    class_skills = _norm_skills(b.skills)
    allowed = SKILLS if cls["skills"] == "any" else cls["skills"]
    _check(len(set(class_skills)) == cls["skill_count"] and all(s in allowed for s in class_skills),
           f"Choose {cls['skill_count']} {cls['name'].lower()} skills")
    extra = _norm_skills(b.extra_skills)
    _check(len(set(extra)) == race.get("extra_skills", 0), f"Choose {race.get('extra_skills', 0)} extra skills")
    bg_skills = _norm_skills(b.background_skills)
    _check(len(set(bg_skills)) == 2, "Choose 2 background skills")
    all_skills = list(dict.fromkeys(race_skills + class_skills + extra + bg_skills))
    _check(len(all_skills) == len(race_skills) + len(class_skills) + len(extra) + len(bg_skills),
           "Each skill can only be chosen once")
    expertise = _norm_skills(b.expertise)
    _check(len(set(expertise)) == cls.get("expertise", 0) and all(s in all_skills for s in expertise),
           f"Choose {cls.get('expertise', 0)} proficient skills for Expertise")

    # Fighting style and ancestry
    style = b.fighting_style
    if cls.get("fighting_styles"):
        _check(style in cls["fighting_styles"], "Choose a fighting style")
    else:
        style = ""
    if race.get("ancestry"):
        _check(b.ancestry in ANCESTRIES, "Choose your draconic ancestry")

    # Hit points and AC
    con = ability_mod(final["constitution"])
    max_hp = max(1, cls["hit_die"] + con + race.get("hp_per_level", 0) + cls.get("hp_per_level", 0))
    kit = cls["kit"]
    dex = ability_mod(final["dexterity"])
    armor_id = kit["armor"] or "none"
    if kit["armor"]:
        armor = equipment()["armor"][kit["armor"]]
        cap = armor["dex_cap"]
        ac = armor["base"] + (dex if cap is None else min(dex, cap))
        if style == "defense":
            ac += 1
    elif cls.get("unarmored"):
        a1, a2 = cls["unarmored"]
        ac = 10 + ability_mod(final[a1]) + ability_mod(final[a2])
    else:
        ac = cls.get("unarmored_base", 10) + dex
    if kit["shield"]:
        ac += 2

    # Attacks
    attacks = [_weapon_attack(wid, cls, final, prof, style) for wid, _ in kit["weapons"]]
    if cls.get("martial_arts"):
        best = max(dex, ability_mod(final["strength"]))  # Martial Arts: Strength or Dexterity, whichever is higher
        attacks.append(Attack(name="Unarmed strike", to_hit=best + prof, damage=f"1d4{best:+d}" if best else "1d4",
                              damage_type="bludgeoning", notes="martial arts; bonus action after attacking"))
    spell_lines, spell_attacks, spell_features = _spellcasting(b, cls, final, prof, race, lib_spells)
    attacks += spell_attacks

    # Features
    class_lines = list(cls["features"])
    if lib_sub:
        gone = _srd_subclass_lines(b.char_class)
        class_lines = [x for x in class_lines if progression.feature_name(x) not in gone]
        class_lines.insert(0, f"{progression.data()['classes'][b.char_class]['subclass']['line']} ({lib_sub['name']}): "
                              f"guidebook subclass ({lib_sub['source']}), the DM adjudicates its features")
    features = list(race["traits"]) + class_lines
    if style:
        features.append(cls["fighting_styles"][style])
    if race.get("ancestry"):
        features.append(f"Draconic Ancestry: {b.ancestry} dragon ({ANCESTRIES[b.ancestry]} breath and resistance); "
                        f"breath weapon save DC {8 + con + prof}")
    if b.char_class == "ranger":
        if b.favored_enemy:
            features.append(f"Favored enemy: {b.favored_enemy}")
        if b.favored_terrain:
            features.append(f"Favored terrain: {b.favored_terrain}")
    features += spell_features

    # Inventory and languages
    eq = equipment()
    inventory: list[str] = []
    for wid, qty in kit["weapons"]:
        name = eq["weapons"][wid]["name"]
        inventory.append(f"{name} ({qty})" if qty > 1 else name)
    if kit["armor"]:
        inventory.append(eq["armor"][kit["armor"]]["name"])
    if kit["shield"]:
        inventory.append("Shield")
    inventory += kit.get("items", []) + eq["packs"][kit["pack"]] + ["Common clothes", "Belt pouch"]
    languages = list(dict.fromkeys(race["languages"] + cls.get("languages", [])
                                   + [l.strip() for l in b.languages if l.strip()][: race.get("extra_languages", 0)]))

    return Character.model_validate({
        "name": b.name.strip(),
        "race": race["name"],
        "class": cls["name"],
        "level": 1,
        "xp": 0,
        "background": b.background.strip(),
        "alignment": b.alignment.strip(),
        "abilities": final,
        "max_hp": max_hp,
        "hp": max_hp,
        "temp_hp": 0,
        "ac": ac,
        "armor": armor_id,
        "shield": bool(kit["shield"]),
        "speed": race["speed"],
        "hit_dice": f"1d{cls['hit_die']}",
        "skill_proficiencies": all_skills,
        "skill_expertise": expertise,
        "save_proficiencies": list(cls["saves"]),
        "attacks": [a.model_dump() for a in attacks],
        "features": features,
        "spells": spell_lines,
        "inventory": inventory,
        "gold": 10,
        "languages": languages,
        "conditions": [],
        "backstory": b.backstory.strip(),
        "subclass": lib_sub["name"] if lib_sub else "",
        "library_options": [guidebook.sheet_entry(o) for o in ([lib_race] if lib_race else [])
                            + ([lib_sub] if lib_sub else []) + lib_spells],
    })


BACKSTORY_SYSTEM = (
    "You help a player write the backstory of a first-level D&D 5th Edition hero. Write 3 to 5 sentences in plain "
    "prose, in the third person, using only original names and places (no published settings). Say where the hero "
    "comes from, one formative event, and one thing they want or fear, leaving an open hook the DM can use. Do not "
    "decide what the hero does next. Reply with the backstory only: no title, no list, no commentary."
)


async def suggest_backstory(settings: dict, body) -> str:
    """A short backstory draft from the local model: race, class, background and (when known) the premise."""
    from . import ollama   # local: keeps the builder importable without the HTTP client at load time

    who = " ".join(x for x in (body.race, body.char_class) if x).strip() or "adventurer"
    lines = [f"Hero: {body.name.strip() or 'unnamed'}, a {who}."]
    if body.background.strip():
        lines.append(f"Background: {body.background.strip()}.")
    if body.alignment.strip():
        lines.append(f"Alignment: {body.alignment.strip()}.")
    if body.premise.strip():
        lines.append(f"The campaign they are starting: {body.premise.strip()}")
    if body.current.strip():
        lines.append(f"The player's own notes so far (build on them, keep their facts): {body.current.strip()}")
    reply = await ollama.chat(settings, [{"role": "system", "content": BACKSTORY_SYSTEM},
                                         {"role": "user", "content": "\n".join(lines)}], temperature=0.9)
    text = " ".join((reply or "").replace("*", "").replace("#", "").split()).strip(" \"'")
    if not text:
        raise ollama.OllamaError("The model sent back nothing.")
    if len(text) > 1200:
        cut = text[:1200]
        text = cut[: cut.rfind(".") + 1] or cut
    return text
