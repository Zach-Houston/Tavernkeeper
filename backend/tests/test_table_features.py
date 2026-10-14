"""Referee, agency check, scene tracker, combat tracker, semantic recall and the character builder."""

import asyncio
import json
import random

import pytest

from app import agency, builder, combat, db, embed, engine, notebook, ollama, prompts, referee, rolls, scene
from app.content import load_template


def run(gen):
    async def collect():
        return [e async for e in gen]
    return asyncio.run(collect())


@pytest.fixture
def campaign(tmp_path):
    db.init(tmp_path / "t.sqlite3")
    return db.create_campaign(load_template("briarhollow"))


@pytest.fixture
def model(monkeypatch):
    """A scripted model: streamed DM replies, and structured answers keyed by schema."""
    replies: list[str] = []
    answers: dict[int, list[str]] = {}
    calls: list[tuple[str, list[dict]]] = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        calls.append(("stream", messages))
        yield replies.pop(0)

    async def chat(settings, messages, temperature=None, schema=None):
        calls.append((schema.get("required", ["?"])[0] if schema else "text", messages))
        queue = answers.get(id(schema)) if schema is not None else answers.get(0)
        return queue.pop(0) if queue else "{}"

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)

    def answer(schema, *texts):
        answers.setdefault(id(schema) if schema is not None else 0, []).extend(texts)

    return replies, answer, calls


# --- referee ------------------------------------------------------------------------------

def test_parse_ruling():
    assert referee.parse_ruling('{"kind": "check", "skill": "investigation", "dc": 13, "reason": "Trace the smell."}') == \
        {"kind": "check", "skill": "Investigation", "dc": 13, "reason": "Trace the smell"}
    assert referee.parse_ruling('{"kind": "none"}') is None
    assert referee.parse_ruling('{"kind": "check", "skill": "Juggling", "dc": 12, "reason": "x"}') is None
    contest = referee.parse_ruling(json.dumps({"kind": "contest", "skill": "Athletics", "opponent": "Gate guard",
                                               "opponent_skill": "athletics", "opponent_bonus": 1, "reason": "Grab him"}))
    assert referee.request_text(contest) == "Grab him. [[contest Athletics vs Gate guard Athletics +1]]"
    attack = referee.parse_ruling(json.dumps({"kind": "attack", "weapon": "Unarmed strike", "opponent": "Gate guard",
                                              "creature": "Guard", "reason": "Choke the guard"}))
    assert referee.request_text(attack) == \
        "Choke the guard. [[spawn Guard as Gate guard]] [[attack Unarmed strike vs Gate guard]]"
    assert referee.parse_ruling("not json") is None
    assert referee.wants_check("I sniff the air") and not referee.wants_check("(OOC) how does AC work?")
    assert not referee.wants_check("[Look] the hooded stranger")


def test_referee_asks_for_roll_before_narrating(campaign, model):
    replies, answer, calls = model
    answer(referee.SCHEMA, '{"kind": "check", "skill": "Investigation", "dc": 13, "reason": "Trace the source of the smell"}')
    events = run(engine.player_turn(campaign["id"], "I try to work out where that rotten smell is coming from."))
    msgs = db.list_messages(campaign["id"])
    assert [m["role"] for m in msgs] == ["player", "dm"]
    ref = msgs[-1]
    assert ref["data"]["referee"]["skill"] == "Investigation"
    assert ref["content"] == "Trace the source of the smell. [[check Investigation DC 13]]"
    assert ref["data"]["requests"][0]["dc"] == 13
    assert not any(kind == "stream" for kind, _ in calls)  # the DM hasn't narrated yet
    assert any(e["type"] == "status" for e in events)

    # Rolling it lets the DM narrate from the result.
    replies.append("You follow the smell to a cellar door. What do you do?")
    run(engine.player_turn(campaign["id"], resolve={"message_id": ref["id"], "index": 0}))
    roles = [m["role"] for m in db.list_messages(campaign["id"])]
    assert roles == ["player", "dm", "roll", "dm"]


