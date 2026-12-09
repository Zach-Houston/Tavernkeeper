"""The referee: decides, before the DM narrates, whether the player's action calls for dice.

Left to itself the DM narrator often just resolves an attempt ("you trace the smell to...", "your
hand closes around his throat") without asking for a roll. At a real table the DM calls for the
roll first, so this runs a short structured call on each player action and rules one of:
- check:   an ability check against a DC (searching, sneaking, persuading...)
- contest: an opposed roll against a specific creature (grapple, shove, trip, wrestling free)
- attack:  an attack on someone; they go on the combat tracker so the app knows their AC and HP
It also reports what the player's hero spends or does (a spell cast, a limited-use feature, a rest, and
the advantage and disadvantage the situation gives an attack, and where the hero moves: the app moves the token,
see engine.apply_hero_move); declared.py applies those to the sheet
before the DM narrates, so the app, not the DM, owns the resources and the numbers.
The app posts the request (with a Roll button) before any narration, and the DM narrates the
outcome from the real result.

The call is sent as a continuation of the DM's own conversation, so it reuses the DM's cached
prompt (see prompts.continuation) instead of costing a full re-read.
"""

from __future__ import annotations

import json
import re

from . import combat, db, ollama, prompts, rolls, rules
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
        "attack_advantage": {"type": "boolean"},
        "attack_disadvantage": {"type": "boolean"},
        "single_attack": {"type": "boolean"},
        "reckless_attack": {"type": "boolean"},
        "bonus_unarmed_strike": {"type": "boolean"},
        "spell": {"type": "string"},
        "spell_level": {"type": "integer"},
        "feature": {"type": "string"},
        "feature_amount": {"type": "integer"},
        "heals_self": {"type": "boolean"},
        "rest": {"type": "string", "enum": ["", "short", "long"]},
        "move_to": {"type": "string"},
        "dash": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["kind", "skill", "dc", "opponent", "opponent_skill", "opponent_bonus", "creature",
                 "opponent_ac", "opponent_hp", "weapon", "attack_advantage", "attack_disadvantage", "single_attack", "reckless_attack", "bonus_unarmed_strike", "spell", "spell_level", "feature",
                 "feature_amount", "heals_self", "rest", "move_to", "dash", "reason"],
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

Also report what {name} spends or does, whatever kind you chose (these are independent of "kind"):
- spell: the spell {name} says they cast now, even if it isn't on the sheet (sheet spells: {spells}); \
spell_level: the slot level the player names, else 0. Not for a spell merely mentioned or planned.
- feature: a limited-use feature {name} says they use now ({features}), e.g. Second Wind, Rage, Channel \
Divinity, Lay on Hands, or a monk's ki option (Flurry of Blows, Patient Defense, Step of the Wind); feature_amount: the points the player names for a pool like Lay on Hands, else 0.
- reckless_attack: true if {name} declares Reckless Attack (a barbarian), else false. Do not put it in attack_advantage: the app adds it.
- bonus_unarmed_strike: true if {name} (a monk) says they also make an unarmed strike as a bonus action after attacking (Martial Arts: "and a bonus unarmed strike", "then punch with my off hand"), else false. Not for Flurry of Blows (that is feature) and not if they only punch once. The app adds the strike itself.
- single_attack: true only if the attack is not the Attack action (an opportunity attack, a single bonus-action strike, a spell attack, or {name} says they make just one attack); otherwise false. The app adds the extra attacks of Extra Attack and a Flurry of Blows itself, so report one attack.
- heals_self: false only if a healing spell or feature is aimed at someone else, otherwise true.
- rest: "long" if {name} sleeps or rests for the night (about eight hours), "short" for resting about an \
hour, otherwise "".
- move_to: where {name} moves to this turn, if they say they walk, run, step or go somewhere: a name from the map (a creature, an exit or a feature, e.g. "Bar counter", "Front door", "Goblin 2") or squares as "x,y"; else "". dash: true only if they Dash or sprint. The app moves the hero along the grid, by their speed; never count the move as a result yourself, and don't report a move for an attack ("I attack the goblin" is not a move: the app closes the distance itself).
- attack_advantage and attack_disadvantage (only when {name} attacks): report both separately, from the target and the surroundings only. attack_advantage is true if the target is prone and within 5 feet, blinded, restrained, paralyzed, stunned or unconscious, or can't see {name} ({name} hidden or unseen, invisible, or the target blind or in total darkness). A target that merely hasn't noticed {name}, is distracted, far away or has its back turned is NOT advantage: only an attacker the target cannot see is. attack_disadvantage is true if the target is prone and farther than 5 feet, or {name} shoots or throws with a hostile creature within 5 feet (the app measures the distance and range on the map when there is one). Both can be true. Never count {name}'s own conditions (blinded, poisoned, prone, frightened...): the app handles those and combines everything.

