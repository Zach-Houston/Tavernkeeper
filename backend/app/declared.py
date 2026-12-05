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


def apply(character: Character, declared: dict, rng: random.Random | None = None) -> dict | None:
    """Apply what the player declared to `character` (changed in place). Returns None if nothing was
    declared, else {"changes", "rolls", "note", "skip"}:
    - changes: sheet changes for the chat line (refused ones carry "refused": True)
    - rolls: dice results the app rolled (healing), to be recorded as the DM's dice
    - note: what the DM is told
    - skip: duplicates to ignore in the DM's reply, as tuples for state.apply_tags
    """
    c = character
    changes: list[dict] = []
    rolls_made: list[dict] = []
    notes: list[str] = []
    skip: list[tuple[str, str]] = []
    who = c.name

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

    if feature := declared.get("feature"):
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

    if not changes:
        return None
    return {"changes": changes, "rolls": rolls_made, "note": " ".join(notes), "skip": skip}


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
            f"applied: narrate it. A [[heal]] tag for it is ignored (if you write one, use {heal['rolled']}).")
