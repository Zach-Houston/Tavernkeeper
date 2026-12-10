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
    out = events(client.post(f"/api/campaigns/{cid}/turn", json={"text": text}))
    client.get(f"/api/campaigns/{cid}/settled")      # the turn's background notebook update is done
    return out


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
    assert [(c["level_min"], c["level_max"]) for c in adv["chapters"]] == [(2, 4), (3, 3), (4, 4)]  # chapter 1 is front matter (the book's), chapter 3 has no level of its own: estimated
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
    assert "chapter 2" in campaign["journal"]
    assert "Harbour Gate" not in campaign["journal"] and "Chapter Three" not in campaign["journal"]   # no book text in the pinned notes
    assert "Harbour Gate" not in db.get_campaign(campaign["id"])["journal"]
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


# --- review fixes: front matter, tags, guard, windowing ---------------------------------------------------------

FRONT = "campaigns/frontmatter.pdf"


def add_front_matter_book(root):
    pages = [para(f"Page {i}. The marsh road crosses the reed beds near the toll house.") for i in range(1, 11)]
    pages[3] = para("Chapter One: The Toll House. Rowan Pike taxes every cart.")
    pages[6] = para("Chapter Two: The Reed Maze. Marsh lights lead travellers astray.")
    (root / "campaigns" / "frontmatter.pdf").write_bytes(make_pdf(pages, [
        ("Cover", 0), ("Credits", 1), ("Contents", 2), ("Chapter 1: The Toll House", 3),
        ("Chapter 2: The Reed Maze", 6), ("Appendix A: Monsters", 9)]))
    library.index_library(root)


def test_library_campaign_defaults_to_the_first_real_chapter_not_the_cover(client, dm, root):
    add_front_matter_book(root)
    out = {a["path"]: a for a in client.get("/api/library/adventures").json()["adventures"]}
    adv = out[FRONT]
    assert adv["first_chapter"] == 4
    assert [c["matter"] for c in adv["chapters"]] == ["front", "front", "front", None, None, "back"]
    evs = events(client.post("/api/campaigns/from-library", json={"book": FRONT, "level": 3}))   # no chapter given
    campaign = next(e["campaign"] for e in evs if e["type"] == "campaign")
    assert campaign["adventure"]["chapter"] == 4 and campaign["adventure"]["chapter_title"].startswith("Chapter 1")
    assert campaign["journal"] == ""                       # the first real chapter: nothing to catch up on
    status = client.get(f"/api/campaigns/{campaign['id']}/adventure").json()
    assert status["chapters"] == 2


def test_library_campaign_dm_outline_labels_numbers_and_refuses_matter(client, dm, root):
    script, sent, _ = dm
    add_front_matter_book(root)
    evs = events(client.post("/api/campaigns/from-library", json={"book": FRONT, "level": 3}))
    c = next(e["campaign"] for e in evs if e["type"] == "campaign")
    script.append("The toll house looms. [[chapter 2]]")       # the book's "Chapter 2" is [5]; [2] is the credits
    play(client, c["id"])
    text = last_user(sent[0])
    assert "[4] Chapter 1: The Toll House; [5] Chapter 2: The Reed Maze" in text
    assert "Cover" not in text and "Credits" not in text and "Appendix" not in text
    assert "number in brackets" in text and "square brackets" in sent[0][0]["content"]
    adv = client.get(f"/api/campaigns/{c['id']}/adventure").json()
    assert adv["chapter"] == 4 and "chapters 4 to 5" in adv["note"]      # refused like an invalid number
    script.append("The reeds close in. [[chapter 5]]")
    play(client, c["id"], "I go on")
    assert "ignored [[chapter 2]]" in sent[1][-1]["content"]
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["chapter"] == 5


def test_library_campaign_book_without_chapters_is_one_chapter(client, dm, root):
    script, sent, _ = dm
    (root / "campaigns" / "plain.pdf").write_bytes(make_pdf([para("The mill by the weir. Old Hob grinds the grain.")] * 3))
    library.index_library(root)
    adv = next(a for a in client.get("/api/library/adventures").json()["adventures"] if a["path"] == "campaigns/plain.pdf")
    assert [(c["chapter"], c["start_page"], c["end_page"]) for c in adv["chapters"]] == [(1, 1, 3)]
    evs = events(client.post("/api/campaigns/from-library", json={"book": "campaigns/plain.pdf", "level": 2}))
    c = next(e["campaign"] for e in evs if e["type"] == "campaign")
    script.append("The wheel creaks.")
    set_scene(c["id"], "The mill by the weir", "")
    play(client, c["id"], "I look at the mill")
    text = last_user(sent[0])
    assert "no longer in the library index" not in text and "[page " in text
    status = client.get(f"/api/campaigns/{c['id']}/adventure").json()
    assert status["available"] is True and status["chapters"] == 1


