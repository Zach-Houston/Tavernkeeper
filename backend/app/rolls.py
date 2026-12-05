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

from . import dice, rules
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

TAG_RE = re.compile(r"\[\[\s*(roll|check|save|attack|contest)\b\s*(.*?)\]\]", re.IGNORECASE | re.DOTALL)
PLAYER_KINDS = ("check", "save", "attack", "contest")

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
    mode: str = "normal"  # normal | advantage | disadvantage | both (an advantage and a disadvantage from the situation)
    foe: str = ""  # attack target on the combat tracker, e.g. "Goblin 2"
    opponent: str = ""  # contest: who the hero is up against and their skill, e.g. "Guard Athletics"
    opponent_bonus: int = 0  # contest: the opponent's modifier
    purpose: str = ""  # "concentration" for the app's own concentration save
    spell: str = ""  # the spell that concentration save protects

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "RollRequest":
        """Rebuild a stored request; requests saved by older versions lack newer fields."""
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


def _mode(text: str) -> str:
    """normal | advantage | disadvantage, or "both" when the tag names a situational advantage and a
    situational disadvantage (the hero's own conditions are added later, and any of each cancels the roll)."""
    adv, dis = bool(_ADV_RE.search(text)), bool(_DIS_RE.search(text))
    if adv and dis:
        return "both"
    return "advantage" if adv else "disadvantage" if dis else "normal"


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
        elif kind == "contest":  # "Athletics/Acrobatics vs Guard Athletics +1"
            parts = re.split(r"\s+(?:vs\.?|against)\s+", body, maxsplit=1, flags=re.IGNORECASE)
            if len(parts) != 2:
                continue
            req.mode = _mode(parts[0])
            req.target = _strip_mode(parts[0])
            om = re.match(r"^(.*?)\s*([+-]\s*\d+)?\s*$", parts[1])
            req.opponent = om.group(1).strip() if om else parts[1].strip()
            req.opponent_bonus = int(om.group(2).replace(" ", "")) if om and om.group(2) else 0
        else:  # attack: "Longsword AC 13", "Longsword vs AC 13" or "Longsword vs Goblin 2"
            am = _AC_RE.match(body)
            target = am.group("target") if am else body
            rest = am.group("rest") if am else ""
            req.ac = int(am.group("ac")) if am else None
            req.mode = _mode(target + " " + rest)
            target = _strip_mode(target)
            req.target = target
            parts = re.split(r"\s+(?:vs\.?|against|at)\s+", target, maxsplit=1, flags=re.IGNORECASE)
            if am is None and len(parts) == 2:
                req.target, req.foe = parts[0].strip(), parts[1].strip()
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


def _best_option(c: Character, target: str) -> tuple[str, int]:
    """For "Athletics/Acrobatics" or "Athletics or Acrobatics", the option with the better modifier."""
    options = [o for o in re.split(r"\s*/\s*|\s+or\s+", target, flags=re.IGNORECASE) if o.strip()]
    return max((_check_target(c, o) for o in options or [target]), key=lambda lm: lm[1])


def is_death_save(target: str) -> bool:
    return target.strip().lower().startswith("death")


