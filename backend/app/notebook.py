"""The DM's private notebook and the hero's codex, kept up to date by one post-turn "keeper" call.

The model has no memory between turns, so anything the DM improvises (a hooded stranger, a
strange noise, a rumor) has no truth behind it until someone writes one down. After each DM turn
the keeper reads the exchange and returns a small structured diff for two documents:

The notebook (hidden from the player): the DM's evolving plan.
- the truth behind anything newly introduced (threads, foreshadowing and its payoff),
- what villains and NPCs are doing off-screen, and what each important NPC knows, believes
  and wants (NPC minds),
- story clocks (countdowns) and the in-game date and time.

The codex (shown to the player): what the hero knows or believes about people, places,
creatures, items and lore, including mistaken beliefs, and how they learned it. The DM reads it to
keep the hero's perceptions honest; the notebook holds the truth, the codex holds the hero's view.

Both are stored as plain text in a fixed layout so people can edit them:

    Time: Day 1, dusk
    ## Clocks
    - Lantern Night: 3 days away; the ritual completes at midnight.
    ## NPC minds
    - Corwin Ashby: Attitude: friendly (feigned). Knows: Rowan is Bram's friend. Wants: ...
"""

from __future__ import annotations

import json
import re

from . import bookkeeper, db, ollama, rolls, scene, state
from .character import Character

_SOURCE_SUFFIX = re.compile(r"\s*\(Source:\s*([^)]*?)\.?\s*\)\s*$", re.IGNORECASE)

SECTIONS = {
    "clocks": "Clocks",
    "threads": "Threads",
    "offscreen": "Off-screen",
    "minds": "NPC minds",
    "foreshadowing": "Foreshadowing",
}
_SECTION_HINTS = {
    "clock": "clocks", "thread": "threads", "off": "offscreen", "mind": "minds", "foreshadow": "foreshadowing",
}

CODEX_SECTIONS = {"people": "People", "places": "Places", "creatures": "Creatures", "items": "Items", "lore": "Lore"}
_CODEX_HINTS = {
    "people": "people", "person": "people", "npc": "people", "character": "people",
    "place": "places", "location": "places",
    "creature": "creatures", "monster": "creatures", "beast": "creatures", "bestiary": "creatures",
    "item": "items", "artifact": "items", "treasure": "items",
    "lore": "lore", "history": "lore", "knowledge": "lore",
}
# A codex entry is the hero's current belief (the summary, rewritten as beliefs change) plus the
# history of how they came to know it, one fact per line. The keeper sends only what's new; the
# app appends it, because asked to rewrite whole entries the model dropped older facts.
_CODEX_FIELDS = ("name", "section", "summary", "learned", "source")


def _entry_schema(sections: dict, extra: dict | None = None) -> dict:
    props = {"section": {"type": "string", "enum": list(sections)}, "name": {"type": "string"},
             "text": {"type": "string"}, **(extra or {})}
    return {"type": "object", "properties": props, "required": list(props)}


# NPC minds get their own structured fields instead of free "upserts": asked to list who was in
# the scene and then write each of their minds, the model reliably updates them; as an optional
# notebook section it tended to skip them once the codex was added to the same call.
_PLAN_SECTIONS = {k: v for k, v in SECTIONS.items() if k != "minds"}
# "learned" is only what's new this exchange; the app appends it to what the NPC already knew,
# because when asked to rewrite the full list the model dropped older knowledge.
_MIND_FIELDS = ("attitude", "learned", "believes", "wants")
_MIND_LABELS = ("Attitude", "Knows", "Believes", "Wants")
_MIND_SPLIT = re.compile(r"\b(Attitude|Knows|Believes|Wants):", re.IGNORECASE)
UPDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "time": {"type": "string"},
        "npcs_in_scene": {"type": "array", "items": {"type": "string"}},
        "minds": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, **{f: {"type": "string"} for f in _MIND_FIELDS}},
                "required": ["name", *_MIND_FIELDS],
            },
        },
        "upserts": {"type": "array", "items": _entry_schema(_PLAN_SECTIONS)},
        "removals": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"section": {"type": "string", "enum": list(SECTIONS)}, "name": {"type": "string"}},
                "required": ["section", "name"],
            },
        },
        "codex": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {f: {"type": "string", "enum": list(CODEX_SECTIONS)} if f == "section"
                               else {"type": "string"} for f in _CODEX_FIELDS},
                "required": list(_CODEX_FIELDS),
            },
        },
        "sheet_tags": {"type": "array", "items": {"type": "string"}},
        **scene.SCHEMA_PROPS,
    },
    "required": ["time", "npcs_in_scene", "minds", "upserts", "removals", "codex", "sheet_tags",
                 *scene.SCHEMA_PROPS],
}

