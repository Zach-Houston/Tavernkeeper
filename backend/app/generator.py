"""Generate a new campaign (setting, interlocking plot, DM notebook, opening) from a premise."""

from __future__ import annotations

import json
import re
from typing import AsyncIterator

from . import content, db, notebook, ollama
from .character import Character

_NOTE_LIST = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "text": {"type": "string"}},
        "required": ["name", "text"],
    },
}


def schema() -> dict:
    # Ollama emits properties in this order, which drives the progress stages below.
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "description": {"type": "string"},
            "monsters": {"type": "array", "items": {"type": "string", "enum": sorted(content.monsters())}},
            "setting": {"type": "string"},
            "dm_secrets": {"type": "string"},
            "notebook": {
                "type": "object",
                "properties": {"time": {"type": "string"}, **{k: _NOTE_LIST for k in notebook.SECTIONS}},
                "required": ["time", *notebook.SECTIONS],
            },
            "opening": {"type": "string"},
        },
        "required": ["name", "description", "monsters", "setting", "dm_secrets", "notebook", "opening"],
    }


STAGES = [
    ("name", "Naming the campaign"),
    ("monsters", "Choosing creatures from the bestiary"),
    ("setting", "Writing the setting and lore"),
    ("dm_secrets", "Plotting the secrets and interlocking threads"),
    ("notebook", "Filling the DM's private notebook"),
    ("opening", "Setting the opening scene"),
]

DESIGNER = """\
You are a veteran D&D 5th Edition adventure designer. Design an original campaign for ONE level {level} \
hero (a solo game) from the player's premise. Use only original names, places and gods; never use \
Forgotten Realms, Greyhawk, Eberron or any other published setting.

Fill in these fields:
- name: an evocative campaign title.
- description: two spoiler-free sentences pitching the campaign to the player.
- monsters: 6 to 12 creature ids from the bestiary below that fit the story and a solo level {level} hero.
- setting (Markdown, spoiler-free, only what the hero could know): ### sections for the region, 4 to 6 \
key locations, gods or factions, and recent troubles that are common knowledge. 300 to 500 words.
- dm_secrets (Markdown, for the DM only): ### The truth (what is really going on and why); ### Threads \
(2 to 4 story threads that interlock: for each, its hidden truth, how it connects to the other threads, \
and three clues found in different places); ### Acts (three acts with key scenes and encounters balanced \
for one hero, including non-combat solutions); ### NPCs (6 to 8 named NPCs: role, personality, what \
they want, what they hide); ### Rewards. 600 to 900 words.
- notebook: the DM's private plan as play begins. time: the starting in-game day and time of day. \
clocks: countdowns to what happens if the hero does nothing. threads: one entry per thread with its \
hidden truth and next beat. offscreen: what each villain and key NPC is doing right now. minds: one \
entry per important NPC written as "Attitude: friendly, indifferent or hostile toward the hero. Knows: \
... Believes: ... Wants: ..." (at the start, NPCs know nothing about the hero). foreshadowing: 2 or 3 \
hints to plant early and what each pays off.
- opening: 3 to 5 sentences directing the DM's first scene: where the hero is, the hook, and a situation \
that ends by asking what the hero does. Never decide the hero's actions or words.

Bestiary (id: name, CR):
{bestiary}"""


def _bestiary() -> str:
    return "\n".join(f"{m['id']}: {m['name']}, CR {m['cr']}" for m in content.monsters().values())


def _notebook_text(data: dict) -> str:
    nb: dict = {"time": str(data.get("time") or "")}
    for key in notebook.SECTIONS:
        nb[key] = {
            str(e.get("name", "")).strip(): " ".join(str(e.get("text", "")).split())
            for e in data.get(key) or []
            if isinstance(e, dict) and str(e.get("name", "")).strip()
        }
    return notebook.render(nb)


