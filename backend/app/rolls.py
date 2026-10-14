"""Roll-request tags emitted by the DM, and resolving them into dice results.

The DM never invents dice results. It writes tags and the app rolls:
    [[check Perception DC 15]]          player ability/skill check (add "adv"/"dis")
    [[save Dexterity DC 13]]            player saving throw
    [[attack Longsword AC 13]]          player attack roll (damage rolled on a hit)
    [[roll 1d20+4 | Goblin attack]]     a roll the app makes for the DM (monsters, NPCs, etc.)
"""

from __future__ import annotations

import random
import re
from dataclasses import asdict, dataclass

from . import dice
from .character import (
    SKILLS,
    Character,
    find_attack,
    fmt_mod,
    resolve_ability,
    resolve_skill,
    save_modifier,
    score,
    ability_mod,
    skill_modifier,
)

TAG_RE = re.compile(r"\[\[\s*(roll|check|save|attack)\b\s*(.*?)\]\]", re.IGNORECASE | re.DOTALL)
PLAYER_KINDS = ("check", "save", "attack")

_DC_RE = re.compile(r"^(?P<target>.*?)\s*(?:\bDC\s*(?P<dc>\d+))(?P<rest>.*)$", re.IGNORECASE)
_AC_RE = re.compile(r"^(?P<target>.*?)\s*(?:\bvs\.?\s*)?\bAC\s*(?P<ac>\d+)(?P<rest>.*)$", re.IGNORECASE)
_ADV_RE = re.compile(r"\b(adv|advantage)\b", re.IGNORECASE)
_DIS_RE = re.compile(r"\b(dis|disadv|disadvantage)\b", re.IGNORECASE)


@dataclass
class RollRequest:
    kind: str
    raw: str
    target: str = ""
    expression: str = ""
    label: str = ""
    dc: int | None = None
    ac: int | None = None
    mode: str = "normal"  # normal | advantage | disadvantage

    def to_dict(self) -> dict:
        return asdict(self)


def _mode(text: str) -> str:
    if _ADV_RE.search(text):
        return "advantage"
    if _DIS_RE.search(text):
        return "disadvantage"
    return "normal"


def _strip_mode(text: str) -> str:
    return _DIS_RE.sub("", _ADV_RE.sub("", text)).strip(" ,;-")


def parse_tags(text: str) -> list[RollRequest]:
    requests: list[RollRequest] = []
    for m in TAG_RE.finditer(text):
        kind = m.group(1).lower()
        body = " ".join(m.group(2).split())
        req = RollRequest(kind=kind, raw=m.group(0))
        if kind == "roll":
            expr, _, label = body.partition("|")
            try:
                dice.parse(expr)
            except dice.DiceError:
                continue
            req.expression = dice.normalize(expr)
            req.label = label.strip() or req.expression
        elif kind in ("check", "save"):
            dm = _DC_RE.match(body)
            target = dm.group("target") if dm else body
            rest = dm.group("rest") if dm else ""
            req.dc = int(dm.group("dc")) if dm else None
            req.mode = _mode(target + " " + rest)
            req.target = _strip_mode(target)
        else:  # attack
            am = _AC_RE.match(body)
            target = am.group("target") if am else body
            rest = am.group("rest") if am else ""
            req.ac = int(am.group("ac")) if am else None
            req.mode = _mode(target + " " + rest)
            req.target = _strip_mode(target)
        requests.append(req)
    return requests


def _d20(mode: str) -> str:
    return {"advantage": "2d20kh1", "disadvantage": "2d20kl1"}.get(mode, "1d20")


def _check_target(c: Character, target: str) -> tuple[str, int]:
    """Returns (label, modifier) for a check against a skill or ability name."""
    inner = re.search(r"\(([^)]+)\)", target)
    name = inner.group(1) if inner else target
    if name.strip().lower() == "initiative":
        return "Initiative", ability_mod(score(c, "dexterity"))
    skill = resolve_skill(name)
    if skill:
        ability = SKILLS[skill]
        return f"{ability.title()} ({skill.title()})", skill_modifier(c, skill)
    ability = resolve_ability(name)
    if ability:
        return ability.title(), ability_mod(score(c, ability))
    return (target.strip() or "Ability").title(), 0


