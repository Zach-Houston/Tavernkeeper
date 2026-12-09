"""Campaigns that follow a library adventure: start, the DM's per-turn passages, chapter progress.

The adventure is a tiny original PDF written by this file; no real book is ever used, and the model is
a script (nothing here talks to Ollama).
"""

import json

import pytest
from fastapi.testclient import TestClient

from app import campaign_library, db, engine, library, library_lookup as lk, main, ollama, prompts
from tests.test_library_index import make_pdf

FILLER = "The wind moved over the hills and the road wound on past the fields and the stone walls. "


def para(*sentences: str) -> list[str]:
    words = (" ".join(sentences) + " " + (FILLER * 4)).split()
    return [" ".join(words[i:i + 12]) for i in range(0, len(words), 12)]


def adventure_pdf() -> bytes:
    pages = [
        para("The Lighthouse Keeper's Debt. An adventure for characters of 2nd to 4th level."),            # 1
        para("Chapter One begins at the Harbour Gate where Brenna Holt sells smoked eel."),                # 2
        para("H1. The fish market. Gulls steal from the stalls and Pilot Sorrel watches the quay."),       # 3
        para("Chapter Two: The Drowned Stair. Suitable for 3rd-level characters."),                         # 4
        para("D3. The tide cellar. Black water covers the floor and a brass compass lies under it."),     # 5
        para("Warden Idris Vane leads the wreckers here and swings a boathook."),                         # 6
        para("Chapter Two ends when the compass is found."),                                               # 7
        para("Chapter Three: The Light Rekindled. Beacon keepers gather at the top of the tower."),        # 8
        para("T9. The lamp room holds the great lens and an ancient oath."),                              # 9
    ]
    return make_pdf(pages, [("Chapter One: The Harbour Gate", 0), ("Chapter Two: The Drowned Stair", 3),
                            ("Chapter Three: The Light Rekindled", 7)])


BOOK = "campaigns/lighthouse.pdf"
GEN = {
    "name": "The Lighthouse Debt", "description": "A debt owed to the sea.", "monsters": ["goblin"],
    "setting": "A harbour town.", "dm_secrets": "The wreckers hold the lens.",
    "notebook": {"time": "Day 1, dusk", "clocks": [], "threads": [], "offscreen": [],
                 "minds": [{"name": "Brenna Holt", "text": "Attitude: friendly. Knows: the harbour."}],
                 "foreshadowing": []},
    "opening": "The hero stands at the Harbour Gate as the market closes. Ask what they do.",
}


@pytest.fixture
def root(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "campaigns").mkdir(parents=True)
    (root / "campaigns" / "lighthouse.pdf").write_bytes(adventure_pdf())
    db.update_settings({"library_path": str(root), "auto_checks": False})
    library.index_library(root)
    return root


@pytest.fixture
def client(root, monkeypatch):
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def dm(monkeypatch):
    """A scripted model: `script` holds the DM replies, `sent` every request, `designer` the campaign designer's."""
    script: list[str] = []
    sent: list[list[dict]] = []
    designer: list[list[dict]] = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        if schema is not None:
            designer.append(messages)
            reply = json.dumps(GEN)
        else:
            sent.append(messages)
            reply = script.pop(0)
        for i in range(0, len(reply), 11):
            yield reply[i:i + 11]

    async def chat(settings, messages, temperature=None, schema=None):
        return '{"tags": []}'

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    return script, sent, designer


def events(resp) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return [json.loads(line) for line in resp.text.splitlines() if line.strip()]


def start(client, chapter=1, **kw) -> dict:
    evs = events(client.post("/api/campaigns/from-library", json={"book": BOOK, "chapter": chapter, "level": 3, **kw}))
    assert evs[-1]["type"] == "done", evs
    return next(e["campaign"] for e in evs if e["type"] == "campaign")


def play(client, cid, text="I look around"):
    return events(client.post(f"/api/campaigns/{cid}/turn", json={"text": text}))


def last_user(request: list[dict]) -> str:
    return next(m["content"] for m in reversed(request) if m["role"] == "user")


def set_scene(cid, location, present=""):
    db.add_snapshot("atlases", cid, 0, f"Scene: {location}\nDescription: Dim.\nPresent: {present}\nExits: none")


# --- starting ------------------------------------------------------------------------------------------

