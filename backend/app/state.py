"""Character-sheet tags the DM writes inline, and applying them to the sheet.

Unlike roll tags these don't pause the DM; they're applied when its turn is saved:
    [[damage 7 slashing]]  [[heal 5]]  [[temp hp 5]]
    [[item add Potion of Healing]]  [[item add Arrows x20]]  [[item remove Bram's letter]]
    [[gold +25]]  [[gold -2]]
    [[condition add Poisoned]]  [[condition remove Poisoned]]
    [[xp 50]]  [[level up]]
    [[set strength 17]]  [[set ac +1]]
"""

from __future__ import annotations

import re

from .character import ABILITIES, Character, ability_mod, fmt_gold, resolve_ability, xp_for_next_level

STATE_TAG_RE = re.compile(
    r"\[\[\s*(damage|heal|temp\s*hp|item|gold|condition|xp|level\s*up|set)\b\s*(.*?)\]\]",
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


def strip_tags(text: str) -> str:
    return STATE_TAG_RE.sub("", text)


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
    c.level = min(20, c.level + 1)
    m = re.fullmatch(r"\s*(\d+)d(\d+)\s*", c.hit_dice)
    gain = max(1, ability_mod(c.abilities.get("constitution", 10)) + (int(m.group(2)) // 2 + 1 if m else 5))
    if m:
        c.hit_dice = f"{int(m.group(1)) + 1}d{m.group(2)}"
    c.max_hp += gain
    c.hp += gain
    return f"Level {c.level}! +{gain} max HP. Check your class features for this level."


def _apply_one(kind: str, body: str, c: Character) -> dict:
    nums = _NUM_RE.findall(body)

    if kind == "damage":
        if not nums:
            return {"kind": kind, "text": f"Unreadable damage: {body}", "ok": False}
        amount = max(0, int(float(nums[0])))
        dtype = _NUM_RE.sub("", body, count=1).replace("damage", "").strip()
        absorbed = min(c.temp_hp, amount)
        c.temp_hp -= absorbed
        c.hp = max(0, c.hp - (amount - absorbed))
        text = f"-{amount} HP" + (f" {dtype}" if dtype else "")
        if absorbed:
            text += f" ({absorbed} absorbed by temp HP)"
        if c.hp == 0 and "Unconscious" not in c.conditions:
            c.conditions.append("Unconscious")
            text += ". Down to 0 HP: unconscious"
        return {"kind": kind, "text": text, "ok": True}

    if kind == "heal":
        if not nums:
            return {"kind": kind, "text": f"Unreadable healing: {body}", "ok": False}
        amount = max(0, int(float(nums[0])))
        was_down = c.hp == 0
        c.hp = min(c.max_hp, c.hp + amount)
        text = f"+{amount} HP"
        if was_down and c.hp > 0 and "Unconscious" in c.conditions:
            c.conditions.remove("Unconscious")
            text += ", conscious again"
        return {"kind": kind, "text": text, "ok": True}

    if kind in ("temp hp", "temphp"):
        if not nums:
            return {"kind": "temp hp", "text": f"Unreadable temp HP: {body}", "ok": False}
        amount = max(0, int(float(nums[0])))
        c.temp_hp = max(c.temp_hp, amount)  # temporary HP doesn't stack
        return {"kind": "temp hp", "text": f"{amount} temp HP", "ok": True}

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
            text += ". " + _level_up(c)
        return {"kind": kind, "text": text, "ok": True}

    if kind in ("level up", "levelup"):
        if c.level >= 20:
            return {"kind": "level up", "text": "Already level 20", "ok": False}
        if (nxt := xp_for_next_level(c.level)) is not None:
            c.xp = max(c.xp, nxt)
        return {"kind": "level up", "text": _level_up(c), "ok": True}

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


def apply_tags(text: str, character: Character) -> tuple[Character, list[dict]]:
    """Apply every sheet tag in the DM's text. Returns the updated copy and a change log."""
    c = character.model_copy(deep=True)
    changes = [_apply_one(kind, body, c) for kind, body in parse_tags(text)]
    return c, changes
