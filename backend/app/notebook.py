"""The DM's private notebook: an evolving, hidden plan that keeps story threads consistent.

The model has no memory between turns, so anything the DM improvises (a hooded stranger, a
strange noise, a rumor) has no truth behind it until someone writes one down. After each DM turn
a "keeper" call reads the exchange and records, in a small structured diff:
- the truth behind anything newly introduced (threads, foreshadowing and its payoff),
- what villains and NPCs are doing off-screen,
- story clocks (countdowns) and the in-game date and time.

The DM reads the notebook every turn. Stored as plain text in a fixed layout so people can edit it:

    Time: Day 1, dusk
    ## Clocks
    - Lantern Night: 3 days away; the ritual completes at midnight.
    ## Threads
    - The hooded stranger: a Cragtooth goblin scout in disguise, sent by Grukk to spy.
"""

from __future__ import annotations

import json

from . import db, ollama, rolls, state

SECTIONS = {
    "clocks": "Clocks",
    "threads": "Threads",
    "offscreen": "Off-screen",
    "foreshadowing": "Foreshadowing",
}
_SECTION_HINTS = {"clock": "clocks", "thread": "threads", "off": "offscreen", "foreshadow": "foreshadowing"}

_ENTRY = {
    "type": "object",
    "properties": {
        "section": {"type": "string", "enum": list(SECTIONS)},
        "name": {"type": "string"},
        "text": {"type": "string"},
    },
    "required": ["section", "name", "text"],
}
UPDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "time": {"type": "string"},
        "upserts": {"type": "array", "items": _ENTRY},
        "removals": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"section": {"type": "string", "enum": list(SECTIONS)}, "name": {"type": "string"}},
                "required": ["section", "name"],
            },
        },
    },
    "required": ["time", "upserts", "removals"],
}

KEEPER = """\
You are the Dungeon Master's private planner for a solo D&D 5e campaign starring {name}. You keep \
the DM's hidden notebook, which the DM reads before every turn so the story stays consistent. The \
player never sees it.

Read the campaign secrets, the current notebook and the latest exchange, then return only what changed:
- "time": the new in-game date and time of day if time passed (e.g. "Day 2, early morning"), else "".
- "upserts": entries to add or rewrite. Use an existing entry's exact name to update it.
- "removals": entries that are finished or no longer true.

What to record:
- threads: every open story thread, its hidden truth, how it links to other threads, and its next beat.
- foreshadowing: when the DM introduced anything unexplained (a stranger, a sound, a symbol, a rumor, \
a locked door), decide the truth behind it NOW, consistent with the secrets and setting, and note the \
intended payoff. This is the most important job: later reveals must match what was hinted.
- offscreen: what villains and important NPCs are doing right now, advanced sensibly as time passes \
and in reaction to what {name} did.
- clocks: countdowns to future events (e.g. "Lantern Night: 2 days away").

Rules:
- If anything the hero noticed has no explanation yet in the secrets or the notebook, you MUST add an \
entry for it with its truth.
- Decide concretely: names, who they serve, what they want. Never hedge with "or", "may be" or "perhaps"; \
the point is that the answer is fixed before the hero learns it.
- If "time" changes, rewrite every clock whose remaining time changed (e.g. "in 3 days" becomes "in 2 days").
- Never contradict what already happened in the exchange or the notebook.
- Keep each entry to one or two sentences. Prefer updating an entry over adding a near-duplicate.
- Return empty lists and "" for time only if truly nothing changed."""


# --- text format ---------------------------------------------------------------------

