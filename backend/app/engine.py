"""The turn loop: stream the DM's narration, roll what it asks for, and let it continue."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncIterator, Awaitable

from . import db, ollama, prompts, rolls, state
from .character import Character

log = logging.getLogger(__name__)

# How many times the DM may chain "request a roll, read the result, keep narrating" in one turn.
MAX_DM_STEPS = 4

_locks: dict[int, asyncio.Lock] = {}
_background: dict[int, asyncio.Task] = {}


def lock_for(campaign_id: int) -> asyncio.Lock:
    return _locks.setdefault(campaign_id, asyncio.Lock())


def run_in_background(campaign_id: int, work: Awaitable) -> None:
    """Run post-turn work (like the notebook update) while the player reads and types.

    Work for one campaign runs in order. Anything that reads or rewrites campaign history
    calls wait_background first, so it never races with it.
    """
    previous = _background.get(campaign_id)

    async def runner() -> None:
        if previous is not None and not previous.done():
            await asyncio.gather(previous, return_exceptions=True)
        try:
            await work
        except Exception:
            log.exception("Background work failed for campaign %s", campaign_id)

    _background[campaign_id] = asyncio.create_task(runner())


async def wait_background(campaign_id: int) -> None:
    task = _background.get(campaign_id)
    if task is not None and not task.done():
        await asyncio.gather(task, return_exceptions=True)


async def wait_all_background() -> None:
    pending = [t for t in _background.values() if not t.done()]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


class TurnError(ValueError):
    pass


def _cut_after_tags(text: str) -> tuple[str, bool]:
    """If the DM kept narrating after a roll tag, cut the text there.

    Returns (text, cut). Tags may be followed by more tags or whitespace, but prose after a
    tag means the model is about to narrate an outcome it hasn't seen yet.
    """
    matches = list(rolls.TAG_RE.finditer(text))
    if not matches:
        return text, False
    end = matches[-1].end()
    tail = text[end:].lstrip()
    if tail and not "[[".startswith(tail[:2]):
        return text[:end], True
    return text, False


def _pending_requests(text: str) -> list[dict]:
    return [r.to_dict() for r in rolls.parse_tags(text) if r.kind in rolls.PLAYER_KINDS]


def resolve_pending(campaign: dict, message_id: int, index: int) -> dict:
    """Roll a player request from a DM message and record the result. Returns the roll message."""
    msg = db.get_message(message_id)
    if not msg or msg["campaign_id"] != campaign["id"] or msg["role"] != "dm":
        raise TurnError("That roll request no longer exists.")
    requests = msg["data"].get("requests", [])
    if not 0 <= index < len(requests):
        raise TurnError("That roll request no longer exists.")
    req = requests[index]
    if req.get("resolved"):
        raise TurnError("That roll has already been made.")

    character = Character.model_validate(campaign["character"])
    result = rolls.resolve_player(rolls.RollRequest(**{k: req[k] for k in rolls.RollRequest.__dataclass_fields__}), character)
    roll_msg = db.add_message(campaign["id"], "roll", result["summary"], result)
    req["resolved"] = roll_msg["id"]
    db.update_message_data(message_id, msg["data"])
    return roll_msg


def _apply_sheet_tags(campaign: dict, text: str) -> tuple[dict, dict | None]:
    """Apply [[damage]], [[item]], etc. Returns the message data and the new sheet (if changed).

    The sheet as it was before is kept on the message so rewinding past it can restore it.
    """
    if not state.parse_tags(text):
        return {}, None
    before = campaign["character"]
    updated, changes = state.apply_tags(text, Character.model_validate(before))
    character = updated.dump()
    db.update_campaign(campaign["id"], {"character": character})
    return {"changes": changes, "state_before": before}, character


def load_prompt_snapshot(campaign_id: int) -> dict | None:
    snap = db.latest_snapshot("prompt_snapshots", campaign_id)
    return json.loads(snap["content"]) if snap else None


def prepare_request(campaign: dict, history: list[dict], num_ctx: int) -> list[dict]:
    """Build the DM request and store what keeps the next one identical up to its new tail:
    a refreshed state snapshot, and the state update attached to the newest message."""
    req = prompts.build_request(campaign, history, num_ctx, load_prompt_snapshot(campaign["id"]))
    if req["new_snapshot"]:
        db.add_snapshot("prompt_snapshots", campaign["id"], req["snapshot"]["base"], json.dumps(req["snapshot"]))
    if req["attach"]:
        message_id, ctx = req["attach"]
        msg = db.get_message(message_id)
        if msg is not None:
            db.update_message_data(message_id, {**msg["data"], "ctx": ctx})
    return req["messages"]


async def run_dm(campaign_id: int) -> AsyncIterator[dict]:
    """Let the DM respond to the current history, chaining through its own dice rolls."""
    for _ in range(MAX_DM_STEPS):
        campaign = db.get_campaign(campaign_id)
        if campaign is None:
            raise TurnError("Campaign not found.")
        settings = db.get_settings()
        messages = prepare_request(campaign, db.list_messages(campaign_id), int(settings["num_ctx"]))

        yield {"type": "dm_start"}
        text = ""
        saved = False
        stats: dict = {}
        try:
            async for chunk in ollama.chat_stream(settings, messages, stats=stats):
                text += chunk
                yield {"type": "token", "text": chunk}
                text, cut = _cut_after_tags(text)
                if cut:
                    break
            text = text.strip()
            if not text:
                yield {"type": "error", "error": "The model returned an empty response. Try regenerating."}
                return
            data, character = _apply_sheet_tags(campaign, text)
            data["requests"] = _pending_requests(text)
            if stats:
                data["stats"] = stats  # shown on the context meter
            dm_msg = db.add_message(campaign_id, "dm", text, data)
            saved = True
        finally:
            # Keep partial narration if the player hit Stop mid-stream (its sheet tags aren't applied).
            if not saved and text.strip():
                db.add_message(campaign_id, "dm", text.strip(), {"requests": _pending_requests(text), "partial": True})
        yield {"type": "message", "message": dm_msg}
        if character is not None:
            yield {"type": "character", "character": character}

        dm_rolls = [r for r in rolls.parse_tags(text) if r.kind == "roll"]
        if not dm_rolls:
            return
        for req in dm_rolls:
            result = rolls.resolve_dm(req)
            yield {"type": "message", "message": db.add_message(campaign_id, "roll", result["summary"], result)}
        if dm_msg["data"]["requests"]:
            return  # the player has a roll to make before the story continues


async def player_turn(campaign_id: int, text: str | None = None, resolve: dict | None = None) -> AsyncIterator[dict]:
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        raise TurnError("Campaign not found.")
    if text:
        yield {"type": "message", "message": db.add_message(campaign_id, "player", text)}
    if resolve:
        yield {"type": "message", "message": resolve_pending(campaign, int(resolve["message_id"]), int(resolve["index"]))}
    async for event in run_dm(campaign_id):
        yield event


def rewind(campaign_id: int, message_id: int) -> int:
    """Delete a message and everything after it, undoing their sheet changes and chronicle updates."""
    removed = [m for m in db.list_messages(campaign_id) if m["id"] >= message_id]
    snapshot = next((m["data"]["state_before"] for m in removed if m["data"].get("state_before")), None)
    if snapshot is not None:
        db.update_campaign(campaign_id, {"character": snapshot})
    db.delete_snapshots_from(campaign_id, message_id)
    return db.delete_messages_from(campaign_id, message_id)


def rewind_for_regenerate(campaign_id: int) -> None:
    """Delete the DM's latest turn (narration and its own rolls) so it can be generated again."""
    messages = db.list_messages(campaign_id)
    cut = None
    for m in reversed(messages):
        if m["role"] == "player" or (m["role"] == "roll" and m["data"].get("by") == "player"):
            break
        cut = m["id"]
    if cut is not None:
        rewind(campaign_id, cut)
