"""The turn loop: stream the DM's narration, roll what it asks for, and let it continue."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import random
from typing import AsyncIterator, Awaitable

from . import adventure_chain, agency, campaign_library, combat, db, declared, dicefix, distances, embed, guidebook, levelup, maps, maptags, ollama, prompts, referee, rolls, rules, scene, state
from .character import Character

log = logging.getLogger(__name__)

# How many times the DM may chain "request a roll, read the result, keep narrating" in one turn.
MAX_DM_STEPS = 4

_locks: dict[int, asyncio.Lock] = {}
_background: dict[int, asyncio.Task] = {}


def lock_for(campaign_id: int) -> asyncio.Lock:
    return _locks.setdefault(campaign_id, asyncio.Lock())


def run_in_background(campaign_id: int, work: Awaitable) -> None:
    """Run post-turn work (like the notebook update) while the player reads and types.

    Work for one campaign runs in order. Anything that reads or rewrites campaign history
    calls wait_background first, so it never races with it.
    """
    previous = _background.get(campaign_id)

    async def runner() -> None:
        if previous is not None and not previous.done():
            await asyncio.gather(previous, return_exceptions=True)
        try:
            await work
        except Exception:
            log.exception("Background work failed for campaign %s", campaign_id)

    _background[campaign_id] = asyncio.create_task(runner())


async def wait_background(campaign_id: int) -> None:
    task = _background.get(campaign_id)
    if task is not None and not task.done():
        await asyncio.gather(task, return_exceptions=True)


async def wait_all_background() -> None:
    pending = [t for t in _background.values() if not t.done()]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


class TurnError(ValueError):
    pass


def _cut_after_tags(text: str) -> tuple[str, bool]:
    """If the DM kept narrating after a roll tag, cut the text there.

    Returns (text, cut). Tags may be followed by more tags or whitespace, but prose after a
    tag means the model is about to narrate an outcome it hasn't seen yet.
    """
    matches = list(rolls.TAG_RE.finditer(text))
    if not matches:
        return text, False
    end = matches[-1].end()
    tail = text[end:].lstrip()
    if tail and not "[[".startswith(tail[:2]):
        return text[:end], True
    return text, False


def _pending_requests(text: str) -> list[dict]:
    return [r.to_dict() for r in rolls.parse_tags(text) if r.kind in rolls.PLAYER_KINDS]


def death_save_pending(campaign_id: int, exclude_id: int | None = None) -> bool:
    """An unresolved death-save request already posted this turn (since the player's last message)."""
    return any(r.get("kind") == "save" and rolls.is_death_save(r.get("target", "")) and not r.get("resolved")
               for m in _turn_since_player(db.list_messages(campaign_id)) if m["id"] != exclude_id
               for r in m["data"].get("requests", []))


def app_requests(character: dict | Character, changes: list[dict], existing: list[dict],
                 turn_ends: bool = True, death_pending: bool = False) -> list[dict]:
    """Roll requests the app adds itself, so the DM never decides them: a Constitution save to keep
    concentrating after damage, and (when the turn ends) the death save of a hero at 0 HP."""
    c = character if isinstance(character, Character) else Character.model_validate(character)
    out = []
    for ch in changes:
        if ch.get("ok") and (cs := ch.get("concentration_save")):
            out.append(rolls.RollRequest(
                kind="save", raw=f"[[save Constitution DC {cs['dc']}]]", target="Constitution", dc=cs["dc"],
                purpose="concentration", spell=cs["spell"]).to_dict())
    if turn_ends and rules.is_dying(c) and not death_pending and not any(
            r["kind"] == "save" and rolls.is_death_save(r.get("target", "")) and not r.get("resolved")
            for r in existing):
        out.append(rolls.RollRequest(kind="save", raw="[[save Death]]", target="Death").to_dict())
    return out


def _requests_for(text: str, character: dict | Character, changes: list[dict], turn_ends: bool = True,
                  campaign_id: int | None = None, exclude_id: int | None = None) -> list[dict]:
    c = character if isinstance(character, Character) else Character.model_validate(character)
    # A death save is only asked of a hero who is dying: not a dead, stable or conscious one.
    existing = [r for r in _pending_requests(text)
                if not (r["kind"] == "save" and rolls.is_death_save(r.get("target", "")) and not rules.is_dying(c))]
    pending = campaign_id is not None and death_save_pending(campaign_id, exclude_id)
    return existing + app_requests(c, changes, existing, turn_ends, death_pending=pending)


def resolve_pending(campaign: dict, message_id: int, index: int, rng: random.Random | None = None) -> dict:
    """Roll a player request from a DM message and record the result. Returns the roll message."""
    msg = db.get_message(message_id)
    sheet_msg = bool(msg) and msg["role"] == "roll" and msg["data"].get("kind") == "sheet"
    if not msg or msg["campaign_id"] != campaign["id"] or (msg["role"] != "dm" and not sheet_msg):
        raise TurnError("That roll request no longer exists.")
    requests = msg["data"].get("requests", [])
    if not 0 <= index < len(requests):
        raise TurnError("That roll request no longer exists.")
    req = requests[index]
    if req.get("resolved"):
        raise TurnError("That roll has already been made.")

    character = Character.model_validate(campaign["character"])
    request = rolls.RollRequest.from_dict(req)
    fight = campaign.get("combat")
    foe = combat.find(fight, request.foe) if request.foe and combat.is_active(fight) else None
    if foe is not None and request.ac is None:
        request.ac = foe["ac"]
    sheet_before = campaign["character"]
    distance_note = ""
    if foe is not None and request.kind == "attack" and not rules.cannot_act(character):
        refusal = _down_refusal(campaign, character, foe)
        if refusal is None:
            refusal, distance_note, _ = check_hero_attack(campaign, character, request, foe)
        if refusal is not None:  # out of reach or range on the grid: nothing is rolled
            refused_msg = db.add_message(campaign["id"], "roll", refusal["summary"], refusal)
            req["resolved"], req["skipped"] = refused_msg["id"], True
            for other in requests:  # the rest of the batch aimed at the same foe is just as far away
                if not other.get("resolved") and other.get("kind") == "attack" and other.get("foe", "").lower() == request.foe.lower():
                    other["resolved"], other["skipped"] = refused_msg["id"], True
            db.update_message_data(message_id, msg["data"])
            return refused_msg
    result = rolls.resolve_player(request, character, rng)
    if distance_note and result.get("roll"):
        result["distance_note"] = distance_note
        result["summary"] += f" ({distance_note})"

    new_fight = None
    if foe is not None and result.get("damage"):
        new_fight = copy.deepcopy(fight)
        note = combat.damage(new_fight, foe["name"], result["damage"]["total"])
        result["combat_note"] = note
        result["summary"] += f". {note}"
    elif result.get("label") == "Initiative check" and combat.is_active(fight):
        new_fight = combat.set_hero_initiative(fight, result["total"])
    if result.pop("sheet_changed", False):
        # Death and concentration saves change the sheet; keep the old one so Rewind can restore it.
        result["state_before"] = sheet_before
        db.update_campaign(campaign["id"], {"character": character.dump()})
    roll_msg = db.add_message(campaign["id"], "roll", result["summary"], result)
    if new_fight is not None:
        db.add_snapshot("encounters", campaign["id"], roll_msg["id"], json.dumps(new_fight))
        _apply_map_tags(campaign["id"], "", roll_msg["id"])  # a foe at 0 HP is marked down on the map
    req["resolved"] = roll_msg["id"]
    if foe is not None and new_fight is not None and (combat.find(new_fight, foe["name"]) or {}).get("hp", 1) <= 0:
        # The foe dropped: the rest of the batch aimed at it is not rolled (the hero may turn on another foe).
        for other in requests:
            if not other.get("resolved") and other.get("kind") == "attack" and other.get("foe", "").lower() == request.foe.lower():
                other["resolved"], other["skipped"] = roll_msg["id"], True
    db.update_message_data(message_id, msg["data"])
    return roll_msg


def awaiting_more_rolls(message_id: int) -> bool:
    """The referee posts every attack of the hero's turn (Extra Attack, a Flurry of Blows) as one message of
    several roll requests; the DM waits until the last of them is rolled."""
    msg = db.get_message(message_id)
    return bool(msg) and msg["role"] == "dm" and bool(msg["data"].get("referee")) and any(
        not r.get("resolved") for r in msg["data"].get("requests", []))


def _apply_combat_tags(campaign: dict, text: str, message_id: int) -> dict | None:
    """Apply [[spawn]], [[hurt]], [[remove]], [[end combat]]; returns the new tracker state."""
    # Hits the app already applied from the hero's attack rolls since the DM's previous message.
    applied = []
    for m in reversed([m for m in db.list_messages(campaign["id"]) if m["id"] < message_id]):
        if m["role"] == "dm":
            break
        d = m["data"]
        if m["role"] == "roll" and d.get("combat_note") and d.get("damage"):
            applied.append((d["combat_note"].split(":")[0], int(d["damage"]["total"])))
    new, notes = combat.apply_tags(text, campaign.get("combat"), already_applied=applied)
    if new is None:
        return None
    if new == campaign.get("combat") and not notes:
        return None
    db.add_snapshot("encounters", campaign["id"], message_id, json.dumps(new))
    msg = db.get_message(message_id)
    if msg is not None and notes:
        db.update_message_data(message_id, {**msg["data"], "combat_notes": notes})
    return new


def _map_context(campaign: dict) -> dict:
    here = scene.parse(campaign.get("atlas") or "")["scene"]
    return {"hero": campaign["character"].get("name", ""), "combat": campaign.get("combat"),
            "present": here.get("present") or [], "location": here.get("location") or ""}


def _apply_map_tags(campaign_id: int, text: str, message_id: int) -> dict | None:
    """Apply the DM's [[map ...]] tags (and bring tracked creatures onto the map; `text` may be empty for that
    alone). The app validates every tag: refused ones change nothing and are kept as notes the DM reads next
    turn. Returns the new layout if it changed. The layout is snapshotted against the message, so Rewind and
    Regenerate roll it back."""
    campaign = db.get_campaign(campaign_id)
    new, notes, moved = maptags.apply_moves(campaign["layout"], text, _map_context(campaign))
    if new is not None:
        db.add_snapshot("layouts", campaign_id, message_id, maps.dumps(new))
    msg = db.get_message(message_id)
    if notes and msg is not None:
        extra = {"map_moved": moved} if moved else {}  # feet each creature walked: the speed it has used this reply
        db.update_message_data(message_id, {**msg["data"], "map_notes": notes, **extra})
    return new


def _has_grid(layout: dict | None) -> bool:
    return bool(layout) and bool(layout.get("areas")) and bool(layout.get("tokens"))


def _hero_moved_this_turn(messages: list[dict]) -> int:
    """Feet the app has already moved the hero since the player's latest message. Known simplification: the
    combat tracker has no round or turn counter (the DM narrates the order), so the budget is per player message,
    not per round: a hero who sends two messages in one round gets a full speed each time."""
    return sum(int(m["data"].get("moved_ft") or 0) for m in _turn_since_player(messages) if m["role"] == "roll")


def _commit_hero_layout(campaign_id: int, layout: dict, notes: list[dict], feet: int, kind: str = "move") -> dict:
    """Record the app's own move of the hero as a message (its chips for the player, its text for the DM) and
    snapshot the layout against it so Rewind and Regenerate roll it back."""
    text = " ".join((n.get("tell") or n["text"]) for n in notes)
    data = {"by": "player", "kind": "sheet", "summary": text, "moved_ft": feet,
            "changes": [{"kind": kind, "text": n["text"], "ok": n["ok"]} for n in notes]}
    msg = db.add_message(campaign_id, "roll", text, data)
    if layout is not None:
        db.add_snapshot("layouts", campaign_id, msg["id"], maps.dumps(layout))
    return msg


def apply_hero_move(campaign_id: int, dest: str, dash: bool = False, quiet: bool = False) -> list[dict]:
    """The app moves the hero toward `dest` before the DM narrates (the referee reported where, or the player's
    words said it): along the shortest path, at most their speed (doubled by Dash) less what they already moved
    this turn, with no limit out of combat. Returns the message recording it ([] when there is no map, nothing
    moved, or `quiet` and the move could not be made)."""
    campaign = db.get_campaign(campaign_id)
    layout = campaign.get("layout")
    c = Character.model_validate(campaign["character"])
    hero = maps.hero(layout or {}, c.name) if _has_grid(layout) else None
    if hero is None or not dest.strip() or rules.cannot_act(c):
        return []
    ctx = {**_map_context(campaign), "moved": {hero["id"]: _hero_moved_this_turn(db.list_messages(campaign_id))}}
    new, notes, feet = maptags.move_hero(layout, ctx, dest.strip(), distances.hero_speed(c), dash,
                                         limit=combat.is_active(campaign.get("combat")))
    if not feet and (quiet or all(n["ok"] for n in notes)):
        return []
    return [_commit_hero_layout(campaign_id, new, notes, feet)]


def _foe_token(layout: dict, foe: dict) -> dict | None:
    return maps.token(layout, foe["name"])


def check_hero_attack(campaign: dict, c: Character, request: rolls.RollRequest, foe: dict) -> tuple[dict | None, str, list[dict]]:
    """The grid's say on the hero's attack on a tracked foe, before any dice: (a refusal result or None, a note on the
    distance the app used, the messages recorded for moving the hero next to the foe). Sets `request.mode` from the
    grid for a ranged attack (disadvantage beyond normal range or with a hostile within 5 ft replaces the referee's)."""
    layout = campaign.get("layout")
    hero = maps.hero(layout, c.name) if _has_grid(layout) else None
    target = _foe_token(layout, foe) if hero is not None else None
    if hero is None or target is None:
        return None, "", []
    profile = distances.hero_profile(c, request.target)
    hostile = bool(distances.hostile_within_5(layout, hero, ("monster",)))
    dist = maps.distance_ft(hero, target)
    verdict = distances.assess(profile, dist, hostile)
    moved: list[dict] = []
    who, foe_name, weapon = c.name, foe["name"], profile.get("name") or request.target or "attack"
    if verdict["status"] == "close":
        limit = combat.is_active(campaign.get("combat"))
        speed = distances.hero_speed(c)
        before = _hero_moved_this_turn(db.list_messages(campaign["id"]))
        ctx = {**_map_context(campaign), "moved": {hero["id"]: before}}
        new, notes, after, feet = maptags.approach(layout, ctx, hero["id"], target["name"], hero_speed=speed, limit=limit,
                                                      reach=profile["melee"])
        if after is not None and after <= profile["melee"]:
            near = "next to" if profile["melee"] <= maps.FEET else "within reach of"
            notes = [{**n, "text": f"{who} moved {feet} ft {near} {foe_name}",
                      "tell": f"{who} moved {feet} ft {near} {foe_name} (it was {dist} ft away; reach is {profile['melee']} ft); "
                              "the app made the move so the attack can be made. Narrate the approach."} for n in notes if n.get("ok")]
            moved.append(_commit_hero_layout(campaign["id"], new, notes, feet))
            layout = new
            hero = maps.hero(layout, c.name)
            target = _foe_token(layout, foe)
            dist = maps.distance_ft(hero, target)
            verdict = distances.assess(profile, dist, hostile)
        else:
            left = max(0, speed - before) if limit else None
            why = (f"{who} has {left} ft of movement left this turn" if left is not None else "there is no way to it")
            text = (f"{who}'s {weapon} attack on {foe_name} was not made: {foe_name} is {dist} ft away, out of reach "
                    f"({profile['melee']} ft), and {who} can't close the distance ({why}). Nothing was rolled; narrate "
                    f"{who} unable to reach {foe_name}.")
            return _refusal(text, dist), "", moved
    if verdict["status"] == "refused":
        text = (f"{who}'s {weapon} attack on {foe_name} was not made: {foe_name} is {verdict['why']}. "
                f"Nothing was rolled; narrate the shot falling short or {who} holding it.")
        return _refusal(text, dist), "", moved
    if verdict["ranged"]:
        adv = request.mode in ("advantage", "both")
        dis = bool(verdict["disadvantage"]) or request.mode in ("disadvantage", "both")  # the referee's own stays
        request.mode = "both" if adv and dis else "advantage" if adv else "disadvantage" if dis else "normal"
    note = f"{foe_name} is {verdict['why']}" if verdict["ranged"] or moved else ""
    return None, note, moved


def _is_down(campaign: dict, foe: dict) -> bool:
    """A tracked foe at 0 HP, or whose map token is marked down."""
    if int(foe.get("hp", 1)) <= 0:
        return True
    layout = campaign.get("layout")
    tok = maps.token(layout, foe["name"]) if _has_grid(layout) else None
    return bool(tok and tok.get("down"))


def _down_refusal(campaign: dict, c: Character, foe: dict) -> dict | None:
    """A refusal when the foe the attack names is already down (nothing is rolled), else None. A name that fits
    several foes ("Goblin" with a Goblin 1 and a Goblin 2) never gets this far: the tracker can't tell which."""
    if not _is_down(campaign, foe):
        return None
    text = (f"{c.name}'s attack on {foe['name']} was not made: {foe['name']} is already down. Nothing was rolled; "
            f"narrate {c.name} seeing {foe['name']} already down, or choose another target.")
    out = _refusal(text, 0)
    out.pop("distance_ft")
    out["already_down"] = True
    return out


def _refusal(text: str, dist: int) -> dict:
    return {"by": "player", "kind": "attack", "label": "Attack refused", "refused": True, "success": False,
            "mode": "normal", "distance_ft": dist, "summary": text, "dc": None, "ac": None}


def _monster_token(layout: dict, label: str, monster: dict, instance: str, campaign: dict) -> dict | None:
    """The map token of the monster a roll label means ("Goblin 2 attack"), or None if the label doesn't say."""
    words = f" {dicefix._norm(label)} "
    named = [t for t in layout.get("tokens") or [] if t.get("kind") in ("monster", "npc")
             and f" {dicefix._norm(t.get('name', ''))} " in words]
    if named:
        return max(named, key=lambda t: len(t["name"]))
    names = [c["name"] for c in (campaign.get("combat") or {}).get("combatants", [])
             if c.get("monster") == monster.get("id") and not c.get("hero")]
    if instance:
        names = [n for n in names if n.lower().endswith(instance.lower())]
    toks = [t for t in (maps.token(layout, n) for n in names) if t is not None and not t.get("down")]
    return toks[0] if len(toks) == 1 else None


def gate_monster_attack(campaign_id: int, req: rolls.RollRequest, campaign: dict, hero: Character,
                        dm_id: int) -> dict:
    """The grid's say on a monster's attack roll on the hero (`[[roll 1d20+4 | Goblin 1 attack]]`) before it is
    rolled. Returns {"req": the request to roll (disadvantage applied), "refused": a result to post instead (or
    None), "note": text for the roll's summary, "key": (creature, action, instance) of an attack, "layout": the
    new layout when the app moved the monster next to the hero}. {} when the grid has nothing to say."""
    layout = db.get_campaign(campaign_id).get("layout")
    found = dicefix.classify(req.expression, req.label or "", campaign)
    if not _has_grid(layout) or found is None or found[0] != "attack" or dicefix._aimed_elsewhere(req.label or "", dicefix._hero_names(hero)):
        return {}
    _, monster, action, _, _, instance = found
    htok = maps.hero(layout, hero.name)
    tok = _monster_token(layout, req.label or "", monster, instance, campaign)
    profile = distances.monster_profile(action["text"], monster["name"])
    if htok is None or tok is None or profile is None or tok.get("down"):
        return {}
    key = (monster["name"], action["name"], instance)
    dist = maps.distance_ft(tok, htok)
    verdict = distances.assess(profile, dist, bool(distances.hostile_within_5(layout, tok, ("hero", "npc"))))
    out: dict = {"req": req, "refused": None, "note": "", "key": key, "layout": None}
    who, me = tok["name"], hero.name
    if verdict["status"] == "close":
        msg = db.get_message(dm_id)
        walked = dict(msg["data"].get("map_moved") or {})
        ctx = {**_map_context(db.get_campaign(campaign_id)), "moved": walked}
        new, notes, after, feet = maptags.approach(layout, ctx, tok["id"], htok["name"], reach=profile["melee"])
        if after is not None and after <= profile["melee"]:
            near = "next to" if profile["melee"] <= maps.FEET else "within reach of"
            notes = [{**n, "text": f"{who} moved {feet} ft {near} {me}"} for n in notes if n.get("ok")]
            db.add_snapshot("layouts", campaign_id, dm_id, maps.dumps(new))
            _add_map_notes(dm_id, notes, {tok["id"]: walked.get(tok["id"], 0) + feet})
            out["layout"], out["note"] = new, f"{who} moved {feet} ft {near} {me} first (it was {dist} ft away)"
            return out
        text = (f"{req.label}: not rolled. {who} is {dist} ft from {me}, out of its {action['name']} reach "
                f"({profile['melee']} ft), and it has no movement left to close the distance")
        out["refused"] = {"by": "dm", "kind": "roll", "label": req.label, "total": 0, "refused": True,
                          "distance_ft": dist, "summary": text}
        _add_map_notes(dm_id, [{"text": f"{who} can't reach {me}", "ok": False,
                                "tell": f"The app did not roll {req.label}: {who} is {dist} ft from {me}, beyond its reach of "
                                        f"{profile['melee']} ft, and it can't close the distance. It did not hit; narrate "
                                        f"{who} moving up or holding back, not attacking."}])
        return out
    if verdict["status"] == "refused":
        text = f"{req.label}: not rolled. {me} is {verdict['why']} for {who}'s {action['name']}"
        out["refused"] = {"by": "dm", "kind": "roll", "label": req.label, "total": 0, "refused": True,
                          "distance_ft": dist, "summary": text}
        _add_map_notes(dm_id, [{"text": f"{who} is out of range of {me}", "ok": False,
                                "tell": f"The app did not roll {req.label}: {me} is {verdict['why']} for "
                                        f"{who}'s {action['name']}. It did not hit; narrate it not firing."}])
        return out
    if verdict["ranged"] and verdict["disadvantage"]:
        out["req"] = rolls.RollRequest(kind=req.kind, raw=req.raw, expression=distances.with_disadvantage(req.expression),
                                       label=req.label)
        out["note"] = "disadvantage: " + "; ".join(verdict["reasons"])
    return out


def _add_map_notes(message_id: int, notes: list[dict], moved: dict[str, int] | None = None) -> None:
    msg = db.get_message(message_id)
    if msg is not None and notes:
        data = {**msg["data"], "map_notes": (msg["data"].get("map_notes") or []) + notes}
        if moved:
            data["map_moved"] = {**(msg["data"].get("map_moved") or {}), **moved}
        db.update_message_data(message_id, data)


def _turn_since_player(messages: list[dict]) -> list[dict]:
    """The messages since the player's latest message (the current turn's exchange)."""
    turn: list[dict] = []
    for m in reversed(messages):
        if m["role"] == "player":
            break
        turn.append(m)
    turn.reverse()
    return turn


def _declared_state(messages: list[dict], exclude_id: int | None = None) -> dict:
    """What the app already did this turn for the player's declared spell, feature or rest: the duplicates
    to ignore in the DM's reply (`skip`) and the heal the app rolled (`heal_total`)."""
    turn = _turn_since_player(messages)
    lines = [m for m in turn if m["role"] == "roll" and m["data"].get("declared")]
    replies = [m for m in turn if m["role"] == "dm" and m["id"] != exclude_id]
    ignored_heals = sum(1 for m in replies for c in m["data"].get("changes", []) if c.get("duplicate") and c.get("kind") == "heal")
    skip = [tuple(x) for m in lines for x in m["data"]["declared"].get("skip", [])]
    for _ in range(ignored_heals):  # the app's one heal was already ignored once in an earlier reply
        if ("heal", "once") in skip:
            skip.remove(("heal", "once"))
    heal_total = next((m["data"]["declared"]["heal_total"] for m in lines if m["data"]["declared"].get("heal_total") is not None), None)
    return {"skip": skip, "heal_total": heal_total}


def _apply_sheet_tags(campaign: dict, text: str, exclude_id: int | None = None,
                      notes: list[str] | None = None) -> tuple[dict, dict | None]:
    """Apply [[damage]], [[item]], etc. Returns the message data and the new sheet (if changed).

    The sheet as it was before is kept on the message so rewinding past it can restore it. Tags that
    repeat what the app did for the player's declared action are ignored, and that action's changes are
    not applied twice (the chat already shows them as a sheet line). `notes` are
    corrections the DM is told about next turn.
    """
    messages = db.list_messages(campaign["id"])
    declared_now = _declared_state(messages, exclude_id)
    data: dict = {}
    character = None
    if state.parse_tags(text):
        before = campaign["character"]
        updated, changes = state.apply_tags(text, Character.model_validate(before), declared_now["skip"])
        character = updated.dump()
        db.update_campaign(campaign["id"], {"character": character})
        data["changes"] = changes
        data["state_before"] = before
        for ch in changes:
            if ch.get("duplicate") and ch["kind"] == "level up":
                notes = (notes or []) + ["The app ignored your [[level up]]: your [[xp]] already levelled the hero. [[xp N]] is the "
                                         "amount gained, and it levels the hero up by itself; never add [[level up]] after it."]
            if ch.get("duplicate") and ch["kind"] == "heal" and declared_now["heal_total"] is not None:
                notes = (notes or []) + [f"The app ignored your [[heal]]: it had already rolled and applied {declared_now['heal_total']} HP of healing."]
    if notes:
        data["corrections"] = notes
    return data, character


def _correct_reply(campaign: dict, text: str) -> tuple[str, list[dict], list[str]]:
    """Put the DM's numbers on the app's dice (monster dice from the stat block, [[damage N]] equal to the
    rolled total, the app's heal) before the reply is saved. Returns (text, dice the app rolled, notes)."""
    messages = db.list_messages(campaign["id"])
    text, notes = dicefix.fix_monster_rolls(text, campaign)
    text, made, more = dicefix.fix_hero_damage(text, campaign, messages, Character.model_validate(campaign["character"]))
    return text, made, notes + more


def _rider_requests(campaign: dict, text: str, made: list[dict], existing: list[dict]) -> list[dict]:
    """The saving throw a monster's hit forces (ghoul claws: DC 10 Constitution), if the DM didn't ask for it."""
    found = dicefix.rider_save(text, campaign, db.list_messages(campaign["id"]), made)
    if found is None or any(r["kind"] == "save" and r.get("target", "").lower().startswith(found[0][:3].lower()) for r in existing):
        return []
    ability, dc = found
    return [rolls.RollRequest(kind="save", raw=f"[[save {ability} DC {dc}]]", target=ability, dc=dc).to_dict()]


def load_prompt_snapshot(campaign_id: int) -> dict | None:
    snap = db.latest_snapshot("prompt_snapshots", campaign_id)
    return json.loads(snap["content"]) if snap else None


async def prepare_request_async(campaign: dict, history: list[dict], num_ctx: int,
                                settings: dict | None = None, library: bool = True) -> list[dict]:
    """prepare_request, with semantic recall scores when the newest message still needs its update
    (that's the only time recall runs; the result is stored, so later turns render identically).
    `settings` are the ones the request itself goes out with: the library lookup guard uses these, not a fresh read.
    `library=False` skips the library reads: the referee only wants the stored state update, and the library text is
    appended to the newest message at the end (the allowance is fixed), so it never changes what is stored."""
    settings = settings if settings is not None else db.get_settings()
    # sqlite reads and writes for the library parts (adventure, lore, guidebook passage) run off the event loop
    if library:
        block, library_text = await asyncio.to_thread(_library_parts, campaign, history, settings)
    else:
        block, library_text = None, ""
    last = history[-1] if history else None
    semantic = None
    if last is not None and last["role"] != "dm" and not last["data"].get("ctx"):
        latest_player = next((m["content"] for m in reversed(history) if m["role"] == "player"), "")
        try:
            semantic = await embed.scores(campaign["id"], latest_player)
        except Exception:  # semantic recall is a bonus; never fail a turn over it
            log.exception("Semantic recall failed")
    messages = prepare_request(campaign, history, num_ctx, semantic, settings, block=block, library_text=library_text)
    if library:
        await asyncio.to_thread(campaign_library.record_used, campaign, block, max((m["id"] for m in history), default=0))
    return messages


_COMPUTE = object()


def _library_parts(campaign: dict, history: list[dict], settings: dict | None) -> tuple[dict | None, str]:
    """(the turn block, the library text of the newest message): every library read of one turn, to run in
    one worker thread so none of them waits for the index on the event loop."""
    block = campaign_library.turn_block(campaign, history, settings)
    return block, library_turn_text(campaign, history, block, settings)


def library_turn_text(campaign: dict, history: list[dict], block: dict | None, settings: dict | None = None) -> str:
    """The library parts of this turn's newest message: the adventure block, then a passage for any guidebook
    option of the hero's the player's message names, then (on a bridge turn) the bridge's closing names line, so
    it is the last thing the DM reads. Never stored, never in the stable prompt."""
    return "\n\n".join(t for t in (block["text"] if block else "", guidebook.turn_text(campaign, history, settings),
                                    (block or {}).get("closing", "")) if t)


def prepare_request(campaign: dict, history: list[dict], num_ctx: int,
                    semantic: dict[str, float] | None = None, settings: dict | None = None,
                    block=_COMPUTE, library_text: str | None = None) -> list[dict]:
    """Build the DM request and store what keeps the next one identical up to its new tail:
    a refreshed state snapshot, and the state update attached to the newest message.
    `block` is the library adventure block for this turn (computed here, and recorded, when not given);
    `library_text` is the whole library part of the newest message when the caller already computed it."""
    computed = block is _COMPUTE
    if computed:     # library passages for this turn (never stored in the prompt)
        block = campaign_library.turn_block(campaign, history, settings)
    if library_text is None:
        library_text = library_turn_text(campaign, history, block, settings)
    req = prompts.build_request(campaign, history, num_ctx, load_prompt_snapshot(campaign["id"]), semantic,
                                adventure=library_text)
    if computed:
        campaign_library.record_used(campaign, block, max((m["id"] for m in history), default=0))
    if req["new_snapshot"]:
        db.add_snapshot("prompt_snapshots", campaign["id"], req["snapshot"]["base"], json.dumps(req["snapshot"]))
    if req["attach"]:
        message_id, ctx = req["attach"]
        msg = db.get_message(message_id)
        if msg is not None:
            db.update_message_data(message_id, {**msg["data"], "ctx": ctx})
    return req["messages"]


async def run_dm(campaign_id: int) -> AsyncIterator[dict]:
    """Let the DM respond to the current history, chaining through its own dice rolls."""
    reviewed = False
    for _ in range(MAX_DM_STEPS):
        campaign = db.get_campaign(campaign_id)
        if campaign is None:
            raise TurnError("Campaign not found.")
        settings = db.get_settings()
        messages = await prepare_request_async(campaign, db.list_messages(campaign_id), int(settings["num_ctx"]),
                                               settings)

        yield {"type": "dm_start"}
        text = ""
        saved = False
        stats: dict = {}
        try:
            async for chunk in ollama.chat_stream(settings, messages, stats=stats):
                text += chunk
                yield {"type": "token", "text": chunk}
                text, cut = _cut_after_tags(text)
                if cut:
                    break
            text = text.strip()
            if not text:
                yield {"type": "error", "error": "The model returned an empty response. Try regenerating."}
                return
            text, made, notes = _correct_reply(campaign, text)
            made_msgs = [db.add_message(campaign_id, "roll", r["summary"], r) for r in made]
            data, character = _apply_sheet_tags(campaign, text, notes=notes)
            dm_rolls_now = [r for r in rolls.parse_tags(text) if r.kind == "roll"]
            data["requests"] = _requests_for(text, character or campaign["character"], data.get("changes", []),
                                             turn_ends=not dm_rolls_now, campaign_id=campaign_id)
            if not dm_rolls_now:
                data["requests"] += _rider_requests(campaign, text, made, data["requests"])
            if stats:
                data["stats"] = stats  # shown on the context meter
            dm_msg = db.add_message(campaign_id, "dm", text, data)
            saved = True
        finally:
            # Keep partial narration if the player hit Stop mid-stream (its sheet tags aren't applied).
            if not saved and text.strip():
                db.add_message(campaign_id, "dm", text.strip(), {"requests": _pending_requests(text), "partial": True})
        fight = _apply_combat_tags(campaign, text, dm_msg["id"])
        if fight is not None:
            dm_msg = db.get_message(dm_msg["id"])
        try:
            if campaign_library.apply_chapter_tags(campaign_id, text, dm_msg["id"]):
                dm_msg = db.get_message(dm_msg["id"])
        except Exception:  # a bad [[chapter]] tag must never cost the reply its map tags or break the turn
            log.exception("Applying [[chapter]] tags failed")
        try:
            if await asyncio.to_thread(adventure_chain.after_reply, campaign_id, text, dm_msg["id"]):
                dm_msg = db.get_message(dm_msg["id"])
        except Exception:  # a bad [[adventure end]] must never break the turn
            log.exception("Applying [[adventure end]] failed")
        layout = None
        if fight is not None or maptags.has_tags(text):
            layout = _apply_map_tags(campaign_id, text, dm_msg["id"])
            dm_msg = db.get_message(dm_msg["id"])
        for roll_msg in made_msgs:
            yield {"type": "message", "message": roll_msg}
        yield {"type": "message", "message": dm_msg}
        if character is not None:
            yield {"type": "character", "character": character}
        if fight is not None:
            yield {"type": "combat", "combat": fight}
        if layout is not None:
            yield {"type": "map", "map": maps.to_json(layout, campaign["character"].get("name", ""))}

        dm_rolls = [r for r in rolls.parse_tags(text) if r.kind == "roll"]
        if not reviewed and (not dm_rolls or dm_msg["data"]["requests"]):
            # The turn would end here, so check the reply once. A rewrite can cut it back to an
            # unrolled moment and add the roll it needed, in which case the turn goes on from there.
            reviewed = True
            async for event in _review_agency(campaign_id, dm_msg):
                if event["type"] == "message":
                    dm_msg = event["message"]
                    text = dm_msg["content"]
                yield event
            dm_rolls = [r for r in rolls.parse_tags(text) if r.kind == "roll"]
        if not dm_rolls:
            return
        fresh = db.get_campaign(campaign_id)  # after this reply's [[spawn]] tags, so new monsters are known
        hero = Character.model_validate(fresh["character"])
        doubled: list[tuple[tuple, str]] = []  # crit damage this reply already rolled with doubled dice
        unrolled: list[tuple] = []  # monster attacks the grid refused: their damage is not rolled either
        for req in dicefix.attacks_first(dm_rolls, fresh):
            gate = gate_monster_attack(campaign_id, req, fresh, hero, dm_msg["id"])
            if gate.get("layout") is not None:
                yield {"type": "map", "map": maps.to_json(gate["layout"], hero.name)}
                yield {"type": "message", "message": db.get_message(dm_msg["id"])}
            if gate.get("refused") is not None:
                unrolled.append(gate["key"])
                yield {"type": "message", "message": db.add_message(campaign_id, "roll", gate["refused"]["summary"], gate["refused"])}
                yield {"type": "message", "message": db.get_message(dm_msg["id"])}
                continue
            if (dkey := dicefix.damage_key(req, fresh)) is not None and any(
                    k[:2] == dkey[:2] and (k[2] == dkey[2] or not k[2] or not dkey[2]) for k in unrolled):
                text_ = f"{req.label}: not rolled. The attack it follows was not made (out of reach or range)"
                yield {"type": "message", "message": db.add_message(campaign_id, "roll", text_, {
                    "by": "dm", "kind": "roll", "label": req.label, "total": 0, "refused": True, "summary": text_})}
                continue
            note, req = gate.get("note", ""), gate.get("req", req)
            crit_req = dicefix.crit_request(req, fresh, db.list_messages(campaign_id), hero)
            if crit_req is req and (first := dicefix.repeats_doubled_crit(req, fresh, doubled, db.list_messages(campaign_id), hero)):
                result = {"by": "dm", "kind": "roll", "label": req.label, "total": 0, "crit_repeat": True,
                          "summary": f"{req.label}: not rolled. The critical hit is already in {first} (the app "
                                     f"doubled its dice), so this adds no damage"}
                yield {"type": "message", "message": db.add_message(campaign_id, "roll", result["summary"], result)}
                continue
            result = rolls.resolve_dm(crit_req)
            if note:
                result["distance_note"] = note
                result["summary"] += f" ({note})"
                if note.startswith("disadvantage"):
                    result["mode"] = "disadvantage"
            if crit_req is not req:
                result["crit_damage"] = True  # not "crit": that key means a natural-20 attack roll
                result["summary"] += " (critical hit: damage dice doubled)"
                doubled.append((dicefix.damage_key(req, fresh), req.label))
            yield {"type": "message", "message": db.add_message(campaign_id, "roll", result["summary"], result)}
        if dm_msg["data"]["requests"]:
            return  # the player has a roll to make before the story continues


async def _review_agency(campaign_id: int, dm_msg: dict) -> AsyncIterator[dict]:
    """Check the reply didn't decide anything for the player's character; rewrite it if it did."""
    yield {"type": "status", "text": "Checking the DM left your choices to you…"}
    try:
        updated = await agency.review(campaign_id, dm_msg)
    except ollama.OllamaError:
        updated = None
    if updated is not None:
        yield {"type": "message", "message": updated}
        if updated["data"].get("agency", {}).get("sheet_redone"):
            yield {"type": "character", "character": db.get_campaign(campaign_id)["character"]}
    yield {"type": "status", "text": ""}


def apply_declared(campaign_id: int, declared_action: dict, rng: random.Random | None = None,
                   ruling: dict | None = None) -> list[dict]:
    """Apply what the player declared their hero casts, uses or does (spell, feature, rest). Spends or
    refuses, rolls the hero's own healing, and records a sheet line the DM reads. Returns the new messages
    (healing dice first, then the sheet line); [] if there was nothing to apply."""
    campaign = db.get_campaign(campaign_id)
    before = campaign["character"]
    c = Character.model_validate(before)
    done = declared.apply(c, declared_action, rng, ruling)
    if done is None:
        return []
    out = [db.add_message(campaign_id, "roll", r["summary"], r) for r in done["rolls"]]
    heal_total = next((ch["rolled"] for ch in done["changes"] if ch.get("kind") == "heal" and ch.get("ok") and not ch.get("other")), None)
    text = "; ".join(ch["text"] for ch in done["changes"])
    data = {"by": "player", "kind": "sheet", "summary": f"{done['note']}", "changes": done["changes"], "state_before": before,
            "declared": {"skip": [list(x) for x in done["skip"]], "heal_total": heal_total, "mods": done["mods"]}}
    changed = c.dump() != before
    if changed:
        db.update_campaign(campaign_id, {"character": c.dump()})
    out.append(db.add_message(campaign_id, "roll", text, data))
    return out


async def _referee(campaign_id: int) -> tuple[dict | None, list[dict]]:
    """Before the DM narrates the player's action: apply the spell, feature or rest the player declared,
    and post a roll request if 5e calls for one. Returns (the request message or None, new sheet messages)."""
    campaign = db.get_campaign(campaign_id)
    history = db.list_messages(campaign_id)
    num_ctx = int(db.get_settings()["num_ctx"])
    # Store the state update on the player's message first, so the referee's request and the DM's
    # request that may follow render the conversation identically (one cached prompt for both).
    await prepare_request_async(campaign, history, num_ctx, library=False)   # the DM's request reads the library
    try:
        ruling, declared_action = await referee.rule(db.get_campaign(campaign_id), db.list_messages(campaign_id),
                                                     load_prompt_snapshot(campaign_id))
    except ollama.OllamaError:
        return None, []
    last = next((m for m in reversed(history) if m["role"] == "player"), None)
    hero_is_monk = Character.model_validate(campaign["character"]).char_class.strip().lower() == "monk"
    if (last is not None and hero_is_monk and declared.wants_bonus_strike(last["content"])
            and not declared_action.get("martial_arts")):
        declared_action = {**declared_action, "martial_arts": True}  # the player said it in words the referee missed
    declared_action = dict(declared_action)
    move_to, dash = str(declared_action.pop("move_to", "") or ""), bool(declared_action.pop("dash", False))
    quiet = False
    if not move_to and last is not None and (wanted := declared.wants_move(last["content"])):
        move_to, dash, quiet = wanted[0], wanted[1], True  # the player said it in words the referee missed
    move_msgs = apply_hero_move(campaign_id, move_to, dash, quiet) if move_to else []
    sheet_msgs = move_msgs + (apply_declared(campaign_id, declared_action, ruling=ruling) if declared_action else [])
    if ruling is None:
        return None, sheet_msgs
    campaign = db.get_campaign(campaign_id)
    mods = next((m["data"]["declared"].get("mods") for m in reversed(sheet_msgs) if m["data"].get("declared")), None)
    ruling = referee.plan_attacks(ruling, Character.model_validate(campaign["character"]), mods)
    text = referee.request_text(ruling, campaign.get("combat"))
    msg = db.add_message(campaign_id, "dm", text, {"requests": referee.pending_requests(text), "referee": ruling})
    if _apply_combat_tags(campaign, text, msg["id"]) is not None:  # an attack put its target on the tracker
        _apply_map_tags(campaign_id, "", msg["id"])
        msg = db.get_message(msg["id"])
    return msg, sheet_msgs


async def player_turn(campaign_id: int, text: str | None = None, resolve: dict | None = None) -> AsyncIterator[dict]:
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        raise TurnError("Campaign not found.")
    if text:
        yield {"type": "message", "message": db.add_message(campaign_id, "player", text)}
        if (db.get_settings().get("auto_checks", True) and referee.wants_check(text)
                and not rules.cannot_act(Character.model_validate(campaign["character"]))):
            yield {"type": "status", "text": "Checking whether that needs a roll…"}
            request, sheet_msgs = await _referee(campaign_id)
            yield {"type": "status", "text": ""}
            for sheet_msg in sheet_msgs:
                yield {"type": "message", "message": sheet_msg}
            if sheet_msgs:
                yield {"type": "character", "character": db.get_campaign(campaign_id)["character"]}
            after = db.get_campaign(campaign_id)
            if after.get("layout") != campaign.get("layout"):  # the app moved the hero
                yield {"type": "map", "map": maps.to_json(after["layout"], after["character"].get("name", ""))}
            if request is not None:
                yield {"type": "message", "message": request}
                fight = db.get_campaign(campaign_id).get("combat")
                if fight is not None and request["data"].get("combat_notes"):
                    yield {"type": "combat", "combat": fight}
                return  # the player rolls first; the DM narrates from the result
    if resolve:
        last_id = max((m["id"] for m in db.list_messages(campaign_id)), default=0)
        roll_msg = resolve_pending(campaign, int(resolve["message_id"]), int(resolve["index"]))
        for extra in db.list_messages(campaign_id):  # the app moved the hero next to the foe first
            if extra["id"] > last_id and extra["id"] != roll_msg["id"]:
                yield {"type": "message", "message": extra}
        yield {"type": "message", "message": roll_msg}
        after = db.get_campaign(campaign_id)
        if after.get("layout") != campaign.get("layout"):
            yield {"type": "map", "map": maps.to_json(after["layout"], after["character"].get("name", ""))}
        if roll_msg["data"].get("state_before"):  # a death or concentration save changed the sheet
            yield {"type": "character", "character": db.get_campaign(campaign_id)["character"]}
        if awaiting_more_rolls(int(resolve["message_id"])):
            return  # the app's own batch of attacks (Extra Attack, Flurry): the DM narrates after the last roll
    async for event in run_dm(campaign_id):
        yield event


SHEET_ACTIONS = ("short_rest", "long_rest", "spend_hit_die", "use", "restore", "end_concentration", "arcane_recovery", "damage", "heal")


def sheet_action(campaign: dict, action: str, name: str = "", amount: int = 1, level: int | None = None,
                 rng: random.Random | None = None, levels: list[int] | None = None) -> dict:
    """A sheet action from the UI: rests, spending a hit die, using or restoring a feature or slot,
    dropping concentration. The result is recorded as a message so the DM sees it in its next update
    (and so Rewind can undo it). Returns {"ok", "text", "message", "character"}; refused actions record nothing."""
    if action not in SHEET_ACTIONS:
        raise TurnError(f"Unknown sheet action: {action}")
    before = campaign["character"]
    c = Character.model_validate(before)
    who = c.name
    ok, refused, text = True, False, ""
    requests: list[dict] = []  # roll requests the app adds itself (a concentration save after damage)
    amount = max(1, int(amount or 1))

    if action in ("short_rest", "arcane_recovery") and not c.dead and rules.is_dying(c):
        ok, refused, text = False, True, f"Can't {'rest' if action == 'short_rest' else 'use Arcane Recovery'}: the character is dying at 0 HP"
    elif action == "short_rest":
        if c.dead:
            ok, refused, text = False, True, "Can't rest: the character is dead"
        else:
            notes: list[str] = []
            if levels:  # a wizard's Arcane Recovery at the end of the rest; refused as a whole if invalid
                ok, msg = rules.arcane_recovery(c, levels)
                refused = not ok
                if ok:
                    notes.append(msg.removeprefix("Arcane Recovery: "))
                else:
                    text = msg
            if ok:
                notes += rules.short_rest(c)
                text = f"{who} takes a short rest" + (": " + ", ".join(notes) if notes else "")
    elif action in ("damage", "heal"):  # same rules as the DM's [[damage N]] / [[heal N]] tags
        change = state._apply_one(action, str(amount), c)
        ok, refused = change["ok"], bool(change.get("refused")) or not change["ok"]
        text = f"{who}: {change['text']}"
        if ok and (sheet_requests := app_requests(c, [change], [], turn_ends=False)):
            requests = sheet_requests
    elif action == "arcane_recovery":
        if c.dead:
            ok, refused, text = False, True, "Can't use Arcane Recovery: the character is dead"
        else:
            ok, msg = rules.arcane_recovery(c, levels or [])
            refused = not ok
            text = f"{who}: {msg}" if ok else msg
    elif action == "long_rest":
        if c.dead or c.hp <= 0:
            ok, refused, text = False, True, "Can't take a long rest at 0 HP" if not c.dead else "Can't rest: the character is dead"
        else:
            notes = rules.long_rest(c)
            text = f"{who} takes a long rest" + (": " + ", ".join(notes) if notes else "")
    elif action == "spend_hit_die":
        ok, msg, _ = rules.spend_hit_die(c, rng)
        refused = not ok
        text = f"{who}: {msg}"
    elif action == "use" and rules.cannot_act(c):
        ok, refused, text = False, True, f"Can't use {name or 'a feature'}: the character is {rules.cannot_act(c)}"
    elif action == "use":
        res = rules.find_resource(c, name)
        change = state._use(c, f"{name} {amount}" if amount > 1 or (res is not None and res.pool) else name)
        ok, refused, text = change["ok"], bool(change.get("refused")), change["text"]
    elif action == "restore":
        slot = next((s for s in c.spell_slots if s.level == level), None) if level else None
        res = rules.find_resource(c, name) if name else None
        if slot is not None:
            gained = min(amount, slot.max - slot.remaining)
            if gained <= 0:
                return {"ok": False, "text": f"{rules.ordinal(slot.level)}-level slots are already full", "message": None, "character": before}
            slot.remaining += gained
            text = f"Restored {gained} {rules.ordinal(slot.level)}-level slot" + ("s" if gained != 1 else "")
        elif res is not None:
            gained = min(amount, res.max - res.remaining)
            if gained <= 0:
                return {"ok": False, "text": f"{res.name} is already full", "message": None, "character": before}
            res.remaining += gained
            text = f"Restored {gained} {'point' if res.pool else 'use'}{'s' if gained != 1 else ''} of {res.name}"
        else:
            ok, refused, text = False, True, f"Nothing to restore: {name or 'unknown'}"
    else:  # end_concentration
        ended = rules.end_concentration(c)
        ok = bool(ended)
        text = f"{who} stops concentrating on {ended}" if ended else "Not concentrating on anything"

    out: dict = {"ok": ok, "text": text, "message": None, "character": campaign["character"]}
    if not ok:
        return out
    data = {"by": "player", "kind": "sheet", "summary": text,
            "changes": [{"kind": action.replace("_", " "), "text": text, "ok": True}], "state_before": before}
    if requests:
        data["requests"] = requests
    db.update_campaign(campaign["id"], {"character": c.dump()})
    out["message"] = db.add_message(campaign["id"], "roll", text, data)
    out["character"] = db.get_campaign(campaign["id"])["character"]
    return out


DM_LEVELUP_NOTE = ("(App: narrate this level-up exactly as listed, without adding any mechanics, features, spells, "
                    "bonuses or numbers of your own. When the player asks what changed, give the listed features and "
                    "numbers as written: dice, uses, HP.)")


def level_up(campaign: dict, choices: dict | None = None, mode: str = "apply", rng: random.Random | None = None) -> dict:
    """The player's level-up from the Character tab: `mode` "apply" takes the next level with the given choices,
    "resolve" settles choices a DM-granted level left open. Recorded in the story like a sheet action (the DM is
    told exactly what was gained; Rewind and Regenerate undo it). A refused level-up returns ok false and changes
    nothing. Returns {"ok", "text", "message", "character"}."""
    before = campaign["character"]
    c = Character.model_validate(before)
    try:
        if mode == "resolve":
            new, notes = levelup.resolve(c, choices, rng)
        elif mode == "apply":
            new, notes = levelup.apply(c, choices, rng)
        else:
            raise TurnError(f"Unknown level-up mode: {mode}")
    except levelup.LevelUpError as e:
        return {"ok": False, "text": str(e), "message": None, "character": before}
    text = f"{c.name} " + (f"reaches level {new.level}. " if mode == "apply" else "settles level-up choices. ") + " ".join(notes)
    data = {"by": "player", "kind": "sheet", "summary": f"{text}\n{DM_LEVELUP_NOTE}",
            "changes": [{"kind": "level up", "text": text, "ok": True}], "state_before": before}
    db.update_campaign(campaign["id"], {"character": new.dump()})
    return {"ok": True, "text": text, "message": db.add_message(campaign["id"], "roll", text, data),
            "character": db.get_campaign(campaign["id"])["character"]}


def rewind(campaign_id: int, message_id: int) -> int:
    """Delete a message and everything after it, undoing their sheet changes and chronicle updates."""
    removed = [m for m in db.list_messages(campaign_id) if m["id"] >= message_id]
    snapshot = next((m["data"]["state_before"] for m in removed if m["data"].get("state_before")), None)
    if snapshot is not None:
        db.update_campaign(campaign_id, {"character": snapshot})
    db.delete_snapshots_from(campaign_id, message_id)
    for m in db.list_messages(campaign_id):  # a roll that's gone can be rolled again
        reqs = m["data"].get("requests") or []
        if m["id"] < message_id and any(isinstance(r.get("resolved"), int) and r["resolved"] >= message_id for r in reqs):
            for r in reqs:
                if isinstance(r.get("resolved"), int) and r["resolved"] >= message_id:
                    r.pop("resolved")
                    r.pop("skipped", None)
            db.update_message_data(m["id"], m["data"])
    return db.delete_messages_from(campaign_id, message_id)


def rewind_for_regenerate(campaign_id: int) -> None:
    """Delete the DM's latest turn (narration and its own rolls) so it can be generated again."""
    messages = db.list_messages(campaign_id)
    cut = None
    for m in reversed(messages):
        if m["role"] == "player" or (m["role"] == "roll" and m["data"].get("by") == "player"):
            break
        cut = m["id"]
    if cut is not None:
        rewind(campaign_id, cut)
