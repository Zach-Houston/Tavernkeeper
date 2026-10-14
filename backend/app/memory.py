"""Long-term memory: fold older messages into a running chronicle the DM always reads.

Recent messages are sent to the model verbatim. Once they grow past SUMMARIZE_AT of the
history budget, the oldest ones are summarized into the chronicle, keeping roughly KEEP_RECENT
of the budget as verbatim history so the DM still sees the current scene word for word.
"""

from __future__ import annotations

from typing import AsyncIterator

from . import db, ollama, prompts, rolls, state

SUMMARIZE_AT = 0.6
KEEP_RECENT = 0.3
FORCE_KEEP_MESSAGES = 6

CHRONICLER = """\
You keep the chronicle for a solo Dungeons & Dragons campaign. The Dungeon Master reads the chronicle \
before every turn, so it is the campaign's long-term memory.

Merge the new transcript into the existing chronicle and output only the complete updated chronicle, \
in Markdown, with these sections:
## Story so far
Chronological bullet points. Keep recent events detailed; compress older events into fewer bullets.
## Quests and leads
Open goals, unanswered questions, and clues found. Mark resolved ones as resolved.
## Promises, debts and notable items
Deals made, favors owed, rewards offered, and important items gained or lost.

People, places, creatures and lore are tracked separately in {name}'s codex and the DM's notebook, so \
don't add sections describing them; name them in the story only where the events need it.

Rules: keep every name, number and unresolved thread. Record only what happened in the transcript or \
the existing chronicle; never invent events. Note secrets {name} has actually uncovered. Write in past tense. \
Stay under 700 words."""


def _transcript(messages: list[dict], player_name: str) -> str:
    lines = []
    for m in messages:
        if m["role"] == "player":
            lines.append(f"PLAYER ({player_name}): {m['content']}")
        elif m["role"] == "roll":
            lines.append(f"DICE: {m['data'].get('summary', m['content'])}")
        else:
            text = state.strip_tags(rolls.TAG_RE.sub("", m["content"])).strip()
            changes = "; ".join(c["text"] for c in m["data"].get("changes", []) if c.get("ok"))
            lines.append(f"DM: {text}" + (f"\n(Sheet changes: {changes})" if changes else ""))
    return "\n\n".join(lines)


def plan_fold(campaign: dict, messages: list[dict], num_ctx: int, force: bool = False) -> list[dict]:
    """Which messages to fold into the chronicle now (oldest first); empty if not needed yet."""
    pending = prompts.unsummarized(campaign, messages)
    if not pending:
        return []
    budget = max(1, prompts.history_budget(campaign, num_ctx, messages))
    costs = [prompts.tokens(prompts.history_message(m)["content"]) for m in pending]
    if not force and sum(costs) <= SUMMARIZE_AT * budget:
        return []

    if force:
        cut = len(pending) - FORCE_KEEP_MESSAGES
    else:
        kept, cut = 0, len(pending)
        while cut > 0 and kept + costs[cut - 1] <= KEEP_RECENT * budget:
            cut -= 1
            kept += costs[cut]
    # Always keep the last few messages verbatim, even if the window is tiny.
    cut = max(0, min(cut, len(pending) - FORCE_KEEP_MESSAGES))
    # Start the verbatim window on a player message so the DM sees a whole exchange.
    while 0 < cut < len(pending) and pending[cut]["role"] != "player":
        cut -= 1
    return pending[:cut]


async def fold(campaign_id: int, force: bool = False) -> bool:
    """Summarize older messages into a new chronicle snapshot. Returns True if it did."""
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        return False
    settings = db.get_settings()
    batch = plan_fold(campaign, db.list_messages(campaign_id), int(settings["num_ctx"]), force)
    if not batch:
        return False

    name = campaign["character"].get("name", "the hero")
    request = (
        "Existing chronicle:\n"
        + (campaign.get("chronicle") or "(empty: this is the start of the campaign)")
        + "\n\nNew transcript to merge:\n"
        + _transcript(batch, name)
    )
    content = await ollama.chat(
        settings,
        [
            {"role": "system", "content": CHRONICLER.format(name=name)},
            {"role": "user", "content": request},
        ],
        temperature=0.3,
    )
    content = content.strip()
    if not content:
        raise ollama.OllamaError("The model returned an empty chronicle.")
    db.add_snapshot("chronicles", campaign_id, batch[-1]["id"], content)
    return True


async def maybe_fold(campaign_id: int) -> AsyncIterator[dict]:
    """Run after a turn: fold history into the chronicle if it has grown too long."""
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        return
    settings = db.get_settings()
    if not plan_fold(campaign, db.list_messages(campaign_id), int(settings["num_ctx"])):
        return
    yield {"type": "memory", "status": "working"}
    try:
        await fold(campaign_id)
        yield {"type": "memory", "status": "done"}
    except ollama.OllamaError as e:
        yield {"type": "memory", "status": "error", "error": f"Couldn't update the chronicle: {e}"}
