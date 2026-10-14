import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import db, engine, generator, main, notebook, ollama, prompts
from app.content import load_template

SAMPLE = """Time: Day 1, dusk
## 1. Clocks
- Lantern Night: in 3 days.
## Threads
* The hooded stranger: a goblin scout in disguise,
  sent by Grukk to spy on the inn.
- Loose thread without detail
## Off-screen
- Corwin: brewing tainted oil.
"""


def run(gen):
    async def collect():
        return [e async for e in gen]
    return asyncio.run(collect())


def test_parse_and_render_round_trip():
    nb = notebook.parse(SAMPLE)
    assert nb["time"] == "Day 1, dusk"
    assert nb["clocks"] == {"Lantern Night": "in 3 days."}
    assert nb["threads"]["The hooded stranger"] == "a goblin scout in disguise, sent by Grukk to spy on the inn."
    assert nb["threads"]["Loose thread without detail"] == ""
    assert notebook.parse(notebook.render(nb)) == nb


def test_apply_updates():
    nb = notebook.parse(SAMPLE)
    assert not notebook.apply_updates(nb, {"time": "", "upserts": [], "removals": []})
    changed = notebook.apply_updates(nb, {
        "time": "Day 1, midnight",
        "upserts": [
            {"section": "threads", "name": "the hooded stranger", "text": "Unmasked: Snitch, a goblin scout."},
            {"section": "foreshadowing", "name": "Green light", "text": "Corwin's lantern on the barrow path."},
            {"section": "bogus", "name": "x", "text": "ignored"},
        ],
        "removals": [{"section": "clocks", "name": "LANTERN NIGHT"}],
    })
    assert changed and nb["time"] == "Day 1, midnight"
    assert nb["threads"]["The hooded stranger"] == "Unmasked: Snitch, a goblin scout."  # kept original name
    assert nb["foreshadowing"] == {"Green light": "Corwin's lantern on the barrow path."}
    assert nb["clocks"] == {}


@pytest.fixture
def campaign(tmp_path):
    db.init(tmp_path / "t.sqlite3")
    return db.create_campaign(load_template("briarhollow"))


def test_template_seeds_notebook_into_prompt(campaign):
    assert campaign["notebook"].startswith("Time: Day 1, dusk") and campaign["notebook_through"] == 0
    assert "## Your private notebook" not in prompts.system_prompt(campaign)  # changes every turn
    assert "## Your private notebook" in prompts.build_messages(campaign, [], 32768)[0]["content"]


def test_update_records_new_thread_and_rewinds(campaign, monkeypatch):
    sent = []

    async def chat(settings, messages, temperature=None, schema=None):
        sent.append(messages)
        assert schema == notebook.UPDATE_SCHEMA
        return json.dumps({
            "time": "Day 1, night",
            "upserts": [{"section": "foreshadowing", "name": "The hooded stranger",
                         "text": "Snitch in a cloak, spying for Grukk; unmasked if followed."}],
            "removals": [],
        })

    monkeypatch.setattr(ollama, "chat", chat)
    cid = campaign["id"]
    db.add_message(cid, "player", "I enter the Crooked Lantern.")
    dm = db.add_message(cid, "dm", "A hooded stranger in the corner watches you over his mug.", {})
    assert asyncio.run(notebook.update(cid, dm["id"] - 1))

    c = db.get_campaign(cid)
    assert c["notebook_through"] == dm["id"] and "Time: Day 1, night" in c["notebook"]
    assert "- The hooded stranger: Snitch in a cloak" in c["notebook"]
    # The keeper continues the DM's own conversation (so it reuses the DM's cached prompt): the
    # secrets come from the DM's system prompt and the task is the final message.
    assert "## DM secrets" in sent[0][0]["content"] and "Corwin" in sent[0][0]["content"]
    assert sent[0][-2] == {"role": "assistant", "content": dm["content"]}
    task = sent[0][-1]["content"]
    assert task.startswith("[A task from the app, not part of the story.")
    assert "PLAYER (Rowan Hale): I enter the Crooked Lantern." in task and "hooded stranger" in task

    engine.rewind(cid, dm["id"])
    assert db.get_campaign(cid)["notebook"].startswith("Time: Day 1, dusk")  # back to the seeded plan


def test_turn_runs_notebook_in_background_and_next_turn_waits(tmp_path, monkeypatch):
    db.init(tmp_path / "api.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    replies = ["A hooded stranger watches you.", "The stranger slips out the back door."]

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        yield replies.pop(0)

    async def chat(settings, messages, temperature=None, schema=None):
        if schema is notebook.UPDATE_SCHEMA:
            await asyncio.sleep(0.2)  # slower than the reply, like the real model
            return json.dumps({"time": "", "removals": [], "upserts": [
                {"section": "threads", "name": "Hooded stranger", "text": "Snitch, spying for Grukk."}]})
        return '{"tags": []}'

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    with TestClient(main.app) as client:
        cid = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()["id"]
        r = client.post(f"/api/campaigns/{cid}/turn", json={"text": "I look around the inn."})
        assert r.status_code == 200
        # The second turn waits for the first turn's notebook update before running.
        r = client.post(f"/api/campaigns/{cid}/turn", json={"text": "I follow him."})
        assert r.status_code == 200
        notebook_text = client.get(f"/api/campaigns/{cid}").json()["notebook"]
        assert "- Hooded stranger: Snitch, spying for Grukk." in notebook_text


# --- generator -------------------------------------------------------------------------

GENERATED = {
    "name": "The Salt-Choke Dirge",
    "description": "Drowned sailors walk ashore at night.",
    "monsters": ["zombie", "ghoul", "not-a-monster"],
    "setting": "### The Weeping Coast\nGray cliffs.",
    "dm_secrets": "### The truth\nA Cult Fanatic leads Cultists in the grotto. Shadows gather.",
    "notebook": {
        "time": "Day 1, sunset",
        "clocks": [{"name": "The Ritual", "text": "6/8 segments."}],
        "threads": [{"name": "Salt-Sickness", "text": "Tainted wells."}],
        "offscreen": [],
        "foreshadowing": [{"name": "Green light", "text": "A warning signal."}],
    },
    "opening": "You stand on the wharf. What do you do?",
}


def test_generate_streams_progress_and_creates_campaign(tmp_path, monkeypatch):
    db.init(tmp_path / "g.sqlite3")
    text = json.dumps(GENERATED)

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        assert schema["properties"]["monsters"]["items"]["enum"]
        assert "Premise: drowned sailors" in messages[1]["content"]
        for i in range(0, len(text), 25):
            yield text[i:i + 25]

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    events = run(generator.generate("drowned sailors", 2))
    assert [e["stage"] for e in events if e["type"] == "progress"] == [s for s, _ in generator.STAGES]
    c = events[-1]["campaign"]
    assert c["name"] == "The Salt-Choke Dirge" and c["dm_notes"].startswith("### The truth")
    assert c["character"]["level"] == 2
    # Unknown ids dropped; creatures named in the secrets added ("Shadows" as a word doesn't count).
    assert c["monsters"] == ["zombie", "ghoul", "cultist", "cult-fanatic"]
    assert c["notebook"].splitlines()[0] == "Time: Day 1, sunset"
    assert "- The Ritual: 6/8 segments." in c["notebook"]


def test_generate_rejects_broken_output(tmp_path, monkeypatch):
    db.init(tmp_path / "g2.sqlite3")

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        yield '{"name": "Half a campaign", "setting": '

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    with pytest.raises(ollama.OllamaError):
        run(generator.generate("anything"))
    assert db.list_campaigns() == []