Answer as JSON, e.g. {{"kind": "contest", "skill": "Athletics", "dc": 0, "opponent": "Gate guard", \
"opponent_skill": "Athletics", "opponent_bonus": 1, "creature": "Guard", "opponent_ac": 0, "opponent_hp": 0, \
"weapon": "", "attack_advantage": false, "attack_disadvantage": false, "single_attack": false, "reckless_attack": false, "bonus_unarmed_strike": false, "spell": "", "spell_level": 0, "feature": "", "feature_amount": 0, \
"heals_self": true, "rest": "", "move_to": "", "dash": false, "reason": "Grab the guard by the throat"}}."""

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


def parse_declared(raw: str) -> dict:
    """What the player's hero declared they spend or do ({} if nothing): spell (+ spell_level, heals_self),
    feature (+ amount) and rest. Attack mode is read by parse_ruling."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict = {}
    if spell := _clean(data.get("spell"), 60):
        out["spell"] = spell
        if 1 <= _int(data.get("spell_level")) <= 9:
            out["spell_level"] = _int(data.get("spell_level"))
    if feature := _clean(data.get("feature"), 60):
        out["feature"] = feature
        if _int(data.get("feature_amount")) > 0:
            out["amount"] = _int(data.get("feature_amount"))
    if data.get("reckless_attack") is True:
        out["reckless"] = True
    if data.get("bonus_unarmed_strike") is True:
        out["martial_arts"] = True
    if str(data.get("rest") or "").strip().lower() in ("short", "long"):
        out["rest"] = str(data["rest"]).strip().lower()
    if move_to := _clean(data.get("move_to"), 60):
        out["move_to"] = move_to
        if data.get("dash") is True:
            out["dash"] = True
    if out and data.get("heals_self") is False:
        out["heals_self"] = False
    return out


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
        old_mode = str(data.get("attack_mode") or "").strip().lower()  # the older single field
        adv = data.get("attack_advantage") is True or old_mode == "advantage"
        dis = data.get("attack_disadvantage") is True or old_mode == "disadvantage"
        return {"kind": "attack", "weapon": _clean(data.get("weapon")) or "Unarmed strike", "opponent": opponent,
                "creature": _clean(data.get("creature")), "ac": max(5, min(25, _int(data.get("opponent_ac"), 12) or 12)),
                "hp": max(1, min(300, _int(data.get("opponent_hp"), 10) or 10)), "reason": reason,
                "advantage": adv, "disadvantage": dis, "single": data.get("single_attack") is True,
                "mode": "normal" if adv == dis else "advantage" if adv else "disadvantage"}
    return None


async def rule(campaign: dict, history: list[dict], snapshot: dict | None) -> tuple[dict | None, dict]:
    """(the roll the action needs or None, what the hero declared they spend or do)."""
    settings = db.get_settings()
    c = Character.model_validate(campaign["character"])
    attacks = ", ".join(a.name for a in c.attacks) or "none"
    spells = ", ".join(s.name for s in rules.sheet_spells(c)) or "none"
    features = ", ".join(r.name for r in c.resources) or "none"
    request = prompts.continuation(campaign, history, int(settings["num_ctx"]), snapshot,
                                   TASK.format(name=c.name, attacks=attacks, spells=spells, features=features))
    raw = await ollama.chat(settings, request, temperature=0, schema=SCHEMA)
    return parse_ruling(raw), parse_declared(raw)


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
    if "advantage" in ruling or "disadvantage" in ruling:
        adv, dis = bool(ruling.get("advantage")), bool(ruling.get("disadvantage"))
    else:  # a ruling saved with the older single mode
        adv, dis = ruling.get("mode") == "advantage", ruling.get("mode") == "disadvantage"

    def mode_of(advantage: bool) -> str:
        return (" adv" if advantage else "") + (" dis" if dis else "")

    count = max(1, int(ruling.get("count") or 1))
    tags = [f"[[attack {ruling['weapon']} vs {name}{mode_of(adv or bool(ruling.get('reckless')))}]]"] * count
    tags += [f"[[attack Unarmed strike vs {name}{mode_of(adv)}]]"] * int(ruling.get("flurry") or 0)  # Flurry strikes: no Reckless
    tags += [f"[[attack Unarmed strike vs {name}{mode_of(adv)}]]"] * int(ruling.get("bonus_strike") or 0)  # Martial Arts: no Reckless
    return f"{lead}{spawn} {' '.join(tags)}"


def plan_attacks(ruling: dict, c: Character, mods: dict | None = None) -> dict:
    """The attack ruling with what the app owns added: one request per attack of the Attack action (Extra
    Attack), the two bonus-action unarmed strikes of a Flurry of Blows the app has paid ki for, and the
    advantage of a Reckless Attack it accepted. Other rulings are returned unchanged."""
    if ruling.get("kind") != "attack":
        return ruling
    mods = mods or {}
    out = dict(ruling)
    spell_attack = bool(ruling.get("spell")) or rules.names_a_spell(ruling.get("weapon", ""))
    # Extra Attack is for weapon attacks of the Attack action; a spell attack (Fire Bolt) is one attack.
    out["count"] = 1 if ruling.get("single") or spell_attack else rules.attacks_per_action(c)
    out["flurry"] = 2 if mods.get("flurry") else 0
    out["bonus_strike"] = 1 if mods.get("martial_arts") and not mods.get("flurry") else 0  # one bonus action: never both
    out["reckless"] = bool(mods.get("reckless"))
    return out


def pending_requests(text: str) -> list[dict]:
    return [r.to_dict() for r in rolls.parse_tags(text) if r.kind in rolls.PLAYER_KINDS]