def resolve_player(req: RollRequest, c: Character, rng: random.Random | None = None) -> dict:
    """Roll a player-facing request against the character sheet."""
    mode_note = "" if req.mode == "normal" else f" with {req.mode}"
    result: dict = {"by": "player", "kind": req.kind, "mode": req.mode, "dc": req.dc, "ac": req.ac}

    if req.kind == "check":
        label, mod = _check_target(c, req.target)
        r = dice.roll(dice.with_modifier(_d20(req.mode), mod), rng)
        result.update(label=f"{label} check", roll=r.to_dict(), total=r.total, natural=r.natural)
        if req.dc is not None:
            result["success"] = r.total >= req.dc

    elif req.kind == "save":
        if req.target.strip().lower() in ("death", "death save", "death saving throw"):
            r = dice.roll(_d20(req.mode), rng)
            nat = r.natural
            result.update(label="Death saving throw", roll=r.to_dict(), total=r.total, natural=nat, dc=10)
            result["success"] = r.total >= 10
            if nat == 20:
                result["note"] = "Natural 20: regains 1 hit point."
            elif nat == 1:
                result["note"] = "Natural 1: counts as two failures."
        else:
            ability = resolve_ability(req.target) or "strength"
            mod = save_modifier(c, ability)
            r = dice.roll(dice.with_modifier(_d20(req.mode), mod), rng)
            result.update(label=f"{ability.title()} saving throw", roll=r.to_dict(), total=r.total, natural=r.natural)
            if req.dc is not None:
                result["success"] = r.total >= req.dc

    elif req.kind == "attack":
        attack = find_attack(c, req.target)
        if attack is None:
            mod = ability_mod(score(c, "strength"))
            name, to_hit, damage, dtype = "Unarmed strike", mod + 2, str(max(1, 1 + mod)), "bludgeoning"
        else:
            name, to_hit, damage, dtype = attack.name, attack.to_hit, attack.damage, attack.damage_type
        r = dice.roll(dice.with_modifier(_d20(req.mode), to_hit), rng)
        nat = r.natural
        crit = nat == 20
        hit = crit or (nat != 1 and (req.ac is None or r.total >= req.ac))
        result.update(
            label=f"{name} attack", weapon=name, roll=r.to_dict(), total=r.total, natural=nat,
            success=hit, crit=crit, fumble=nat == 1,
        )
        if hit:
            dmg = dice.roll(dice.double_dice(damage) if crit else damage, rng)
            result["damage"] = {"roll": dmg.to_dict(), "total": max(0, dmg.total), "type": dtype}

    result["summary"] = summarize(c.name, result, mode_note)
    return result


def resolve_dm(req: RollRequest, rng: random.Random | None = None) -> dict:
    r = dice.roll(req.expression, rng)
    result = {
        "by": "dm",
        "kind": "roll",
        "label": req.label,
        "roll": r.to_dict(),
        "total": r.total,
        "natural": r.natural,
    }
    nat = f" (natural {r.natural})" if r.natural in (1, 20) else ""
    result["summary"] = f"{req.label}: {req.expression} = {r.total}{nat} [{r.breakdown()}]"
    return result


def roll_free(expression: str, who: str, rng: random.Random | None = None) -> dict:
    r = dice.roll(expression, rng)
    return {
        "by": "player",
        "kind": "free",
        "label": f"{dice.normalize(expression)}",
        "roll": r.to_dict(),
        "total": r.total,
        "natural": r.natural,
        "summary": f"{who} rolled {dice.normalize(expression)} = {r.total} [{r.breakdown()}]",
    }


def summarize(name: str, res: dict, mode_note: str = "") -> str:
    roll = res["roll"]
    text = f"{name} rolled a {res['label']}{mode_note}: {res['total']} [{roll['breakdown']}]"
    if res.get("kind") == "attack":
        target = f" vs AC {res['ac']}" if res.get("ac") is not None else ""
        if res.get("crit"):
            text += f"{target}: CRITICAL HIT"
        elif res.get("fumble"):
            text += f"{target}: natural 1, MISS"
        else:
            text += f"{target}: {'HIT' if res['success'] else 'MISS'}"
        if res.get("damage"):
            d = res["damage"]
            text += f", {d['total']} {d['type']} damage [{d['roll']['breakdown']}]".replace("  ", " ")
    elif res.get("dc") is not None:
        text += f" vs DC {res['dc']}: {'SUCCESS' if res.get('success') else 'FAILURE'}"
    if res.get("note"):
        text += f". {res['note']}"
    return text


def describe_request(req: dict, c: Character) -> str:
    """Short button label for a pending player request, e.g. 'Perception check (+3)'."""
    kind = req["kind"]
    adv = {"advantage": ", adv", "disadvantage": ", dis"}.get(req.get("mode", "normal"), "")
    if kind == "check":
        label, mod = _check_target(c, req.get("target", ""))
        return f"{label} check ({fmt_mod(mod)}{adv})"
    if kind == "save":
        if req.get("target", "").strip().lower().startswith("death"):
            return "Death saving throw"
        ability = resolve_ability(req.get("target", "")) or "strength"
        return f"{ability.title()} save ({fmt_mod(save_modifier(c, ability))}{adv})"
    attack = find_attack(c, req.get("target", ""))
    if attack:
        return f"{attack.name} attack ({fmt_mod(attack.to_hit)}{adv})"
    return f"Unarmed strike{adv}"