def test_no_roll_means_dm_narrates(campaign, model):
    replies, answer, calls = model
    answer(referee.SCHEMA, '{"kind": "none"}')
    replies.append("Marta nods. What do you do?")
    run(engine.player_turn(campaign["id"], "I say hello to Marta."))
    assert [m["role"] for m in db.list_messages(campaign["id"])] == ["player", "dm"]
    # The referee's request and the DM's share the conversation (one cached prompt).
    ref_msgs = next(m for kind, m in calls if kind == "kind")
    dm_msgs = next(m for kind, m in calls if kind == "stream")
    assert ref_msgs[:-1] == dm_msgs


# --- agency -----------------------------------------------------------------------------------

def test_agency_quotes_and_revision_rules():
    reply = "The door creaks. You nod and step inside, drawing your sword. [[damage 2 piercing]] What now?"
    raw = json.dumps({"violated": True, "quotes": ["You nod and step inside, drawing your sword.", "something invented"]})
    assert agency.parse_quotes(raw, reply) == ["You nod and step inside, drawing your sword."]
    assert agency.accept_revision(reply, "The door creaks open. [[damage 2 piercing]] What do you do?")
    assert not agency.accept_revision(reply, "The door creaks open. What do you do?")  # dropped a tag


def test_agency_review_rewrites_reply(campaign, model):
    replies, answer, _ = model
    answer(referee.SCHEMA, '{"kind": "none"}')
    replies.append("Corwin offers a potion. You thank him warmly and drink it at once. What do you do?")
    answer(agency.SCHEMA, json.dumps({"violated": True, "quotes": ["You thank him warmly and drink it at once."], "unrolled": []}))
    answer(None, "Corwin offers a potion, holding it out to you. What do you do?")
    run(engine.player_turn(campaign["id"], "I listen to Corwin."))
    dm = db.list_messages(campaign["id"])[-1]
    assert dm["content"] == "Corwin offers a potion, holding it out to you. What do you do?"
    assert dm["data"]["agency"]["revised"] is True


# --- scene ------------------------------------------------------------------------------------

def test_scene_parse_render_apply():
    doc = scene.parse("")
    assert scene.apply(doc, {"scene": {"location": "The Crooked Lantern, common room",
                                       "description": "Low beams, hearth on the north wall.",
                                       "present": ["Marta Quell (behind the bar)", "a hooded stranger"],
                                       "exits": "front door; stairs up"},
                             "locations": [{"name": "The Crooked Lantern", "text": "Two-story timber inn."}]})
    text = scene.render(doc)
    assert scene.parse(text) == doc
    assert not scene.apply(doc, {"scene": {"location": "", "description": "", "present": [], "exits": ""}, "locations": []})
    assert "Present: Marta Quell (behind the bar); a hooded stranger" in text


def test_keeper_records_scene_and_dm_sees_it(campaign, model):
    _, answer, _ = model
    db.add_message(campaign["id"], "player", "I enter the inn.")
    dm = db.add_message(campaign["id"], "dm", "The Crooked Lantern is warm and smoky. What do you do?", {})
    answer(notebook.UPDATE_SCHEMA, json.dumps({
        "time": "", "npcs_in_scene": [], "minds": [], "upserts": [], "removals": [], "codex": [], "sheet_tags": [],
        "scene": {"location": "The Crooked Lantern, common room", "description": "Warm and smoky.",
                  "present": ["Marta Quell"], "exits": "front door"},
        "locations": [{"name": "The Crooked Lantern", "text": "A smoky timber inn with a leaning lantern-post."}],
    }))
    assert asyncio.run(notebook.update(campaign["id"], dm["id"] - 2))
    c = db.get_campaign(campaign["id"])
    assert c["atlas"].startswith("Scene: The Crooked Lantern, common room")
    assert "## Where Rowan Hale is now" in prompts.build_messages(c, db.list_messages(campaign["id"]), 32768)[0]["content"]


# --- combat -----------------------------------------------------------------------------------