def _names_creature(text: str, name: str) -> bool:
    """Whether the plot names this creature: "a Cult Fanatic", "the Ghouls below".

    Matches the capitalized name as a whole word. A one-word name at the start of a sentence
    doesn't count, so "Shadows gather." isn't read as the Shadow creature.
    """
    for m in re.finditer(rf"\b{re.escape(name)}s?\b", text):
        before = text[: m.start()].rstrip()
        if " " in name or (before and before[-1] not in ".!?:#*-\n"):
            return True
    return False


def hero_text(c: Character) -> str:
    """The player's already-built hero, for the designer's prompt: the opening is written for this character."""
    who = f"{c.name}, a level {c.level} {c.race} {c.char_class}" + (f" ({c.background} background)" if c.background else "")
    return (f"\n\nThe player's hero is already created: {who}."
            + (f" Backstory: {c.backstory}" if c.backstory else "")
            + f" Write the opening for {c.name} by name, tie the hook to the backstory when it fits, and set every "
              "NPC's starting knowledge as if they have never met the hero. Do not change the hero.")


def build_fields(data: dict, level: int, character: Character | None = None) -> dict:
    """Validate the model's JSON and turn it into campaign fields."""
    missing = [k for k in ("name", "setting", "dm_secrets", "opening") if not str(data.get(k) or "").strip()]
    if missing:
        raise ValueError(f"The generated campaign is missing: {', '.join(missing)}")
    known = content.monsters()
    chosen = [m for m in data.get("monsters") or [] if m in known]
    # The model sometimes names a creature in the plot (e.g. the boss) but leaves it out of the list.
    secrets = str(data["dm_secrets"])
    chosen += [mid for mid, m in known.items() if _names_creature(secrets, m["name"])]
    character = (character or Character(level=level)).dump()
    return {
        "name": str(data["name"]).strip(),
        "description": str(data.get("description") or "").strip(),
        "setting": str(data["setting"]).strip(),
        "dm_notes": str(data["dm_secrets"]).strip(),
        "journal": "",
        "opening": str(data["opening"]).strip(),
        "notebook": _notebook_text(data.get("notebook") or {}),
        "monsters": list(dict.fromkeys(chosen)),
        "character": character,
        "template_id": "generated",
    }


async def generate(premise: str, level: int = 1, name: str | None = None, *, messages: list[dict] | None = None,
                   extra: dict | None = None, settings: dict | None = None,
                   character: Character | None = None) -> AsyncIterator[dict]:
    """Stream progress events, then {"type": "campaign"} with the created campaign. `messages` replaces the
    premise prompt and `extra` adds campaign fields (a library adventure uses both: see campaign_library.py)."""
    settings = settings if settings is not None else db.get_settings()
    messages = messages or [
        {"role": "system", "content": DESIGNER.format(level=level, bestiary=_bestiary())},
        {"role": "user", "content": f"Premise: {premise.strip()}"},
    ]
    if character is not None:
        messages = [*messages[:-1], {**messages[-1], "content": messages[-1]["content"] + hero_text(character)}]
    buffer = ""
    stage = -1
    async for chunk in ollama.chat_stream(settings, messages, temperature=0.9, schema=schema()):
        buffer += chunk
        while stage + 1 < len(STAGES) and f'"{STAGES[stage + 1][0]}"' in buffer:
            stage += 1
            yield {"type": "progress", "stage": STAGES[stage][0], "label": STAGES[stage][1],
                   "step": stage + 1, "of": len(STAGES)}
    try:
        data = json.loads(buffer)
    except json.JSONDecodeError as e:
        raise ollama.OllamaError("The model returned an incomplete campaign. Try again.") from e
    try:
        fields = build_fields(data, level, character)
    except ValueError as e:
        raise ollama.OllamaError(str(e)) from e
    if name and name.strip():
        fields["name"] = name.strip()
    fields.update(extra or {})
    yield {"type": "campaign", "campaign": db.create_campaign(fields)}
