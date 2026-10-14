"""Catches sheet changes the narrator forgot to tag.

The DM writes [[item remove ...]] and friends inline, but models sometimes narrate a change
(the player tears up a letter, gives away a trinket) without tagging it. The post-turn keeper
call (notebook.update) also lists item, money and condition changes still missing from the sheet,
following RULES below; this module filters and applies them.

Damage, healing, XP and stats are left to the DM's own tags: they come from dice and are where a
duplicate would hurt most. Anything matching a change the DM already made this turn is dropped
in code, since the model can't be trusted to skip duplicates on its own.
"""

from __future__ import annotations

from . import db, state
from .character import Character, fmt_gold

# Instructions for the "sheet_tags" part of the keeper call.
RULES = """Sheet bookkeeping (the "sheet_tags" list): list changes to {name}'s inventory, money and conditions that clearly happened in the latest exchange but are NOT under "Already applied to the sheet". Write each in exactly one of these forms: item add Rope | item add Arrows x20 | item remove Bram's letter | item remove Torches x1 | gold +10 | gold -0.5 | condition add Poisoned | condition remove Poisoned
- Only changes that definitely happened to {name}: items dropped, destroyed, given away, used up, eaten, drunk, bought, sold, found or received; money spent or gained; conditions gained or ended.
- Never repeat anything already applied. Never guess amounts the exchange doesn't state.
- For item removals, use the item's name exactly as it appears in the inventory.
- Plans, offers, and things merely seen or discussed are not changes.
- Return an empty list if nothing is missing."""

BOOKKEEPER_KINDS = ("item", "gold", "condition")


def sheet_line(c: Character) -> str:
    return (
        f"HP {c.hp}/{c.max_hp} (temp {c.temp_hp}) | {fmt_gold(c.gold)} | XP {c.xp} | level {c.level}\n"
        f"Conditions: {', '.join(c.conditions) or 'none'}\n"
        f"Inventory: {'; '.join(c.inventory) or 'empty'}"
    )


def _clean(tag: str) -> str:
    return tag.strip().strip("[]").strip()


def new_tags(tags: list[str], applied: list[dict]) -> list[str]:
    """Keep only item/gold/condition tags that don't repeat a change the DM already made."""
    items = {(c.get("verb"), c.get("target")) for c in applied if c["kind"] == "item"}
    conditions = {c.get("target") for c in applied if c["kind"] == "condition"}
    gold_done = any(c["kind"] == "gold" for c in applied)
    keep = []
    for tag in tags:
        parsed = state.parse_tags(f"[[{tag}]]")
        if len(parsed) != 1 or parsed[0][0] not in BOOKKEEPER_KINDS:
            continue
        kind, body = parsed[0]
        if kind == "item" and state.item_key(body) not in items:
            keep.append(tag)
        elif kind == "gold" and not gold_done:
            keep.append(tag)
        elif kind == "condition" and body.split(" ", 1)[-1].strip().lower() not in conditions:
            keep.append(tag)
    return keep


def apply_missing(campaign: dict, dm_turn: list[dict], proposed: list[str]) -> bool:
    """Apply item/gold/condition changes the DM narrated but didn't tag.

    `proposed` comes from the post-turn keeper call (see notebook.update), which handles this
    together with the notebook and codex so only one background call runs between DM turns:
    with gemma4 on Ollama's llama.cpp runner, a second call evicts the DM's cached prompt.
    """
    if not dm_turn:
        return False
    applied = [c for m in dm_turn for c in m["data"].get("changes", []) if c.get("ok")]
    tags = new_tags([_clean(t) for t in proposed if isinstance(t, str) and _clean(t)], applied)
    if not tags:
        return False
    character = Character.model_validate(campaign["character"])
    updated, changes = state.apply_tags(" ".join(f"[[{t}]]" for t in tags), character)
    changes = [c | {"auto": True} for c in changes if c["ok"]]
    if not changes:
        return False
    target = db.get_message(dm_turn[-1]["id"])
    data = target["data"]
    data.setdefault("state_before", campaign["character"])
    data["changes"] = data.get("changes", []) + changes
    db.update_message_data(target["id"], data)
    db.update_campaign(campaign["id"], {"character": updated.dump()})
    return True
