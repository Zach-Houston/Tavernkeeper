"""s21: every new campaign is created with a character built in the wizard (names say 'character', 'wizard' or 'campaign')."""

import json

import pytest
from fastapi.testclient import TestClient

from app import content, db, generator, main, ollama, prompts  # noqa: F401
from app.character import Character
from tests.test_library_campaign import BOOK, GEN, client as lib_client, dm, events, root  # noqa: F401  (fixtures)


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init(tmp_path / "wiz.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        yield c


def hero(**kw) -> dict:
    base = {"name": "Mira Voss", "race": "Elf", "class": "Rogue", "background": "Urchin", "level": 1,
            "backstory": "Raised on the rooftops of Caldreth, Mira owes a debt to a fence who has gone quiet."}
    return Character.model_validate({**base, **kw}).dump()


# --- the new-campaign API keeps the hero it is given ----------------------------------------------------

def test_wizard_campaign_blank_stores_the_built_character_and_names_it_in_the_opening(client):
    resp = client.post("/api/campaigns", json={"template_id": "blank", "character": hero()})
    assert resp.status_code == 201
    c = resp.json()
    assert (c["character"]["name"], c["character"]["race"], c["character"]["class"]) == ("Mira Voss", "Elf", "Rogue")
    assert c["character"]["name"] != "Adventurer"
    assert "Mira Voss" in c["opening"] and "Rogue" in c["opening"] and "backstory" in c["opening"]


def test_wizard_campaign_without_a_character_still_uses_the_templates_own_hero(client):
    c = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()
    assert c["character"]["name"] == "Rowan Hale"


def test_wizard_campaign_template_keeps_its_hero_and_its_text_untouched(client):
    written = content.load_template("briarhollow")
    c = client.post("/api/campaigns", json={"template_id": "briarhollow", "character": written["character"]}).json()
    assert c["opening"] == written["opening"] and c["dm_notes"] == written["dm_notes"]
    assert "Hero note" not in c["dm_notes"]


def test_wizard_campaign_template_hero_swap_renames_the_hero_and_adds_one_dm_note(client):
    written = content.load_template("briarhollow")
    assert "Rowan" in written["opening"]
    c = client.post("/api/campaigns", json={"template_id": "briarhollow", "character": hero()}).json()
    assert "Rowan" not in c["opening"] and "Mira" in c["opening"]
    assert "Bram" in c["opening"]                      # other people are left alone
    assert c["dm_notes"].count("Hero note") == 1
    assert "written for Rowan Hale" in c["dm_notes"] and "Mira Voss" in c["dm_notes"] and "backstory" in c["dm_notes"]
    assert "Rowan" not in c["dm_notes"].split("Hero note")[0]
    assert c["character"]["name"] == "Mira Voss"


def test_wizard_campaign_template_swap_reaches_the_dms_prompt_with_the_backstory(client):
    c = client.post("/api/campaigns", json={"template_id": "seventh-lamp", "character": hero()}).json()
    assert "Cassian" not in c["opening"]
    system = prompts.current_state(c, [])["sheet"]
    assert "Backstory: Raised on the rooftops of Caldreth" in system
    assert "Mira Voss" in system


def test_wizard_campaign_rejects_a_bad_or_oversized_character(client):
    bad = client.post("/api/campaigns", json={"template_id": "blank", "character": {"level": 99}})
    assert bad.status_code == 400
    long = client.post("/api/campaigns", json={"template_id": "blank", "character": hero(backstory="x" * 2001)})
    assert long.status_code == 400 and "too long" in long.json()["detail"]
    blank = client.post("/api/campaigns", json={"template_id": "blank", "character": hero(name="  ")})
    assert blank.status_code == 400


def test_wizard_templates_list_carries_the_written_hero_but_blank_has_none(client):
    ts = {t["id"]: t for t in client.get("/api/templates").json()}
    assert ts["blank"].get("hero") is None
    assert ts["briarhollow"]["hero"]["name"] == "Rowan Hale"


def test_wizard_character_build_accepts_a_backstory_and_caps_its_length(client):
    choices = {"name": "Tam", "race": "human", "class": "fighter", "abilities": {"strength": 15, "dexterity": 14,
               "constitution": 13, "intelligence": 12, "wisdom": 10, "charisma": 8}, "fighting_style": "defense",
               "skills": ["athletics", "perception"], "background": "Sailor", "background_skills": ["acrobatics", "survival"],
               "backstory": "Tam fled a burning ship."}
    ok = client.post("/api/character/build", json=choices)
    assert ok.status_code == 200 and ok.json()["backstory"] == "Tam fled a burning ship."
    assert client.post("/api/character/build", json={**choices, "backstory": "y" * 2001}).status_code == 422


# --- generated and library campaigns ---------------------------------------------------------------------

def test_wizard_generate_campaign_uses_the_character_and_tells_the_designer(client, monkeypatch):
    seen = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        seen.append(messages)
        yield json.dumps(GEN)

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    resp = client.post("/api/campaigns/generate", json={"premise": "a drowned port", "character": hero()})
    evs = events(resp)
    created = next(e["campaign"] for e in evs if e["type"] == "campaign")
    assert created["character"]["name"] == "Mira Voss" and created["character"]["backstory"].startswith("Raised")
    prompt = seen[0][-1]["content"]
    assert "Mira Voss" in prompt and "Elf Rogue" in prompt and "Urchin" in prompt and "fence who has gone quiet" in prompt


def test_wizard_generate_campaign_rejects_a_bad_character_before_streaming(client):
    assert client.post("/api/campaigns/generate", json={"premise": "a drowned port", "character": {"level": 0}}).status_code == 400


def test_wizard_library_campaign_opening_is_made_for_the_built_character(lib_client, dm):
    script, sent, designer = dm
    evs = events(lib_client.post("/api/campaigns/from-library", json={"book": BOOK, "chapter": 1, "character": hero()}))
    created = next(e["campaign"] for e in evs if e["type"] == "campaign")
    assert created["character"]["name"] == "Mira Voss" and created["character"]["name"] != "Adventurer"
    ask = designer[0][-1]["content"]
    assert "Mira Voss" in ask and "Elf Rogue" in ask and "Urchin" in ask and "fence who has gone quiet" in ask
    assert created["template_id"] == "library"


def test_wizard_library_campaign_without_a_character_still_works_for_the_api(lib_client, dm):
    evs = events(lib_client.post("/api/campaigns/from-library", json={"book": BOOK, "chapter": 1, "level": 3}))
    created = next(e["campaign"] for e in evs if e["type"] == "campaign")
    assert created["character"]["level"] == 3


def test_wizard_generator_build_fields_prefers_a_given_character():
    fields = generator.build_fields({**GEN, "dm_secrets": "The truth."}, 1, Character.model_validate(hero()))
    assert fields["character"]["name"] == "Mira Voss"


# --- the backstory suggestion ------------------------------------------------------------------------------

def test_wizard_backstory_suggest_asks_the_model_with_race_class_background_and_premise(client, monkeypatch):
    seen = []

    async def chat(settings, messages, temperature=None, schema=None):
        seen.append(messages)
        return '  "**Mira** grew up on the rooftops.  She fears the river."\n'

    monkeypatch.setattr(ollama, "chat", chat)
    resp = client.post("/api/character/backstory", json={"race": "Elf", "class": "Rogue", "background": "Urchin",
                                                           "name": "Mira Voss", "premise": "A city of lamps and secrets"})
    assert resp.status_code == 200
    assert resp.json()["backstory"] == "Mira grew up on the rooftops. She fears the river."
    asked = seen[0][-1]["content"]
    assert "Elf Rogue" in asked and "Urchin" in asked and "Mira Voss" in asked and "lamps and secrets" in asked


def test_wizard_backstory_suggest_says_so_when_the_model_is_unreachable(client, monkeypatch):
    async def chat(settings, messages, temperature=None, schema=None):
        raise ollama.OllamaError("Can't reach Ollama at http://x. Is it running?")

    monkeypatch.setattr(ollama, "chat", chat)
    resp = client.post("/api/character/backstory", json={"race": "Elf", "class": "Rogue"})
    assert resp.status_code == 503 and "Can't reach Ollama" in resp.json()["detail"]


def test_wizard_backstory_suggest_treats_an_empty_reply_as_an_error(client, monkeypatch):
    async def chat(settings, messages, temperature=None, schema=None):
        return "  "

    monkeypatch.setattr(ollama, "chat", chat)
    assert client.post("/api/character/backstory", json={"race": "Elf"}).status_code == 503


# --- a starting level above 1: the unsaved hero is levelled through the level-up engine -------------------

def built_fighter(client) -> dict:
    choices = {"name": "Tam", "race": "human", "class": "fighter", "abilities": {"strength": 15, "dexterity": 14,
               "constitution": 13, "intelligence": 12, "wisdom": 10, "charisma": 8}, "fighting_style": "defense",
               "skills": ["athletics", "perception"], "background": "Sailor", "background_skills": ["acrobatics", "survival"]}
    return client.post("/api/character/build", json=choices).json()


def level_to(client, h: dict, target: int) -> dict:
    while h["level"] < target:
        nxt = h["level"] + 1
        out = client.post("/api/character/level-up", json={"character": h, "choices": {"subclass": "Champion"} if nxt == 3 else {}}).json()
        assert out["ok"], out
        h = out["character"]
    return h


def test_wizard_level_plan_and_up_walk_an_unsaved_hero_to_level_3(client):
    h = built_fighter(client)
    plan = client.post("/api/character/level-plan", json={"character": h}).json()
    assert plan["plan"]["level"] == 2 and plan["pending"] == []
    h2 = level_to(client, h, 2)
    assert h2["level"] == 2 and h2["max_hp"] > h["max_hp"] and h2["xp"] == 300
    assert client.post("/api/character/level-plan", json={"character": h2}).json()["plan"]["choices"]["subclass"]
    h3 = level_to(client, h2, 3)
    assert h3["xp"] == 900 and h3["subclass"] == "Champion" and h3["hp"] == h3["max_hp"]


def test_wizard_level_up_refuses_a_bad_choice_and_changes_nothing(client):
    h = built_fighter(client)
    out = client.post("/api/character/level-up", json={"character": h, "choices": {"hp": "lots"}}).json()
    assert out["ok"] is False and "average" in out["text"] and out["character"]["level"] == 1
    assert client.post("/api/character/level-up", json={"character": {"level": 99}}).status_code == 400
    assert client.post("/api/character/level-up", json={"character": {**h, "level": 20}, "choices": {}}).json()["ok"] is False


def test_wizard_campaign_created_at_level_3_keeps_the_levelled_hero(client):
    h = level_to(client, built_fighter(client), 3)
    c = client.post("/api/campaigns", json={"template_id": "blank", "character": h}).json()
    assert c["character"]["level"] == 3 and c["character"]["xp"] == 900


def test_wizard_library_campaign_at_level_4_without_a_chapter_joins_where_the_hero_fits(lib_client, dm):
    from app import adventure_chain
    want = adventure_chain.entry_chapter(BOOK, 4)["chapter"]
    evs = events(lib_client.post("/api/campaigns/from-library", json={"book": BOOK, "character": hero(level=4)}))
    created = next(e["campaign"] for e in evs if e["type"] == "campaign")
    assert created["adventure"]["chapter"] == want and created["character"]["level"] == 4
    script, sent, designer = dm
    assert "level 4" in designer[0][0]["content"] and "level 4" in designer[0][-1]["content"]
