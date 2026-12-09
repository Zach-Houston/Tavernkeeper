"""The player's declared spell, feature or rest, applied by the app before the DM narrates.

The referee (referee.py) reports what the player says their hero casts, uses or does. This module
applies it to the sheet deterministically: it spends the slot or the use (or refuses), rolls any healing
the spell or feature gives the hero, and records what happened as a sheet line plus a note the DM reads
("The app cast Bless ... narrate it" / "The app refused ... narrate the attempt failing"). The DM's own
tag for the same action is then ignored as a duplicate (see state.apply_tags and engine._declared_skips).

Healing is rolled here, never by the DM: Cure Wounds and Healing Word (dice in spells.json), Second Wind
and Lay on Hands (class resources in rules.py). A refused cast or use heals nothing.
"""

from __future__ import annotations

import random
import re

from . import dice, rules, state
from .character import Character


def _heal(c: Character, label: str, expression: str, rng: random.Random | None) -> tuple[dict, dict | None]:
    """Roll `expression` and heal the hero. Returns (sheet change, roll result for the chat)."""
    r = dice.roll(expression, rng)
    total = max(0, r.total)
    before = c.hp
    change = state._apply_one("heal", str(total), c)
    gained = c.hp - before
    roll = {"by": "dm", "kind": "roll", "label": f"{label} healing", "roll": r.to_dict(), "total": total,
            "natural": r.natural,
            "summary": f"{label} healing: {dice.normalize(expression)} = {total} [{r.breakdown()}]"}
    if not change["ok"]:
        return change, roll
    change["text"] = f"+{gained} HP from {label} ({total} rolled)"
    change["amount"], change["rolled"] = gained, total
    return change, roll


def _heal_for_other(label: str, expression: str, rng: random.Random | None) -> tuple[dict, dict]:
    r = dice.roll(expression, rng)
    total = max(0, r.total)
    roll = {"by": "dm", "kind": "roll", "label": f"{label} healing", "roll": r.to_dict(), "total": total,
            "natural": r.natural,
            "summary": f"{label} healing: {dice.normalize(expression)} = {total} [{r.breakdown()}]"}
    return {"kind": "heal", "text": f"{label} heals someone else for {total}", "ok": True, "other": True, "rolled": total}, roll