def resolve_player(req: RollRequest, c: Character, rng: random.Random | None = None) -> dict:
    """Roll a player-facing request against the character sheet.

    The hero's conditions change the roll mode (advantage and disadvantage cancel, they never stack).
    Death saves and concentration saves also update `c` in place, and the result then carries
    "sheet_changed": True and the "changes" to show; the caller saves the sheet.
    """
    result: dict = {"by": "player", "kind": req.kind, "dc": req.dc, "ac": req.ac}
    why = rules.cannot_act(c)
    if why and not (req.kind == "save"):
        # Incapacitated creatures can't take actions or reactions: no roll is made.
        result.update(label=f"{req.kind.title()} refused", refused=True, success=False, mode="normal",
                      summary=f"{c.name} can't act ({why}), so no {req.kind} roll was made")
        return result
    fx = rules.RollEffects()
    if req.kind == "save" and is_death_save(req.target):
        fx = rules.roll_effects(c, "none", request_mode=req.mode)  # death saves ignore conditions
    elif req.kind == "save":
        fx = rules.roll_effects(c, "save", resolve_ability(req.target) or "strength", req.mode)
    elif req.kind == "attack":
        fx = rules.roll_effects(c, "attack", request_mode=req.mode)
    else:
        fx = rules.roll_effects(c, "check", request_mode=req.mode)
    mode = fx.mode()
    result["mode"] = mode
    mode_note = "" if mode == "normal" else f" with {mode}"
    notes: list[str] = []
    applied = [x for x in fx.advantage + fx.disadvantage if x != "the request"]
    if applied or fx.auto_fail:  # say which conditions changed the roll
        notes.append(fx.notes())
        result["conditions_applied"] = applied

    if req.kind == "check":
        label, mod = _check_target(c, req.target)
        r = dice.roll(dice.with_modifier(_d20(mode), mod), rng)
        result.update(label=f"{label} check", roll=r.to_dict(), total=r.total, natural=r.natural)
        if req.dc is not None:
            result["success"] = r.total >= req.dc

    elif req.kind == "save":
        if is_death_save(req.target):
            r = dice.roll(_d20(mode), rng)
            nat = r.natural
            result.update(label="Death saving throw", roll=r.to_dict(), total=r.total, natural=nat, dc=10)
            result["success"] = r.total >= 10
            outcome, text = rules.apply_death_save(c, nat or 0, r.total)
            result["death"] = {"outcome": outcome, "successes": c.death_saves.successes,
                               "failures": c.death_saves.failures, "dead": c.dead, "stable": c.stable}
            notes.append(text)
            if outcome != "none":
                result["sheet_changed"] = True
                result["changes"] = [{"kind": "death save", "text": text, "ok": True}]
        else:
            ability = resolve_ability(req.target) or "strength"
            mod = save_modifier(c, ability)
            r = dice.roll(dice.with_modifier(_d20(mode), mod), rng)
            label = "Concentration save" if req.purpose == "concentration" else f"{ability.title()} saving throw"
            result.update(label=label, roll=r.to_dict(), total=r.total, natural=r.natural)
            if req.dc is not None:
                result["success"] = r.total >= req.dc
            if fx.auto_fail:
                result["success"] = False
                result["auto_fail"] = True
            if req.purpose == "concentration":
                result["purpose"], result["spell"] = "concentration", req.spell
                if c.concentration and (not req.spell or c.concentration == req.spell):
                    if result.get("success"):
                        notes.append(f"Keeps concentrating on {c.concentration}")
                    else:
                        ended = rules.end_concentration(c)
                        notes.append(f"Concentration on {ended} ends")
                        result["sheet_changed"] = True
                        result["changes"] = [{"kind": "concentration", "text": f"Concentration on {ended} ends", "ok": True}]
                else:
                    notes.append("Not concentrating on that spell any more")

    elif req.kind == "contest":
        label, mod = _best_option(c, req.target)
        r = dice.roll(dice.with_modifier(_d20(mode), mod), rng)
        theirs = dice.roll(dice.with_modifier("1d20", req.opponent_bonus), rng)
        result.update(label=f"{label} contest", roll=r.to_dict(), total=r.total, natural=r.natural,
                      opponent=req.opponent, opponent_roll=theirs.to_dict(), opponent_total=theirs.total)
        if r.total != theirs.total:
            result["success"] = r.total > theirs.total
        else:
            notes.append("Tie: the situation stays as it was")

    elif req.kind == "attack":
        attack = find_attack(c, req.target)
        if attack is None:
            mod = ability_mod(score(c, "strength"))
            name, to_hit, damage, dtype = "Unarmed strike", mod + 2, str(max(1, 1 + mod)), "bludgeoning"
        else:
            name, to_hit, damage, dtype = attack.name, attack.to_hit, attack.damage, attack.damage_type
        r = dice.roll(dice.with_modifier(_d20(mode), to_hit), rng)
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

    if notes:
        result["note"] = ". ".join(n[:1].upper() + n[1:] for n in notes)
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
    elif res.get("kind") == "contest":
        text += f" vs {res['opponent']} {res['opponent_total']} [{res['opponent_roll']['breakdown']}]"
        if "success" in res:
            text += f": {name.upper() if res['success'] else res['opponent'].upper()} WINS"
    elif res.get("death"):
        text += f": {'SUCCESS' if res.get('success') else 'FAILURE'}"
    elif res.get("dc") is not None:
        text += f" vs DC {res['dc']}: {'SUCCESS' if res.get('success') else 'FAILURE'}"
    if res.get("note"):
        text += f". {res['note']}"
    return text


def describe_request(req: dict, c: Character) -> str:
    """Short button label for a pending player request, e.g. 'Perception check (+3)'."""
    kind = req["kind"]
    ability_for_mode = resolve_ability(req.get("target", "")) or "strength"
    if kind == "save" and is_death_save(req.get("target", "")):
        effective = rules.roll_effects(c, "none", request_mode=req.get("mode", "normal")).mode()
    else:
        effective = rules.roll_effects(c, {"save": "save", "attack": "attack"}.get(kind, "check"),
                                       ability_for_mode, req.get("mode", "normal")).mode()
    adv = {"advantage": ", adv", "disadvantage": ", dis"}.get(effective, "")
    if kind == "save" and req.get("purpose") == "concentration":
        return f"Concentration save ({fmt_mod(save_modifier(c, 'constitution'))}{adv})"
    if kind == "check":
        label, mod = _check_target(c, req.get("target", ""))
        return f"{label} check ({fmt_mod(mod)}{adv})"
    if kind == "save":
        if is_death_save(req.get("target", "")):
            return "Death saving throw" + (" (adv)" if adv == ", adv" else " (dis)" if adv == ", dis" else "")
        ability = resolve_ability(req.get("target", "")) or "strength"
        return f"{ability.title()} save ({fmt_mod(save_modifier(c, ability))}{adv})"
    if kind == "contest":
        label, mod = _best_option(c, req.get("target", ""))
        who = re.sub(r"\s+(athletics|acrobatics|stealth|perception|insight|deception|persuasion|intimidation|strength|dexterity)$",
                     "", req.get("opponent", ""), flags=re.IGNORECASE)
        return f"{label} contest vs {who or 'them'} ({fmt_mod(mod)}{adv})"
    attack = find_attack(c, req.get("target", ""))
    foe = f" on {req['foe']}" if req.get("foe") else ""
    if attack:
        return f"{attack.name} attack{foe} ({fmt_mod(attack.to_hit)}{adv})"
    return f"Unarmed strike{foe}{adv}"
