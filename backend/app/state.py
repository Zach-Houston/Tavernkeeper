"""Character-sheet tags the DM writes inline, and applying them to the sheet.

Unlike roll tags these don't pause the DM; they're applied when its turn is saved:
    [[damage 7 slashing]]  [[heal 5]]  [[temp hp 5]]
    [[item add Potion of Healing]]  [[item add Arrows x20]]  [[item remove Bram's letter]]
    [[gold +25]]  [[gold -2]]
    [[condition add Poisoned]]  [[condition remove Poisoned]]
    [[xp 50]]  [[level up]]
    [[set strength 17]]  [[set ac +1]]
    [[cast Bless]]  [[cast Cure Wounds at 2nd level]]  [[cast Detect Magic ritual]]
    [[use Second Wind]]  [[use Lay on Hands 5]]  [[concentration end]]
    [[rest short]]  [[rest long]]
Changes the app refuses (no slot left, no uses left) carry "refused": True so the DM can be told.
"""

from __future__ import annotations

import re

from . import maptags, rules
from .character import ABILITIES, Character, Resource, ability_mod, fmt_gold, resolve_ability, xp_for_next_level

STATE_TAG_RE = re.compile(
    r"\[\[\s*(damage|heal|temp\s*hp|item|gold|condition|xp|level\s*up|set|cast|use|concentration|rest)\b\s*(.*?)\]\]",
    re.IGNORECASE | re.DOTALL,
)

_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
_COUNT_RE = re.compile(r"^(.*?)\s*\((\d+)\)\s*$")
_QTY_SUFFIX_RE = re.compile(r"^(.*?)\s*(?:x\s*(\d+)|\((\d+)\))\s*$", re.IGNORECASE)
_QTY_PREFIX_RE = re.compile(r"^(\d+)\s+(.*)$")
_SET_FIELDS = {"ac": "ac", "armor class": "ac", "speed": "speed", "max hp": "max_hp", "max_hp": "max_hp",
               "hp max": "max_hp", "maximum hp": "max_hp"}


def parse_tags(text: str) -> list[tuple[str, str]]:
    return [
        (re.sub(r"\s+", " ", m.group(1).lower()), " ".join(m.group(2).split()))
        for m in STATE_TAG_RE.finditer(text)
    ]


# [[chapter N]] moves a library adventure along (see campaign_library.py); like the other tags it is not story text
CHAPTER_TAG_RE = re.compile(r"\[\[\s*chapter\b\s*(.*?)\]\]", re.IGNORECASE | re.DOTALL)


# [[adventure end]] marks the library adventure finished (see adventure_chain.py)
ADVENTURE_END_TAG_RE = re.compile(r"\[\[\s*adventure\s+end\s*\]\]", re.IGNORECASE)


def strip_tags(text: str) -> str:
    return ADVENTURE_END_TAG_RE.sub("", CHAPTER_TAG_RE.sub("", maptags.TAG_RE.sub("", STATE_TAG_RE.sub("", text))))


# --- inventory helpers -----------------------------------------------------------

def _split_count(item: str) -> tuple[str, int | None]:
    m = _COUNT_RE.match(item)
    return (m.group(1).strip(), int(m.group(2))) if m else (item.strip(), None)


def _norm(name: str) -> str:
    n = name.lower().strip()
    n = re.sub(r"^(a|an|the|some|one|your|my)\s+", "", n)
    n = re.sub(r"[^a-z0-9' ]+", " ", n)
    n = " ".join(n.split())
    return re.sub(r"(es|s)$", "", n)


def _find_item(inventory: list[str], name: str) -> int | None:
    key = _norm(name)
    if not key:
        return None
    names = [_norm(_split_count(i)[0]) for i in inventory]
    for i, n in enumerate(names):
        if n == key:
            return i
    if len(key) >= 3:
        for i, n in enumerate(names):
            if n and (key in n or n in key):
                return i
    return None