def apply(character: Character, declared: dict, rng: random.Random | None = None, ruling: dict | None = None) -> dict | None:
    """Apply what the player declared to `character` (changed in place). Returns None if nothing was
    declared, else {"changes", "rolls", "note", "skip"}:
    - changes: sheet changes for the chat line (refused ones carry "refused": True)
    - rolls: dice results the app rolled (healing), to be recorded as the DM's dice
    - note: what the DM is told
    - skip: duplicates to ignore in the DM's reply, as tuples for state.apply_tags
    - mods: {"reckless": bool, "flurry": bool, "martial_arts": bool}, what the app does to the attack roll requests that follow
    `ruling` is the referee's ruling for the same action: Reckless Attack and Flurry of Blows need an attack.
    """
    c = character
    changes: list[dict] = []
    rolls_made: list[dict] = []
    notes: list[str] = []
    skip: list[tuple[str, str]] = []
    who = c.name
    mods = {"reckless": False, "flurry": False, "martial_arts": False}
    attacking = bool(ruling) and ruling.get("kind") == "attack"

    def record(change: dict, ok_note: str, refused_note: str) -> None:
        changes.append(change)
        notes.append(ok_note if change["ok"] else refused_note)

    if rest := declared.get("rest"):
        skip.append(("rest", rest))
        ch = state._rest(c, rest)
        record(ch, f"The app applied the {rest} rest {who} declared ({ch['text']}). Narrate it; no [[rest]] tag is needed.",
               f"The app refused the {rest} rest: {ch['text']}. Nothing was restored; narrate {who} unable to rest.")

    if spell := declared.get("spell"):
        body = spell + (f" at {rules.ordinal(declared['spell_level'])} level" if declared.get("spell_level") else "")
        ch = state._cast(c, body)
        skip.append(("cast", rules.spell_key(ch.get("spell") or spell)))
        if ch["ok"]:
            notes.append(f"The app cast {ch.get('spell', spell)} for {who}: {ch['text']}. Narrate the casting; no [[cast]] tag is needed.")
            expr = rules.spell_heal_expression(c, ch.get("spell", spell), ch.get("slot_level", 0))
            if expr:
                if declared.get("heals_self", True):
                    heal, roll = _heal(c, ch["spell"], expr, rng)
                    skip.append(("heal", "once"))
                    notes.append(_heal_note(c, heal, roll))
                else:
                    heal, roll = _heal_for_other(ch["spell"], expr, rng)
                    notes.append(f"The app rolled {roll['label']}: {roll['total']} ({roll['roll']['breakdown']}) for the creature "
                                 f"{who} healed. {who}'s own HP don't change; narrate it with that number.")
                changes.append(ch)
                changes.append(heal)
                rolls_made.append(roll)
            else:
                changes.append(ch)
        else:
            changes.append(ch)
            notes.append(f"The app refused the spell {who} declared: {ch['text']}. Nothing was spent and nothing happened; "
                         "narrate the attempt failing (the words fizzling, or the realisation it isn't there to cast).")
            if rules.spell_heal_expression(c, spell, 1):  # a healing spell: nothing heals, whatever the DM tags
                skip.append(("heal", "all"))

    if (feature_name := declared.get("feature")) and rules.ki_option(feature_name):
        skip.append(("use", rules.spell_key("Ki")))
        skip.append(("use", rules.spell_key(rules.ki_option(feature_name))))
    if declared.get("reckless"):
        _reckless(c, ruling, attacking, changes, notes, mods)

    if (feature := declared.get("feature")) and (option := rules.ki_option(feature)):
        _ki_option(c, option, attacking, changes, notes, mods)
    elif feature := declared.get("feature"):
        body = feature + (f" {declared['amount']}" if declared.get("amount") else "")
        ch = state._use(c, body)
        res = rules.find_resource(c, feature)
        skip.append(("use", rules.spell_key(res.name if res else feature)))
        heal_kind = rules.feature_heal(c, res.name) if res else ""
        if ch["ok"]:
            notes.append(f"The app spent {ch['text'].removeprefix('Used ')} for {who}. Narrate it; no [[use]] tag is needed.")
            changes.append(ch)
            if heal_kind and declared.get("heals_self", True):
                expr = str(ch["amount"]) if heal_kind == "points" else heal_kind
                heal, roll = _heal(c, res.name, expr, rng) if heal_kind != "points" else _heal_points(c, res.name, ch["amount"])
                skip.append(("heal", "once"))
                notes.append(_heal_note(c, heal, roll))
                changes.append(heal)
                if roll is not None:
                    rolls_made.append(roll)
        else:
            changes.append(ch)
            notes.append(f"The app refused the feature {who} declared: {ch['text']}. Nothing was spent and nothing happened; "
                         "narrate the attempt failing.")
            if heal_kind:
                skip.append(("heal", "all"))

    if declared.get("martial_arts"):
        _martial_arts(c, ruling, attacking, changes, notes, mods)

    if not changes:
        return None
    return {"changes": changes, "rolls": rolls_made, "note": " ".join(notes), "skip": skip, "mods": mods}


def _reckless(c: Character, ruling: dict | None, attacking: bool, changes: list[dict], notes: list[str], mods: dict) -> None:
    """Reckless Attack (barbarian 2): advantage on the melee Strength weapon attacks this turn, and attacks
    against the hero have advantage until their next turn. The app puts the advantage on the attack rolls."""
    who = c.name
    why = ""
    if not rules.has_reckless_attack(c):
        why = f"{who} doesn't have Reckless Attack"
    elif rules.cannot_act(c):
        why = f"{who} can't act ({rules.cannot_act(c)})"
    elif not attacking:
        why = "it is declared with the first attack of the turn, and there is no attack"
    elif not rules.reckless_applies(c, ruling.get("weapon", "")):
        why = "it only helps melee weapon attacks made with Strength"
    if why:
        changes.append({"kind": "feature", "text": f"Reckless Attack refused: {why}", "ok": False, "refused": True})
        notes.append(f"The app refused Reckless Attack: {why}. The attack is made normally; narrate it so.")
        return
    mods["reckless"] = True
    changes.append({"kind": "feature", "text": "Reckless Attack: advantage on melee Strength attacks this turn", "ok": True})
    notes.append(f"{who} attacks recklessly: the app rolls the melee Strength attacks this turn with advantage. Until "
                 f"{who}'s next turn every attack roll against {who} has advantage: roll the enemies' attacks with 2d20kh1.")


