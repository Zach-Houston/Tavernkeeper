"""The referee: decides, before the DM narrates, whether the player's action calls for dice.

Left to itself the DM narrator often just resolves an attempt ("you trace the smell to...", "your
hand closes around his throat") without asking for a roll. At a real table the DM calls for the
roll first, so this runs a short structured call on each player action and rules one of:
- check:   an ability check against a DC (searching, sneaking, persuading...)
- contest: an opposed roll against a specific creature (grapple, shove, trip, wrestling free)
- attack:  an attack on someone; they go on the combat tracker so the app knows their AC and HP
The app posts the request (with a Roll button) before any narration, and the DM narrates the
outcome from the real result.

The call is sent as a continuation of the DM's own conversation, so it reuses the DM's cached
prompt (see prompts.continuation) instead of costing a full re-read.
"""

from __future__ import annotations

import json
import re

from . import combat, db, ollama, prompts, rolls
from .character import Character, resolve_ability, resolve_skill

KINDS = ("none", "check", "contest", "attack")

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "skill": {"type": "string"},
        "dc": {"type": "integer"},
        "opponent": {"type": "string"},
        "opponent_skill": {"type": "string"},
        "opponent_bonus": {"type": "integer"},
        "creature": {"type": "string"},
        "opponent_ac": {"type": "integer"},
        "opponent_hp": {"type": "integer"},
        "weapon": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["kind", "skill", "dc", "opponent", "opponent_skill", "opponent_bonus", "creature",
                 "opponent_ac", "opponent_hp", "weapon", "reason"],
}

TASK = """\
[A task from the app, not part of the story. Don't continue the narration; answer only with the JSON requested.]

You are the rules referee. {name}'s player just declared the action in the last message. Before the DM \
narrates anything, decide whether D&D 5e settles it with dice, and how.

kind "attack": {name} tries to hurt someone: a weapon, a punch or kick, choking, a thrown object. \
weapon: the attack from {name}'s sheet ({attacks}), or "Unarmed strike". opponent: a short name for the \
target (e.g. "Gate guard"). creature: the target's creature type from the bestiary roster (e.g. Guard, \
Goblin, Commoner) if one fits, else "". opponent_ac and opponent_hp: your estimate if creature is "".
kind "contest": {name} grabs, grapples, shoves, trips, disarms or wrestles free from someone, or sneaks \
past someone actively watching. skill: {name}'s skill (Athletics for grabbing and shoving; Stealth for \
sneaking; "Athletics/Acrobatics" for escaping a grab). opponent, opponent_skill (Athletics/Acrobatics \
to resist a grab or shove; Perception against sneaking) and opponent_bonus (from its stat block: the \
skill bonus if listed, else the ability modifier).
kind "check": the outcome is uncertain and failure would matter, with no specific opponent: Investigation \
(searching, deducing where something comes from), Perception (noticing something hidden or faint), \
Insight (reading someone), Persuasion/Deception/Intimidation (someone who might refuse), Athletics \
(climbing, jumping, forcing), Acrobatics (balancing), Arcana/History/Nature/Religion (recalling lore), \
Survival, Medicine, Animal Handling, Sleight of Hand. dc: 10 easy, 13 moderate, 15 hard, 18 to 20 very hard.
kind "none": ordinary conversation, simple actions anyone could do, anything certain to succeed or fail, \
out-of-character questions, or if the DM's last message already asked for the roll this action needs.

reason: what {name} attempts, in under ten words, from the player's point of view ("Grab the guard by \
the throat"). Fill unused fields with "" or 0.

Answer as JSON, e.g. {{"kind": "contest", "skill": "Athletics", "dc": 0, "opponent": "Gate guard", \
"opponent_skill": "Athletics", "opponent_bonus": 1, "creature": "Guard", "opponent_ac": 0, "opponent_hp": 0, \
"weapon": "", "reason": "Grab the guard by the throat"}}."""

# Actions that are never adjudicated: out-of-character remarks and "look closer" requests.
_SKIP_RE = re.compile(r"^\s*(\(|ooc\b|\[look\])", re.IGNORECASE)