KEEPER_FACTS = 3  # facts per codex entry the keeper sees; enough for it not to repeat them

KEEPER = """\
You are the Dungeon Master's private planner for a solo D&D 5e campaign starring {name}. You keep \
two documents up to date: the DM's hidden notebook (the truth and the plan, never shown to the player) \
and {name}'s codex (what {name} knows or believes, shown to the player).

Read the campaign secrets, the current notebook, the current codex and the latest exchange, then \
return only what changed:
- "time": the new in-game date and time of day if time passed (e.g. "Day 2, early morning"), else "".
- "npcs_in_scene": every named NPC who appeared, spoke, or was present in the latest exchange.
- "minds": one entry for EVERY name in npcs_in_scene (see NPC minds below).
- "upserts": other notebook entries to add or rewrite. Use an existing entry's exact name to update it.
- "removals": notebook entries that are finished or no longer true.
- "codex": codex entries for anything {name} learned about (see Codex below).
- "sheet_tags": sheet changes the DM narrated but didn't record (see Sheet bookkeeping below).

Notebook sections (the "upserts" list):
- threads: every open story thread, its hidden truth, how it links to other threads, and its next beat.
- foreshadowing: when the DM introduced anything unexplained (a stranger, a sound, a symbol, a rumor, \
a locked door), decide the truth behind it NOW, consistent with the secrets and setting, and note the \
intended payoff. Later reveals must match what was hinted.
- offscreen: what villains and important NPCs are doing right now, advanced sensibly as time passes \
and in reaction to what {name} did.
- clocks: countdowns to future events (e.g. "Lantern Night: 2 days away").

NPC minds (the "minds" list): for each NPC in the scene, starting from their existing entry under \
NPC minds:
- attitude: friendly, indifferent or hostile toward {name}, with a short note (e.g. "friendly, \
feigned" or "hostile, now wary of {name}").
- learned: ONLY what they newly learned in this exchange: what {name} told them or did in front of \
them, and anything else they witnessed. Don't repeat what they already knew; it is kept automatically. \
Write "" if they learned nothing new.
- believes: their current beliefs, including what they now think about {name} and {name}'s intentions.
- wants: what they want now, including any new plan prompted by this exchange.
An NPC learns something ONLY if they were present for it, were told about it, or found it out on \
screen. Never give an NPC knowledge of events they didn't witness. NPCs not in the scene keep their \
entries unchanged unless an upsert under "offscreen" says they learned something.

Codex (the "codex" list, strictly {name}'s point of view): one entry for each person, place, \
creature, item or piece of lore {name} met, saw, was told about, or recalled with a successful check \
in this exchange. Use an existing entry's exact name to update it.
- section: people, places, creatures, items (notable or magical items, keys, letters, maps, \
artifacts; not ordinary gear) or lore.
- summary: what {name} currently believes about it, in one or two sentences. Repeat the existing \
summary unless this exchange changed or added to {name}'s view; then rewrite it.
- learned: ONLY what {name} newly learned about it in this exchange, as one short fact. Don't repeat \
what the entry already says; earlier facts are kept automatically. Write "" if nothing new.
- Record what {name} believes, even when it is wrong. If villagers say the goblins took someone, write \
that belief, not the truth from the secrets. Correct an entry only when {name} learns better on screen.
- Never put anything in the codex that {name} hasn't actually seen, heard, been told, or worked out.
- Creatures: name a creature only if {name} knows or was told what it is; otherwise describe it by what \
was seen (e.g. "Shambling grave-corpse"). Add details (weaknesses, abilities) only after {name} fights \
it, observes them, or succeeds on an Arcana, Religion, Nature or History check about it.
- source: where and when, e.g. "Told by Marta Quell at the Crooked Lantern, Day 1" or "Fought one at \
the palisade, Day 1" or "Recalled with a Religion check".

Rules:
- If anything the hero noticed has no explanation yet in the secrets or the notebook, you MUST add a \
notebook entry for it with its truth.
- Decide concretely: names, who they serve, what they want. Never hedge with "or", "may be" or "perhaps" \
in the notebook; the point is that the answer is fixed before the hero learns it.
- If "time" changes, rewrite every clock whose remaining time changed (e.g. "in 3 days" becomes "in 2 days").
- Never contradict what already happened in the exchange, the notebook or the codex.
- Keep each entry to one to three sentences. Prefer updating an entry over adding a near-duplicate.
- Return empty lists and "" for time only if truly nothing changed."""