def _parse_item(body: str) -> tuple[str, str, int]:
    """'add Arrows x20' -> ('add', 'Arrows', 20)."""
    verb, _, rest = body.partition(" ")
    verb = verb.lower()
    if verb in ("+", "gain", "get", "add"):
        verb = "add"
    elif verb in ("-", "lose", "drop", "remove", "use", "spend", "give"):
        verb = "remove"
    else:
        verb, rest = "add", body
    rest = rest.strip()
    qty = 1
    m = _QTY_SUFFIX_RE.match(rest)
    if m:
        rest, qty = m.group(1).strip(), int(m.group(2) or m.group(3))
    else:
        m = _QTY_PREFIX_RE.match(rest)
        if m:
            qty, rest = int(m.group(1)), m.group(2).strip()
    return verb, rest, max(1, qty)


def _fmt_item(name: str, count: int | None) -> str:
    return f"{name} ({count})" if count is not None else name


# --- applying tags -----------------------------------------------------------------

def _level_up(c: Character) -> str:
    """The DM's level-up: the level at once, with the fixed average HP, the SRD subclass and no other choices;
    what is still open waits on `Character.pending_levelup` for the player (see levelup.py)."""
    from . import levelup  # local: levelup imports rules and builder

    try:
        new, notes = levelup.apply(c, {}, defer=True)
    except levelup.LevelUpError as e:
        return f"Level up refused: {e}"
    levelup.copy_into(c, new)
    return " ".join(notes)


# --- hit points, death and concentration ----------------------------------------------------

_CRIT_RE = re.compile(r"\bcrit(?:ical)?(?:\s+hit)?\b", re.IGNORECASE)


def _damage(c: Character, body: str, amount: int) -> dict:
    crit = bool(_CRIT_RE.search(body))
    dtype = _CRIT_RE.sub("", _NUM_RE.sub("", body, count=1)).replace("damage", "")
    dtype = " ".join(dtype.split())
    out: dict = {"kind": "damage", "ok": True}
    text = f"-{amount} HP" + (f" {dtype}" if dtype else "")
    if c.dead:
        return {**out, "text": text + ". Already dead", "ok": False}
    absorbed = min(c.temp_hp, amount)
    c.temp_hp -= absorbed
    through = amount - absorbed
    if absorbed:
        text += f" ({absorbed} absorbed by temp HP)"
    if c.hp > 0:
        if through >= c.hp:
            left = through - c.hp
            rules.go_unconscious(c)
            ended = rules.end_concentration(c)
            if left >= c.max_hp:
                rules.die(c)
                text += ". Massive damage: killed outright"
            else:
                text += ". Down to 0 HP: unconscious"
            if ended:
                text += f". Concentration on {ended} ends"
        else:
            c.hp -= through
            if c.concentration and amount > 0:
                dc = rules.concentration_dc(amount)
                out["concentration_save"] = {"dc": dc, "spell": c.concentration}
                text += f". Concentration on {c.concentration}: Constitution save DC {dc}"
    elif through > 0:  # already at 0 HP: each hit is a failed death save
        if through >= c.max_hp:
            rules.die(c)
            text += ". Massive damage: killed outright"
        else:
            c.stable = False
            died = rules.add_death_failures(c, 2 if crit else 1)
            text += f". Death save failure{'s (critical hit)' if crit else ''}: {rules.death_save_note(c)}"
            if died:
                text += ". Dead"
    return {**out, "text": text}


# --- spells, features and rests ---------------------------------------------------------------

_CAST_LEVEL_RE = re.compile(r"\s+(?:at\s+)?(?:(?:level|lvl)\s*(\d)|(\d)(?:st|nd|rd|th)(?:[\s-]*level)?)\s*$", re.IGNORECASE)
_CAST_RITUAL_RE = re.compile(r"\s+(?:as\s+a\s+|as\s+)?ritual\s*$", re.IGNORECASE)


def _refuse(kind: str, text: str) -> dict:
    return {"kind": kind, "text": text, "ok": False, "refused": True}