def test_library_campaign_lists_the_adventures_without_text(client):
    out = client.get("/api/library/adventures").json()
    assert out["lookup_allowed"] is True
    (adv,) = out["adventures"]
    assert adv["path"] == BOOK and adv["title"] and (adv["level_min"], adv["level_max"]) == (2, 4)
    assert [(c["chapter"], c["start_page"], c["end_page"]) for c in adv["chapters"]] == [(1, 1, 3), (2, 4, 7), (3, 8, 9)]
    assert [(c["level_min"], c["level_max"]) for c in adv["chapters"]] == [(2, 4), (3, 3), (2, 4)]  # no level of its own: the book's
    assert "Brenna" not in json.dumps(out) and "eel" not in json.dumps(out)


def test_library_campaign_records_the_adventure_and_chapter(client, dm):
    campaign = start(client, name="My Debt")
    assert campaign["name"] == "My Debt" and campaign["template_id"] == "library"
    adv = campaign["adventure"]
    assert (adv["book"], adv["chapter"], adv["finished_adventures"]) == (BOOK, 1, [])
    assert adv["chapter_title"].startswith("Chapter One") and adv["title"]
    assert campaign["journal"] == ""                      # starting at chapter 1: no catch-up note
    status = client.get(f"/api/campaigns/{campaign['id']}/adventure").json()
    assert (status["active"], status["chapter"], status["chapters"], status["available"]) == (True, 1, 3, True)
    assert status["used"] == []


def test_library_campaign_opening_gets_chapter_one_passages_only(client, dm):
    _, _, designer = dm
    start(client)
    prompt = "\n".join(m["content"] for m in designer[0])
    assert "Brenna Holt sells smoked eel" in prompt and "fish market" in prompt
    for other in ("tide cellar", "Warden Idris Vane", "lamp room", "Light Rekindled"):
        assert other not in prompt


def test_library_campaign_starting_later_adds_an_editable_catch_up_note(client, dm):
    _, _, designer = dm
    campaign = start(client, chapter=2)
    assert campaign["adventure"]["chapter"] == 2
    assert "chapter 2" in campaign["journal"] and "Chapter One: The Harbour Gate" in campaign["journal"]
    assert "Chapter Three" not in campaign["journal"]
    prompt = "\n".join(m["content"] for m in designer[0])
    assert "tide cellar" in prompt and "smoked eel" not in prompt
    # the player edits it on the Campaign tab: the note is the pinned notes
    assert client.patch(f"/api/campaigns/{campaign['id']}", json={"journal": "Mine."}).json()["journal"] == "Mine."
    assert client.get(f"/api/campaigns/{campaign['id']}").json()["adventure"]["chapter"] == 2


def test_library_campaign_refuses_an_unknown_book_or_chapter(client, dm):
    assert client.post("/api/campaigns/from-library", json={"book": "campaigns/none.pdf"}).status_code == 400
    assert client.post("/api/campaigns/from-library", json={"book": BOOK, "chapter": 9}).status_code == 400


# --- a DM turn ----------------------------------------------------------------------------------------------

def test_library_campaign_turn_gets_the_current_chapter_area_and_npc_passages(client, dm):
    script, sent, _ = dm
    c = start(client, chapter=2)
    set_scene(c["id"], "The tide cellar", "Warden Idris Vane (by the stair)")
    script.append("Black water laps at your boots. What do you do?")
    play(client, c["id"], "I wade toward the brass compass")
    request = sent[0]
    text = last_user(request)
    assert "Library adventure" in text and "chapter 2 of 3" in text
    assert "brass compass" in text and "Idris Vane" in text           # the area and the NPC, from chapter 2
    for other in ("smoked eel", "fish market", "great lens", "lamp room"):
        assert other not in text                                      # nothing from chapters 1 or 3
    assert text.count("[page ") <= campaign_library.TURN_PASSAGES
    assert prompts.tokens(text) <= lk.MAX_TOKENS + 400                # bounded: never the whole book
    # the stable system prompt carries the rules, never book text
    assert "Library adventure" in request[0]["content"] and "brass compass" not in request[0]["content"]


def test_library_campaign_passages_are_per_turn_and_the_stable_prefix_holds(client, dm):
    script, sent, _ = dm
    c = start(client, chapter=2)
    set_scene(c["id"], "The tide cellar", "")
    script += ["Cold water.", "A boathook gleams."]
    play(client, c["id"], "I wade toward the brass compass")
    play(client, c["id"], "I look for Warden Idris Vane")
    first, second = sent
    assert first[0] == second[0]                                      # same system prompt, passages or not
    assert "[page " in last_user(second)
    assert sum("[page " in m["content"] for m in second[1:]) == 1     # only the newest message carries them


