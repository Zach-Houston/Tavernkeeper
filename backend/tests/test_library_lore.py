"""Setting-book lore for places: a covered place pulls a short passage into the newest message only.

The setting book is a tiny original PDF written by this file (invented places); no real book is ever used,
and the model is a script.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app import campaign_library, db, library, library_lookup as lk, main, ollama, prompts, setting_lore
from tests.test_library_campaign import adventure_pdf

from tests.test_library_index import make_pdf

FILLER = "Gulls wheel over the cold water and the nets hang drying along the stone quay. "


def para(*sentences: str) -> list[str]:
    words = (" ".join(sentences) + " " + FILLER * 3).split()
    return [" ".join(words[i:i + 12]) for i in range(0, len(words), 12)]


def setting_pdf() -> bytes:
    pages = [
        para("The coast is wide. Many travellers say the sea is cold."),                                   # 1
        para("Chapter One: Saltreach Fen. Saltreach Fen is a drowned bog where heron kings keep a court of reeds."),  # 2
        para("Merchants of the south rarely cross Vorlake and its pelican wardens, who weigh every coin."),  # 3
        para("The ferrymen of Vorlake sing at dusk, and Vorlake pelicans never leave their roost."),       # 4
        para("It is said that Vorlake has no winter, and the Forest road bends past the old Forest gate."),  # 5
        para("Many roads cross the Forest, and a Tavern stands at every Forest crossing in the old Forest."),  # 6
        para("A Tavern keeper in the Tavern remembers the Forest. Dunmere has a single bell."),             # 7
        para("The Tavern trade is old. Dunmere lies north."),                                                # 8
    ]
    return make_pdf(pages, [("Chapter One: Saltreach Fen", 1), ("Chapter Two: The Coast Road", 4)])


PAGES_MARKERS = {"fen": "heron kings", "vorlake": "pelican"}


@pytest.fixture
def root(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "settings").mkdir(parents=True)
    (root / "settings" / "coast.pdf").write_bytes(setting_pdf())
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
    script: list[str] = []
    sent: list[list[dict]] = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        sent.append(messages)
        reply = script.pop(0)
        for i in range(0, len(reply), 11):
            yield reply[i:i + 11]

    async def chat(settings, messages, temperature=None, schema=None):
        return '{"tags": []}'

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    return script, sent


def play(client, cid, text):
    resp = client.post(f"/api/campaigns/{cid}/turn", json={"text": text})
    assert resp.status_code == 200, resp.text
    client.get(f"/api/campaigns/{cid}/settled")      # the turn's background notebook update is done
    return resp


def last_user(request):
    return next(m["content"] for m in reversed(request) if m["role"] == "user")


def new_campaign(client, **patch):
    c = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()
    if patch:
        c = client.patch(f"/api/campaigns/{c['id']}", json=patch).json()
    return c


def set_scene(cid, location):
    db.add_snapshot("atlases", cid, 0, f"Scene: {location}\nDescription: Dim.\nPresent: \nExits: none")


def lore_of(text):
    return text.split("## Setting lore (this turn)", 1)[1] if "## Setting lore" in text else ""


# --- what counts as covered ----------------------------------------------------------------------------------

def test_library_lore_chapter_title_place_in_the_message_pulls_a_capped_passage(client, dm):
    script, sent = dm
    c = new_campaign(client)
    script.append("Reeds hiss. What do you do?")
    play(client, c["id"], "We wade into Saltreach Fen at dawn")
    text = last_user(sent[0])
    assert "Setting lore (this turn)" in text and "heron kings" in text
    assert "never read" in text and "win over the books" in text
    assert text.count("[Saltreach Fen") == 1
    assert prompts.tokens(lore_of(text)) <= setting_lore.LORE_TOKENS + 120


def test_library_lore_place_on_several_pages_is_covered(client, dm):
    script, sent = dm
    c = new_campaign(client)
    set_scene(c["id"], "Vorlake, the east shore")
    script.append("Pelicans watch.")
    play(client, c["id"], "I look around")
    assert "pelican" in lore_of(last_user(sent[0]))


def test_library_lore_generic_words_and_uncovered_names_pull_nothing(client, dm):
    script, sent = dm
    c = new_campaign(client)
    set_scene(c["id"], "The Tavern, common room")
    script.append("Quiet.")
    play(client, c["id"], "Forest Road: I go to the Tavern near the Forest, and then to Dunmere and Zandria.")
    text = last_user(sent[0])
    assert "Setting lore" not in text and "[page " not in text
    assert text.endswith("Zandria.")                                  # the player's own words are untouched


def test_library_lore_name_rules_are_strict(root):
    lk_names = setting_lore._names_in("Then Saltreach Fen and the Tavern at Forest Road, Dunmere. i see Vorlake")
    assert "Saltreach Fen" in lk_names and "Vorlake" in lk_names and "Dunmere" in lk_names
    assert not any(n.lower() in {"tavern", "forest road", "then"} for n in lk_names)
    assert not setting_lore._is_proper("the tavern") and not setting_lore._is_proper("Forest")
    assert not setting_lore._is_proper("One Two Three Four Five")


def test_library_lore_caps_hold_with_many_places(client, dm):
    script, sent = dm
    c = new_campaign(client)
    set_scene(c["id"], "Vorlake")
    script.append("Mist.")
    play(client, c["id"], "I ask about Saltreach Fen, Vorlake and also Saltreach Fen again, Dunmere, Zandria")
    text = last_user(sent[0])
    assert text.count("[Saltreach Fen") + text.count("[Vorlake") <= setting_lore.MAX_LORE
    block = lk_block(c["id"])
    assert len(block["lore"]) <= setting_lore.MAX_LORE
    assert prompts.tokens(block["text"]) <= setting_lore.LORE_TOKENS + 150


def lk_block(cid, **kw):
    from app import campaign_library
    return campaign_library.turn_block(db.get_campaign(cid), db.list_messages(cid), **kw)


def test_library_lore_only_the_newest_message_carries_it_and_nothing_is_stored(client, dm):
    script, sent = dm
    c = new_campaign(client)
    script += ["Reeds hiss.", "Heron cries."]
    play(client, c["id"], "We wade into Saltreach Fen")
    play(client, c["id"], "I keep going through Saltreach Fen")
    second = sent[1]
    assert sum("heron kings" in m["content"] for m in second) == 1    # only the newest message
    assert "heron kings" in second[-1]["content"]
    assert "heron kings" not in sent[0][0]["content"]
    stored = json.dumps(db.list_messages(c["id"]))
    for needle in ("heron kings", "pelican", "Setting lore", "Stay consistent"):
        assert needle not in stored
    assert "heron kings" not in json.dumps(db.get_campaign(c["id"]))


def test_library_lore_stable_system_prompt_is_identical_across_turns(client, dm):
    script, sent = dm
    c = new_campaign(client)
    set_scene(c["id"], "Vorlake")
    script += ["One.", "Two.", "Three."]
    play(client, c["id"], "I look around")
    play(client, c["id"], "We wade into Saltreach Fen")
    play(client, c["id"], "I wait")
    assert sent[0][0] == sent[1][0] == sent[2][0]
    assert "pelican" not in sent[0][0]["content"] and "heron kings" not in sent[1][0]["content"]


def test_library_lore_works_beside_a_library_adventure(root, client, dm):
    (root / "campaigns").mkdir()
    (root / "campaigns" / "lighthouse.pdf").write_bytes(adventure_pdf())
    library.index_library(root)
    script, sent = dm
    c = db.get_campaign(new_campaign(client)["id"])
    adv = {"book": "campaigns/lighthouse.pdf", "title": "Lighthouse", "chapter": 2, "chapter_title": "Chapter Two",
           "finished_adventures": [], "used": [], "note": ""}
    db.add_snapshot("adventures", c["id"], 0, json.dumps(adv))
    script.append("Cold water.")
    play(client, c["id"], "I wade toward the brass compass in Saltreach Fen")
    text = last_user(sent[0])
    assert "Library adventure" in text and "brass compass" in text and "heron kings" in text
    status = client.get(f"/api/campaigns/{c['id']}/adventure").json()
    assert status["active"] and status["lore"] and status["used"]


def test_library_lore_skips_a_place_the_adventure_passages_already_cover(root):
    campaign = {"id": 1, "atlas": "", "setting": "", "layout": None, "character": {}}
    history = [{"role": "player", "content": "We cross Saltreach Fen", "data": {}}]
    assert setting_lore.lore_block(campaign, history) is not None
    assert setting_lore.lore_block(campaign, history, covered="... guarded by saltreach fen herons ...") is None


# --- nothing leaks / nothing without the library ----------------------------------------------------------------

def test_library_lore_off_machine_model_gets_nothing(client, dm):
    script, sent = dm
    c = new_campaign(client)
    db.update_settings({"ollama_url": "http://192.168.1.20:11434"})
    script.append("Reeds.")
    play(client, c["id"], "We wade into Saltreach Fen")
    text = last_user(sent[0])
    assert "heron kings" not in text and "Setting lore" not in text
    assert "heron" not in json.dumps(sent[0])
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json() == {"active": False}


def test_library_lore_no_library_or_no_setting_book_changes_nothing(tmp_path, monkeypatch):
    db.init(tmp_path / "app.sqlite3")
    campaign = {"id": 1, "atlas": "", "setting": "Saltreach Fen", "layout": None, "character": {}}
    history = [{"role": "player", "content": "We cross Saltreach Fen", "data": {}}]
    assert setting_lore.lore_block(campaign, history) is None          # no index at all
    root = tmp_path / "books"
    (root / "campaigns").mkdir(parents=True)
    (root / "campaigns" / "a.pdf").write_bytes(adventure_pdf())
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    assert setting_lore.lore_block(campaign, history) is None          # an index, but no setting book
    assert setting_lore.add_to(None, campaign, history) is None
    sentinel = {"text": "x", "used": [], "state": "ok"}
    assert setting_lore.add_to(sentinel, campaign, history) is sentinel


def test_library_lore_context_meter_counts_it_under_library_passages(client, dm):
    c = new_campaign(client)
    set_scene(c["id"], "Vorlake")
    before = client.get(f"/api/campaigns/{c['id']}/context").json()
    parts = {p["label"]: p["tokens"] for p in before["parts"]} if "parts" in before else {}
    assert parts.get("Library passages (this turn)", 0) > 0
    assert "pelican" not in json.dumps(before)


def test_library_lore_status_lists_titles_and_pages_never_text(client, dm):
    script, sent = dm
    c = new_campaign(client)
    set_scene(c["id"], "Saltreach Fen")
    assert "lore" not in client.get(f"/api/campaigns/{c['id']}/adventure").json()    # nothing recorded before a turn
    script.append("Reeds hiss.")
    play(client, c["id"], "I look around")
    out = client.get(f"/api/campaigns/{c['id']}/adventure").json()
    assert out["active"] is False and out["lore"]
    assert all(set(u) == {"book", "title", "page"} for u in out["lore"])
    assert "heron" not in json.dumps(out)


# --- review fixes: rules words, candidate order, what counts as covered, what the Campaign tab shows ------------------

def realm_book(tmp_path):
    """A setting book whose chapters are named like rules words (History, Religion, Magic) and three real places."""
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "settings").mkdir(parents=True)
    pages = [para("The realm is old."), para("History. Long ago the kings of the coast fell."),
             para("Religion. The gods of the tide are many."), para("Magic is rare and feared."),
             para("Saltreach Fen is a drowned bog."), para("Vorlake is a lake of pelicans."),
             para("Brindlemarch is a market town of bells.")]
    pages += [para(f"Travellers say the bells of Brindlemarch ring at noon, and Vorlake is far ({i}).") for i in range(3)]
    (root / "settings" / "realm.pdf").write_bytes(make_pdf(pages, [("History", 1), ("Religion", 2), ("Magic", 3), ("Saltreach Fen", 4),
                                                                     ("Vorlake", 5), ("Brindlemarch", 6)]))
    db.update_settings({"library_path": str(root), "auto_checks": False})
    library.index_library(root)
    return root


def bare(setting="", **extra):
    return {"id": 1, "atlas": "", "setting": setting, "layout": None, "character": {}, **extra}


def said(text):
    return [{"role": "player", "content": text, "data": {}}]


def test_library_lore_rules_words_that_title_a_chapter_pull_no_lore(tmp_path):
    realm_book(tmp_path)
    try:
        for msg in ("I make a History check on the statue", "Religion check: what do I know about this altar?",
                    "Magic Missile at the goblin", "Could you look at the Magic of the place? Let's go on",
                    "I roll Arcana and then Nature, and ask about the Gods and Factions"):
            assert setting_lore.lore_block(bare(), said(msg)) is None, msg
        # a place on the scene is trusted: its chapter covers it at once
        set_scene_atlas = bare(atlas="Scene: Vorlake\nDescription: Dim.\nPresent: \nExits: none")
        assert setting_lore.lore_block(set_scene_atlas, said("I look around"))["used"][0]["page"] == 6
    finally:
        library.reset_index()
        db.update_settings({"library_path": ""})


def test_library_lore_the_players_place_outranks_the_setting_text_and_and_does_not_join_names(tmp_path):
    realm_book(tmp_path)
    try:
        campaign = bare("A coastal land between Saltreach Fen and Vorlake.")
        names = setting_lore.candidates(campaign, said("We ride on to Brindlemarch"))
        assert names[0] == "Brindlemarch" and names.index("Saltreach Fen") > 0
        assert "Saltreach Fen and Vorlake" not in names and {"Saltreach Fen", "Vorlake"} <= set(names)
        text = setting_lore.lore_block(campaign, said("We ride on to Brindlemarch"))["text"]
        assert text.split("\n[", 1)[1].startswith("Brindlemarch")     # Brindlemarch first, not the setting text's names
        assert setting_lore.candidates(bare(), said("Could we go? Let's look at it.")) == []
    finally:
        library.reset_index()
        db.update_settings({"library_path": ""})


def test_library_lore_already_covered_means_in_the_adventure_passages_with_whole_words(tmp_path):
    realm_book(tmp_path)
    try:
        campaign, msg = bare(), said("We reach Vorlake at dusk")
        outline_only = {"text": 'Chapters: [3] Vorlake; [4] The Mill', "used": [], "state": "ok", "passages": ""}
        assert setting_lore.add_to(outline_only, campaign, msg)["lore"]               # a chapter title alone doesn't cover it
        in_passage = {**outline_only, "passages": "The ferrymen of Vorlake sing at dusk."}
        assert "lore" not in setting_lore.add_to(in_passage, campaign, msg)           # the passage names it: skipped
        longer = {**outline_only, "passages": "Vorlakes and Vorlakean pelicans."}
        assert setting_lore.add_to(longer, campaign, msg)["lore"]                     # a longer word is not the place
    finally:
        library.reset_index()
        db.update_settings({"library_path": ""})


def test_library_lore_campaign_tab_shows_what_the_dm_got_not_a_fresh_guess(client, dm, monkeypatch):
    script, sent = dm
    c = new_campaign(client)
    set_scene(c["id"], "Vorlake")
    script.append("Pelicans watch.")
    play(client, c["id"], "I look around")
    recorded = client.get(f"/api/campaigns/{c['id']}/adventure").json()["lore"]
    assert recorded and all(set(u) == {"book", "title", "page"} for u in recorded)

    def boom(*a, **k):
        raise AssertionError("the Campaign tab must not recompute the turn block")

    monkeypatch.setattr(campaign_library, "turn_block", boom)
    set_scene(c["id"], "Saltreach Fen")                      # the scene moved on, the DM's last turn did not
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["lore"] == recorded
    monkeypatch.undo()
    script.append("Quiet.")
    play(client, c["id"], "I look around again")             # a turn that gets lore again records the new place
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["lore"] != recorded
    script.append("Nothing.")
    set_scene(c["id"], "The Tavern, common room")
    play(client, c["id"], "I wait")
    assert "lore" not in client.get(f"/api/campaigns/{c['id']}/adventure").json()    # no lore this turn: nothing shown