def _cast(c: Character, body: str) -> dict:
    if why := rules.cannot_act(c):
        return _refuse("cast", f"Can't cast: the character is {why}")
    text = body.strip()
    ritual = False
    if m := _CAST_RITUAL_RE.search(text):
        ritual, text = True, text[: m.start()]
    want = None
    if m := _CAST_LEVEL_RE.search(text):
        want, text = int(m.group(1) or m.group(2)), text[: m.start()]
    text = re.sub(r"^\s*(?:the\s+spell\s+)?", "", text).strip()
    if not text:
        return {"kind": "cast", "text": f"Unreadable spell: {body}", "ok": False}
    spell = rules.find_sheet_spell(c, text)
    if spell is None:
        return _refuse("cast", f"Can't cast {text.title()}: it isn't on the character's sheet")

    def start_concentration(msg: str) -> str:
        if not spell.concentration:
            return msg
        old = rules.end_concentration(c)
        c.concentration = spell.name
        return msg + (f". Concentration on {old} ends" if old else "") + f". Concentrating on {spell.name}"

    if spell.level == 0:
        return {"kind": "cast", "text": start_concentration(f"Cast {spell.name}"), "ok": True, "spell": spell.name}
    if spell.racial:  # a racial leveled spell is a once-per-long-rest feature, not a slot spell
        name = f"{spell.name} (racial)"
        res = rules.find_resource(c, name)
        if res is None:
            res = Resource(name=name, max=1, remaining=1, recharge="long")
            c.resources.append(res)
        if res.remaining < 1:
            return _refuse("cast", f"Can't cast {spell.name}: already used since the last long rest")
        res.remaining -= 1
        return {"kind": "cast", "text": start_concentration(f"Cast {spell.name} (racial, once per long rest)"), "ok": True,
                "spell": spell.name, "slot_level": spell.level}
    if spell.arcanum and c.char_class.strip().lower() == "warlock":
        # Mystic Arcanum (SRD 5.1): one use per long rest, no slot, and it can't be cast at a higher level
        name = f"Mystic Arcanum ({rules.ordinal(spell.level)} level)"
        if want is not None and want != spell.level:
            return _refuse("cast", f"Can't cast {spell.name} at {rules.ordinal(want)} level: a Mystic Arcanum spell is only "
                           f"cast at its own {rules.ordinal(spell.level)} level")
        res = rules.find_resource(c, name)
        if res is None:
            res = Resource(name=name, max=1, remaining=1, recharge="long")
            c.resources.append(res)
        if res.remaining < 1:
            return _refuse("cast", f"Can't cast {spell.name}: the {name} is already used since the last long rest")
        res.remaining -= 1
        return {"kind": "cast", "text": start_concentration(f"Cast {spell.name} ({name}, once per long rest, no slot)"), "ok": True,
                "spell": spell.name, "slot_level": spell.level}
    if ritual:
        if not spell.ritual:
            return _refuse("cast", f"Can't cast {spell.name} as a ritual: it isn't a ritual spell")
        return {"kind": "cast", "text": start_concentration(f"Cast {spell.name} as a ritual (no slot)"), "ok": True,
                "spell": spell.name}
    if want is not None and want < spell.level:
        return _refuse("cast", f"Can't cast {spell.name} at {rules.ordinal(want)} level: it is a {rules.ordinal(spell.level)}-level spell")
    level = max(want or spell.level, spell.level)
    if want is not None:
        slot = next((s for s in c.spell_slots if s.level == level and s.remaining > 0), None)
    else:
        slot = next((s for s in sorted(c.spell_slots, key=lambda s: s.level) if s.level >= level and s.remaining > 0), None)
    if slot is None:
        where = f"{rules.ordinal(level)}-level" if want is not None else f"{rules.ordinal(level)}-level or higher"
        return _refuse("cast", f"Can't cast {spell.name}: no {where} spell slots left")
    slot.remaining -= 1
    msg = f"Cast {spell.name}" + (f" at {rules.ordinal(slot.level)} level" if slot.level != spell.level else "")
    msg += f" ({rules.ordinal(slot.level)}-level slot, {slot.remaining}/{slot.max} left)"
    return {"kind": "cast", "text": start_concentration(msg), "ok": True, "spell": spell.name, "slot_level": slot.level}