def wants_check(text: str) -> bool:
    return bool(text.strip()) and not _SKIP_RE.match(text)


def _clean(value: object, limit: int = 80) -> str:
    return " ".join(str(value or "").replace("[", "").replace("]", "").replace("|", "").split())[:limit]


def _int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _skill(name: str) -> str | None:
    found = resolve_skill(name) or resolve_ability(name)
    return found.title() if found else None


def parse_ruling(raw: str) -> dict | None:
    """A usable ruling, or None if no roll is needed (or the answer is unusable)."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    kind = data.get("kind")
    if kind is None and data.get("roll"):  # the older, check-only shape
        kind = "check"
    reason = _clean(data.get("reason"), 120).rstrip(".")
    if kind == "check":
        skill = _skill(str(data.get("skill") or ""))
        if not skill:
            return None
        return {"kind": "check", "skill": skill, "dc": min(30, max(5, _int(data.get("dc"), 13) or 13)), "reason": reason}
    if kind == "contest":
        options = [_skill(o) for o in re.split(r"\s*/\s*|\s+or\s+", str(data.get("skill") or ""))]
        options = [o for o in options if o]
        opponent = _clean(data.get("opponent"))
        if not options or not opponent:
            return None
        their_skill = _skill(str(data.get("opponent_skill") or "")) or "Athletics"
        return {"kind": "contest", "skill": "/".join(dict.fromkeys(options)), "opponent": opponent,
                "opponent_skill": their_skill, "opponent_bonus": max(-5, min(15, _int(data.get("opponent_bonus")))),
                "reason": reason}
    if kind == "attack":
        opponent = _clean(data.get("opponent"))
        if not opponent:
            return None
        return {"kind": "attack", "weapon": _clean(data.get("weapon")) or "Unarmed strike", "opponent": opponent,
                "creature": _clean(data.get("creature")), "ac": max(5, min(25, _int(data.get("opponent_ac"), 12) or 12)),
                "hp": max(1, min(300, _int(data.get("opponent_hp"), 10) or 10)), "reason": reason}
    return None


async def rule(campaign: dict, history: list[dict], snapshot: dict | None) -> dict | None:
    settings = db.get_settings()
    c = Character.model_validate(campaign["character"])
    attacks = ", ".join(a.name for a in c.attacks) or "none"
    request = prompts.continuation(campaign, history, int(settings["num_ctx"]), snapshot,
                                   TASK.format(name=c.name, attacks=attacks))
    raw = await ollama.chat(settings, request, temperature=0, schema=SCHEMA)
    return parse_ruling(raw)


def request_text(ruling: dict, fight: dict | None = None) -> str:
    """The referee's message, written like a DM roll request so the DM's history stays natural.

    For an attack on someone who isn't on the combat tracker yet, it also spawns them there
    (with their bestiary stats when the creature type is known) so the app has their AC and HP.
    """
    lead = f"{ruling['reason']}." if ruling.get("reason") else "That calls for a roll."
    kind = ruling["kind"]
    if kind == "check":
        return f"{lead} [[check {ruling['skill']} DC {ruling['dc']}]]"
    if kind == "contest":
        bonus = f"{ruling['opponent_bonus']:+d}"
        return f"{lead} [[contest {ruling['skill']} vs {ruling['opponent']} {ruling['opponent_skill']} {bonus}]]"
    # attack
    tracked = combat.find(fight, ruling["opponent"]) if combat.is_active(fight) else None
    spawn = ""
    name = ruling["opponent"]
    if tracked is not None:
        name = tracked["name"]
    elif ruling["creature"] and combat._monster(ruling["creature"]):
        spawn = f" [[spawn {ruling['creature']} as {name}]]"
    else:
        spawn = f" [[spawn {name} hp {ruling['hp']} ac {ruling['ac']}]]"
    return f"{lead}{spawn} [[attack {ruling['weapon']} vs {name}]]"


def pending_requests(text: str) -> list[dict]:
    return [r.to_dict() for r in rolls.parse_tags(text) if r.kind in rolls.PLAYER_KINDS]