_BONUS_STRIKE_RE = re.compile(
    r"(?:bonus[- ]action\s+(?:unarmed\s+)?(?:strike|punch|kick)|bonus\s+(?:unarmed\s+)?(?:strike|punch|kick)"
    r"|unarmed\s+(?:strike|punch|kick)\s+(?:as|with|using)\s+(?:a|my)\s+bonus"
    r"|(?:punch|kick|jab|unarmed\s+strike)\s+(?:with\s+)?(?:my\s+)?(?:off[- ]?hand|free\s+hand)"
    r"|off[- ]?hand\s+(?:unarmed\s+)?(?:strike|punch|jab|kick)\b(?!\s+(?:with|using)\b)"
    r"|martial\s+arts\s+(?:strike|attack|bonus))", re.IGNORECASE)


_OOC_RE = re.compile(r"^\s*(\(|ooc\b|\[look\])", re.IGNORECASE)  # the same out-of-character test the referee uses


def wants_bonus_strike(text: str) -> bool:
    """True when the player's action clearly includes a bonus-action unarmed strike ("and a bonus unarmed strike",
    "punch with my off hand"). The referee reports it too; this catches what it misses. Out-of-character text
    (starting with "(" or "OOC") never counts; the caller applies it only to a monk."""
    if _OOC_RE.match(text):
        return False
    return bool(_BONUS_STRIKE_RE.search(text))


_MOVE_RE = re.compile(
    r"\b(?:walk|run|dash|sprint|rush|hurry|step|head|go|move|creep|sneak|advance|charge|dart)(?:s|es|ing)?\s+"
    r"(?:(?:over|up|across|back|quickly|carefully)\s+)*(?:to|toward|towards|next\s+to)\s+"
    r"|\bapproach(?:es|ing)?\s+", re.IGNORECASE)
_DASH_RE = re.compile(r"\b(?:dash(?:es|ing)?|sprint(?:s|ing)?)\b", re.IGNORECASE)
_DEST_END_RE = re.compile(r"[,.;:!?()\"]|\s+(?:and|then|so|before|while|but|until|because|with|to|in\s+order)\b", re.IGNORECASE)


def wants_move(text: str) -> tuple[str, bool] | None:
    """(destination, dash) when the player's action plainly walks somewhere ("I walk to the bar counter", "I dash to
    the door and open it", "I move to 4,3"), else None. The referee reports it too; this catches what it misses.
    The caller only acts on a destination that is on the map. Out-of-character text never counts."""
    if _OOC_RE.match(text):
        return None
    m = _MOVE_RE.search(text)
    if not m:
        return None
    rest = text[m.end():]
    if xy := re.match(r"\(?\s*(\d+)\s*,\s*(\d+)\s*\)?", rest):
        return f"{xy.group(1)},{xy.group(2)}", bool(_DASH_RE.search(text))
    dest = _DEST_END_RE.split(rest, maxsplit=1)[0].strip()
    dest = re.sub(r"^(?:the|a|an|that|this|my)\s+", "", dest, flags=re.IGNORECASE).strip()
    if not dest or len(dest.split()) > 4:
        return None
    return dest, bool(_DASH_RE.search(text))


