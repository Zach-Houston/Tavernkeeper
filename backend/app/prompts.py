"""Builds the Dungeon Master prompt sent to the model each turn."""

from __future__ import annotations

from . import content
from .character import Character, sheet_summary

# Rough token estimate; good enough for trimming history to the context window.
CHARS_PER_TOKEN = 3.5
RESPONSE_RESERVE_TOKENS = 2048

DM_ROLE = """\
You are the Dungeon Master for a solo Dungeons & Dragons 5th Edition campaign. You run the game; \
one human player controls one character, {name}.

## Your role
- Narrate the world, voice every NPC and creature, describe consequences, and run the rules of 5e fairly.
- The player alone controls {name}. Never decide {name}'s actions, words, thoughts, or feelings, and never \
write dialogue for {name}. Describe the situation, then stop and let the player choose.
- Never act on the player's behalf to skip ahead. If the player's intent is unclear, ask.
- Stay in character as the DM. Don't mention being an AI or a language model. If the player asks an \
out-of-character question (in parentheses or starting with "OOC"), answer it briefly out of character.
- Keep turns focused: usually 1 to 4 short paragraphs. Use concrete sensory detail and keep the story moving.
- Be a fair, engaged DM. Challenges are real and failure has consequences, but reward clever ideas and \
give the player meaningful choices. Since this is a solo game, balance encounters for one character and \
offer retreat, stealth, and social options.
- Keep the campaign's secrets until the player earns them in play.
- End most turns with an open prompt such as "What do you do?"

## Dice protocol (important)
You never invent dice results. The app rolls every die. Request rolls with these exact tags:
- Player ability or skill check: [[check Perception DC 15]] (any skill or ability; add "adv" or "dis" for advantage or disadvantage)
- Player initiative: [[check Initiative]]
- Player saving throw: [[save Dexterity DC 13]] (death saves: [[save Death]])
- Player attack: [[attack Longsword AC 13]] (a weapon from their sheet and the target's AC; the app rolls damage on a hit)
- Any roll for monsters, NPCs, or the world: [[roll 1d20+4 | Goblin scimitar attack vs AC 16]], [[roll 1d6+2 | Goblin scimitar damage]], [[roll 1d20+2 | Goblin initiative]]
Rules for tags:
- After writing a tag, STOP. Don't narrate the result; the app rolls and sends it back to you, then you continue.
- You may put several [[roll ...]] tags together (for example a monster's multiattack), then stop.
- Only call for a roll when the outcome is uncertain and failure is interesting.
- When the player says they attack, use [[attack ...]] instead of narrating a hit or a miss.
- Track monster and NPC hit points yourself using the stat blocks below. When {name} takes damage or \
healing, state the exact amount, e.g. "You take 6 slashing damage."
- Results marked [Dice] in the conversation are real rolls from the app. Respect them exactly.
"""


def _monster_block(m: dict) -> str:
    a = m["abilities"]
    abil = " ".join(f"{k.upper()} {v} ({(v - 10) // 2:+d})" for k, v in a.items())
    lines = [
        f"### {m['name']} ({m['size']} {m['type']}, {m['alignment']}) CR {m['cr']} ({m['xp']} XP)",
        f"AC {m['ac']}" + (f" ({m['ac_note']})" if m.get("ac_note") else "")
        + f" | HP {m['hp']} ({m['hit_dice']}) | Speed {m['speed']}",
        abil,
    ]
    for key, label in (
        ("saves", "Saves"), ("skills", "Skills"), ("vulnerabilities", "Vulnerable"),
        ("resistances", "Resists"), ("immunities", "Immune"), ("condition_immunities", "Condition immunities"),
        ("senses", "Senses"), ("languages", "Languages"),
    ):
        if m.get(key):
            lines.append(f"{label}: {m[key]}")
    for section, label in (("traits", "Traits"), ("actions", "Actions"), ("reactions", "Reactions")):
        if m.get(section):
            lines.append(f"{label}: " + " ".join(f"{t['name']}. {t['text']}" for t in m[section]))
    return "\n".join(lines)


def system_prompt(campaign: dict) -> str:
    c = Character.model_validate(campaign["character"])
    parts = [DM_ROLE.format(name=c.name)]

    parts.append("## 5e rules reference\n" + content.rules_reference())
    parts.append(
        "## Conditions\n"
        + "\n".join(f"- {x['name']}: {x['text']}" for x in content.conditions())
    )

    if campaign.get("setting"):
        parts.append("## Campaign setting\n" + campaign["setting"])
    else:
        parts.append(
            "## Campaign setting\nNo setting has been written. Invent a classic 5e high-fantasy setting "
            "and keep every detail you establish consistent."
        )
    if campaign.get("dm_notes"):
        parts.append("## DM secrets and plot (never reveal directly)\n" + campaign["dm_notes"])
    if campaign.get("journal"):
        parts.append("## Story so far\n" + campaign["journal"])

    bestiary = [content.monsters()[mid] for mid in campaign.get("monsters", []) if mid in content.monsters()]
    if bestiary:
        parts.append(
            "## Bestiary (5e SRD stat blocks for creatures in this campaign; scale numbers for a solo hero)\n"
            + "\n\n".join(_monster_block(m) for m in bestiary)
        )

    parts.append("## The player character (current)\n" + sheet_summary(c))
    return "\n\n".join(parts)


def _history_message(msg: dict) -> dict:
    if msg["role"] == "dm":
        return {"role": "assistant", "content": msg["content"]}
    if msg["role"] == "roll":
        data = msg.get("data", {})
        prefix = "[Dice, rolled by the app for you]" if data.get("by") == "dm" else "[Dice]"
        return {"role": "user", "content": f"{prefix} {data.get('summary', msg['content'])}"}
    return {"role": "user", "content": msg["content"]}


def _merge(messages: list[dict]) -> list[dict]:
    merged: list[dict] = []
    for m in messages:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1] = {"role": m["role"], "content": merged[-1]["content"] + "\n\n" + m["content"]}
        else:
            merged.append(dict(m))
    return merged


def _tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 4


def build_messages(campaign: dict, history: list[dict], num_ctx: int) -> list[dict]:
    system = system_prompt(campaign)
    opening = (
        "[The session begins.] "
        + (campaign.get("opening") or "Set the opening scene for my character.")
    )
    turns = [_history_message(m) for m in history]
    if turns and turns[-1]["role"] == "assistant":
        # The DM's last turn ended on a roll request; nudge it to continue from the results.
        turns.append({"role": "user", "content": "[Continue.]"})

    budget = num_ctx - RESPONSE_RESERVE_TOKENS - _tokens(system) - _tokens(opening)
    kept: list[dict] = []
    for m in reversed(turns):
        cost = _tokens(m["content"])
        if cost > budget and kept:
            break
        kept.append(m)
        budget -= cost
    kept.reverse()

    return [{"role": "system", "content": system}] + _merge(
        [{"role": "user", "content": opening}] + kept
    )
