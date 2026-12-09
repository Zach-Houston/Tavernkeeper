"""Keeps the DM's numbers on the app's dice.

Left alone the DM rolls a monster's damage with the wrong dice (1d8+4 for a greatclub that does 2d8+4),
rolls it twice, or skips the roll and writes an invented [[damage 13]]. Before a DM reply is saved the
app corrects what it can from the bestiary and the rolls already made:

- a monster's attack or damage [[roll]] tag gets the dice of its stat block action, and an identical
  repeated damage roll for a creature without Multiattack is dropped; a roll that is one of the action's
  riders (the spider's 2d8 poison, a "plus 7 (2d6) fire damage") keeps the rider's own dice;
- a [[damage N]] for the hero uses the total of the monster damage roll made for it (or, when the DM
  skipped the roll after a hit, a roll the app makes from the stat block now);

- a monster's damage roll after a natural 20 on the hero doubles the stat-block dice (modifier once); each
  damage roll is matched to its own attack roll, so a multiattack with one crit doubles only that hit.

Every correction returns a note for the DM's next update.
"""

from __future__ import annotations

import json
import random
import re
from functools import lru_cache

from . import combat, content, dice, rolls
from .character import Character

_ROLL_TAG_RE = re.compile(r"\[\[\s*roll\b\s*(.*?)\]\]", re.IGNORECASE | re.DOTALL)
_DAMAGE_TAG_RE = re.compile(r"\[\[\s*damage\b\s*(.*?)\]\]", re.IGNORECASE | re.DOTALL)
_ATTACK_LINE_RE = re.compile(r"([+-]\d+)\b.*?Hit: \d+ \((\d+d\d+(?:\s*[+-]\s*\d+)?)\)")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower()).strip()


def _find_monster(label: str, campaign: dict) -> dict | None:
    """The bestiary creature a roll label names ("Goblin 2 scimitar attack"): the creatures in this
    scene first, then the whole bestiary; the longest name wins."""
    words = f" {_norm(label)} "
    known = content.monsters()
    scene_ids = [c.get("monster") for c in (campaign.get("combat") or {}).get("combatants", []) if c.get("monster")]
    scene_ids += list(campaign.get("monsters") or [])
    for pool in ([known[i] for i in dict.fromkeys(scene_ids) if i in known], list(known.values())):
        hits = [m for m in pool if f" {_norm(m['name'])} " in words]
        if hits:
            return max(hits, key=lambda m: len(m["name"]))
    for c in (campaign.get("combat") or {}).get("combatants", []):  # a named creature on the tracker ("Varga")
        if c.get("monster") in known and not c.get("hero") and c.get("name") and f" {_norm(c['name'])} " in words:
            return known[c["monster"]]
    return None


def stat_block_attack(label: str, campaign: dict) -> tuple[dict, dict, int, str] | None:
    """(monster, action, attack bonus, damage dice) for a label such as "Ogre greatclub damage"."""
    monster = _find_monster(label, campaign)
    if monster is None:
        return None
    words = f" {_norm(label)} "
    for action in monster.get("actions", []):
        if f" {_norm(action['name'])} " in words and (m := _ATTACK_LINE_RE.search(action["text"])):
            return monster, action, int(m.group(1)), re.sub(r"\s+", "", m.group(2))
    return None


_RIDER_RE = re.compile(r"\((\d+d\d+(?:\s*[+-]\s*\d+)?)\)\s+([a-z]+)\s+damage", re.IGNORECASE)
_SAVE_WORD_RE = re.compile(r"\b(?:save|saving throw)\b", re.IGNORECASE)
_RIDER_LABEL_RE = re.compile(r"\b(?:extra|rider|additional|bonus damage|failed|failure|fails?|saving throw|save)\b", re.IGNORECASE)


def riders(action: dict) -> list[tuple[str, str, bool]]:
    """The extra damage of a stat block attack besides its primary damage: [(dice, damage type, save based)].
    "plus 7 (2d6) fire damage" comes from the hit itself (a critical hit doubles it); the spider's "DC 11
    Constitution save, taking 9 (2d8) poison damage on a failure" comes from the save, which a crit doesn't touch."""
    text = action.get("text", "")
    first = _ATTACK_LINE_RE.search(text)
    if not first:
        return []
    out = []
    for m in _RIDER_RE.finditer(text, first.end()):
        out.append((re.sub(r"\s+", "", m.group(1)), m.group(2).lower(), bool(_SAVE_WORD_RE.search(text[first.end():m.start()]))))
    return out