def _use(c: Character, body: str) -> dict:
    if why := rules.cannot_act(c):
        return _refuse("use", f"Can't use a feature: the character is {why}")
    m = re.match(r"^(.*?)(?:\s+(?:x\s*)?(\d+))?\s*$", body.strip(), re.IGNORECASE)
    name, num = (m.group(1).strip(), m.group(2)) if m else (body.strip(), None)
    if not name:
        return {"kind": "use", "text": f"Unreadable feature: {body}", "ok": False}
    res = rules.find_resource(c, name)
    if res is None and num is not None:  # the number might be part of a name
        res = rules.find_resource(c, body)
    if res is None:
        return _refuse("use", f"Can't use {name.title()}: it isn't a tracked feature on the sheet")
    if res.pool and num is None:
        return {"kind": "use", "text": f"{res.name} needs an amount, e.g. [[use {res.name} 5]]", "ok": False}
    amount = max(1, int(num)) if num is not None else 1
    if res.remaining < amount:
        unit = "points" if res.pool else "uses"
        return _refuse("use", f"Can't use {res.name}"
                       + (f" for {amount}" if res.pool else "") + f": only {res.remaining} {unit} left")
    res.remaining -= amount
    unit = f"{amount} point{'s' if amount != 1 else ''} of " if res.pool else ""
    return {"kind": "use", "text": f"Used {unit}{res.name} ({res.remaining}/{res.max} left)", "ok": True,
            "resource": res.name, "amount": amount}


def _rest(c: Character, body: str) -> dict:
    word = body.strip().lower()
    if c.dead:
        return _refuse("rest", "Can't rest: the character is dead")
    if word.startswith("short"):
        if rules.is_dying(c):
            return _refuse("rest", "Can't take a short rest while dying: stabilize the character first")
        notes = rules.short_rest(c)
        return {"kind": "rest", "text": "Short rest" + (": " + ", ".join(notes) if notes else ""), "ok": True}
    if word.startswith("long"):
        if c.hp <= 0:
            return _refuse("rest", "Can't take a long rest at 0 HP")
        notes = rules.long_rest(c)
        return {"kind": "rest", "text": "Long rest" + (": " + ", ".join(notes) if notes else ""), "ok": True}
    return {"kind": "rest", "text": f"Unknown rest: {body}", "ok": False}


def _cast_spell_key(c: Character, body: str) -> str:
    text = _CAST_RITUAL_RE.sub("", body.strip())
    text = _CAST_LEVEL_RE.sub("", text)
    spell = rules.find_sheet_spell(c, re.sub(r"^\s*(?:the\s+spell\s+)?", "", text).strip())
    return rules.spell_key(spell.name) if spell else rules.spell_key(text)


def _use_resource_key(c: Character, body: str) -> str:
    m = re.match(r"^(.*?)(?:\s+(?:x\s*)?(\d+))?\s*$", body.strip(), re.IGNORECASE)
    name = m.group(1).strip() if m else body.strip()
    res = rules.find_resource(c, name) or rules.find_resource(c, body)
    return rules.spell_key(res.name if res else name)


def duplicate_of(kind: str, body: str, c: Character, skip: list[tuple[str, str]]) -> tuple[str, str] | None:
    """The `skip` entry this tag repeats, if any. `skip` holds what the app already did for the player's
    declared action this turn: ("cast", spell key), ("use", feature key), ("rest", "short"/"long"),
    ("heal", "once") for a heal the app rolled, ("heal", "all") when a healing cast or use was refused."""
    if kind == "cast":
        key = ("cast", _cast_spell_key(c, body))
    elif kind == "use":
        key = ("use", _use_resource_key(c, body))
    elif kind == "rest":
        key = ("rest", "short" if body.strip().lower().startswith("short") else "long")
    elif kind == "heal":
        return next((s for s in skip if s == ("heal", "all")), None) or next((s for s in skip if s == ("heal", "once")), None)
    else:
        return None
    return key if key in skip else None


