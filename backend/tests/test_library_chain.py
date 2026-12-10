"""Chaining library adventures: finishing one, "What's next?" cards, moving on, scaling.

Every book here is a tiny original PDF written by this file (three or four adventures with their own level
ranges, and two small setting books that define two worlds); no real book is ever used, and the model is a
script (nothing here talks to Ollama).
"""

import json

import pytest
from fastapi.testclient import TestClient

from app import adventure_chain as chain, campaign_library, db, engine, library, library_lookup as lk, main, ollama, prompts, state
from tests.test_library_campaign import events, last_user, para, set_scene
from tests.test_library_index import make_pdf


def nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def adventure(title: str, levels: tuple[int, int], chapters: list[tuple[str, str]], places: list[str],
              cover: bool = False) -> bytes:
    """A small adventure: a title page that states the levels, then two pages per chapter that name a place.
    With `cover` the title page is its own (front matter) entry, so chapter 1 can state a range of its own."""
    pages = [para(f"{title}. An adventure for characters of {nth(levels[0])} to {nth(levels[1])} level.")]
    outline = [("Cover", 0)] if cover else []
    for i, (name, own_levels) in enumerate(chapters):
        outline.append((name, 0 if i == 0 and not cover else len(pages)))
        place = places[i % len(places)]
        pages.append(para(f"{name}. {own_levels} The party arrives at {place} as the lamps are lit."))
        pages.append(para(f"Area {i + 1}A. The cellar below {place} hides a rusted key and a sleeping watchman."))
    return make_pdf(pages, outline)


def setting_book(title: str, places: list[str]) -> bytes:
    """A setting book with a chapter per place, and the place named on three pages mid-sentence."""
    pages = []
    outline = []
    for p in places:
        outline.append((p, len(pages)))
        pages.append(para(f"{p}. Travellers say the road to {p} is long and the folk of {p} are proud."))
        pages.append(para(f"The market of {p} sells salt, and the wells of {p} never run dry."))
        pages.append(para(f"Old songs about {p} are sung wherever the wind blows."))
    return make_pdf([para(f"{title}. A gazetteer.")] + pages, [(t, i + 1) for (t, i) in outline])


VALE = ["Brindlemarch", "Oakenfold", "Thistlewick"]
SALT = ["Kelvaran", "Dunmarrow", "Saltreach"]
RIDGE = "campaigns/Ashfall Ridge.pdf"          # the hero's first adventure: levels 2-4, three chapters, in the Vale
CROWN = "campaigns/Hollow Crown Reach.pdf"          # levels 3-8, a cover [1]; chapter [2] is for level 3 only, [3] for levels 5-7
LAMPS = "campaigns/Tide-Lamps of Corvane.pdf"          # levels 3-5, two chapters (a side quest), in the Salt country
TOWER = "campaigns/The Spire of Ash.pdf"          # levels 8-10: never fits a hero of level 3 or 6
SETTING_VALE = "settings/The Vale Gazetteer.pdf"
SETTING_SALT = "settings/The Salt Country Gazetteer.pdf"

GEN = {
    "name": "Chain", "description": "A chain of adventures.", "monsters": ["goblin"], "setting": "A harbour town.",
    "dm_secrets": "A secret.", "notebook": {"time": "Day 1, dusk", "clocks": [], "threads": [], "offscreen": [],
                                            "minds": [{"name": "Brenna Holt", "text": "Attitude: friendly."}],
                                            "foreshadowing": []},
    "opening": "The hero stands at the gate. Ask what they do.",
}


def build_books(root) -> None:
    (root / "campaigns").mkdir(parents=True, exist_ok=True)
    (root / "settings").mkdir(parents=True, exist_ok=True)
    (root / RIDGE).write_bytes(adventure("Ashfall Ridge", (2, 4), [
        ("Chapter One: The Beacon Stair", ""), ("Chapter Two: The Kettle Mill", "Suitable for 3rd-level characters."),
        ("Chapter Three: The Last Ember", "")], VALE))
    (root / CROWN).write_bytes(adventure("Hollow Crown Reach", (3, 8), [
        ("Chapter One: The Border Post", "Suitable for 3rd-level characters."),
        ("Chapter Two: The Thaw Road", "Suitable for 5th to 7th level characters."),
        ("Chapter Three: The Headless Seal", "Suitable for 6th to 8th level characters.")], VALE, cover=True))
    (root / LAMPS).write_bytes(adventure("Tide-Lamps of Corvane", (3, 5), [
        ("Chapter One: The Lamplighter", ""), ("Chapter Two: The Keeping Night", "")], SALT))
    (root / TOWER).write_bytes(adventure("The Spire of Ash", (8, 10), [
        ("Chapter One: The Spire Gate", ""), ("Chapter Two: The Ash Stair", "")], VALE))
    (root / SETTING_VALE).write_bytes(setting_book("The Vale Gazetteer", VALE))
    (root / SETTING_SALT).write_bytes(setting_book("The Salt Country Gazetteer", SALT))