_STRONG_RIDER_RE = re.compile(r"\b(?:extra|rider|additional|bonus damage|failed|failure|fails?)\b", re.IGNORECASE)
_DAMAGE_WORD_RE = re.compile(r"\b(?:damage|dmg)\b", re.IGNORECASE)


def _looks_primary(got: tuple, label: str, action: dict, am: re.Match) -> bool:
    """True when a roll with the wrong dice still reads as the action's primary damage: it carries the attack's
    own damage modifier, or the label says "damage" (not "extra"/"failed save") without the rider's type."""
    primary = _canon(am.group(2))
    if primary and primary[1] and got[1] == primary[1]:
        return True
    return bool(_DAMAGE_WORD_RE.search(label)) and not _STRONG_RIDER_RE.search(label)


def rider_roll(expr: str, label: str, campaign: dict) -> tuple[dict, dict, int, str, bool, str] | None:
    """(monster, action, attack bonus, rider dice, save based, instance) when the roll `expr` labelled `label` is a
    rider of a stat block action: its dice are the rider's (doubled or not), or the label names the rider's damage
    type or says "extra damage" / "on a failed save" and the dice are not the action's primary damage."""
    monster = _find_monster(label, campaign)
    if monster is None:
        return None
    got = _canon(expr)
    if not got or (len(got[0]) == 1 and got[0][0][2] == 20):
        return None
    words = f" {_norm(label)} "
    cands = [(a, am) for a in monster.get("actions", []) if (am := _ATTACK_LINE_RE.search(a["text"])) and riders(a)]
    named = [(a, am) for a, am in cands if f" {_norm(a['name'])} " in words]
    for action, am in (named or cands):
        if got in (_canon(am.group(2)), _canon(dice.double_dice(am.group(2)))):
            continue  # the primary damage
        for dice_text, dtype, saved in riders(action):
            by_dice = got in (_canon(dice_text), _canon(dice.double_dice(dice_text)))
            by_words = f" {dtype} " in words or (bool(_RIDER_LABEL_RE.search(label)) and len(riders(action)) == 1
                                                 and not _looks_primary(got, label, action, am))
            if by_dice or by_words:
                return monster, action, int(am.group(1)), dice_text, saved, _instance(label, monster, campaign)
    return None


def _has_multiattack(monster: dict) -> bool:
    return any(a["name"].lower() == "multiattack" for a in monster.get("actions", []))


def _canon(expr: str) -> tuple | None:
    """The dice of `expr` as a comparable value, whatever the order, case or spacing ("3 + 1D12" == "1d12+3")."""
    try:
        terms = dice.parse(expr)
    except dice.DiceError:
        return None
    parts = sorted((t.sign, t.count, t.sides, t.keep or "", t.keep_n or 0) for t in terms if t.is_dice)
    return tuple(parts), sum(t.sign * t.constant for t in terms if not t.is_dice)


_NOT_AN_ATTACK_RE = re.compile(r"\b(?:save|saving|check|initiative|death)\b", re.IGNORECASE)
_HIT_WORD_RE = re.compile(r"\b(?:hit|hits|strike|strikes|swing|swings|slash|slashes|damage|dmg)\b", re.IGNORECASE)
_HIT_POINTS_RE = re.compile(r"\b(?:hit\s*points?|hp)\b", re.IGNORECASE)
_TARGET_RE = re.compile(r"\b(?:vs\.?|against|on|at)\s+(.+)$", re.IGNORECASE)
_GENERIC_WORDS = {"damage", "dmg", "hit", "hits", "strike", "strikes", "attack", "the", "a", "vs", "ac", "against", "on", "at"}


@lru_cache
def _spell_names() -> tuple[str, ...]:
    data = json.loads((content.SRD_DIR / "spells.json").read_text(encoding="utf-8"))
    return tuple(f" {_norm(s['name'])} " for s in data)


def _names_a_spell(label: str, monster: dict) -> bool:
    words = f" {_norm(label).replace(_norm(monster['name']), ' ')} "
    return any(name in words for name in _spell_names())


def _targets_a_creature(label: str) -> bool:
    """True when the label's "vs X" / "on X" target is a bestiary creature, not the hero ("Longsword damage vs Wolf")."""
    other = _TARGET_RE.search(_AC_CLAUSE_RE.sub("", label))
    if not other:
        return False
    target = f" {_norm(other.group(1))} "
    return any(f" {_norm(m['name'])} " in target for m in content.monsters().values())


