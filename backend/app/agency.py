"""Checks every DM reply against two table rules, and rewrites it when it breaks them.

1. The player decides their character's actions, words, thoughts and feelings. Models still slip
   ("You nod and draw your sword"); those sentences are reworked.
2. Dice settle what others do to the hero. Models narrate "the guard shoves you back" without a
   roll; such a reply is cut back to the moment the creature acts and ends with the roll it needed
   (an attack roll, a contest or a save), and the turn continues from the result.

One short structured call finds problems; only if there are any, a second call rewrites the reply.
A rewrite is accepted only if it keeps the reply's other tags (the app already acted on them) and,
for rule 2, adds the missing roll. Sheet changes from an outcome that was cut are undone. Both
calls continue the DM's own conversation, so they reuse its cached prompt.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from . import combat, db, maptags, ollama, prompts, rolls

SCHEMA = {
    "type": "object",
    "properties": {
        "violated": {"type": "boolean"},
        "quotes": {"type": "array", "items": {"type": "string"}},
        "unrolled": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"quote": {"type": "string"}, "tag": {"type": "string"}},
                "required": ["quote", "tag"],
            },
        },
    },
    "required": ["violated", "quotes", "unrolled"],
}

CHECK_TASK = """\
[A task from the app, not part of the story. Don't continue the narration; answer only with the JSON requested.]

Check your last reply (the message just above) against two rules.

Rule 1: the player alone decides {name}'s actions, words, thoughts, feelings and decisions. Under \
"quotes", copy exactly every sentence where you made {name} do, say, think, feel or decide something the \
player did not declare in their latest message. Set "violated" to true if there are any. These are fine \
and must NOT be quoted: restating what the player declared; what {name} perceives (sees, hears, smells); \
involuntary results of rolled game events; questions such as "What do you do?".

Rule 2: dice settle what others do to {name}. Under "unrolled", list every sentence where you decided the \
result of something an NPC, creature or hazard did to {name} that 5e settles with dice (an attack \
hitting, a shove or grab working, a trip, a poison or spell taking hold) when no [Dice] result for it \
appears in the conversation. For each, give "quote" (the sentence, copied exactly) and "tag" (the roll \
that should have come first):
- its attack: [[roll 1d20+3 | Gate guard spear attack vs AC 18]] (its attack bonus, {name}'s AC)
- a shove, grab or trip: [[contest Athletics/Acrobatics vs Gate guard Athletics +1]] ({name}'s skills first)
- poison, a spell or a trap: [[save Constitution DC 12]]
Attempts that haven't landed yet ("he lunges for your arm") are fine; only decided results count.

Answer as JSON: {{"violated": false, "quotes": [], "unrolled": [{{"quote": "He shoves you back two steps.", \
"tag": "[[contest Athletics/Acrobatics vs Gate guard Athletics +1]]"}}]}}, or with empty lists if both rules hold."""

REVISE_TASK = """\
[A task from the app, not part of the story.]

Rewrite your last reply to fix these problems:
{problems}
Change only what these problems require and keep everything else word for word, including every [[...]] \
tag that stays. Output only the revised reply, nothing else."""

_TAG_RE = re.compile(r"\[\[.*?\]\]", re.DOTALL)
_ROLL_KINDS = ("roll", "check", "save", "contest")


def _norm(tag: str) -> str:
    return " ".join(tag.split())


def _tags(text: str) -> Counter:
    return Counter(_norm(t) for t in _TAG_RE.findall(text))


def _flat(text: str) -> str:
    return " ".join(text.split())


def parse_findings(raw: str, reply: str) -> tuple[list[str], list[dict]]:
    """(quotes for rule 1, [{"quote", "tag"}] for rule 2), keeping only what really appears in the
    reply (the checker sometimes paraphrases) and roll tags the app understands."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return [], []
    if not isinstance(data, dict):
        return [], []
    flat = _flat(reply)
    quotes = []
    if data.get("violated"):
        for q in data.get("quotes") or []:
            q = _flat(str(q)).strip()
            if len(q) >= 8 and q in flat:
                quotes.append(q)
    unrolled = []
    for u in data.get("unrolled") or []:
        if not isinstance(u, dict):
            continue
        q, tag = _flat(str(u.get("quote", ""))).strip(), _norm(str(u.get("tag", "")))
        parsed = rolls.parse_tags(tag)
        if len(q) >= 8 and q in flat and len(parsed) == 1 and parsed[0].kind in _ROLL_KINDS:
            unrolled.append({"quote": q, "tag": tag})
    return quotes, unrolled


def parse_quotes(raw: str, reply: str) -> list[str]:
    return parse_findings(raw, reply)[0]


def accept_revision(original: str, revised: str, needed: list[str] = ()) -> bool:
    """Rule 1 fixes must keep every tag. Rule 2 fixes may drop the cut outcome's tags, must add a
    roll for each unrolled result, and must not touch combat-tracker tags."""
    revised = revised.strip()
    if not revised or len(revised) < len(original) * (0.2 if needed else 0.3):
        return False
    old, new = _tags(original), _tags(revised)
    if not needed:
        return new == old
    added = new - old
    added_rolls = [t for t in added.elements() if (p := rolls.parse_tags(t)) and p[0].kind in _ROLL_KINDS]
    if len(added_rolls) < len(needed) or len(added_rolls) != sum(added.values()):
        return False  # a needed roll is missing, or something other than rolls was added
    return all(Counter(rx.findall(original)) == Counter(rx.findall(revised))
               for rx in (combat.COMBAT_TAG_RE, maptags.TAG_RE))


def _problems(name: str, quotes: list[str], unrolled: list[dict]) -> str:
    lines = [f'- "{q}" decides something for {name}. Remove or rework it so {name} doesn\'t act, and end '
             'with an open question such as "What do you do?".' for q in quotes]
    lines += [f'- "{u["quote"]}" decides the result without dice. Stop the reply at the moment that creature '
              f'acts: describe the attempt but not its result, delete everything after it (including any '
              f'[[...]] tags for its effects), and end with exactly this tag: {u["tag"]}' for u in unrolled]
    return "\n".join(lines)


def _redo_sheet(campaign_id: int, msg: dict, revised: str) -> dict:
    """The rewrite cut an outcome: undo the reply's sheet changes and apply the revised text's."""
    from . import engine  # local: engine imports this module

    data = dict(msg["data"])
    before = data.pop("state_before", None)
    data.pop("changes", None)
    if before is not None:
        db.update_campaign(campaign_id, {"character": before})
    redo, _ = engine._apply_sheet_tags(db.get_campaign(campaign_id), revised, exclude_id=msg["id"])
    data.update(redo)
    turn_ends = not any(r.kind == "roll" for r in rolls.parse_tags(revised))
    data["requests"] = engine._requests_for(revised, db.get_campaign(campaign_id)["character"],
                                            data.get("changes", []), turn_ends, campaign_id, msg["id"])
    return data


async def review(campaign_id: int, dm_msg: dict) -> dict | None:
    """Check the reply; returns the updated message if it was revised or flagged, else None."""
    settings = db.get_settings()
    if not settings.get("agency_check", True):
        return None
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        return None
    from . import engine  # local: engine imports this module

    name = campaign["character"].get("name", "the hero")
    history = db.list_messages(campaign_id)
    snapshot = engine.load_prompt_snapshot(campaign_id)
    num_ctx = int(settings["num_ctx"])
    raw = await ollama.chat(
        settings, prompts.continuation(campaign, history, num_ctx, snapshot, CHECK_TASK.format(name=name)),
        temperature=0, schema=SCHEMA,
    )
    quotes, unrolled = parse_findings(raw, dm_msg["content"])
    if not quotes and not unrolled:
        return None

    task = REVISE_TASK.format(problems=_problems(name, quotes, unrolled))
    revised = (await ollama.chat(settings, prompts.continuation(campaign, history, num_ctx, snapshot, task),
                                 temperature=0.4)).strip()
    needed = [u["tag"] for u in unrolled]
    data = dict(dm_msg["data"])
    note = {"quotes": quotes + [u["quote"] for u in unrolled], "unrolled": needed}
    if accept_revision(dm_msg["content"], revised, needed):
        if needed:
            data = _redo_sheet(campaign_id, dm_msg, revised)
            note["sheet_redone"] = True
        data["agency"] = {"revised": True, "original": dm_msg["content"], **note}
        db.update_message(dm_msg["id"], content=revised, data=data)
    else:
        data["agency"] = {"revised": False, **note}
        db.update_message(dm_msg["id"], data=data)
    return db.get_message(dm_msg["id"])