# --- text format ---------------------------------------------------------------------

def parse(text: str, sections: dict = SECTIONS, hints: dict = _SECTION_HINTS) -> dict:
    """Parse the plain-text layout into {"time": str, section: {name: text}}."""
    doc: dict = {"time": "", **{k: {} for k in sections}}
    section = None
    last: tuple[str, str] | None = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if section is None and line.lower().startswith("time:"):
            doc["time"] = line[5:].strip()
            continue
        if line.startswith("#"):
            title = line.lstrip("#").strip().lower()
            section = next((k for hint, k in hints.items() if hint in title), None)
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
            doc[section][name] = rest.strip()
            last = (section, name)
        elif last:  # continuation of the previous entry
            sec, name = last
            doc[sec][name] = (doc[sec][name] + " " + line).strip()
    return doc


def render(doc: dict, sections: dict = SECTIONS, with_time: bool = True) -> str:
    lines = [f"Time: {doc.get('time') or 'unknown'}"] if with_time else []
    for key, title in sections.items():
        entries = doc.get(key) or {}
        if entries:
            lines.append(f"## {title}")
            lines += [f"- {name}: {text}" if text else f"- {name}" for name, text in entries.items()]
    return "\n".join(lines)


def _split_source(text: str) -> tuple[str, str]:
    """Split "Text (Source: how.)", the one-line entry format from before facts were kept, into
    ("Text", "how")."""
    source = ""
    while m := _SOURCE_SUFFIX.search(text):
        source = source or m.group(1).strip()
        text = text[:m.start()].strip()
    return text, source


def parse_codex(text: str) -> dict:
    """Parse the codex into {section: {name: entry}}, where an entry is
    {"summary": str, "source": str, "facts": [{"source": str, "fact": str}]}:

        ## People
        - Marta Quell: Innkeeper at the Crooked Lantern; thinks goblins took Lissa.
          - Day 1, at the Crooked Lantern: Runs the inn.
          - Told by Marta, Day 1: She thinks goblins took Lissa.

    "source" is only set for entries still in the older one-line "- Name: text (Source: how.)" form.
    """
    doc: dict = {k: {} for k in CODEX_SECTIONS}
    section = None
    last: dict | None = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            title = line.lstrip("#").strip().lower()
            section = next((k for hint, k in _CODEX_HINTS.items() if hint in title), None)
            last = None
            continue
        if section is None:
            continue
        bullet = line.startswith(("-", "*"))
        if bullet and last is not None and raw[:1] in (" ", "\t"):  # an indented fact line
            source, sep, fact = line[1:].strip().partition(":")
            if not sep:
                source, fact = "", source
            last["facts"].append({"source": source.strip(), "fact": fact.strip()})
        elif bullet:
            body = line[1:].strip()
            name, sep, rest = body.partition(":")
            if not sep:
                name, rest = body, ""
            name = name.strip().strip("*").strip()
            last = {"summary": rest.strip(), "source": "", "facts": []}
            doc[section][name] = last
        elif last is not None:  # continuation of the previous line
            if last["facts"]:
                last["facts"][-1]["fact"] = (last["facts"][-1]["fact"] + " " + line).strip()
            else:
                last["summary"] = (last["summary"] + " " + line).strip()
    for entries in doc.values():
        for e in entries.values():
            e["summary"], e["source"] = _split_source(e["summary"])
    return doc


