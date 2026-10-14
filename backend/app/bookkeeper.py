"""Second pass after each DM turn that catches sheet changes the narrator forgot to tag.

The DM writes [[item remove ...]] and friends inline, but models sometimes narrate a change
(the player tears up a letter, gives away a trinket) without tagging it. This asks the model, in a
short structured call, which item, money and condition changes are still missing from the sheet.

Damage, healing, XP and stats are left to the DM's own tags: they come from dice and are where a
duplicate would hurt most. Anything matching a change the DM already made this turn is dropped
in code, since the model can't be trusted to skip duplicates on its own.
"""

from __future__ import annotations

import json
from typing import AsyncIterator

from . import db, ollama, rolls, state
from .character import Character, fmt_gold

SCHEMA = {
    "type": "object",
    "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
    "required": ["tags"],
}

INSTRUCTIONS = """\
You are the bookkeeper for a D&D 5e game. You keep the player character's sheet in sync with the story.
Read the exchange and the sheet, then list changes to {name}'s inventory, money and conditions that \
clearly happened in this exchange but are NOT already listed under "Already applied".

Write each change in exactly one of these forms:
item add Rope | item add Arrows x20 | item remove Bram's letter | item remove Torches x1 | gold +10 | \
gold -0.5 | condition add Poisoned | condition remove Poisoned

Rules:
- Only changes that definitely happened to {name}: items dropped, destroyed, given away, used up, eaten, \
drunk, bought, sold, found or received; money spent or gained; conditions gained or ended.
- Never repeat anything under "Already applied". Never guess amounts the exchange doesn't state.
- For item removals, use the item's name exactly as it appears in the inventory.
- Plans, offers, and things merely seen or discussed are not changes.
- If nothing is missing, return an empty list.
Respond as JSON: {{"tags": ["item remove Bram's letter"]}}"""

BOOKKEEPER_KINDS = ("item", "gold", "condition")


def _sheet(c: Character) -> str:
    return (
        f"HP {c.hp}/{c.max_hp} (temp {c.temp_hp}) | {fmt_gold(c.gold)} | XP {c.xp} | level {c.level}\n"
        f"Conditions: {', '.join(c.conditions) or 'none'}\n"
        f"Inventory: {'; '.join(c.inventory) or 'empty'}"
    )


def _exchange(turn: list[dict], name: str) -> str:
    lines = []
    for m in turn:
        if m["role"] == "player":
            lines.append(f"PLAYER ({name}): {m['content']}")
        elif m["role"] == "roll":
            lines.append(f"DICE: {m['data'].get('summary', m['content'])}")
        else:
            lines.append("DM: " + state.strip_tags(rolls.TAG_RE.sub("", m["content"])).strip())
    return "\n\n".join(lines)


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


async def reconcile(campaign_id: int, after_message_id: int) -> AsyncIterator[dict]:
    """Check this turn's messages (ids after `after_message_id`) for untagged sheet changes."""
    settings = db.get_settings()
    if not settings.get("bookkeeper", True):
        return
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        return
    messages = db.list_messages(campaign_id)
    turn = [m for m in messages if m["id"] > after_message_id]
    dm_turn = [m for m in turn if m["role"] == "dm" and not m["data"].get("partial")]
    if not dm_turn:
        return
    # Include the player's message that prompted this turn, if it came before (e.g. a roll resolution).
    if not any(m["role"] == "player" for m in turn):
        prior = [m for m in messages if m["id"] <= after_message_id and m["role"] == "player"]
        turn = prior[-1:] + turn

    character = Character.model_validate(campaign["character"])
    applied = [c for m in dm_turn for c in m["data"].get("changes", []) if c.get("ok")]
    prompt = (
        f"Sheet now (already includes applied changes):\n{_sheet(character)}\n\n"
        f"Already applied: {'; '.join(c['text'] for c in applied) or 'nothing'}\n\n"
        f"Exchange:\n{_exchange(turn, character.name)}"
    )
    try:
        raw = await ollama.chat(
            settings,
            [
                {"role": "system", "content": INSTRUCTIONS.format(name=character.name)},
                {"role": "user", "content": prompt},
            ],
            temperature=0,
            schema=SCHEMA,
        )
        tags = [_clean(t) for t in json.loads(raw).get("tags", []) if isinstance(t, str) and _clean(t)]
    except (ollama.OllamaError, json.JSONDecodeError, AttributeError):
        return  # bookkeeping is best-effort; never break the turn over it
    tags = new_tags(tags, applied)
    if not tags:
        return

    updated, changes = state.apply_tags(" ".join(f"[[{t}]]" for t in tags), character)
    changes = [c | {"auto": True} for c in changes if c["ok"]]
    if not changes:
        return
    target = dm_turn[-1]
    data = target["data"]
    data.setdefault("state_before", campaign["character"])
    data["changes"] = data.get("changes", []) + changes
    db.update_message_data(target["id"], data)
    db.update_campaign(campaign_id, {"character": updated.dump()})
    yield {"type": "message", "message": db.get_message(target["id"])}
    yield {"type": "character", "character": updated.dump()}