@pytest.fixture
def root(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    build_books(root)
    db.update_settings({"library_path": str(root), "auto_checks": False})
    library.index_library(root)
    return root


@pytest.fixture
def client(root, monkeypatch):
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        yield c


class Model:
    """A scripted model: DM replies in `script`, every DM request in `sent`, the hooks it is asked for in `hook_calls`."""

    def __init__(self):
        self.script: list[str] = []
        self.sent: list[list[dict]] = []
        self.hook_calls: list[list[dict]] = []
        self.hooks = lambda ids: {i: f"A hook for {i}." for i in ids}


@pytest.fixture
def dm(monkeypatch):
    model = Model()

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        if schema is not None:
            reply = json.dumps(GEN)
        else:
            model.sent.append(messages)
            reply = model.script.pop(0)
        for i in range(0, len(reply), 11):
            yield reply[i:i + 11]

    async def chat(settings, messages, temperature=None, schema=None):
        if schema is chain.HOOK_SCHEMA:
            model.hook_calls.append(messages)
            ids = [part.split('"')[1] for part in messages[1]["content"].split("Card ")[1:]]
            return json.dumps({"hooks": [{"id": i, "hook": h} for i, h in model.hooks(ids).items()]})
        return '{"tags": []}'

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    return model


def start(client, book=RIDGE, chapter=None, level=3) -> dict:
    body = {"book": book, "level": level, **({"chapter": chapter} if chapter else {})}
    evs = events(client.post("/api/campaigns/from-library", json=body))
    assert evs[-1]["type"] == "done", evs
    return next(e["campaign"] for e in evs if e["type"] == "campaign")


def play(client, cid, text="I look around"):
    out = events(client.post(f"/api/campaigns/{cid}/turn", json={"text": text}))
    client.get(f"/api/campaigns/{cid}/settled")      # the turn's background notebook update is done
    return out


def record(cid) -> dict:
    return db.get_campaign(cid)["adventure"]


def to_last_chapter(client, dm, cid):
    dm.script.append("You climb on. [[chapter 3]]")
    play(client, cid, "I climb")
    assert record(cid)["chapter"] == 3


def finish(client, dm, cid, level=None):
    """Play the first adventure's last chapter to its end."""
    to_last_chapter(client, dm, cid)
    if level:
        db.update_campaign(cid, {"character": {**db.get_campaign(cid)["character"], "level": level}})
    dm.script.append("The last ember gutters out. [[adventure end]] The village cheers.")
    return play(client, cid, "I light the beacon")


def offers(client, cid, **body):
    return client.post(f"/api/campaigns/{cid}/adventure/offers", json=body).json()


def card(offer, kind=None, title=None):
    return next(c for c in offer["cards"] if (kind is None or c["kind"] == kind) and (title is None or c["title"] == title))


def choose(client, cid, card_id, **body):
    return client.post(f"/api/campaigns/{cid}/adventure/choose", json={"card": card_id, **body})


def set_level(cid, level):
    db.update_campaign(cid, {"character": {**db.get_campaign(cid)["character"], "level": level}})


# --- the sample books say what the tests need ---------------------------------------------------------------

def test_chain_sample_books_have_the_levels_and_worlds_the_tests_assume(client):
    info = {b["path"]: lk.level_info(b["path"]) for b in lk.books("adventure")}
    assert {p: (i["level_min"], i["level_max"]) for p, i in info.items()} == {
        RIDGE: (2, 4), CROWN: (3, 8), LAMPS: (3, 5), TOWER: (8, 10)}
    assert [(c["level_min"], c["level_max"]) for c in info[CROWN]["chapters"]] == [(3, 8), (3, 3), (5, 7), (6, 8)]
    assert chain.world_of(RIDGE)["title"] == "The Vale Gazetteer" == chain.world_of(CROWN)["title"]
    assert chain.world_of(LAMPS)["title"] == "The Salt Country Gazetteer"


# --- the end tag ---------------------------------------------------------------------------------------------

def test_chain_end_tag_is_not_story_text():
    assert state.strip_tags("The beacon dies. [[adventure end]] Cheers. [[ Adventure  End ]]") == "The beacon dies.  Cheers. "


def test_chain_end_tag_is_refused_before_the_last_chapter_and_the_dm_is_told(client, dm):
    c = start(client)
    dm.script += ["The beacon dies. [[adventure end]]", "You wait."]
    play(client, c["id"])
    adv = record(c["id"])
    assert adv["book"] == RIDGE and adv["finished_adventures"] == [] and not adv.get("offers")
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    note = msgs[-1]["data"]["adventure_notes"][0]
    assert note["ok"] is False and "last chapter" in note["tell"]
    play(client, c["id"], "I wait")
    assert "ignored [[adventure end]]" in dm.sent[1][-1]["content"]          # the DM reads the refusal next turn


def test_chain_end_tag_in_the_last_chapter_records_the_adventure_and_opens_the_offers(client, dm):
    c = start(client)
    finish(client, dm, c["id"])
    adv = record(c["id"])
    assert adv["book"] == "" and not campaign_library.following(adv)             # the road: no adventure is followed
    (fin,) = adv["finished_adventures"]
    assert (fin["book"], fin["title"], fin["level"], fin["chapter"], fin["outcome"]) == (RIDGE, "Ashfall Ridge", 3, 3, "finished")
    assert adv["offers"]["open"] and adv["offers"]["why"] == "ended"
    status = client.get(f"/api/campaigns/{c['id']}/adventure").json()
    assert status["active"] is False and status["offer_open"] and status["finished_adventures"][0]["title"] == "Ashfall Ridge"
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    assert msgs[-1]["data"]["adventure_notes"][0]["ok"] is True
    # the stable prompt no longer carries the adventure's rules
    assert "Library adventure" not in prompts.system_prompt(db.get_campaign(c["id"]))


def test_chain_end_tag_with_the_chapter_tag_in_one_reply_works(client, dm):
    c = start(client, chapter=3)
    dm.script.append("[[chapter 3]] It ends. [[adventure end]]")
    play(client, c["id"])
    assert record(c["id"])["finished_adventures"][0]["book"] == RIDGE


def test_chain_end_tag_without_an_adventure_changes_nothing(client, dm):
    c = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()
    dm.script.append("The tale ends. [[adventure end]]")
    play(client, c["id"])
    assert db.get_campaign(c["id"])["adventure"] is None


# --- the cards --------------------------------------------------------------------------------------------------

def test_chain_offers_are_two_or_three_cards_with_the_road_always_there(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=6)
    o = offers(client, c["id"])
    assert o["open"] and 2 <= len(o["cards"]) <= 3
    assert [x["kind"] for x in o["cards"]][:2] == ["road", "adventure"] or o["cards"][0]["kind"] == "road"
    assert any(x["kind"] == "road" and x["id"] == "road" and not x["jump"] for x in o["cards"])
    assert all(x["world"] in ("same", "jump") for x in o["cards"])


def test_chain_level_fit_and_the_chapter_to_enter_at(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=6)
    o = offers(client, c["id"])
    adventures = [x for x in o["cards"] if x["kind"] == "adventure"]
    assert [x["title"] for x in adventures] == ["Hollow Crown Reach"]            # the spire (8-10) and the lamps (3-5) don't fit level 6
    crown = adventures[0]
    assert crown["chapter"] == 3 and crown["entry"] == 3 and crown["levels"] == "5-7" and crown["chapters"] == 3
    assert crown["jump"] is False and crown["world"] == "same"
    # the road card plus one adventure; the finished adventure is not offered
    assert RIDGE not in [x["book"] for x in o["cards"]]


def test_chain_a_level_that_fits_the_start_of_an_adventure_enters_at_its_first_chapter(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    o = offers(client, c["id"])
    crown = card(o, "adventure", "Hollow Crown Reach")
    assert crown["chapter"] == 2 and crown["entry"] is None                   # the first real chapter (the cover is [1])
    assert [x["title"] for x in o["cards"] if x["kind"] == "adventure"] == ["Hollow Crown Reach", "Tide-Lamps of Corvane"]  # same world first
    assert len(o["cards"]) == 3


def test_chain_when_nothing_fits_only_the_road_shows_with_a_hint(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=14)
    o = offers(client, c["id"])
    assert [x["kind"] for x in o["cards"]] == ["road"] and "Index more adventures" in o["hint"]


def test_chain_no_library_means_only_the_road_card_and_nothing_to_hide_or_break(tmp_path, monkeypatch, dm):
    db.init(tmp_path / "app.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as client:
        c = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()
        assert client.get(f"/api/campaigns/{c['id']}/adventure").json() == {"active": False}
        assert client.get(f"/api/campaigns/{c['id']}/adventure/offers").json()["open"] is False
        o = offers(client, c["id"], request=True)
        assert [x["kind"] for x in o["cards"]] == ["road"] and o["hint"]
        assert client.get("/api/library/adventures").json()["adventures"] == []


def test_chain_whats_next_on_request_midway_and_not_now_dismisses_it(client, dm):
    c = start(client)
    assert offers(client, c["id"])["open"] is False                              # nothing open, none asked for
    o = offers(client, c["id"], request=True)
    assert o["open"] and o["why"] == "request" and RIDGE not in [x["book"] for x in o["cards"]]   # the current one isn't offered
    assert record(c["id"])["book"] == RIDGE                                      # asking switched nothing
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["offer_open"] is True
    assert client.post(f"/api/campaigns/{c['id']}/adventure/offers/dismiss").json() == {"open": False}
    assert client.get(f"/api/campaigns/{c['id']}/adventure/offers").json()["open"] is False
    assert offers(client, c["id"], request=True)["open"] is True                 # and asking again reopens it


def test_chain_leaving_records_the_adventure_as_left_and_opens_the_cards(client, dm):
    c = start(client)
    o = client.post(f"/api/campaigns/{c['id']}/adventure/leave").json()
    assert o["open"] and o["why"] == "left"
    adv = record(c["id"])
    assert adv["book"] == "" and adv["finished_adventures"][0]["outcome"] == "left" and adv["finished_adventures"][0]["chapter"] == 1
    assert RIDGE not in [x["book"] for x in o["cards"]]                          # a left adventure isn't offered again
    assert client.post(f"/api/campaigns/{c['id']}/adventure/leave").status_code == 400   # nothing left to leave


# --- worlds -------------------------------------------------------------------------------------------------------

def test_chain_a_card_in_a_different_world_is_a_jump_and_needs_the_players_ok(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    o = offers(client, c["id"])
    lamps = card(o, "adventure", "Tide-Lamps of Corvane")
    assert lamps["jump"] is True and lamps["world"] == "jump" and lamps["world_title"] == "The Salt Country Gazetteer"
    assert card(o, "adventure", "Hollow Crown Reach")["world"] == "same"
    refused = choose(client, c["id"], lamps["id"])
    assert refused.status_code == 400 and "world jump" in refused.json()["detail"]
    assert record(c["id"])["book"] == "" and record(c["id"])["offers"]["open"]    # nothing switched
    dm.script.append("A lamplighter waits at the quay.")
    evs = events(choose(client, c["id"], lamps["id"], confirm_jump=True))
    assert evs[-1]["type"] == "done"
    adv = record(c["id"])
    assert adv["book"] == LAMPS and adv["world"]["title"] == "The Salt Country Gazetteer"


def test_chain_unknown_world_against_known_is_a_jump_and_both_unknown_is_not(client, dm, root):
    (root / "campaigns" / "Plain Tale.pdf").write_bytes(adventure("Plain Tale", (3, 4), [("Chapter One: Start", "")], ["Mossbank"]))
    library.index_library(root)
    assert chain.world_of("campaigns/Plain Tale.pdf")["id"] is None
    known, unknown = {"id": SETTING_VALE, "title": "V"}, {"id": None, "title": ""}
    assert chain.is_jump(known, unknown) and chain.is_jump(unknown, known) and chain.is_jump(known, {"id": SETTING_SALT})
    assert not chain.is_jump(unknown, unknown) and not chain.is_jump(known, known)
    # a premise campaign (world unknown) is offered the unknown-world adventure as same-world, a known one as a jump
    c = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()
    set_level(c["id"], 3)
    o = offers(client, c["id"], request=True)
    assert card(o, "adventure", "Plain Tale")["world"] == "same"
    assert all(x["world"] == "jump" for x in o["cards"] if x["kind"] == "adventure" and x["title"] != "Plain Tale")


# --- finished adventures are never started again -----------------------------------------------------------------

def test_chain_a_finished_adventure_is_refused_by_the_api_and_left_out_of_offers(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    o = offers(client, c["id"])
    crown = card(o, "adventure", "Hollow Crown Reach")
    dm.script.append("The courier arrives.")
    events(choose(client, c["id"], crown["id"]))
    # forge a stale card for the finished adventure into an open offer: the API still refuses it
    adv = record(c["id"])
    forged = {**crown, "id": "adv:9", "book": RIDGE, "title": "Ashfall Ridge", "chapter": 1, "jump": False}
    campaign_library._save(c["id"], {**adv, "offers": {"id": 9, "open": True, "cards": [forged], "hooked": True}}, 10_000)
    r = choose(client, c["id"], "adv:9")
    assert r.status_code == 400 and "already finished" in r.json()["detail"]
    client.post(f"/api/campaigns/{c['id']}/adventure/offers/dismiss")
    r = client.post(f"/api/campaigns/{c['id']}/adventure/offers", json={"request": True}).json()
    assert RIDGE not in [x["book"] for x in r["cards"]]
    assert choose(client, c["id"], "nope").status_code == 400


def test_chain_choosing_with_nothing_open_is_refused(client, dm):
    c = start(client)
    assert choose(client, c["id"], "road").status_code == 400


# --- the bridge --------------------------------------------------------------------------------------------------------

def test_chain_choosing_a_card_sets_the_adventure_and_the_dm_gets_the_bridge_instruction(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    crown = card(offers(client, c["id"]), "adventure", "Hollow Crown Reach")
    dm.script.append("A courier rides in with a headless seal on her cloak.")
    evs = events(choose(client, c["id"], crown["id"]))
    assert [e["type"] for e in evs][:2] == ["message", "dm_start"] and evs[0]["message"]["role"] == "player"
    assert evs[0]["message"]["data"]["kind"] == "adventure_choice" and "Hollow" not in evs[0]["message"]["content"]   # no book title in the story
    text = last_user(dm.sent[-1])
    assert "Moving on (this turn only)" in text and "Hollow Crown Reach" in text and "own words" in text
    assert "Stay in this campaign's world" in text and "Ashfall Ridge" in text and "Never replay" in text
    assert "[page " in text and "The party arrives at Brindlemarch" in text      # the new adventure's opening passages
    assert "Ashfall" not in dm.sent[-1][0]["content"] and "Hollow" in dm.sent[-1][0]["content"]   # the stable prompt names the adventure in play only
    adv = record(c["id"])
    assert (adv["book"], adv["chapter"], adv["start_chapter"], adv["bridge"]) == (CROWN, 2, 2, None)  # the bridge was written, so it is spent
    assert adv["finished_adventures"][0]["book"] == RIDGE and adv["offers"] is None
    # the bridge instruction is for that one reply only
    dm.script.append("You ride out.")
    play(client, c["id"], "I ride out")
    assert "Moving on" not in last_user(dm.sent[-1])


def test_chain_the_bridge_block_is_per_turn_and_the_stable_prefix_holds(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    crown = card(offers(client, c["id"]), "adventure", "Hollow Crown Reach")
    dm.script += ["Bridge.", "Next."]
    events(choose(client, c["id"], crown["id"]))
    play(client, c["id"], "I ride out")
    a, b = dm.sent[-2:]
    assert a[0] == b[0]                                                         # same system prompt before and after the bridge turn
    assert sum("Moving on" in m["content"] for m in a[1:]) == 1                  # only the newest message carried it
    assert not any("Moving on" in m["content"] for m in b)


def test_chain_the_road_card_continues_the_dms_own_story(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    dm.script.append("A letter points north.")
    events(choose(client, c["id"], "road"))
    text = last_user(dm.sent[-1])
    assert "your own story again" in text and "Ashfall Ridge" in text and "[page " not in text.split("Moving on")[1].split("<")[0]
    adv = record(c["id"])
    assert adv["book"] == "" and adv["offers"] is None and adv["bridge"] is None
    assert len(adv["finished_adventures"]) == 1


def test_chain_the_bridge_names_and_passages_stay_out_while_lookup_is_off(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    o = offers(client, c["id"])
    db.update_settings({"ollama_url": "http://192.168.1.20:11434"})
    off = client.get(f"/api/campaigns/{c['id']}/adventure/offers").json()
    assert off["lookup_allowed"] is False
    assert all(x["disabled"] for x in off["cards"] if x["kind"] != "road") and not card(off, "road")["disabled"]
    r = choose(client, c["id"], card(o, "adventure", "Hollow Crown Reach")["id"])
    assert r.status_code == 400 and "Library lookup is off" in r.json()["detail"]
    dm.script.append("A letter points north.")
    events(choose(client, c["id"], "road"))                                     # the road card still works
    text = last_user(dm.sent[-1])
    assert "Moving on" in text and "Ashfall" not in text and "[page " not in text and "Hollow" not in text
    assert "already finished" in text or "Never replay" in text


def test_chain_a_side_quest_keeps_the_adventure_to_return_to(client, dm):
    c = start(client)
    set_level(c["id"], 3)
    o = offers(client, c["id"], request=True)                                   # asked for midway, in chapter 1
    lamps = card(o, "adventure", "Tide-Lamps of Corvane")
    assert lamps["side_quest"] is True and card(o, "adventure", "Hollow Crown Reach")["side_quest"] is False
    dm.script += ["The lamplighter begs you to stay one night."]
    events(choose(client, c["id"], lamps["id"], confirm_jump=True))
    adv = record(c["id"])
    assert adv["book"] == LAMPS and adv["suspended"]["book"] == RIDGE and adv["suspended"]["chapter"] == 1
    assert adv["finished_adventures"] == []                                     # not finished, not left: waiting
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["suspended"] == "Ashfall Ridge"
    # the side quest ends in its last chapter: the first card is the way back (across the jump back, which needs the OK)
    dm.script.append("[[chapter 2]] The night passes.")
    play(client, c["id"], "I keep watch")
    dm.script.append("Dawn breaks. [[adventure end]]")
    play(client, c["id"], "I wait for dawn")
    adv = record(c["id"])
    assert adv["finished_adventures"][0]["book"] == LAMPS and adv["suspended"]["book"] == RIDGE
    o = offers(client, c["id"])
    first = o["cards"][0]
    assert first["kind"] == "return" and first["title"] == "Ashfall Ridge" and first["chapter"] == 1 and first["jump"] is True
    assert "road" in [x["kind"] for x in o["cards"]] and len(o["cards"]) <= 3
    assert choose(client, c["id"], "return").status_code == 400                 # a world jump back needs the OK too
    dm.script.append("You walk back up the ridge road.")
    events(choose(client, c["id"], "return", confirm_jump=True))
    adv = record(c["id"])
    assert (adv["book"], adv["chapter"], adv["suspended"]) == (RIDGE, 1, None)
    assert [f["book"] for f in adv["finished_adventures"]] == [LAMPS]
    assert "Ashfall Ridge" in last_user(dm.sent[-1]) and "left unfinished" in last_user(dm.sent[-1])


def test_chain_picking_something_else_over_the_way_back_drops_the_waiting_adventure(client, dm):
    c = start(client)
    set_level(c["id"], 3)
    lamps = card(offers(client, c["id"], request=True), "adventure", "Tide-Lamps of Corvane")
    dm.script.append("Lamps.")
    events(choose(client, c["id"], lamps["id"], confirm_jump=True))
    dm.script.append("[[chapter 2]] Done.")
    play(client, c["id"])
    dm.script.append("All done. [[adventure end]]")
    play(client, c["id"])
    dm.script.append("Road.")
    events(choose(client, c["id"], "road"))
    assert record(c["id"])["suspended"]["book"] == RIDGE                         # the road keeps the way back open
    o = offers(client, c["id"], request=True)
    assert o["cards"][0]["kind"] == "return"


# --- scaling -----------------------------------------------------------------------------------------------------------

def test_chain_every_adventure_block_states_the_range_and_the_hero_and_scales_when_outside(client, dm):
    c = start(client)                                                            # level 3 in a 2-4 adventure: in range
    play_text = lambda: last_user(dm.sent[-1])
    dm.script.append("Fine.")
    play(client, c["id"])
    assert "levels 2-4" in play_text() and "hero is level 3" in play_text() and "use the encounters as written" in play_text()
    set_level(c["id"], 7)
    dm.script.append("Fine.")
    play(client, c["id"], "I go on")
    assert "hero is level 7" in play_text() and "scale the encounters up" in play_text() and "[[spawn]]" in play_text()
    set_level(c["id"], 1)
    dm.script.append("Fine.")
    play(client, c["id"], "I go on again")
    assert "scale the encounters down" in play_text()
    # chapter two states its own range (3rd level): the note follows the chapter
    dm.script.append("Down. [[chapter 2]]")
    play(client, c["id"], "I go down")
    dm.script.append("Fine.")
    play(client, c["id"], "I look")
    assert "level 3; the hero is level 1" in play_text()


def test_chain_level_note_without_a_range_still_gives_the_hero_level():
    assert chain.level_note({}, 1, 5) == "The hero is level 5. This chapter states no level range."


# --- hooks ---------------------------------------------------------------------------------------------------------------

def test_chain_hooks_are_capped_and_a_hook_that_copies_the_passages_is_dropped():
    passage = "the lamps are lit and the party arrives at the border post where the guards wait in silence"
    assert chain.clean_hook("x " * 80, []).count(" ") < chain.HOOK_WORDS
    assert len(chain.clean_hook(" ".join(f"w{i}" for i in range(90)), []).split()) == chain.HOOK_WORDS
    assert chain.clean_hook("A letter says: the party arrives at the border post where the guards wait.", [passage]) == ""
    assert chain.clean_hook("Seven words copied: the party arrives at the border post", [passage]).startswith("Seven")   # 7 in a row is fine
    assert chain.clean_hook("  \"A quiet hook.\"  ", [passage]) == "A quiet hook."


def test_chain_hooks_are_written_once_from_the_campaigns_state_and_stored_as_card_text(client, dm):
    c = start(client)
    set_scene(c["id"], "The beacon stair")
    finish(client, dm, c["id"], level=3)
    o = offers(client, c["id"])
    assert o["hooked"] is True and all(x["hook"] for x in o["cards"])
    (call,) = dm.hook_calls
    user = call[1]["content"]
    assert "beacon stair" in user.lower() and "Hollow Crown Reach" in user and "Reference passages" in user
    assert "The party arrives at Brindlemarch" in user
    offers(client, c["id"])                                                      # fetched again: no second model call
    assert len(dm.hook_calls) == 1
    assert client.get(f"/api/campaigns/{c['id']}/adventure/offers").json()["cards"][0]["hook"]


def test_chain_a_hook_that_copies_a_passage_is_dropped_from_the_card(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    copy = " ".join(lk.chapter_start(CROWN, 2, max_passages=1)[0]["text"].split()[:12])
    dm.hooks = lambda ids: {i: (copy if i.startswith("adv") else "Own words.") for i in ids}
    o = offers(client, c["id"])
    assert card(o, "adventure", "Hollow Crown Reach")["hook"] == "" and card(o, "road")["hook"] == "Own words."


def test_chain_a_failing_hook_call_leaves_bare_cards_that_still_work(client, dm, monkeypatch):
    c = start(client)
    finish(client, dm, c["id"], level=3)

    async def broken(settings, messages, temperature=None, schema=None):
        raise ollama.OllamaError("down")

    monkeypatch.setattr(ollama, "chat", broken)
    o = offers(client, c["id"])
    assert o["hooked"] is False and all(x["hook"] == "" for x in o["cards"]) and len(o["cards"]) >= 2   # may be asked again
    dm.script.append("The road.")
    assert choose(client, c["id"], "road").status_code == 200


def test_chain_hooks_with_lookup_off_leave_the_library_titles_out_of_the_request(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    db.update_settings({"ollama_url": "http://192.168.1.20:11434"})
    o = offers(client, c["id"])
    (call,) = dm.hook_calls[-1:]
    assert "Hollow" not in call[1]["content"] and "Lamps" not in call[1]["content"] and "Reference passages" not in call[1]["content"]
    assert card(o, "road")["hook"] and all(x["hook"] == "" for x in o["cards"] if x["kind"] != "road")


# --- rewind, regenerate ---------------------------------------------------------------------------------------------------

def test_chain_regenerate_the_ending_reply_restores_the_adventure_and_drops_the_offers(client, dm):
    c = start(client)
    to_last_chapter(client, dm, c["id"])
    dm.script += ["The beacon dies. [[adventure end]]", "The beacon flickers on."]
    play(client, c["id"], "I light it")
    assert record(c["id"])["offers"]["open"]
    offers(client, c["id"])                                                      # hooks written (a snapshot too)
    events(client.post(f"/api/campaigns/{c['id']}/regenerate"))
    adv = record(c["id"])
    assert adv["book"] == RIDGE and adv["chapter"] == 3 and adv["finished_adventures"] == [] and not adv.get("offers")
    assert client.get(f"/api/campaigns/{c['id']}/adventure/offers").json()["open"] is False


def test_chain_rewinding_the_players_choice_restores_the_offers_and_the_old_adventure(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    crown = card(offers(client, c["id"]), "adventure", "Hollow Crown Reach")
    dm.script.append("Bridge.")
    evs = events(choose(client, c["id"], crown["id"]))
    choice_id = evs[0]["message"]["id"]
    assert record(c["id"])["book"] == CROWN
    assert client.delete(f"/api/campaigns/{c['id']}/messages/{choice_id}").status_code == 200
    adv = record(c["id"])
    assert adv["book"] == "" and adv["offers"]["open"] and len(adv["finished_adventures"]) == 1


def test_chain_regenerating_the_bridge_keeps_the_choice_and_asks_for_the_bridge_again(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    crown = card(offers(client, c["id"]), "adventure", "Hollow Crown Reach")
    dm.script += ["Bridge one.", "Bridge two."]
    events(choose(client, c["id"], crown["id"]))
    events(client.post(f"/api/campaigns/{c['id']}/regenerate"))
    assert record(c["id"])["book"] == CROWN
    assert "Moving on (this turn only)" in last_user(dm.sent[-1]) and "Hollow Crown Reach" in last_user(dm.sent[-1])


def test_chain_a_bridge_that_fails_leaves_the_switch_whole_and_regenerate_retries_it(client, dm, monkeypatch):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    crown = card(offers(client, c["id"]), "adventure", "Hollow Crown Reach")
    good = ollama.chat_stream

    async def down(settings, messages, temperature=None, schema=None, stats=None):
        raise ollama.OllamaError("down")
        yield ""

    monkeypatch.setattr(ollama, "chat_stream", down)
    evs = events(choose(client, c["id"], crown["id"]))
    assert "error" in [e["type"] for e in evs]
    adv = record(c["id"])                                   # not half-applied: the new adventure is current and the old one finished
    assert adv["book"] == CROWN and adv["offers"] is None and adv["finished_adventures"][0]["book"] == RIDGE
    assert adv["bridge"] and adv["bridge"]["title"] == "Hollow Crown Reach"       # the bridge is still owed
    monkeypatch.setattr(ollama, "chat_stream", good)        # the model is back: Regenerate writes the bridge
    dm.script.append("A courier rides in.")
    events(client.post(f"/api/campaigns/{c['id']}/regenerate"))
    assert "Moving on (this turn only)" in last_user(dm.sent[-1])
    assert record(c["id"])["book"] == CROWN and not record(c["id"]).get("bridge")


def test_chain_a_failed_hook_call_is_reported_and_retry_asks_again(client, dm, monkeypatch):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    good = ollama.chat

    async def broken(settings, messages, temperature=None, schema=None):
        raise ollama.OllamaError("down")

    monkeypatch.setattr(ollama, "chat", broken)
    o = offers(client, c["id"])
    assert o["hooked"] is False and "reachable" in o["hook_error"]
    assert client.get(f"/api/campaigns/{c['id']}/adventure/offers").json()["hook_error"] == o["hook_error"]
    monkeypatch.setattr(ollama, "chat", good)
    assert offers(client, c["id"])["hook_error"] == o["hook_error"]           # no silent re-asking until Retry
    o = offers(client, c["id"], retry=True)
    assert o["hooked"] is True and not o["hook_error"] and all(x["hook"] for x in o["cards"])


def test_chain_opening_the_offers_can_skip_the_model_and_the_hooks_follow(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    o = offers(client, c["id"], request=True, hooks=False)
    assert o["open"] and o["hooked"] is False and not dm.hook_calls
    assert offers(client, c["id"])["hooked"] is True and len(dm.hook_calls) == 1


def test_chain_rewinding_a_dismissed_offer_brings_it_back(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    offers(client, c["id"])
    client.post(f"/api/campaigns/{c['id']}/adventure/offers/dismiss")
    assert client.get(f"/api/campaigns/{c['id']}/adventure/offers").json()["open"] is False
    last = client.get(f"/api/campaigns/{c['id']}/messages").json()[-1]
    client.delete(f"/api/campaigns/{c['id']}/messages/{last['id']}")
    assert client.get(f"/api/campaigns/{c['id']}/adventure").json()["chapter"] == 3     # back inside the adventure
    assert record(c["id"])["book"] == RIDGE


# --- the rest still behaves --------------------------------------------------------------------------------------------------

def test_chain_a_busy_dm_refuses_a_choice(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    offers(client, c["id"])
    import asyncio
    lock = engine.lock_for(c["id"])
    asyncio.run(lock.acquire())
    try:
        assert choose(client, c["id"], "road").status_code == 409
    finally:
        lock.release()


def test_chain_the_road_record_keeps_the_turn_block_and_lore_working(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    campaign = db.get_campaign(c["id"])
    assert campaign_library.turn_block(campaign, [])["text"].count("Finished adventures") == 1
    assert campaign_library.record_used(campaign, None, 5) is None
    assert prompts.system_prompt(campaign)                                       # builds with a road record
    dm.script.append("Fine.")
    play(client, c["id"], "I rest")
    assert "Finished adventures" in last_user(dm.sent[-1]) and "Ashfall Ridge" in last_user(dm.sent[-1])


def test_chain_the_off_block_header_has_no_book_title_and_the_road_passes_resolve(client, dm):
    c = start(client)
    campaign = db.get_campaign(c["id"])
    off = campaign_library.turn_block(campaign, [], {**db.get_settings(), "ollama_url": "http://10.0.0.9:11434"})
    assert off["state"] == "off" and "Ashfall" not in off["text"] and "Library adventure (current" in off["text"]
    finish(client, dm, c["id"], level=3)
    road = db.get_campaign(c["id"])["adventure"]
    assert campaign_library.resolve(road) == road                              # no book: nothing to re-chapter
    dm.script.append("Bridge.")
    crown = card(offers(client, c["id"]), "adventure", "Hollow Crown Reach")
    events(choose(client, c["id"], crown["id"]))
    adv = record(c["id"])
    assert adv["chapter_page"] is not None and adv["chapter_page"] == adv["start_page"]


# --- review fixes (round 6) ---------------------------------------------------------------------------------

def test_chain_the_dm_is_told_the_end_tag_exists_and_when_to_use_it(client, dm):
    c = start(client)
    assert "[[adventure end]]" in campaign_library.stable_section(db.get_campaign(c["id"]))[1]
    dm.script.append("Fine.")
    play(client, c["id"])
    assert "last chapter" not in last_user(dm.sent[-1])                      # chapter 1 of 3: no cue yet
    to_last_chapter(client, dm, c["id"])
    dm.script.append("Fine.")
    play(client, c["id"], "I go on")
    assert "last chapter" in last_user(dm.sent[-1]) and "[[adventure end]]" in last_user(dm.sent[-1])


def test_chain_the_finished_note_and_the_choice_message_carry_no_book_title(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    msgs = client.get(f"/api/campaigns/{c['id']}/messages").json()
    note = msgs[-1]["data"]["adventure_notes"][0]
    assert note["text"] == "The adventure is finished." and "Ashfall" not in json.dumps(msgs[-1]["data"])
    dm.script.append("Road.")
    events(choose(client, c["id"], "road"))
    choice = next(m for m in client.get(f"/api/campaigns/{c['id']}/messages").json() if m["data"].get("kind") == "adventure_choice")
    assert {k: choice["data"][k] for k in ("kind", "card", "card_kind")} == {"kind": "adventure_choice", "card": "road", "card_kind": "road"}
    assert "title" not in choice["data"]


def test_chain_only_the_best_few_adventures_get_their_world_worked_out(client, dm, monkeypatch):
    c = start(client)
    set_level(c["id"], 3)
    calls = []
    real = chain.world_of
    monkeypatch.setattr(chain, "world_of", lambda p: calls.append(p) or real(p))
    monkeypatch.setattr(chain, "WORLD_CANDIDATES", 1)
    cards, _ = chain.build_cards(db.get_campaign(c["id"]), chain.base_record(db.get_campaign(c["id"])))
    assert len([x for x in calls if x != RIDGE]) == 1 and sum(1 for x in cards if x["kind"] == "adventure") == 1


def test_chain_a_world_is_cached_on_the_books_index_time_not_the_index_file(client):
    chain._world_cached.cache_clear()
    chain.world_of(LAMPS)
    chain.world_of(LAMPS)
    assert chain._world_cached.cache_info().hits == 1
    import os
    os.utime(library.index_path())                                            # the file changes, not this book
    chain.world_of(LAMPS)
    assert chain._world_cached.cache_info().hits == 2
    with library._connect() as conn:
        conn.execute("UPDATE books SET updated_at = updated_at + 5 WHERE rel_path = ?", (LAMPS,))
    chain.world_of(LAMPS)
    assert chain._world_cached.cache_info().misses == 2                       # this book was re-indexed


def test_chain_a_failed_world_lookup_counts_as_a_jump(client, monkeypatch):
    def busy(*a, **k):
        raise library.sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(chain, "_world_cached", busy)
    w = chain.world_of(RIDGE)
    assert w == {"id": None, "title": "", "error": True}
    assert chain.is_jump({"id": None, "title": ""}, w) is True and chain.is_jump(w, {"id": None, "title": ""}) is True
    assert chain._kept(w) is None                                             # never stored


def test_chain_leave_dismiss_and_offers_wait_while_a_turn_is_streaming(client, dm, monkeypatch):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    class Held:
        def locked(self):
            return True
    monkeypatch.setattr(engine, "lock_for", lambda cid: Held())
    for path in ("offers/dismiss", "leave"):
        assert client.post(f"/api/campaigns/{c['id']}/adventure/{path}").status_code == 409
    assert client.post(f"/api/campaigns/{c['id']}/adventure/offers", json={"request": True}).status_code in (200, 409)
    assert record(c["id"])["offers"]["open"] is True                          # nothing was changed


def test_chain_leaving_survives_regenerating_the_last_reply(client, dm):
    c = start(client)
    dm.script.append("Fine.")
    play(client, c["id"])
    assert client.post(f"/api/campaigns/{c['id']}/adventure/leave").status_code == 200
    assert record(c["id"])["book"] == "" and record(c["id"])["finished_adventures"][0]["outcome"] == "left"
    dm.script.append("Another take.")
    events(client.post(f"/api/campaigns/{c['id']}/regenerate"))
    assert record(c["id"])["book"] == "" and record(c["id"])["finished_adventures"][0]["outcome"] == "left"


def test_chain_offer_ids_are_never_reused_after_a_rewind(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    first = record(c["id"])["offers"]["id"]
    last = client.get(f"/api/campaigns/{c['id']}/messages").json()[-1]
    client.delete(f"/api/campaigns/{c['id']}/messages/{last['id']}")
    dm.script.append("The last ember gutters out. [[adventure end]]")
    play(client, c["id"], "I light the beacon again")
    assert record(c["id"])["offers"]["id"] != first


def test_chain_returning_with_nothing_suspended_is_a_refusal_not_a_crash(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    rec = record(c["id"])
    fake = {**rec["offers"]["cards"][0], "id": "return", "kind": "return"}
    campaign_library._save(c["id"], {**rec, "suspended": None, "offers": {**rec["offers"], "cards": [fake]}},
                           max(m["id"] for m in db.list_messages(c["id"])))
    assert choose(client, c["id"], "return").status_code == 400


def test_chain_a_card_enters_the_chapter_holding_its_page_even_after_a_re_chaptering(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    o = offers(client, c["id"])
    crown = card(o, "adventure", "Hollow Crown Reach")
    assert crown["chapter_page"] is not None
    rec = record(c["id"])
    stale = [{**x, "chapter": 1} if x["id"] == crown["id"] else x for x in rec["offers"]["cards"]]    # a stale number
    campaign_library._save(c["id"], {**rec, "offers": {**rec["offers"], "cards": stale}},
                           max(m["id"] for m in db.list_messages(c["id"])))
    dm.script.append("On.")
    events(choose(client, c["id"], crown["id"], confirm_jump=False))
    assert record(c["id"])["chapter"] == crown["chapter"]


def test_chain_an_end_tag_beside_a_chapter_move_or_in_the_bridge_reply_is_ignored(client, dm):
    c = start(client)
    dm.script.append("You climb on. [[chapter 3]] And it is over. [[adventure end]]")
    play(client, c["id"], "I climb")
    adv = record(c["id"])
    assert adv["book"] == RIDGE and adv["chapter"] == 3 and adv["finished_adventures"] == []
    note = client.get(f"/api/campaigns/{c['id']}/messages").json()[-1]["data"]["adventure_notes"][-1]
    assert note["ok"] is False and "moved the story" in note["text"]
    # the bridge reply: the adventure was just entered at its last chapter
    last_msg = max(m["id"] for m in db.list_messages(c["id"]))
    campaign_library._save(c["id"], {**adv, "bridge": {"kind": "adventure", "title": "Ashfall Ridge", "book": RIDGE,
                           "chapter": 3, "chapter_title": adv["chapter_title"], "jump": False}}, last_msg)
    dm.script.append("The beacon dies. [[adventure end]]")
    play(client, c["id"], "I wait")
    adv = record(c["id"])
    assert adv["book"] == RIDGE and adv["finished_adventures"] == [] and not adv.get("bridge")


def test_chain_the_road_picked_from_an_asked_for_whats_next_leaves_the_adventure_waiting(client, dm):
    c = start(client)
    offers(client, c["id"], request=True)
    dm.script.append("The road goes on.")
    events(choose(client, c["id"], "road"))
    adv = record(c["id"])
    assert adv["book"] == "" and adv["suspended"]["book"] == RIDGE and adv["finished_adventures"] == []
    assert offers(client, c["id"], request=True)["cards"][0]["kind"] == "return"


def test_chain_an_adventure_with_no_stated_level_is_offered_last_and_tagged(client, dm, root):
    (root / "campaigns" / "Nameless Tale.pdf").write_bytes(make_pdf(
        [para("A tale of the marsh."), para("Chapter One. The party wades in."), para("Chapter Two. It ends.")],
        [("Chapter One", 1), ("Chapter Two", 2)]))
    library.index_library(root)
    c = start(client)
    set_level(c["id"], 9)
    o = offers(client, c["id"], request=True)
    advs = [x for x in o["cards"] if x["kind"] == "adventure"]
    assert [x["title"] for x in advs] == ["The Spire of Ash", "Nameless Tale"]
    assert advs[0]["level_unknown"] is False and advs[1]["level_unknown"] is True and advs[1]["levels"] is None
    assert o["hint"] == ""
    client.post(f"/api/campaigns/{c['id']}/adventure/offers/dismiss")
    set_level(c["id"], 20)                                                    # nothing fits: only the unstated one
    o = offers(client, c["id"], request=True)
    assert [x["title"] for x in o["cards"] if x["kind"] == "adventure"] == ["Nameless Tale"] and o["hint"]


def test_chain_a_reply_with_no_hooks_is_reported_and_retry_keeps_the_error_until_it_is_answered(client, dm, monkeypatch):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    good = ollama.chat

    async def empty(settings, messages, temperature=None, schema=None):
        return '{"hooks": []}'

    monkeypatch.setattr(ollama, "chat", empty)
    o = offers(client, c["id"])
    assert o["hooked"] is False and "no hooks" in o["hook_error"]
    assert offers(client, c["id"])["hook_error"] == o["hook_error"]            # not asked again on every load

    async def check(settings, messages, temperature=None, schema=None):
        assert db.get_campaign(c["id"])["adventure"]["offers"]["hook_error"]                                              # still recorded while the retry runs
        return await good(settings, messages, temperature=temperature, schema=schema)

    monkeypatch.setattr(ollama, "chat", check)
    o = offers(client, c["id"], retry=True)
    assert o["hooked"] is True and not o["hook_error"]