def codex_lines(name: str, entry: dict, max_facts: int | None = None) -> list[str]:
    """One entry as text; max_facts keeps only the latest facts (for prompts)."""
    head = entry["summary"]
    if entry.get("source"):
        head = f"{head} (Source: {entry['source']}.)".strip()
    lines = [f"- {name}: {head}" if head else f"- {name}"]
    facts = entry["facts"] if max_facts is None else entry["facts"][-max_facts:] if max_facts else []
    lines += [f"  - {f['source']}: {f['fact']}" if f["source"] else f"  - {f['fact']}" for f in facts]
    return lines


def codex_text(entry: dict, max_facts: int | None = None) -> str:
    """An entry's text without its name: the summary, then one fact per line."""
    head, *facts = codex_lines("", entry, max_facts)
    return "\n".join([head[len("- : "):], *facts]).strip()


def render_codex(doc: dict, max_facts: int | None = None) -> str:
    lines = []
    for key, title in CODEX_SECTIONS.items():
        entries = doc.get(key) or {}
        if entries:
            lines.append(f"## {title}")
            for name, entry in entries.items():
                lines += codex_lines(name, entry, max_facts)
    return "\n".join(lines)


def _match(entries: dict, name: str) -> str | None:
    key = name.strip().lower()
    return next((n for n in entries if n.lower() == key), None)


def _upsert(doc: dict, section: str | None, name: str, text: str) -> bool:
    entries = doc.get(section) if section else None
    name, text = (name or "").strip(), " ".join((text or "").split())
    if not isinstance(entries, dict) or not name or not text:
        return False
    existing = _match(entries, name) or name
    # Models sometimes return the whole line ("- Name: text") as the text; keep just the text.
    text = re.sub(r"^[-*]\s*", "", text)
    for prefix in {name, existing}:
        if text.lower().startswith(prefix.lower() + ":"):
            text = text[len(prefix) + 1:].strip()
    if not text:
        return False
    if entries.get(existing) == text:
        return False
    entries[existing] = text
    return True


def apply_updates(nb: dict, updates: dict) -> bool:
    """Apply the notebook part of a keeper diff in place. Returns True if anything changed."""
    changed = False
    time = (updates.get("time") or "").strip()
    if time and time != nb.get("time"):
        nb["time"] = time
        changed = True
    for r in updates.get("removals") or []:
        entries = nb.get(r.get("section"), None)
        if not isinstance(entries, dict):
            continue
        existing = _match(entries, r.get("name", ""))
        if existing is not None:
            del entries[existing]
            changed = True
    for u in updates.get("upserts") or []:
        changed |= _upsert(nb, u.get("section"), u.get("name", ""), u.get("text", ""))
    for m in updates.get("minds") or []:
        if isinstance(m, dict):
            changed |= _update_mind(nb, m)
    return changed


def _clean(value: object) -> str:
    return " ".join(str(value or "").split()).strip().rstrip(".;")


def _mind_fields(text: str) -> dict:
    """Split "Attitude: ... Knows: ... Believes: ... Wants: ..." into its fields."""
    fields = {label.lower(): "" for label in _MIND_LABELS}
    parts = _MIND_SPLIT.split(text or "")
    for label, value in zip(parts[1::2], parts[2::2]):
        fields[label.lower()] = _clean(value)
    return fields