def parse(text: str) -> dict:
    nb: dict = {"time": "", **{k: {} for k in SECTIONS}}
    section = None
    last: tuple[str, str] | None = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.lower().startswith("time:"):
            nb["time"] = line[5:].strip()
            continue
        if line.startswith("#"):
            title = line.lstrip("#").strip().lower()
            section = next((k for hint, k in _SECTION_HINTS.items() if hint in title), None)
            last = None
            continue
        if section is None:
            continue
        if line.startswith(("-", "*")):
            body = line[1:].strip()
            name, sep, rest = body.partition(":")
            if not sep:
                name, rest = body, ""
            name = name.strip().strip("*").strip()
            nb[section][name] = rest.strip()
            last = (section, name)
        elif last:  # continuation of the previous entry
            sec, name = last
            nb[sec][name] = (nb[sec][name] + " " + line).strip()
    return nb


def render(nb: dict) -> str:
    lines = [f"Time: {nb.get('time') or 'unknown'}"]
    for key, title in SECTIONS.items():
        entries = nb.get(key) or {}
        if entries:
            lines.append(f"## {title}")
            lines += [f"- {name}: {text}" if text else f"- {name}" for name, text in entries.items()]
    return "\n".join(lines)


def _match(entries: dict, name: str) -> str | None:
    key = name.strip().lower()
    return next((n for n in entries if n.lower() == key), None)


def apply_updates(nb: dict, updates: dict) -> bool:
    """Apply a keeper diff in place. Returns True if anything changed."""
    changed = False
    time = (updates.get("time") or "").strip()
    if time and time != nb.get("time"):
        nb["time"] = time
        changed = True
    for r in updates.get("removals") or []:
        entries = nb.get(r.get("section"), None)
        if entries is None:
            continue
        existing = _match(entries, r.get("name", ""))
        if existing is not None:
            del entries[existing]
            changed = True
    for u in updates.get("upserts") or []:
        entries = nb.get(u.get("section"), None)
        name, text = (u.get("name") or "").strip(), " ".join((u.get("text") or "").split())
        if entries is None or not name or not text:
            continue
        existing = _match(entries, name) or name
        if entries.get(existing) != text:
            entries[existing] = text
            changed = True
    return changed


# --- keeper ----------------------------------------------------------------------------

def _exchange(messages: list[dict], name: str) -> str:
    lines = []
    for m in messages:
        if m["role"] == "player":
            lines.append(f"PLAYER ({name}): {m['content']}")
        elif m["role"] == "roll":
            lines.append(f"DICE: {m['data'].get('summary', m['content'])}")
        else:
            lines.append("DM: " + state.strip_tags(rolls.TAG_RE.sub("", m["content"])).strip())
    return "\n\n".join(lines)


async def update(campaign_id: int, after_message_id: int) -> bool:
    """Update the notebook from this turn's messages (ids after `after_message_id`)."""
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        return False
    messages = db.list_messages(campaign_id)
    turn = [m for m in messages if m["id"] > after_message_id]
    if not any(m["role"] == "dm" and not m["data"].get("partial") for m in turn):
        return False
    # Give the keeper the previous DM turn and player message too, for context.
    earlier = [m for m in messages if m["id"] <= after_message_id]
    prev_dm = next((i for i in range(len(earlier) - 1, -1, -1) if earlier[i]["role"] == "dm"), None)
    context = earlier[prev_dm:] if prev_dm is not None else earlier[-2:]

    name = campaign["character"].get("name", "the hero")
    nb = parse(campaign["notebook"])
    request = (
        f"Campaign secrets:\n{campaign.get('dm_notes') or '(none written; the DM is improvising)'}\n\n"
        f"Current notebook:\n{render(nb)}\n\n"
        f"Latest exchange:\n{_exchange(context + turn, name)}"
    )
    raw = await ollama.chat(
        db.get_settings(),
        [{"role": "system", "content": KEEPER.format(name=name)}, {"role": "user", "content": request}],
        temperature=0.4,
        schema=UPDATE_SCHEMA,
    )
    try:
        updates = json.loads(raw)
    except json.JSONDecodeError:
        return False
    if not isinstance(updates, dict) or not apply_updates(nb, updates):
        return False
    db.add_snapshot("notebooks", campaign_id, turn[-1]["id"], render(nb))
    return True