def test_combat_tags():
    rng = random.Random(4)
    state, notes = combat.apply_tags("Three goblins leap out! [[spawn goblin x3]] [[spawn bandit as Varga]]", None, rng)
    names = [c["name"] for c in state["combatants"]]
    assert names == ["Goblin 1", "Goblin 2", "Goblin 3", "Varga"]
    assert state["combatants"][0]["hp"] == 7 and state["combatants"][0]["ac"] == 15
    state, _ = combat.apply_tags("[[hurt Goblin 2 5]] [[remove Goblin 3]] [[spawn Cult Leader hp 30 ac 14]]", state, rng)
    assert combat.find(state, "goblin 2")["hp"] == 2
    assert combat.find(state, "Goblin 3") is None
    assert combat.find(state, "Cult Leader")["max_hp"] == 30
    text = combat.render_for_dm(state, "Rowan Hale")
    assert "Goblin 2, 2/7 HP, AC 15" in text and "hasn't rolled initiative" in text
    state, _ = combat.apply_tags("[[end combat]]", state, rng)
    assert not combat.is_active(state)


class _MaxRandom(random.Random):
    """Every die rolls its maximum: attacks are natural 20s."""

    def randint(self, a, b):
        return b


def test_attack_on_tracked_foe_applies_damage_and_rewinds(campaign, model, monkeypatch):
    replies, answer, _ = model
    monkeypatch.setattr(random, "SystemRandom", _MaxRandom)
    cid = campaign["id"]
    replies.append("A goblin charges! [[spawn goblin]] Roll initiative. [[check Initiative]]")
    run(engine.run_dm(cid))
    dm = db.list_messages(cid)[-1]
    assert db.get_campaign(cid)["combat"]["combatants"][0]["name"] == "Goblin"

    replies.append("You're quicker. What do you do?")
    run(engine.player_turn(cid, resolve={"message_id": dm["id"], "index": 0}))  # initiative
    assert db.get_campaign(cid)["combat"]["hero_init"] == 21  # 20 + DEX 13

    replies.append("It's your turn. [[attack Longsword vs Goblin]]")
    run(engine.run_dm(cid))
    attack_msg = db.list_messages(cid)[-1]
    assert attack_msg["data"]["requests"][0]["foe"] == "Goblin"
    replies.append("The goblin falls. What do you do?")
    events = run(engine.player_turn(cid, resolve={"message_id": attack_msg["id"], "index": 0}))
    roll = next(e["message"] for e in events if e["type"] == "message" and e["message"]["role"] == "roll")
    assert roll["data"]["ac"] == 15 and roll["data"]["crit"]
    assert db.get_campaign(cid)["combat"]["combatants"][0]["hp"] == 0
    assert "Goblin: 7 → 0/7 HP (down)" in roll["data"]["summary"]
    engine.rewind(cid, attack_msg["id"])
    assert db.get_campaign(cid)["combat"]["combatants"][0]["hp"] == 7


def test_old_requests_without_foe_still_resolve():
    req = rolls.RollRequest.from_dict({"kind": "check", "raw": "[[check Perception DC 10]]", "target": "Perception",
                                       "expression": "", "label": "", "dc": 10, "ac": None, "mode": "normal"})
    assert req.foe == ""


# --- semantic recall ----------------------------------------------------------------------------

def test_semantic_scores_add_recall_for_paraphrases():
    old = [{"id": 1, "role": "dm", "content": "The herbalist's cottage smells of drying sage."},
           {"id": 2, "role": "dm", "content": "Rain drums on the roof all night."}]
    assert prompts.recall("I go back to see the plant seller", old, old) == []  # no shared keywords
    got = prompts.recall("I go back to see the plant seller", old, old, semantic={"message:1": 0.74, "message:2": 0.3})
    assert len(got) == 1 and "herbalist" in got[0]