def _apply_one(kind: str, body: str, c: Character) -> dict:
    nums = _NUM_RE.findall(body)

    if kind == "damage":
        if not nums:
            return {"kind": kind, "text": f"Unreadable damage: {body}", "ok": False}
        return _damage(c, body, max(0, int(float(nums[0]))))

    if kind == "heal":
        if not nums:
            return {"kind": kind, "text": f"Unreadable healing: {body}", "ok": False}
        amount = max(0, int(float(nums[0])))
        if c.dead:
            return {"kind": kind, "text": "Can't heal a dead character", "ok": False, "refused": True}
        was_down = c.hp == 0
        c.hp = min(c.max_hp, c.hp + amount)
        text = f"+{amount} HP"
        if was_down and c.hp > 0:
            rules.regain_consciousness(c)
            text += ", conscious again"
        return {"kind": kind, "text": text, "ok": True}

    if kind in ("temp hp", "temphp"):
        if not nums:
            return {"kind": "temp hp", "text": f"Unreadable temp HP: {body}", "ok": False}
        amount = max(0, int(float(nums[0])))
        c.temp_hp = max(c.temp_hp, amount)  # temporary HP doesn't stack
        return {"kind": "temp hp", "text": f"{amount} temp HP", "ok": True}

    if kind == "cast":
        return _cast(c, body)

    if kind == "use":
        return _use(c, body)

    if kind == "concentration":
        ended = rules.end_concentration(c)
        if not ended:
            return {"kind": kind, "text": "Not concentrating on anything", "ok": False}
        return {"kind": kind, "text": f"Concentration on {ended} ends", "ok": True}

    if kind == "rest":
        return _rest(c, body)

    if kind == "item":
        verb, name, qty = _parse_item(body)
        if not name:
            return {"kind": kind, "text": f"Unreadable item: {body}", "ok": False}
        idx = _find_item(c.inventory, name)
        if verb == "add":
            if idx is None:
                c.inventory.append(_fmt_item(name, qty if qty > 1 else None))
            else:
                base, count = _split_count(c.inventory[idx])
                c.inventory[idx] = _fmt_item(base, (count or 1) + qty)
            return {"kind": kind, "verb": "add", "target": _norm(name),
                    "text": f"Gained {name}" + (f" x{qty}" if qty > 1 else ""), "ok": True}
        if idx is None:
            return {"kind": kind, "verb": "remove", "target": _norm(name),
                    "text": f"Couldn't remove {name}: not in inventory", "ok": False}
        base, count = _split_count(c.inventory[idx])
        if count is not None and count > qty:
            c.inventory[idx] = _fmt_item(base, count - qty)
        else:
            c.inventory.pop(idx)
        return {"kind": kind, "verb": "remove", "target": _norm(name),
                "text": f"Lost {base}" + (f" x{qty}" if qty > 1 else ""), "ok": True}

    if kind == "gold":
        if not nums:
            return {"kind": kind, "text": f"Unreadable gold: {body}", "ok": False}
        amount = float(nums[0])
        if re.search(r"\bsp\b|silver", body, re.I):
            amount /= 10
        elif re.search(r"\bcp\b|copper", body, re.I):
            amount /= 100
        if c.gold + amount < 0:
            return {"kind": kind, "text": f"Not enough gold to pay {fmt_gold(-amount)}", "ok": False}
        c.gold = round(c.gold + amount, 2)
        sign = "+" if amount >= 0 else "-"
        return {"kind": kind, "text": f"{sign}{fmt_gold(abs(amount))}", "ok": True}

    if kind == "condition":
        verb, _, rest = body.partition(" ")
        if verb.lower() not in ("add", "remove", "+", "-"):
            verb, rest = "add", body
        name = rest.strip().title()
        if not name:
            return {"kind": kind, "text": f"Unreadable condition: {body}", "ok": False}
        if re.fullmatch(r"exhaustion(?:\s+\d+)?", name, re.IGNORECASE):  # a counter, not a condition
            lvl = re.search(r"\d+", name)
            removing = verb.lower() in ("remove", "-")
            if removing:  # remove: one level, or N levels
                c.exhaustion = max(0, c.exhaustion - (int(lvl.group()) if lvl else 1))
            else:  # add N: set to exactly N (0-6); add: one more level
                c.exhaustion = min(6, int(lvl.group())) if lvl else min(6, c.exhaustion + 1)
            return {"kind": kind, "verb": "remove" if removing else "add", "target": "exhaustion",
                    "text": f"Exhaustion {c.exhaustion}" if c.exhaustion else "No longer exhausted", "ok": True}
        existing = next((x for x in c.conditions if x.lower() == name.lower()), None)
        if verb.lower() in ("remove", "-"):
            if existing:
                c.conditions.remove(existing)
            return {"kind": kind, "verb": "remove", "target": name.lower(), "text": f"No longer {name}", "ok": True}
        if not existing:
            c.conditions.append(name)
        return {"kind": kind, "verb": "add", "target": name.lower(), "text": name, "ok": True}

    if kind == "xp":
        if not nums:
            return {"kind": kind, "text": f"Unreadable XP: {body}", "ok": False}
        amount = max(0, int(float(nums[0])))
        c.xp += amount
        text = f"+{amount} XP"
        while (nxt := xp_for_next_level(c.level)) is not None and c.xp >= nxt:
            level = c.level
            text += ". " + _level_up(c)
            if c.level == level:  # refused: don't try again
                break
        return {"kind": kind, "text": text, "ok": True}

    if kind in ("level up", "levelup"):
        if c.level >= 20:
            return {"kind": "level up", "text": "Already level 20", "ok": False}
        level, xp = c.level, c.xp
        if (nxt := xp_for_next_level(c.level)) is not None:
            c.xp = max(c.xp, nxt)
        text = _level_up(c)
        if c.level == level:
            c.xp = xp
            return {"kind": "level up", "text": text, "ok": False}
        return {"kind": "level up", "text": text, "ok": True}

    if kind == "set":
        m = re.match(r"^(.*?)\s*(?:to\s+)?([+-]?\d+)$", body)
        if not m:
            return {"kind": kind, "text": f"Unreadable change: {body}", "ok": False}
        field_name, raw = m.group(1).strip().lower(), m.group(2)
        relative = raw[0] in "+-"
        value = int(raw)
        ability = resolve_ability(field_name)
        if ability in ABILITIES:
            old = c.abilities.get(ability, 10)
            c.abilities[ability] = max(1, min(30, old + value if relative else value))
            return {"kind": kind, "text": f"{ability.title()} {old} → {c.abilities[ability]}", "ok": True}
        attr = _SET_FIELDS.get(field_name)
        if not attr:
            return {"kind": kind, "text": f"Can't change {field_name}", "ok": False}
        old = getattr(c, attr)
        new = max(0, old + value if relative else value)
        setattr(c, attr, new)
        if attr == "max_hp":
            c.hp = min(c.hp + max(0, new - old), new)
        label = {"ac": "AC", "speed": "Speed", "max_hp": "Max HP"}[attr]
        return {"kind": kind, "text": f"{label} {old} → {new}", "ok": True}

    return {"kind": kind, "text": f"Unknown change: {kind} {body}", "ok": False}


