"""Periodic consistency check across the campaign's memory documents.

The keeper updates the notebook and codex a turn at a time, so they can drift from what actually
happened: a slain NPC still plotting off-screen, a resolved thread still open, a clock that has
passed its deadline, a codex entry claiming knowledge the hero never gained. Every so often (and on
demand) one structured call compares them against the chronicle and the recent transcript, which
count as the record of what happened, and returns fixes that the app applies.

The hero's false beliefs are not errors: the codex may disagree with the notebook's truth. A codex
entry is only flagged if the story has already shown the hero otherwise.
"""

from __future__ import annotations

import json

from . import db, notebook, ollama

AUDIT_EVERY_DM_TURNS = 10
TRANSCRIPT_MESSAGES = 12

_SECTION_KEYS = list(notebook.SECTIONS) + list(notebook.CODEX_SECTIONS)
SCHEMA = {
    "type": "object",
    "properties": {
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "document": {"type": "string", "enum": ["notebook", "codex"]},
                    "section": {"type": "string", "enum": _SECTION_KEYS},
                    "name": {"type": "string"},
                    "problem": {"type": "string"},
                    "action": {"type": "string", "enum": ["rewrite", "remove"]},
                    "text": {"type": "string"},
                },
                "required": ["document", "section", "name", "problem", "action", "text"],
            },
        }
    },
    "required": ["issues"],
}

AUDITOR = """\
You check the memory documents of a solo D&D 5e campaign starring {name} for contradictions. The \
chronicle and the recent transcript are the record of what has actually happened; trust them over \
everything else.

Check the notebook (the DM's hidden plan) for entries that contradict what happened:
- an NPC who died, left, or was captured still acting off-screen or still holding old plans;
- a thread that was resolved but is still written as open, or an open thread whose stated truth \
conflicts with events;
- a clock whose deadline has passed or that is out of step with the current in-game time;
- an NPC mind that knows something the NPC never witnessed or was told, or that misses something \
they plainly witnessed.

Check the codex ({name}'s knowledge) for entries that:
- claim {name} knows something {name} never saw, was told, or worked out; or
- contradict what {name} personally experienced in the chronicle or transcript.
Do NOT report codex entries just because they differ from the notebook or the secrets. {name} is \
allowed to be wrong. A false belief is only an issue once events have already shown {name} the truth.

For each real issue return: document, section (the entry's section key), name (the exact existing \
entry name), problem (one sentence), action ("rewrite" with the corrected full entry text, or \
"remove"), and text ("" when removing). A codex entry is a summary line followed by indented \
"- source: fact" lines; a rewrite's text replaces the summary and keeps those lines, unless one of them \
is wrong: then give the corrected summary followed by every fact line to keep, one per line. Return an empty list if everything is consistent. Never invent \
problems, and never "fix" an entry by adding events that didn't happen."""


def _transcript(messages: list[dict], name: str) -> str:
    return notebook._exchange(messages, name)


def due(campaign: dict, messages: list[dict]) -> bool:
    """Run after every AUDIT_EVERY_DM_TURNS DM turns, and after the chronicle condenses history."""
    through = campaign.get("audit_through") or 0
    dm_turns = sum(1 for m in messages if m["role"] == "dm" and m["id"] > through)
    folded = (campaign.get("chronicle_through") or 0) > through
    return dm_turns >= AUDIT_EVERY_DM_TURNS or (folded and dm_turns > 0)


def _apply(issue: dict, nb: dict, codex: dict) -> bool:
    doc = nb if issue.get("document") == "notebook" else codex
    entries = doc.get(issue.get("section"))
    if not isinstance(entries, dict):
        return False
    existing = notebook._match(entries, issue.get("name", ""))
    if existing is None:
        return False
    if issue.get("action") == "remove":
        del entries[existing]
        return True
    if doc is codex:
        return notebook.revise_codex(codex, issue["section"], existing, issue.get("text", ""))
    return notebook._upsert(doc, issue["section"], existing, issue.get("text", ""))


async def run(campaign_id: int) -> dict | None:
    """Check and fix the notebook and codex. Returns the report, which is also saved."""
    campaign = db.get_campaign(campaign_id)
    messages = db.list_messages(campaign_id)
    if campaign is None or not messages:
        return None
    name = campaign["character"].get("name", "the hero")
    nb = notebook.parse(campaign["notebook"])
    codex = notebook.parse_codex(campaign["codex"])
    request = (
        f"Chronicle:\n{campaign.get('chronicle') or '(nothing condensed yet)'}\n\n"
        f"Recent transcript:\n{_transcript(messages[-TRANSCRIPT_MESSAGES:], name)}\n\n"
        f"Notebook:\n{notebook.render(nb)}\n\n"
        f"Codex:\n{notebook.render_codex(codex) or '(empty)'}"
    )
    raw = await ollama.chat(
        db.get_settings(),
        [{"role": "system", "content": AUDITOR.format(name=name)}, {"role": "user", "content": request}],
        temperature=0,
        schema=SCHEMA,
    )
    try:
        issues = [i for i in json.loads(raw).get("issues", []) if isinstance(i, dict)]
    except (json.JSONDecodeError, AttributeError):
        issues = []

    nb_before, codex_before = notebook.render(nb), notebook.render_codex(codex)
    for issue in issues:
        issue["applied"] = _apply(issue, nb, codex)
    through = messages[-1]["id"]
    if notebook.render(nb) != nb_before:
        db.add_snapshot("notebooks", campaign_id, through, notebook.render(nb))
    if notebook.render_codex(codex) != codex_before:
        db.add_snapshot("codices", campaign_id, through, notebook.render_codex(codex))
    report = {"through": through, "issues": issues}
    db.add_snapshot("audits", campaign_id, through, json.dumps(report))
    return report


async def maybe_run(campaign_id: int) -> None:
    """Background hook after each turn: run the check when it's due."""
    if not db.get_settings().get("audit", True):
        return
    campaign = db.get_campaign(campaign_id)
    if campaign is not None and due(campaign, db.list_messages(campaign_id)):
        await run(campaign_id)