def _bare_label(label: str, monster: dict) -> bool:
    """True when the label is only the creature and a hit/damage word ("Wolf damage", "Goblin 2 hits vs AC 15")."""
    rest = _norm(_AC_CLAUSE_RE.sub("", label)).replace(_norm(monster["name"]), " ")
    return all(w in _GENERIC_WORDS or w.isdigit() for w in rest.split())


def _instance(label: str, monster: dict, campaign: dict) -> str:
    """Which creature of its type a label means: "2" for "Goblin 2", the tracker name ("varga") for a named one, ""
    when the label says only the type."""
    name = _norm(monster["name"])
    m = re.search(rf"\b{re.escape(name)}\s*#?\s*(\d+)\b", _norm(label))
    if m:
        return m.group(1)
    words = f" {_norm(label)} "
    best = ""
    for c in (campaign.get("combat") or {}).get("combatants", []):
        n = _norm(str(c.get("name", "")))
        if n and n != name and not c.get("hero") and f" {n} " in words and len(n) > len(best):
            best = n
    return best


def _rider_aimed_elsewhere(label: str, monster: dict) -> bool:
    """A rider roll that names a spell or targets another creature is not the monster's damage to the hero."""
    return _names_a_spell(label, monster) or _targets_a_creature(label)


def _primary_with_save_word(expr: str, label: str, campaign: dict) -> bool:
    """A damage roll for a named attack that merely mentions its save ("Giant Spider bite, DC 11 Con save"): it has
    the attack's own damage modifier, so it is the primary damage written with the wrong dice, not a saving throw."""
    if re.search(r"\b(?:check|initiative|death)\b", label, re.IGNORECASE):
        return False
    found = stat_block_attack(label, campaign)
    got = _canon(expr)
    primary = _canon(found[3]) if found else None
    return bool(got and primary and got[0] and primary[1] and got[1] == primary[1] and got[0][0][2] != 20)


def classify(expr: str, label: str, campaign: dict) -> tuple[str, dict, dict, int, str, str] | None:
    """(role, monster, action, attack bonus, stat-block damage dice, instance) for a monster roll, or None when it
    isn't one. role is "attack" or "damage". The creature comes from the label; the action from the label or, when
    the label only says "Orc hits", from the dice (the action whose damage dice the roll has, doubled or not, in any
    order or spacing) or, for a bare "Wolf damage", the creature's only attack. A label needn't say "damage" or
    "attack". A roll that names a spell, targets another creature or is about hit points is never taken for one
    unless its dice are the creature's. instance is "2" for "Goblin 2", a tracker name, or "" for just the type."""
    if (rider := rider_roll(expr, label, campaign)) is not None:
        if _rider_aimed_elsewhere(label, rider[0]):
            return None
        monster, action, bonus, dmg, _, inst = rider
        return "damage", monster, action, bonus, dmg, inst
    if _NOT_AN_ATTACK_RE.search(label) and not _primary_with_save_word(expr, label, campaign):
        return None
    monster = _find_monster(label, campaign)
    if monster is None:
        return None
    words = f" {_norm(label)} "
    actions = [(a, m) for a in monster.get("actions", []) if (m := _ATTACK_LINE_RE.search(a["text"]))]
    named = [(a, m) for a, m in actions if f" {_norm(a['name'])} " in words]
    got = _canon(expr)
    is_d20 = bool(got) and len(got[0]) == 1 and got[0][0][2] == 20
    plain = _HIT_POINTS_RE.sub(" ", label)  # "hit points" is not a hit
    if named:
        pick = named[0]
    elif _names_a_spell(label, monster) or _targets_a_creature(label) or _HIT_POINTS_RE.search(label):
        return None
    elif is_d20 or not got:
        if len(actions) != 1 or not (_HIT_WORD_RE.search(plain) or "attack" in plain.lower()):
            return None
        pick = actions[0]
    else:
        match = [(a, m) for a, m in actions if got in (_canon(m.group(2)), _canon(dice.double_dice(m.group(2))))]
        if len(match) == 1:
            pick = match[0]
        elif not match and len(actions) == 1 and _bare_label(label, monster) and _HIT_WORD_RE.search(plain):
            pick = actions[0]
        else:
            return None
    action, m = pick
    low = label.lower()
    role = "damage" if "damage" in low or (not is_d20 and "attack" not in low) else "attack"
    return role, monster, action, int(m.group(1)), re.sub(r"\s+", "", m.group(2)), _instance(label, monster, campaign)