def _update_mind(nb: dict, m: dict) -> bool:
    entries = nb["minds"]
    name = (m.get("name") or "").strip()
    if not name:
        return False
    existing = _match(entries, name)
    old = _mind_fields(entries.get(existing, "")) if existing else _mind_fields("")
    learned = _clean(m.get("learned"))
    knows = old["knows"]
    if learned and learned.lower() not in knows.lower():
        knows = f"{knows}; {learned}" if knows else learned
    new = {
        "attitude": _clean(m.get("attitude")) or old["attitude"],
        "knows": knows,
        "believes": _clean(m.get("believes")) or old["believes"],
        "wants": _clean(m.get("wants")) or old["wants"],
    }
    text = " ".join(f"{label}: {new[label.lower()]}." for label in _MIND_LABELS if new[label.lower()])
    return _upsert(nb, "minds", existing or name, text)


def _strip_name(text: str, *names: str) -> str:
    """Drop a "- Name:" prefix the model sometimes copies into a value."""
    text = re.sub(r"^[-*]\s*", "", text.strip())
    for prefix in names:
        if prefix and text.lower().startswith(prefix.lower() + ":"):
            text = text[len(prefix) + 1:].strip()
    return text


def _codex_value(value: object, *names: str) -> str:
    """One line of keeper output, without a copied "- Name:" prefix or "(Source: ...)" suffix."""
    return _split_source(_strip_name(" ".join(str(value or "").split()), *names))[0]


def _update_codex_entry(codex: dict, u: dict, when: str) -> bool:
    entries = codex.get(u.get("section"))
    name = " ".join(str(u.get("name") or "").split()).strip("*").strip()
    if not isinstance(entries, dict) or not name:
        return False
    existing = _match(entries, name)
    summary = _codex_value(u.get("summary") or u.get("text"), name, existing or "")
    learned = _codex_value(u.get("learned"), name, existing or "")
    # The source goes before a colon on its fact line, so it can't contain one.
    source = " ".join(str(u.get("source") or "").split()).rstrip(".").replace(":", ",") or when or "Learned"
    if existing is None:
        if not (summary or learned):
            return False
        entries[name] = {"summary": summary or learned, "source": "",
                         "facts": [{"source": source, "fact": learned or summary}]}
        return True
    entry = entries[existing]
    before = codex_text(entry)
    known = [f["fact"] for f in entry["facts"]] or [entry["summary"]]
    new_fact = bool(learned) and not any(learned.lower().rstrip(".") in k.lower() for k in known)
    revised = bool(summary) and summary != entry["summary"]
    if (new_fact or revised) and not entry["facts"] and entry["summary"]:
        # A one-line entry (seeded, typed by hand, or from an older version): what it said becomes
        # the first fact, so a new summary doesn't lose it.
        entry["facts"].append({"source": entry["source"] or "Earlier", "fact": entry["summary"]})
        entry["source"] = ""
    if new_fact:
        entry["facts"].append({"source": source, "fact": learned})
    if revised:
        entry["summary"] = summary
    return codex_text(entry) != before


def apply_codex(codex: dict, updates: dict, when: str = "") -> bool:
    """Apply the codex part of a keeper diff in place: replace each entry's summary and append
    newly learned facts to its history. `when` (the in-game time) stands in for a missing source.
    Returns True if anything changed."""
    changed = False
    for u in updates.get("codex") or []:
        if isinstance(u, dict):
            changed |= _update_codex_entry(codex, u, when)
    return changed