def item_key(body: str) -> tuple[str, str]:
    """(verb, normalized name) for an item tag body, for comparing changes."""
    verb, name, _ = _parse_item(body)
    return verb, _norm(name)


def apply_tags(text: str, character: Character, skip: list[tuple[str, str]] | None = None) -> tuple[Character, list[dict]]:
    """Apply every sheet tag in the DM's text. Returns the updated copy and a change log.

    `[[xp N]]` is the amount gained (never a total) and levels the hero up by itself at the 5e thresholds, so a
    `[[level up]]` in the same reply as an `[[xp]]` that levelled the hero is ignored (it would be a second level).
    Tags that repeat something the app already did for the player's declared action (see `duplicate_of`)
    are not applied again; they show up in the log as {"duplicate": True, "ok": False}."""
    c = character.model_copy(deep=True)
    pending = list(skip or [])
    changes = []
    xp_levelled = False
    xp_before_level_up = None  # the hero's XP before a [[level up]] in this reply raised it to the threshold
    for kind, body in parse_tags(text):
        hit = duplicate_of(kind, body, c, pending) if pending else None
        if hit is not None:
            if hit != ("heal", "all"):
                pending.remove(hit)
            changes.append({"kind": kind, "text": f"{kind} {body}".strip(), "ok": False, "duplicate": True})
            continue
        if kind in ("level up", "levelup") and xp_levelled:
            # The XP the same reply awarded already levelled the hero; a second [[level up]] would be a free extra level.
            changes.append({"kind": "level up", "text": "level up ignored: the XP just awarded already levelled the hero",
                            "ok": False, "duplicate": True})
            continue
        level_before, xp_before = c.level, c.xp
        if kind == "xp" and xp_before_level_up is not None:
            # [[level up]] then [[xp N]]: count N from the XP the hero had, as the other order does, so the
            # level-up's bump to the threshold isn't added on top of the award.
            c.xp = xp_before_level_up
            changes.append(_apply_one(kind, body, c))
            c.xp = max(c.xp, xp_before)
        else:
            changes.append(_apply_one(kind, body, c))
        if kind == "xp" and c.level > level_before:
            xp_levelled = True
        if kind in ("level up", "levelup") and c.level > level_before and xp_before_level_up is None:
            xp_before_level_up = xp_before
    return c, changes