def _with_words(label: str, *words: str) -> str:
    """`label` with each of `words` added (before a "vs <target>" clause) unless it already has them."""
    have = f" {_norm(label)} "
    extra = " ".join(w for w in words if f" {_norm(w)} " not in have)
    if not extra:
        return label
    m = re.search(r"\s+(?:vs\.?|against|at|on)\s", label, re.IGNORECASE)
    return f"{label[:m.start()]} {extra}{label[m.start():]}" if m else f"{label} {extra}"


def attacks_first(requests: list, campaign: dict) -> list:
    """`requests` with the monster attack rolls ahead of the monster damage rolls (each group in its own order),
    so a damage roll the DM wrote before its attack is still rolled after it and can see a natural 20."""
    def rank(req) -> int:
        c = classify(req.expression, req.label or "", campaign) if req.kind == "roll" else None
        return 1 if c and c[0] == "damage" else 0
    return sorted(requests, key=rank)


def _tag_label(tag: str) -> tuple[str, str]:
    expr, _, label = _ROLL_TAG_RE.match(tag).group(1).partition("|")
    return expr.strip(), label.strip()


def fix_monster_rolls(text: str, campaign: dict) -> tuple[str, list[str]]:
    """Give a monster's attack and damage [[roll]] tags the dice of its stat block, and drop an identical
    repeated damage roll (unless the creature has Multiattack)."""
    notes: list[str] = []
    seen: set[str] = set()

    def fix(m: re.Match) -> str:
        tag = m.group(0)
        expr, label = _tag_label(tag)
        found = classify(expr, label, campaign)
        if found is None:
            return tag
        role, monster, action, bonus, dmg, _ = found
        want = dice.normalize(dmg) if role == "damage" else dice.normalize(f"1d20{bonus:+d}")
        new_label = _with_words(label, action["name"], role)  # so the chat and the pairing can read the roll
        key = f"{want}|{new_label.lower()}"
        if role == "damage" and key in seen and not _has_multiattack(monster):
            notes.append(f"The app dropped a repeated {monster['name']} {action['name']} damage roll: one hit means one damage roll.")
            return ""
        seen.add(key)
        same = dice.normalize(expr) == want
        if same and new_label == label:
            return tag
        if not same:
            notes.append(f"The app rolled {monster['name']}'s {action['name']} {role} as {want} (its stat block), not {expr}.")
        return f"[[roll {want} | {new_label}]]"

    return _ROLL_TAG_RE.sub(fix, text), notes


def _window(messages: list[dict]) -> list[dict]:
    """The monster dice rolled since the hero last acted and since damage was last applied to the hero."""
    window: list[dict] = []
    for m in reversed(messages):
        d = m.get("data") or {}
        if m["role"] == "player" or (m["role"] == "roll" and d.get("by") == "player"):
            break
        if m["role"] == "dm" and not d.get("referee") and any(
                c.get("kind") == "damage" and c.get("ok") for c in d.get("changes", [])):
            break  # an earlier reply already applied the damage these rolls were for
        if m["role"] == "roll" and d.get("by") == "dm" and d.get("roll"):
            window.append(m)
    window.reverse()
    return window


def _hits(roll: dict, hero: Character) -> bool:
    nat = roll.get("natural")
    return nat == 20 or (nat != 1 and roll["total"] >= hero.ac)


_OTHER_TARGET_RE = re.compile(r"\b(?:vs\.?|against|on|at)\s+(.+)$", re.IGNORECASE)


_AC_CLAUSE_RE = re.compile(r"\b(?:vs\.?|against|at)\s+AC\s*\d+", re.IGNORECASE)


def _hero_names(hero: Character) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", hero.name.lower()) if len(w) > 2} | {"you", "hero"}


def _aimed_elsewhere(label: str, names: set[str]) -> bool:
    """True when a roll label names a target other than the hero ("... damage vs Bram"); "vs AC 18" is not one."""
    other = _OTHER_TARGET_RE.search(_AC_CLAUSE_RE.sub("", label))
    return bool(other and not names & set(re.findall(r"[a-z]+", other.group(1).lower())))


def _damage_on_hero(window: list[dict], hero: Character) -> list[dict]:
    """The damage rolls in `window` that land on the hero: not damage after an attack that missed, and not
    damage whose label names another target ("Ogre greatclub damage vs Bram")."""
    names = _hero_names(hero)
    out: list[dict] = []
    last_attack_hit: bool | None = None
    for r in window:
        label = str(r.get("label", ""))
        low = label.lower()
        if "damage" in low:
            if _aimed_elsewhere(label, names):
                continue
            if last_attack_hit is False:
                continue
            out.append(r)
        elif "attack" in low and not _aimed_elsewhere(label, names):  # an attack on someone else says nothing here
            last_attack_hit = _hits(r, hero)
    return out