def test_library_campaign_catch_up_titles_reach_only_the_guarded_turn_block(client, dm):
    script, sent, _ = dm
    c = start(client, chapter=2)
    assert "Harbour Gate" not in db.get_campaign(c["id"])["journal"]
    script.append("Cold water.")
    play(client, c["id"], "I look around")
    assert "already dealt with: Chapter One: The Harbour Gate" in last_user(sent[0])
    assert "Harbour Gate" not in sent[0][0]["content"]                  # nothing from the book in the stable prompt


def test_library_campaign_book_title_stays_out_of_the_stable_prompt_when_lookup_is_off(client, dm):
    c = start(client)
    campaign = db.get_campaign(c["id"])
    title = campaign["adventure"]["title"]
    assert f'"{title}"' in prompts.system_prompt(campaign)
    db.update_settings({"ollama_url": "http://192.168.1.20:11434"})
    stable = prompts.system_prompt(db.get_campaign(c["id"]))
    assert title not in stable and "## Library adventure" in stable


def test_library_campaign_chapter_tag_edge_cases_never_break_the_turn(client, dm):
    script, _, _ = dm
    c = start(client)
    # a Unicode digit is not a chapter number, and a title after the number is fine
    assert campaign_library.apply_chapter_tags(c["id"], "[[chapter \u00b2]] [[chapter \u0663]]", 1)[0]["ok"] is False
    assert lk._chapter([{"idx": 2, "title": "x"}], "\u00b2") is None and lk._chapter([{"idx": 2, "title": "x"}], "#2")
    msg = db.add_message(c["id"], "dm", "x", {})
    notes = campaign_library.apply_chapter_tags(c["id"], "[[chapter 3: The Light Rekindled]]", msg["id"])
    assert notes[0]["ok"] is True and db.get_campaign(c["id"])["adventure"]["chapter"] == 3
    notes = campaign_library.apply_chapter_tags(c["id"], "[[chapter " + "9" * 5000 + "]]", msg["id"])
    assert notes[0]["ok"] is False


def test_library_campaign_a_failing_chapter_tag_does_not_skip_the_map_tags(client, dm, monkeypatch):
    script, _, _ = dm
    c = start(client)
    seen = []

    def boom(*a, **k):
        raise ValueError("bad tag")

    monkeypatch.setattr(campaign_library, "apply_chapter_tags", boom)
    monkeypatch.setattr(engine, "_apply_map_tags", lambda cid, text, mid: seen.append(text) or None)
    script.append("Mist. [[chapter \u00b2]] [[map new 6x6]]")
    evs = play(client, c["id"])
    assert seen and evs[-1]["type"] == "done" and not any(e["type"] == "error" for e in evs)


def test_library_chapter_tags_are_not_story_text():
    from app import state
    assert state.strip_tags("Mist rolls in. [[chapter 2]] More. [[ Chapter 3: The Light ]]") == "Mist rolls in.  More. "


def test_library_campaign_turn_block_uses_the_settings_it_is_given(client, dm):
    c = start(client, chapter=2)
    campaign = db.get_campaign(c["id"])
    off = {**db.get_settings(), "ollama_url": "http://10.0.0.9:11434"}
    assert db.get_settings()["ollama_url"].startswith("http://localhost") or "127.0.0.1" in db.get_settings()["ollama_url"]
    assert campaign_library.turn_block(campaign, [], off)["state"] == "off"      # not the stored (local) settings
    assert campaign_library.turn_block(campaign, [], db.get_settings())["state"] == "ok"


def test_library_campaign_request_passes_one_settings_dict_through(client, dm, monkeypatch):
    import asyncio
    c = start(client, chapter=2)
    campaign = db.get_campaign(c["id"])
    got = []
    real = campaign_library.turn_block
    monkeypatch.setattr(campaign_library, "turn_block", lambda camp, hist, settings=None: got.append(settings) or real(camp, hist, settings))
    mine = db.get_settings()
    db.add_message(c["id"], "player", "hello", {})
    asyncio.run(engine.prepare_request_async(campaign, db.list_messages(c["id"]), 8192, mine))
    assert got and got[0] is mine