def test_library_campaign_records_the_sections_used_without_text(client, dm):
    script, _, _ = dm
    c = start(client, chapter=2)
    set_scene(c["id"], "The tide cellar", "")
    script.append("Cold water.")
    play(client, c["id"], "I wade toward the brass compass")
    status = client.get(f"/api/campaigns/{c['id']}/adventure").json()
    assert status["used"] and all(set(u) == {"chapter", "title", "page"} for u in status["used"])
    assert {u["page"] for u in status["used"]} <= {4, 5, 6, 7} and status["used"][0]["chapter"] == 2
    assert "compass" not in json.dumps(status)


# --- chapter progress ------------------------------------------------------------------------------------------

def test_library_campaign_chapter_tag_advances_and_an_invalid_one_is_refused(client, dm):
    script, sent, _ = dm
    c = start(client)
    script.append("The gate closes behind you. [[chapter 9]]")
    play(client, c["id"])
    adv = client.get(f"/api/campaigns/{c['id']}").json()["adventure"]
    assert adv["chapter"] == 1 and "chapters 1 to 3" in adv["note"]
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    assert msgs[-1]["data"]["adventure_notes"][0]["ok"] is False
    script.append("You climb down the Drowned Stair. [[chapter 2]]")
    play(client, c["id"], "I go down the stair")
    assert "ignored [[chapter 9]]" in sent[1][-1]["content"]          # the DM reads the refusal next turn
    adv = client.get(f"/api/campaigns/{c['id']}/adventure").json()
    assert (adv["chapter"], adv["note"]) == (2, "") and adv["chapter_title"].startswith("Chapter Two")
    script.append("Later. [[chapter 2]] [[chapter Nowhere]]")
    play(client, c["id"], "I wait")
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["chapter"] == 2


def test_library_campaign_rewind_restores_the_previous_chapter(client, dm):
    script, _, _ = dm
    c = start(client)
    script.append("You descend. [[chapter 2]]")
    play(client, c["id"], "I go down")
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["chapter"] == 2
    assert client.delete(f"/api/campaigns/{c['id']}/messages/{msgs[-1]['id']}").status_code == 200
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["chapter"] == 1


def test_library_campaign_regenerate_restores_the_chapter_too(client, dm):
    script, _, _ = dm
    c = start(client)
    script += ["You descend. [[chapter 2]]", "You stay put."]
    play(client, c["id"], "I go down")
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["chapter"] == 2
    events(client.post(f"/api/campaigns/{c['id']}/regenerate"))
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["chapter"] == 1


# --- fallbacks ------------------------------------------------------------------------------------------------------

def test_library_campaign_off_machine_model_gets_no_passages(client, dm):
    script, sent, _ = dm
    c = start(client, chapter=2)
    set_scene(c["id"], "The tide cellar", "")
    db.update_settings({"ollama_url": "http://192.168.1.20:11434"})
    script.append("Cold water.")
    play(client, c["id"], "I wade toward the brass compass")
    text = last_user(sent[0])
    assert "[page " not in text and "brass compass" not in text.replace("I wade toward the brass compass", "")
    assert "Library lookup is off" in text and "campaign notes" in text
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["lookup_allowed"] is False
    # and a new library campaign can't be designed from passages the model would receive
    assert client.post("/api/campaigns/from-library", json={"book": BOOK}).status_code == 400


def test_library_campaign_book_removed_falls_back_to_the_campaign_notes(client, dm, root):
    script, sent, _ = dm
    c = start(client, chapter=2)
    (root / "campaigns" / "lighthouse.pdf").unlink()
    library.index_library(root)
    assert lk.books("adventure") == []
    script.append("Cold water.")
    play(client, c["id"], "I look at the tide cellar")
    text = last_user(sent[0])
    assert "no longer in the library index" in text and "[page " not in text
    status = client.get(f"/api/campaigns/{c['id']}/adventure").json()
    assert status["active"] and status["available"] is False and status["title"]
    assert client.get("/api/library/adventures").json()["adventures"] == []


def test_library_campaign_no_library_behaves_as_before(client, dm):
    script, sent, _ = dm
    c = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()
    assert c["adventure"] is None
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json() == {"active": False}
    script.append("Dusk settles. What do you do?")
    play(client, c["id"], "I look around")
    assert "Library adventure" not in json.dumps(sent[0]) and "[page " not in json.dumps(sent[0])
    assert last_user(sent[0]).endswith("I look around")
    assert campaign_library.turn_block(db.get_campaign(c["id"]), []) is None
    assert campaign_library.apply_chapter_tags(c["id"], "[[chapter 2]]", 1) == []
    assert engine.rewind(c["id"], 1) == 2                             # unaffected