def crit_request(req: rolls.RollRequest, campaign: dict, messages: list[dict], hero: Character) -> rolls.RollRequest:
    """The monster damage roll `req`, with its dice doubled when the attack it belongs to was a natural 20 on
    the hero (SRD 5.1: roll all the damage dice twice, add the modifier once). Attack and damage rolls are
    paired in the order they were rolled since the hero last acted: a damage roll takes the oldest unpaired
    attack of the same creature and action that hit the hero (an attack written later in the same reply is
    rolled first: see attacks_first). Creature and action come from the label and the stat block, so a label
    without "damage", or dice in another order or already doubled, still pair. `messages` are the chat messages so far."""
    label = req.label or ""
    block = classify(req.expression, label, campaign)
    if block is None or block[0] != "damage":
        return req
    rider = rider_roll(req.expression, label, campaign)
    if rider is not None and rider[4]:
        return req  # a save based rider (the spider's poison) comes from the save, not the attack roll
    mate = paired_attack(req, campaign, messages, hero)
    if mate is None or mate.get("natural") != 20:
        return req
    return rolls.RollRequest(kind=req.kind, raw=req.raw, expression=dice.normalize(dice.double_dice(block[4])),
                             label=label)  # the stat-block dice doubled, even if the DM wrote them doubled already


def paired_attack(req: rolls.RollRequest, campaign: dict, messages: list[dict], hero: Character) -> dict | None:
    """The attack roll on the hero that the monster damage roll `req` pairs with (see crit_request), or None."""
    label = req.label or ""
    block = classify(req.expression, label, campaign)
    if block is None or block[0] != "damage":
        return None
    names = _hero_names(hero)

    def aimed_elsewhere(text: str) -> bool:
        return _aimed_elsewhere(text, names)

    def key(roll: dict) -> tuple[str, str, str] | None:
        b = classify(str((roll.get("roll") or {}).get("expression", "")), str(roll.get("label", "")), campaign)
        return (b[1]["name"], b[2]["name"], b[5]) if b else None

    def same(a: tuple, b: tuple) -> bool:  # the same creature type and action, and the same one of them if both say
        return a is not None and b is not None and a[:2] == b[:2] and (a[2] == b[2] or not a[2] or not b[2])

    mine = (block[1]["name"], block[2]["name"], block[5])
    pending: list[dict] = []  # attacks that hit the hero and have no damage roll yet
    spent: list[dict] = []  # attacks whose primary damage is rolled: a rider from the hit still pairs with them
    for m in _window(messages):
        r = m["data"]
        text = str(r.get("label", ""))
        found = classify(str((r.get("roll") or {}).get("expression", "")), text, campaign)
        if found is None:
            continue
        if found[0] == "damage":
            if aimed_elsewhere(text) or rider_roll(str((r.get("roll") or {}).get("expression", "")), text, campaign):
                continue  # a rider is extra damage of the same hit: the primary damage still pairs with the attack
            k = (found[1]["name"], found[2]["name"], found[5])
            idx = next((i for i, a in enumerate(pending) if same(key(a), k)), None)
            if idx is not None:
                spent.append(pending.pop(idx))
        elif not aimed_elsewhere(text) and _hits(r, hero):
            pending.append(r)
    if aimed_elsewhere(label):
        return None
    found = next((a for a in pending if same(key(a), mine)), None)
    rider = rider_roll(req.expression, label, campaign)
    if found is None and rider is not None and not rider[4]:
        found = next((a for a in reversed(spent) if same(key(a), mine)), None)
    return found


_CRIT_WORD_RE = re.compile(r"\bcrit(?:ical)?\b", re.IGNORECASE)


def damage_key(req: rolls.RollRequest, campaign: dict) -> tuple[str, str, str] | None:
    """(creature, action, instance) of a monster damage roll, or None."""
    block = classify(req.expression, req.label or "", campaign)
    return (block[1]["name"], block[2]["name"], block[5]) if block and block[0] == "damage" else None