def test_library_campaign_generate_reports_a_book_that_vanished_as_an_error_event(client, dm, monkeypatch):
    real = campaign_library.adventure_or_error
    calls = {"n": 0}

    def vanishing(path, chapter=None, level=None):
        calls["n"] += 1
        if calls["n"] > 1:
            raise ValueError("That adventure isn't in your library index (any more). Index the library in Settings.")
        return real(path, chapter, level)

    monkeypatch.setattr(campaign_library, "adventure_or_error", vanishing)
    evs = events(client.post("/api/campaigns/from-library", json={"book": BOOK, "level": 3}))
    assert evs[0]["type"] == "error" and "any more" in evs[0]["error"] and evs[-1]["type"] == "done"


def test_library_campaign_the_invalid_chapter_note_shows_for_one_turn(client, dm):
    script, _, _ = dm
    c = start(client)
    script += ["The gate closes. [[chapter 9]]", "You wait."]
    play(client, c["id"])
    assert "chapters 1 to 3" in client.get(f"/api/campaigns/{c['id']}/adventure").json()["note"]
    play(client, c["id"], "I wait")
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["note"] == ""


def test_library_campaign_history_window_is_the_same_for_every_request(client, dm):
    """The adventure block's real size doesn't move the window: a fixed allowance does, so the DM's request,
    the keeper's continuation and the budget all keep and fold the same messages."""
    c = start(client)
    campaign = db.get_campaign(c["id"])
    for i in range(30):
        db.add_message(c["id"], "player" if i % 2 == 0 else "dm", f"Message {i}. " + "word " * 120, {})
    history = db.list_messages(c["id"])
    num_ctx = 7000
    small = prompts.build_request(campaign, history, num_ctx, None, adventure="")
    big = prompts.build_request(campaign, history, num_ctx, None, adventure="Library block. " + "passage " * 1200)
    assert small["report"]["older_messages"] == big["report"]["older_messages"] > 0
    cont = prompts.continuation(campaign, history, num_ctx, None, "task")
    assert len(cont) == len(small["messages"])        # the keeper's task replaces the "[Continue.]" nudge
    plain = {**campaign, "adventure": None}
    assert prompts.history_budget(plain, num_ctx, history) - prompts.history_budget(campaign, num_ctx, history) \
        >= prompts.ADVENTURE_ALLOWANCE_TOKENS


# --- final review fixes -------------------------------------------------------------------------------------------

def test_library_status_counts_only_playable_chapters(client, dm, root):
    add_front_matter_book(root)
    books = {b["path"]: b for b in library.status()["books"]}
    assert books[FRONT]["chapters"] == 2          # not the cover, credits, contents and appendix


def test_library_bridge_turn_survives_a_locked_index(client, dm, root, monkeypatch):
    import sqlite3
    from app import adventure_chain

    hit = []

    def locked(*a, **k):
        hit.append(1)
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(lk, "chapter_start", locked)
    monkeypatch.setattr(lk, "library_allowed", lambda settings=None: True)
    campaign = {"adventure": {"book": BOOK, "bridge": {"book": BOOK, "chapter": 2, "title": "The Drowned Stair"}}}
    out = adventure_chain.extend_block(None, campaign, [], None)
    assert hit                                      # the lookup ran and raised
    assert out is None or isinstance(out, dict)    # no passages, no exception
    if out:
        assert "[page " not in out["text"]


def test_library_schema_is_migrated_once_per_process_and_again_after_a_reset(client, dm, root, monkeypatch):
    calls = []
    real = library._migrate
    monkeypatch.setattr(library, "_migrate", lambda conn: (calls.append(1), real(conn))[1])
    library._migrated.clear()
    for _ in range(3):
        with library._connect():
            pass
    assert len(calls) == 1
    library.reset_index()
    with library._connect():
        pass
    assert len(calls) == 2                          # a new index file is migrated again
    index = library.index_path()
    with library._connect():
        pass
    index.unlink()                                  # a file replaced behind our back
    with library._connect():
        pass
    assert len(calls) == 3
