import json

import pytest
from fastapi.testclient import TestClient

from app import db, engine, main, ollama, prompts


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init(tmp_path / "test.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def fake_dm(monkeypatch):
    """Replace Ollama with a scripted DM; records the prompts it was sent."""
    script: list[str] = []
    sent: list[list[dict]] = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        sent.append(messages)
        reply = script.pop(0)
        for i in range(0, len(reply), 7):
            yield reply[i:i + 7]

    async def chat(settings, messages, temperature=None, schema=None):
        return '{"tags": []}'  # bookkeeper finds nothing missing

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    return script, sent


def events(resp) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return [json.loads(line) for line in resp.text.splitlines() if line.strip()]


def new_campaign(client, template="briarhollow") -> dict:
    resp = client.post("/api/campaigns", json={"template_id": template})
    assert resp.status_code == 201
    return resp.json()


def test_templates_and_create(client):
    ids = [t["id"] for t in client.get("/api/templates").json()]
    assert ids[0] == "blank" and "briarhollow" in ids
    c = new_campaign(client)
    assert c["character"]["name"] == "Rowan Hale"
    assert "wight" in c["monsters"]
    listed = client.get("/api/campaigns").json()
    assert listed[0]["character_summary"].startswith("Rowan Hale, level 1")


def test_system_prompt_contains_campaign_and_bestiary(client):
    c = new_campaign(client)
    system = prompts.system_prompt(c)
    assert "Rowan Hale" in system and "Briarhollow" in system and "[[check" in system
    assert "- Wight (CR 3, 700 XP): AC 14, HP 45" in system  # roster line, not the full block
    assert "### Wight" not in system
    assert "Corwin Ashby" in system  # DM secrets reach the DM


def test_opening_turn_streams_and_saves(client, fake_dm):
    script, sent = fake_dm
    c = new_campaign(client)
    script.append("Dusk settles over Briarhollow. What do you do?")
    evs = events(client.post(f"/api/campaigns/{c['id']}/turn", json={}))
    types = [e["type"] for e in evs]
    assert types[0] == "dm_start" and "token" in types and types[-1] == "done"
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    assert [m["role"] for m in msgs] == ["dm"]
    assert sent[0][0]["role"] == "system" and "## Campaign state" in sent[0][0]["content"]
    assert sent[0][1]["content"] == "[The session begins.] " + c["opening"]


def test_dm_roll_chains_and_cuts_premature_narration(client, fake_dm):
    script, sent = fake_dm
    c = new_campaign(client)
    script += [
        "A goblin lunges! [[roll 1d20+4 | Goblin scimitar vs AC 18]] It hits you for 5!",
        "The blade glances off your shield. What do you do?",
    ]
    evs = events(client.post(f"/api/campaigns/{c['id']}/turn", json={"text": "I walk down the trail."}))
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    assert [m["role"] for m in msgs] == ["player", "dm", "roll", "dm"]
    assert msgs[1]["content"].endswith("]]")  # narration after the tag was cut
    assert msgs[2]["data"]["by"] == "dm"
    assert "[Dice, rolled by the app for you]" in sent[1][-1]["content"]
    assert evs[-1]["type"] == "done"


def test_player_check_request_and_resolve(client, fake_dm):
    script, sent = fake_dm
    c = new_campaign(client)
    script.append("You hear rustling. [[check Perception DC 15]]")
    events(client.post(f"/api/campaigns/{c['id']}/turn", json={"text": "I listen."}))
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    dm = msgs[-1]
    assert dm["data"]["requests"][0]["button"] == "Wisdom (Perception) check (+3)"

    script.append("You spot a goblin in the brush.")
    evs = events(client.post(
        f"/api/campaigns/{c['id']}/turn", json={"resolve": {"message_id": dm["id"], "index": 0}}
    ))
    roll_msg = next(e["message"] for e in evs if e["type"] == "message" and e["message"]["role"] == "roll")
    assert roll_msg["data"]["by"] == "player" and roll_msg["data"]["dc"] == 15
    assert "[Dice] Rowan Hale rolled a Wisdom (Perception) check" in sent[-1][-1]["content"]

    again = events(client.post(
        f"/api/campaigns/{c['id']}/turn", json={"resolve": {"message_id": dm["id"], "index": 0}}
    ))
    assert again[0] == {"type": "error", "error": "That roll has already been made."}


def test_regenerate_and_rewind(client, fake_dm):
    script, _ = fake_dm
    c = new_campaign(client)
    script += ["First take.", "Second take."]
    events(client.post(f"/api/campaigns/{c['id']}/turn", json={"text": "Hello"}))
    events(client.post(f"/api/campaigns/{c['id']}/regenerate"))
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    assert [m["content"] for m in msgs] == ["Hello", "Second take."]
    client.delete(f"/api/campaigns/{c['id']}/messages/{msgs[0]['id']}")
    assert client.get(f"/api/campaigns/{c['id']}/messages").json() == []


def test_free_roll_and_character_patch(client):
    c = new_campaign(client, "blank")
    r = client.post(f"/api/campaigns/{c['id']}/roll", json={"expression": "2d6+1"})
    assert r.status_code == 200 and 3 <= r.json()["data"]["total"] <= 13
    assert client.post(f"/api/campaigns/{c['id']}/roll", json={"expression": "nope"}).status_code == 400

    ch = c["character"] | {"hp": 3, "name": "Ilsa"}
    updated = client.patch(f"/api/campaigns/{c['id']}", json={"character": ch}).json()
    assert updated["character"]["hp"] == 3 and updated["character"]["name"] == "Ilsa"


def test_cut_after_tags():
    assert engine._cut_after_tags("a [[roll 1d6 | x]] [[roll 1d4 | y]]") == ("a [[roll 1d6 | x]] [[roll 1d4 | y]]", False)
    assert engine._cut_after_tags("a [[roll 1d6 | x]] [") == ("a [[roll 1d6 | x]] [", False)
    assert engine._cut_after_tags("a [[roll 1d6 | x]] It hits.") == ("a [[roll 1d6 | x]]", True)


def test_old_saves_get_new_character_fields(client):
    # Characters saved before fields like xp existed must still load with defaults.
    c = new_campaign(client)
    old = {k: v for k, v in c["character"].items() if k not in ("xp", "gold", "conditions")}
    db.update_campaign(c["id"], {"character": old})
    loaded = client.get(f"/api/campaigns/{c['id']}").json()["character"]
    assert loaded["xp"] == 0 and loaded["gold"] == 0 and loaded["conditions"] == []