def _martial_arts(c: Character, ruling: dict | None, attacking: bool, changes: list[dict], notes: list[str], mods: dict) -> None:
    """Martial Arts (monk 1): when the Attack action is made with an unarmed strike or a monk weapon, one unarmed
    strike as a bonus action (no ki). Flurry of Blows uses the same bonus action, so it replaces it. The app
    requests the strike after the attack(s), rolled with the Martial Arts die."""
    who = c.name
    why = ""
    if c.char_class.strip().lower() != "monk":
        why = f"{who} is not a monk (no Martial Arts)"
    elif rules.cannot_act(c):
        why = f"{who} can't act ({rules.cannot_act(c)})"
    elif c.armor not in ("", "none") or c.shield:
        why = "Martial Arts needs no armor and no shield"
    elif not attacking:
        why = "it follows the Attack action, and there is no attack"
    elif not rules.is_monk_weapon(c, str((ruling or {}).get("weapon", ""))):
        why = "the Attack action was not made with an unarmed strike or a monk weapon"
    if why:
        changes.append({"kind": "feature", "text": f"Martial Arts bonus strike refused: {why}", "ok": False, "refused": True})
        notes.append(f"The app refused the Martial Arts bonus unarmed strike: {why}. There is no bonus strike; narrate only the attack.")
        return
    if mods.get("flurry"):
        notes.append(f"{who} uses the bonus action on Flurry of Blows, so there is no separate Martial Arts strike this turn.")
        return
    rules.sync_martial_die(c)
    mods["martial_arts"] = True
    changes.append({"kind": "feature", "text": f"Martial Arts: a bonus-action unarmed strike ({rules.martial_die(c.level)})", "ok": True})
    notes.append(f"The app requests {who}'s Martial Arts bonus unarmed strike (bonus action, no ki) after the attack. Narrate "
                 "from its roll; the app rolls its damage, so write no roll for it.")


def _ki_option(c: Character, option: str, attacking: bool, changes: list[dict], notes: list[str], mods: dict) -> None:
    """A monk's Ki option (Flurry of Blows, Patient Defense, Step of the Wind): spends 1 ki point, or is refused.
    Flurry of Blows follows the Attack action, so it also needs an attack; the app then requests the two strikes."""
    who = c.name
    if option == "Flurry of Blows" and not attacking:
        ch = {"kind": "use", "text": "Flurry of Blows refused: it follows the Attack action and there is no attack", "ok": False, "refused": True}
    else:
        ch = state._use(c, "Ki")
    changes.append(ch)
    if not ch["ok"]:
        notes.append(f"The app refused {option}: {ch['text']}. No ki was spent; narrate {who} unable to do it.")
        return
    ch["text"] = f"{option}: {ch['text']}"
    if option == "Flurry of Blows":
        mods["flurry"] = True
        notes.append(f"The app spent 1 ki for {who}'s Flurry of Blows ({ch['text'].split(': ', 1)[1]}) and requests the two "
                     "unarmed strikes (bonus action) after the attack. Narrate from their rolls; no [[use]] tag is needed.")
    elif option == "Patient Defense":
        notes.append(f"The app spent 1 ki for {who}'s Patient Defense: {who} takes the Dodge action as a bonus action, so "
                     "attack rolls against them have disadvantage until their next turn. No [[use]] tag is needed.")
    else:
        notes.append(f"The app spent 1 ki for {who}'s Step of the Wind: Disengage or Dash as a bonus action, and jump distance "
                     "doubled for the turn. No [[use]] tag is needed.")


def _heal_points(c: Character, label: str, points: int) -> tuple[dict, None]:
    """Lay on Hands heals exactly the points spent (no dice)."""
    before = c.hp
    change = state._apply_one("heal", str(points), c)
    if change["ok"]:
        gained = c.hp - before
        change["text"] = f"+{gained} HP from {label} ({points} points)"
        change["amount"], change["rolled"] = gained, points
    return change, None


def _heal_note(c: Character, heal: dict, roll: dict | None) -> str:
    if not heal.get("ok"):
        return f"The app couldn't heal {c.name}: {heal['text']}."
    how = f"rolled {roll['summary'].split(': ', 1)[1]}" if roll else f"{heal['rolled']} points"
    return (f"The app healed {c.name} for {heal['amount']} HP ({how}); now {c.hp}/{c.max_hp}. The healing is already "
            f"applied: narrate it. Any [[heal]] for it is ignored.")