def repeats_doubled_crit(req: rolls.RollRequest, campaign: dict, doubled: list[tuple[tuple, str]],
                         messages: list[dict], hero: Character) -> str | None:
    """The label of the damage roll this reply already doubled for a crit that `req` repeats, or None. A DM who
    splits a monster's crit into its damage and a "crit damage" roll of the same dice ("1d12+3" twice, or the extra
    "1d12") is asking again for the dice the app already doubled. Other dice (a 2d8 poison rider) are their own
    damage, and a roll with an attack of its own to pair with is never one of these (see crit_request)."""
    block = classify(req.expression, req.label or "", campaign)
    if block is None or block[0] != "damage" or rider_roll(req.expression, req.label or "", campaign):
        return None
    got, base = _canon(req.expression), _canon(block[4])
    if not got or not base or got[0] != base[0] or paired_attack(req, campaign, messages, hero) is not None:
        return None
    mine = (block[1]["name"], block[2]["name"], block[5])
    for key, label in doubled:
        if key and key[:2] == mine[:2] and (key[2] == mine[2] or not key[2] or not mine[2]) and (
                _CRIT_WORD_RE.search(req.label or "") or _CRIT_WORD_RE.search(label)):
            return label
    return None


def fix_hero_damage(text: str, campaign: dict, messages: list[dict], hero: Character,
                    rng: random.Random | None = None) -> tuple[str, list[dict], list[str]]:
    """Make [[damage N]] for the hero equal the monster damage that was rolled. Returns (text, damage
    rolls the app made itself, notes); the caller records those rolls before the reply."""
    tags = list(_DAMAGE_TAG_RE.finditer(text))
    if not tags or any(True for _ in _ROLL_TAG_RE.finditer(text)):
        return text, [], []  # nothing to fix, or the reply still has dice to roll before it can apply damage
    window = [m["data"] for m in _window(messages)]
    attacks = [r for r in window if "damage" not in str(r.get("label", "")).lower() and "attack" in str(r.get("label", "")).lower()]
    damage_rolls = _damage_on_hero(window, hero)
    made: list[dict] = []
    totals = [int(r["total"]) for r in damage_rolls]

    if not totals:  # the DM skipped the damage roll after a hit: roll it from the stat block now
        for atk in attacks:
            if not _hits(atk, hero):
                continue
            block = stat_block_attack(str(atk["label"]), campaign)
            if block is None:
                continue
            monster, action, _, dmg = block
            crit = atk.get("natural") == 20
            expr = dice.double_dice(dmg) if crit else dmg
            label = f"{monster['name']} {action['name']} damage"
            result = rolls.resolve_dm(rolls.RollRequest(kind="roll", raw="", expression=dice.normalize(expr), label=label), rng)
            made.append(result)
        totals = [int(r["total"]) for r in made]
    if not totals:
        return text, [], []

    n = len(tags)
    wanted = [sum(totals)] if n == 1 and len(totals) > 1 else totals[:n]
    notes: list[str] = []
    out, last = [], 0
    for i, m in enumerate(tags):
        out.append(text[last:m.start()])
        body = m.group(1)
        if i < len(wanted):
            num = re.search(r"\d+", body)
            if num and int(num.group()) != wanted[i]:
                body = body[:num.start()] + str(wanted[i]) + body[num.end():]
                notes.append(f"The app changed your [[damage {num.group()}]] to {wanted[i]}, the total of the monster damage "
                             "roll. Use the rolled totals exactly.")
            elif not num:
                body = f"{wanted[i]} {body}".strip()
        out.append(f"[[damage {body.strip()}]]")
        last = m.end()
    out.append(text[last:])
    if made:
        notes.append("The app rolled the monster's damage from its stat block because your reply skipped the damage roll.")
    return "".join(out), made, notes


_RIDER_SAVE_RE = re.compile(r"DC (\d+) (Strength|Dexterity|Constitution|Intelligence|Wisdom|Charisma) sav", re.IGNORECASE)


def rider_save(text: str, campaign: dict, messages: list[dict], made: list[dict]) -> tuple[str, int] | None:
    """(ability, DC) of the save a monster's action forces on a hit (a ghoul's claws), when this reply applies
    that action's damage to the hero: the app asks for it, so the DM can't skip it."""
    if not _DAMAGE_TAG_RE.search(text):
        return None
    rolls_seen = [m["data"] for m in _window(messages)] + list(made)
    for r in reversed(rolls_seen):
        label = str(r.get("label", ""))
        if "damage" not in label.lower():
            continue
        block = stat_block_attack(label, campaign)
        if block and (m := _RIDER_SAVE_RE.search(block[1]["text"])):
            return m.group(2).title(), int(m.group(1))
    return None