def test_index_and_scores(campaign, monkeypatch):
    async def available(settings):
        return True

    async def fake_embed(settings, texts):
        return [[1.0, 0.0] if "potion" in t.lower() else [0.0, 1.0] for t in texts]

    monkeypatch.setattr(embed, "available", available)
    monkeypatch.setattr(embed, "embed", fake_embed)
    cid = campaign["id"]
    db.add_message(cid, "dm", "Corwin hands you a healing potion.")
    db.add_message(cid, "dm", "The wind howls.")
    codex_entries = sum(len(v) for v in notebook.parse_codex(campaign["codex"]).values() if isinstance(v, dict))
    assert asyncio.run(embed.index_campaign(cid)) == 2 + codex_entries
    assert asyncio.run(embed.index_campaign(cid)) == 0  # unchanged text isn't re-embedded
    scores = asyncio.run(embed.scores(cid, "the potion"))
    best = max(scores, key=scores.get)
    assert db.get_message(int(best.split(":")[1]))["content"].startswith("Corwin")


# --- character builder -------------------------------------------------------------------------

def _auto_choices(race_id: str, class_id: str) -> dict:
    data = builder.creation_data()
    race, cls = builder.races()[race_id], builder.classes()[class_id]
    taken = set(race.get("skills", []))
    pool = list(data["skills"]) if cls["skills"] == "any" else cls["skills"]
    skills = [s for s in pool if s not in taken][: cls["skill_count"]]
    taken |= set(skills)
    extra = [s for s in data["skills"] if s not in taken][: race.get("extra_skills", 0)]
    taken |= set(extra)
    bg = [s for s in data["skills"] if s not in taken][:2]
    taken |= set(bg)
    order = cls["primary"] + [a for a in data["abilities"] if a not in cls["primary"]]
    abilities = dict(zip(order, builder.STANDARD_ARRAY))
    choices = {"name": "Test", "race": race_id, "class": class_id, "abilities": abilities,
               "skills": skills, "extra_skills": extra, "background_skills": bg,
               "expertise": sorted(taken)[: cls.get("expertise", 0)],
               "fighting_style": "defense" if cls.get("fighting_styles") else "",
               "ancestry": "Red" if race.get("ancestry") else "",
               "bonus_choices": ["dexterity", "constitution"] if race.get("choose_bonuses") else []}
    spells = builder.spells()
    if race.get("bonus_cantrip"):
        choices["race_cantrip"] = "light"
    sc = cls.get("spellcasting")
    if sc:
        final = {a: abilities[a] + race["bonuses"].get(a, 0) + (1 if a in choices["bonus_choices"] else 0) for a in abilities}
        n = sc.get("spellbook") or (max(1, (final[sc["ability"]] - 10) // 2 + 1) if sc.get("prepared") else sc["known"])
        on = lambda lvl: [s["id"] for s in spells.values() if s["level"] == lvl and sc["list"] in s["classes"]
                          and s["id"] not in sc.get("always", [])]
        choices["cantrips"] = on(0)[: sc["cantrips"]]
        choices["spells"] = on(1)[:n]
    return choices


@pytest.mark.parametrize("class_id", list(builder.classes()))
def test_every_class_builds(class_id):
    for race_id in builder.races():
        c = builder.build(builder.BuildIn.model_validate(_auto_choices(race_id, class_id)))
        assert c.level == 1 and c.max_hp >= 1 and 8 <= c.ac <= 21 and c.attacks


def test_builder_rules():
    wiz = builder.build(builder.BuildIn.model_validate(_auto_choices("high-elf", "wizard")))
    # Suggested order puts INT 15, CON 14, STR 13, DEX 12: HP d6 + 2, AC 10 + DEX (12 + 2 elf = +2)
    assert wiz.max_hp == 8 and wiz.ac == 12 and wiz.abilities["intelligence"] == 16
    assert any(a.name == "Fire Bolt" or a.notes.startswith("spell") for a in wiz.attacks) or wiz.spells
    barb = builder.build(builder.BuildIn.model_validate(_auto_choices("half-orc", "barbarian")))
    assert barb.ac == 10 + 1 + 2  # unarmored: DEX 13 (+1) + CON 14+1 (+2)
    bad = _auto_choices("human", "fighter") | {"abilities": {"strength": 18, "dexterity": 14, "constitution": 13,
                                                             "intelligence": 12, "wisdom": 10, "charisma": 8}}
    with pytest.raises(builder.BuildError):
        builder.build(builder.BuildIn.model_validate(bad))


def test_dm_repeating_the_heros_hit_does_not_count_twice():
    state, _ = combat.apply_tags("[[spawn zombie]]", None, random.Random(1))
    state["combatants"][0]["hp"] = 13  # the app already applied the hero's 9 damage
    new, notes = combat.apply_tags("The blade bites deep. [[hurt Zombie 1 9]] [[hurt Zombie 4]]", state,
                                   already_applied=[("Zombie", 9)])
    assert combat.find(new, "Zombie")["hp"] == 9  # only the second, different hit counts
    assert notes == ["Zombie: 13 → 9/22 HP"]


def test_contest_roll(monkeypatch):
    from app.content import load_template as lt
    from app.character import Character

    c = Character.model_validate(lt("briarhollow")["character"])
    req = rolls.parse_tags("[[contest Athletics/Acrobatics vs Gate guard Athletics +1]]")[0]
    assert (req.kind, req.target, req.opponent, req.opponent_bonus) == ("contest", "Athletics/Acrobatics", "Gate guard Athletics", 1)
    assert rolls.describe_request(req.to_dict(), c) == "Strength (Athletics) contest vs Gate guard (+5)"
    res = rolls.resolve_player(req, c, random.Random(2))
    assert res["label"] == "Strength (Athletics) contest" and res["roll"]["expression"] == "1d20+5"
    assert res["opponent_roll"]["expression"] == "1d20+1"
    assert "vs Gate guard Athletics" in res["summary"]


def test_referee_attack_puts_target_on_tracker(campaign, model):
    _, answer, _ = model
    answer(referee.SCHEMA, json.dumps({"kind": "attack", "weapon": "Unarmed strike", "opponent": "Gate guard",
                                       "creature": "Guard", "skill": "", "dc": 0, "opponent_skill": "",
                                       "opponent_bonus": 0, "opponent_ac": 0, "opponent_hp": 0, "reason": "Choke him"}))
    events = run(engine.player_turn(campaign["id"], "Squish his neckie weckie"))
    fight = db.get_campaign(campaign["id"])["combat"]
    assert fight["combatants"][0]["name"] == "Gate guard" and fight["combatants"][0]["ac"] == 16
    ref = db.list_messages(campaign["id"])[-1]
    assert ref["data"]["requests"][0]["foe"] == "Gate guard"
    assert any(e["type"] == "combat" for e in events)


def test_unrolled_outcome_is_cut_back_to_a_roll(campaign, model):
    replies, answer, _ = model
    answer(referee.SCHEMA, '{"kind": "none"}')
    replies.append("The guard lunges and shoves you hard; you stumble back into the mud. [[condition add Prone]] What do you do?")
    answer(agency.SCHEMA, json.dumps({"violated": False, "quotes": [], "unrolled": [
        {"quote": "The guard lunges and shoves you hard; you stumble back into the mud.",
         "tag": "[[contest Athletics/Acrobatics vs Gate guard Athletics +1]]"}]}))
    answer(None, "The guard lunges to shove you back. [[contest Athletics/Acrobatics vs Gate guard Athletics +1]]")
    run(engine.player_turn(campaign["id"], "I stand my ground at the gate."))
    dm = db.list_messages(campaign["id"])[-1]
    assert dm["content"].endswith("[[contest Athletics/Acrobatics vs Gate guard Athletics +1]]")
    assert dm["data"]["requests"][0]["kind"] == "contest"
    assert dm["data"]["agency"]["revised"] and dm["data"]["agency"]["sheet_redone"]
    assert "Prone" not in db.get_campaign(campaign["id"])["character"]["conditions"]  # the cut outcome is undone


def test_unarmed_strike_isnt_the_longsword():
    from app.content import load_template as lt
    from app.character import Character, find_attack

    c = Character.model_validate(lt("briarhollow")["character"])
    assert find_attack(c, "Unarmed strike") is None and find_attack(c, "longsword").name == "Longsword"