def revise_codex(codex: dict, section: str, name: str, text: str) -> bool:
    """Correct an existing entry (the consistency check). `text` replaces the summary; if it also
    has "  - source: fact" lines, they replace the entry's facts. Returns True if anything changed."""
    entries = codex.get(section)
    existing = _match(entries, name) if isinstance(entries, dict) else None
    if existing is None:
        return False
    first, *rest = (text or "").strip().splitlines() or [""]
    first = _strip_name(first, name, existing)
    body = "\n".join([f"- {existing}: {first}", *("  " + line.strip() for line in rest if line.strip())])
    parsed = next(iter(parse_codex(f"## {CODEX_SECTIONS[section]}\n{body}")[section].values()), None)
    if parsed is None or not (parsed["summary"] or parsed["facts"]):
        return False
    entry = entries[existing]
    before = codex_text(entry)
    if parsed["facts"]:
        entry["facts"] = parsed["facts"]
    if parsed["source"]:
        if entry["facts"]:
            entry["facts"].append({"source": parsed["source"], "fact": parsed["summary"]})
        else:
            entry["source"] = parsed["source"]
    if parsed["summary"]:
        entry["summary"] = parsed["summary"]
    return codex_text(entry) != before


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
    """The one post-turn keeper call: update the notebook, NPC minds and codex from this turn's
    messages (ids after `after_message_id`), and apply sheet changes the DM forgot to tag.

    It's a single call on purpose: with gemma4 on Ollama's llama.cpp runner, two calls between
    DM turns push the DM's cached prompt out of Ollama's prompt cache, and the next turn has to
    re-read the whole prompt (several seconds).
    """
    settings = db.get_settings()
    plan_on, sheet_on = settings.get("notebook", True), settings.get("bookkeeper", True)
    campaign = db.get_campaign(campaign_id)
    if campaign is None or not (plan_on or sheet_on):
        return False
    messages = db.list_messages(campaign_id)
    turn = [m for m in messages if m["id"] > after_message_id]
    dm_turn = [m for m in turn if m["role"] == "dm" and not m["data"].get("partial")]
    if not dm_turn:
        return False
    # Give the keeper the previous DM turn and player message too, for context.
    earlier = [m for m in messages if m["id"] <= after_message_id]
    prev_dm = next((i for i in range(len(earlier) - 1, -1, -1) if earlier[i]["role"] == "dm"), None)
    context = earlier[prev_dm:] if prev_dm is not None else earlier[-2:]

    character = Character.model_validate(campaign["character"])
    name = character.name
    nb = parse(campaign["notebook"])
    codex = parse_codex(campaign["codex"])
    atlas = scene.parse(campaign.get("atlas") or "")
    applied =[c["text"] for m in dm_turn for c in m["data"].get("changes", []) if c.get("ok")]
    task = (
        "[A task from the app, not part of the story. Don't continue the narration; answer only "
        "with the JSON requested.]\n\n"
        + KEEPER.format(name=name) + "\n\n" + bookkeeper.RULES.format(name=name) + "\n\n"
        + scene.KEEPER_RULES.format(name=name) + "\n\n"
        f"Current notebook:\n{render(nb)}\n\n"
        f"Current codex ({name}'s knowledge, latest facts only):\n"
        f"{render_codex(codex, KEEPER_FACTS) or '(empty)'}\n\n"
        f"Current scene and locations:\n{scene.render(atlas) or '(nothing recorded yet)'}\n\n"
        f"{name}'s sheet now (already includes applied changes):\n{bookkeeper.sheet_line(character)}\n"
        f"Already applied to the sheet: {'; '.join(applied) or 'nothing'}\n\n"
        f"Latest exchange (the end of the conversation above):\n{_exchange(context + turn, name)}"
    )
    # Sent as a continuation of the DM's conversation (secrets and all are already in it) so it
    # reuses the DM's cached prompt and leaves it in place for the next turn.
    from . import engine, prompts  # local: prompts imports this module

    request = prompts.continuation(campaign, messages, int(settings["num_ctx"]),
                                   engine.load_prompt_snapshot(campaign_id), task)
    raw = await ollama.chat(settings, request, temperature=0.4, schema=UPDATE_SCHEMA)
    try:
        updates = json.loads(raw)
    except json.JSONDecodeError:
        return False
    if not isinstance(updates, dict):
        return False

    changed = False
    if sheet_on:
        changed |= bookkeeper.apply_missing(campaign, dm_turn, updates.get("sheet_tags") or [])
    if plan_on:
        through = turn[-1]["id"]
        if apply_updates(nb, updates):
            db.add_snapshot("notebooks", campaign_id, through, render(nb))
            changed = True
        if apply_codex(codex, updates, nb.get("time") or ""):
            db.add_snapshot("codices", campaign_id, through, render_codex(codex))
            changed = True
        if scene.apply(atlas, updates):
            db.add_snapshot("atlases", campaign_id, through, scene.render(atlas))
            changed = True
    return changed
