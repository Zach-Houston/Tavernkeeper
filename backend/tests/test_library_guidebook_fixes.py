"""Review fixes for guidebook options: library subclasses on the DM level-up path and at level 1, the SRD subclass's
own picks, a busy index, the per-turn allowance, stale and repeated options, extraction junk and the start-up
backfill. The guidebooks are tiny original PDFs written by the tests (invented options); no real book is used and
the model is never called."""

import asyncio
import sqlite3
import time

import pytest

from app import builder, campaign_library, db, engine, guidebook, levelup, library, prompts, setting_lore
from app.character import Character
from tests.levelup_support import hero, level_to, legal
from tests.test_library_options import client, lib, make_pdf, option_id, srd_legal, stored  # noqa: F401  (fixtures)
from tests.test_table_features import _auto_choices


@pytest.fixture(autouse=True)
def _fresh_busy_state():
    guidebook.reset_busy()
    guidebook._spell_cache.update(key=None, map={})
    yield
    guidebook.reset_busy()
    guidebook._spell_cache.update(key=None, map={})


def tide_book() -> bytes:
    """A druid circle, a ranger archetype, a cleric domain, a sorcerer archetype and a feat."""
    pages = [["Druid", "Druid Circles", "Circle of Tides", "Druids of the tide."],
             ["Ranger", "Ranger Archetypes", "Tide Stalker", "Rangers who hunt the shore."],
             ["Cleric", "Divine Domains", "Tide Domain", "Clerics of the tide."],
             ["Sorcerer", "Sorcerous Archetypes", "Storm Lineage", "Sorcerers born in a gale."],
             ["Feats", "Shore-Runner", "You run on sand."]]
    outline = [(0, "Druid", 0), (1, "Druid Circles", 0), (2, "Circle of Tides", 0),
               (0, "Ranger", 1), (1, "Ranger Archetypes", 1), (2, "Tide Stalker", 1),
               (0, "Cleric", 2), (1, "Divine Domains", 2), (2, "Tide Domain", 2),
               (0, "Sorcerer", 3), (1, "Sorcerous Archetypes", 3), (2, "Storm Lineage", 3),
               (0, "Feats", 4), (1, "Shore-Runner", 4)]
    return make_pdf(pages, outline)


@pytest.fixture
def tide(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "guidebooks").mkdir(parents=True)
    (root / "guidebooks" / "tide_options.pdf").write_bytes(tide_book())
    db.update_settings({"library_path": str(root), "auto_checks": False})
    library.index_library(root)
    yield root
    library.reset_index()
    db.update_settings({"library_path": ""})


# --- 1. a library subclass is reachable on the DM's level-up path and at level 1 -------------------------------------

def test_library_dm_level_up_leaves_the_subclass_open_while_the_library_offers_one(lib):
    wiz = hero("wizard")
    new, notes = levelup.apply(wiz, {}, defer=True)           # the [[xp]] / [[level up]] path
    assert new.level == 2 and new.subclass == ""
    assert not any("Arcane Tradition" in f or "Evocation" in f for f in new.features)
    assert "subclass" in new.pending_levelup[0]["open"]
    assert any("Subclass: not chosen yet" in n for n in notes)
    view = levelup.overview(new)["pending"][0]["choices"]
    assert [o["label"] for o in view["subclass"]["options"]] == ["School of Evocation", "School of Tides"]
    # a second DM level while it is open keeps it open (and adds nothing of the SRD subclass)
    more, _ = levelup.apply(new, {}, defer=True)
    assert more.subclass == "" and not any("Evocation" in f for f in more.features)
    # settling it with the library one
    done, text = levelup.resolve(new, {"subclass": "School of Tides"})
    assert done.subclass == "School of Tides"
    assert [(o.kind, o.name) for o in done.library_options] == [("subclass", "School of Tides")]
    assert "subclass" not in done.pending_levelup[0]["open"]
    assert any("School of Tides (WCA, DM adjudicates)" in t for t in text)
    assert not any("Evocation" in f for f in done.features)
    # ... or with the SRD one
    srd, _ = levelup.resolve(new, {"subclass": "School of Evocation"})
    assert srd.subclass == "School of Evocation" and any("Evocation" in f for f in srd.features) and not srd.library_options
    with pytest.raises(levelup.LevelUpError):
        levelup.resolve(done, {"subclass": "School of Tides"})        # settled once
    with pytest.raises(levelup.LevelUpError):
        levelup.resolve(new, {"subclass": "Path of the Tide"})        # not a wizard's


def test_library_dm_level_up_without_library_subclasses_still_gives_the_srd_one(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    new, _ = levelup.apply(hero("wizard"), {}, defer=True)
    assert new.subclass == "School of Evocation" and "subclass" not in new.pending_levelup[0]["open"]


def test_library_dm_level_up_resolving_later_srd_picks_needs_the_subclass_first(tide):
    ranger = level_to(hero("ranger"), 2)
    new, _ = levelup.apply(ranger, {}, defer=True)             # level 3: the archetype level
    assert new.subclass == "" and "subclass" in new.pending_levelup[0]["open"]
    open_kinds = new.pending_levelup[0]["open"]
    assert "hunters_prey" in open_kinds                         # the SRD subclass's pick is open until it is known
    view = levelup.overview(new)["pending"][0]["choices"]
    assert view["hunters_prey"]["srd_subclass"] is True
    done, _ = levelup.resolve(new, {"subclass": "Tide Stalker"})
    assert "hunters_prey" not in done.pending_levelup[0]["open"] and done.subclass == "Tide Stalker"
    assert not any("Hunter's Prey" in f for f in done.features)


def test_library_builder_offers_a_library_subclass_for_a_level_one_class(tide):
    def build(cls, **over):
        return builder.build(builder.BuildIn.model_validate({**_auto_choices("human", cls), **over}))

    domain = option_id_of("Tide Domain")
    plain, lib_c = build("cleric"), build("cleric", library_subclass=domain)
    assert plain.subclass == "Life Domain" and lib_c.subclass == "Tide Domain"
    assert any(f.startswith("Divine Domain (Tide Domain)") for f in lib_c.features)
    assert not any(x in " ".join(lib_c.features) for x in ("Disciple of Life", "Bonus Proficiency"))
    assert not any("always prepared" in s for s in lib_c.spells) and any("always prepared" in s for s in plain.spells)
    assert [(o.kind, o.name, o.char_class) for o in lib_c.library_options] == [("subclass", "Tide Domain", "cleric")]
    # the SRD subclass's hit points and armor formula go with it
    sorc, sorc_lib = build("sorcerer"), build("sorcerer", library_subclass=option_id_of("Storm Lineage"))
    assert sorc.max_hp == sorc_lib.max_hp + 1 and sorc_lib.ac == 10 + (sorc_lib.abilities["dexterity"] - 10) // 2
    assert "Draconic" in sorc.languages and "Draconic" not in sorc_lib.languages
    # only a class that picks at level 1, and only its own class's subclass
    with pytest.raises(builder.BuildError):
        build("ranger", library_subclass=option_id_of("Tide Stalker"))
    with pytest.raises(builder.BuildError):
        build("cleric", library_subclass=option_id_of("Storm Lineage"))
    with pytest.raises(builder.BuildError):
        build("cleric", library_subclass=9999)
    # and it levels on without growing the SRD subclass back
    nxt, _ = levelup.apply(lib_c, srd_legal(levelup.plan(lib_c)))
    assert nxt.subclass == "Tide Domain" and not any("Disciple of Life" in f for f in nxt.features)
    assert next(c for c in builder.creation_data()["classes"] if c["id"] == "cleric")["subclass_level"] == 1


def option_id_of(name: str) -> int:
    with library._connect() as conn:
        return conn.execute("SELECT id FROM options WHERE name = ?", (name,)).fetchone()["id"]


# --- 2. the SRD subclass's picks and features stay out of a library subclass -----------------------------------------

def test_library_subclass_does_not_get_the_srd_subclass_picks_or_features(tide):
    ranger = level_to(hero("ranger"), 2)
    plan = levelup.plan(ranger)
    assert plan["choices"]["hunters_prey"]["srd_subclass"] is True
    assert plan["features"]["srd_subclass"] and any("Hunter" in x for x in plan["features"]["srd_subclass"])
    assert {o["label"] for o in plan["choices"]["subclass"]["options"]} >= {"Hunter", "Tide Stalker"}
    choices = {k: v for k, v in legal(plan, skip=("feat",)).items()
               if not plan["choices"].get(k, {}).get("srd_subclass")}
    new, _ = levelup.apply(ranger, {**choices, "subclass": "Tide Stalker"})
    assert new.subclass == "Tide Stalker"
    assert not any("Hunter's Prey" in f or "Hunter" in f.split(":")[0] for f in new.features)
    # the SRD pick is still demanded with the SRD subclass
    with pytest.raises(levelup.LevelUpError):
        levelup.apply(ranger, {**choices, "subclass": "Hunter"})
    # later levels keep no SRD-subclass lines either
    later = level_to(new, 5, asi="spread", skip=("feat",))
    assert not any("Hunter" in f.split(":")[0] and "Hunter's Prey" in f for f in later.features)
    assert not any("Defensive Tactics" in f for f in later.features)


# --- 3. a busy index never breaks or freezes a turn ---------------------------------------------------------------------

def _hold_index():
    conn = sqlite3.connect(library.index_path(), timeout=0, isolation_level=None)
    conn.execute("BEGIN EXCLUSIVE")
    return conn


def test_library_busy_index_never_raises_and_the_next_reads_answer_at_once(lib):
    hold = _hold_index()
    try:
        t = time.monotonic()
        assert guidebook.available() is False                    # waits the short lookup timeout, once
        first = time.monotonic() - t
        t = time.monotonic()
        assert guidebook.list_options("feat")["options"] == [] and guidebook.get_option(1) is None
        assert guidebook.spell_map() == {} and guidebook.available() is False
        assert time.monotonic() - t < 1.0 and first < 15
        wiz = hero("wizard")
        assert levelup.plan(wiz)["choices"]["subclass"]["options"][0]["label"] == "School of Evocation"   # SRD only
        new, _ = levelup.apply(wiz, {}, defer=True)             # the DM path carries on: the SRD subclass
        assert new.subclass == "School of Evocation"
        campaign = {"id": 1, "atlas": "", "setting": "A land of Brindlemarch", "layout": None, "adventure": None,
                    "character": {"library_options": [{"kind": "feat", "name": "Lantern-Bearer", "book": "x"}]}}
        history = [{"role": "player", "content": "We ride to Brindlemarch and I use Lantern-Bearer", "data": {}}]
        assert guidebook.turn_text(campaign, history) == ""
        assert campaign_library.turn_block(campaign, history) is None
        assert engine.library_turn_text(campaign, history, None) == ""
    finally:
        hold.execute("ROLLBACK")
        hold.close()


def test_library_busy_pause_ends_when_reset(lib):
    hold = _hold_index()
    try:
        assert guidebook.available() is False
    finally:
        hold.execute("ROLLBACK")
        hold.close()
    assert guidebook.available() is False                         # still paused for a moment
    guidebook.reset_busy()
    assert guidebook.available() is True


def test_library_turn_reads_run_off_the_event_loop(lib, client, monkeypatch):
    on_loop: list[str] = []
    real_lore, real_text = setting_lore.lore_block, guidebook.turn_text

    def lore(*a, **k):
        if asyncio._get_running_loop() is not None:
            on_loop.append("lore")
        return real_lore(*a, **k)

    def text(*a, **k):
        if asyncio._get_running_loop() is not None:
            on_loop.append("guidebook")
        return real_text(*a, **k)

    async def no_scores(*a, **k):
        return None

    monkeypatch.setattr(setting_lore, "lore_block", lore)
    monkeypatch.setattr(guidebook, "turn_text", text)
    monkeypatch.setattr(engine.embed, "scores", no_scores)
    c = client.post("/api/campaigns", json={"template_id": "blank"}).json()
    db.add_message(c["id"], "player", "We ride to Brindlemarch", {})
    campaign, history = db.get_campaign(c["id"]), db.list_messages(c["id"])
    messages = asyncio.run(engine.prepare_request_async(campaign, history, 8192))
    assert messages and on_loop == []        # the lore and guidebook reads of one turn ran in one worker thread
    assert asyncio._get_running_loop() is None


def test_library_levelup_endpoint_runs_off_the_event_loop(client, monkeypatch):
    seen: list[bool] = []
    real = engine.level_up
    monkeypatch.setattr(engine, "level_up", lambda *a, **k: (seen.append(asyncio._get_running_loop() is None), real(*a, **k))[1])
    c = client.post("/api/campaigns", json={"template_id": "blank"}).json()
    client.patch(f"/api/campaigns/{c['id']}", json={"character": hero("fighter").dump()})
    plan = client.get(f"/api/campaigns/{c['id']}/level-up").json()["plan"]
    resp = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": srd_legal(plan)})
    assert resp.status_code == 200 and resp.json()["ok"] is True and seen == [True]


# --- 4. the per-turn allowance counts the lore and the guidebook passage -----------------------------------------------------

def test_library_allowance_reserves_the_lore_and_guidebook_caps_for_every_campaign(lib):
    extra = prompts.library_allowance()
    caps = setting_lore.LORE_TOKENS + guidebook.TURN_OPTIONS * guidebook.TURN_TOKENS
    assert extra >= caps + prompts.tokens(setting_lore.INSTRUCTION)
    assert prompts.adventure_allowance({"adventure": None}) == extra
    assert prompts.adventure_allowance({"adventure": {"book": "x"}}) == extra + prompts.ADVENTURE_ALLOWANCE_TOKENS
    campaign = {"id": 1, "name": "t", "character": hero("fighter").dump(), "adventure": None}
    with_lib = prompts.history_budget(campaign, 16384)
    monkey_off = prompts.library_allowance
    try:
        prompts.library_allowance = lambda: 0
        without = prompts.history_budget(campaign, 16384)
    finally:
        prompts.library_allowance = monkey_off
    assert without - with_lib == extra


def test_library_allowance_is_zero_without_an_index_or_with_lookup_off(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    assert prompts.library_allowance() == 0 and prompts.adventure_allowance({}) == 0
    root = tmp_path / "books"
    (root / "guidebooks").mkdir(parents=True)
    (root / "guidebooks" / "a.pdf").write_bytes(tide_book())
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    assert prompts.library_allowance() > 0
    db.update_settings({"ollama_url": "http://192.168.1.50:11434"})
    assert prompts.library_allowance() == 0
    library.reset_index()
    db.update_settings({"library_path": ""})


# --- 8, 9, 10. stale options, a repeated feat, library spells and the level rules -----------------------------------------

def _wizard_with_tides(lib_fixture=None) -> Character:
    wiz = hero("wizard")
    new, _ = levelup.apply(wiz, srd_legal(levelup.plan(wiz), subclass="School of Tides"))
    return new


def test_library_stale_race_and_subclass_options_leave_the_sheet(lib):
    c = _wizard_with_tides()
    assert [o.name for o in c.library_options] == ["School of Tides"]
    again = Character.model_validate(c.dump())
    assert [o.name for o in again.library_options] == ["School of Tides"]            # unchanged while it matches
    other = c.model_copy(deep=True)
    other.subclass = "School of Evocation"
    assert Character.model_validate(other.dump()).library_options == []
    fighter = c.model_copy(deep=True)
    fighter.char_class = "Fighter"
    assert Character.model_validate(fighter.dump()).library_options == []
    # a library race follows the race name
    choices = {**_auto_choices("human", "wizard"), "race": "", "library_race": option_id_of("Tidefolk"),
               "library_bonuses": {"dexterity": 2, "intelligence": 1}}
    tidefolk = builder.build(builder.BuildIn.model_validate(choices))
    assert [o.name for o in tidefolk.library_options] == ["Tidefolk"]
    edited = tidefolk.model_copy(deep=True)
    edited.race = "Elf"
    assert Character.model_validate(edited.dump()).library_options == []


def test_library_same_feat_cannot_be_taken_twice(lib):
    fighter = level_to(hero("fighter"), 3)
    fighter, _ = levelup.apply(fighter, {"hp": "average", "feat": "Lantern-Bearer"})
    fighter = level_to(fighter, 5)
    options = levelup.plan(fighter)["choices"]["feat"]["options"]
    assert [o["label"] for o in options] == ["Sand-Reader"]
    with pytest.raises(levelup.LevelUpError):
        levelup.apply(fighter, {"hp": "average", "feat": "Lantern-Bearer"})
    both, _ = levelup.apply(fighter, {"hp": "average", "feat": "Sand-Reader"})
    assert sorted(o.name for o in both.library_options) == ["Lantern-Bearer", "Sand-Reader"]


def _with_library_spells(c: Character) -> Character:
    c = c.model_copy(deep=True)
    spells = guidebook.spell_map()
    for name in ("Tide Bolt", "Salt Lantern"):
        s = spells[progression_key(name)]
        c.spells.append(f"{name} ({'cantrip' if s['level'] == 0 else 'level ' + str(s['level'])}, WCA, DM adjudicates): guidebook spell")
        c.library_options.append(guidebook_entry(s))
    return Character.model_validate(c.dump())


def progression_key(name: str) -> str:
    from app import rules
    return rules.spell_key(name)


def guidebook_entry(spell: dict):
    from app.character import LibraryOption
    return LibraryOption.model_validate(spell["library"])


def test_library_spells_follow_the_level_and_caster_rules_on_a_hand_edit(lib):
    wiz = _with_library_spells(level_to(hero("wizard"), 3))        # level 2 spells are fine at level 3
    assert any(s.startswith("Salt Lantern") for s in wiz.spells)
    lowered = wiz.model_copy(deep=True)
    lowered.level = 2                                                # a level 1 wizard has no level 2 slots
    lowered.level = 1
    notes = levelup.change_class_or_level(lowered, wiz)
    assert not any(s.startswith("Salt Lantern") for s in lowered.spells) and any(s.startswith("Tide Bolt") for s in lowered.spells)
    assert any("Salt Lantern" in n for n in notes if n.startswith("Spells removed"))
    kept = [o.name for o in Character.model_validate(lowered.dump()).library_options if o.kind == "spell"]
    assert "Tide Bolt" in kept and "Salt Lantern" not in kept
    fighter = wiz.model_copy(deep=True)
    fighter.char_class = "Fighter"
    levelup.change_class_or_level(fighter, wiz)                      # a non-caster keeps no guidebook spells
    assert not any(s.startswith(("Salt Lantern", "Tide Bolt")) for s in fighter.spells)
    cleric = wiz.model_copy(deep=True)
    cleric.char_class = "Cleric"
    levelup.change_class_or_level(cleric, wiz)                       # another caster keeps them (no list to check)
    assert any(s.startswith(("Salt Lantern")) for s in cleric.spells)


# --- 14. the ASI refusal only mentions a feat when feats are offered -----------------------------------------------------------

def test_library_asi_refusal_mentions_a_feat_only_when_feats_are_offered(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    fighter = level_to(hero("fighter"), 3)
    with pytest.raises(levelup.LevelUpError) as e:
        levelup.apply(fighter, {"hp": "average"})
    assert "feat" not in str(e.value) and "required" in str(e.value)


def test_library_asi_refusal_with_feats_offered_says_so(lib):
    with pytest.raises(levelup.LevelUpError) as e:
        levelup.apply(level_to(hero("fighter"), 3), {"hp": "average"})
    assert "or take a feat" in str(e.value)


# --- 15. a guidebook option is named by its sheet spelling, not by a common lowercase word ------------------------------------

def test_library_turn_text_matches_one_word_names_case_sensitively(lib):
    wiz = hero("wizard")
    c = {"character": {"library_options": [{"kind": "feat", "name": "Lantern-Bearer", "book": "wayfarers codex of arts",
                                            "source": "WCA", "page": 11}, {"kind": "spell", "name": "Brine Ward",
                                            "book": "wayfarers codex of arts", "source": "WCA", "page": 9}]}}
    one = lambda text: [{"role": "player", "content": text, "data": {}}]  # noqa: E731
    assert "Lantern-Bearer" in guidebook.turn_text(c, one("I hold up my Lantern-Bearer light"))
    assert "Brine Ward" in guidebook.turn_text(c, one("i cast brine ward"))                 # several words: any case
    single = {"character": {"library_options": [{"kind": "feat", "name": "Lantern", "book": "wayfarers codex of arts",
                                                 "source": "WCA", "page": 11}]}}
    assert guidebook.turn_text(single, one("I light the lantern")) == ""                    # a common word, lowercase
    assert guidebook._named_in("Lantern", "I use Lantern now") and not guidebook._named_in("Lantern", "a lantern")
    assert wiz  # (the sheet itself is not needed)


# --- 16. extraction junk ----------------------------------------------------------------------------------------------------

def junk_book() -> bytes:
    pages = [["Races", "Tidefolk", "Ability Score Increase. Your Constitution score increases by 2."],
             ["Subraces", "Sea Tidefolk are strong swimmers."],
             ["Origins", "Hermit", "Ability Score Increase. Your Wisdom score increases by 1."],
             ["Peoples", "Wanderer", "Ability Score Increase. Your Dexterity score increases by 1."],
             ["Wizard Spells", "Path of the Moon", "A line shaped like a subclass name.", "Tide Bolt",
              "Evocation cantrip", "A lance of water."]]
    outline = [(0, "Races", 0), (1, "Tidefolk", 0), (1, "Subraces", 1), (0, "Origins", 2), (1, "Hermit", 2),
               (0, "Peoples", 3), (1, "Wanderer", 3), (0, "Wizard Spells", 4)]
    return make_pdf(pages, outline)


def test_library_extraction_skips_origins_peoples_subraces_and_class_spell_lists(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "guidebooks").mkdir(parents=True)
    (root / "guidebooks" / "junk_book.pdf").write_bytes(junk_book())
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    try:
        got = {(r[0], r[1]) for r in stored("junk_book")}
        assert got == {("race", "Tidefolk"), ("spell", "Tide Bolt")}
    finally:
        library.reset_index()
        db.update_settings({"library_path": ""})


# --- 17. an older index gets its options when the app starts ---------------------------------------------------------------

def test_library_options_backfill_runs_at_start_up_for_an_older_index(lib):
    with library._connect() as conn:
        conn.execute("DELETE FROM options")
        conn.execute("UPDATE books SET options_done = 0")
    assert stored("wayfarers") == []
    assert library.start_options_backfill() is True
    library.wait(30)
    assert len(stored("wayfarers")) == 9 and len(stored("dune_roads")) == 5
    assert library.start_options_backfill() is False              # nothing left to do: no thread, no work
    assert library.progress()["running"] is False


def test_library_options_backfill_does_nothing_without_a_library(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    assert library.start_options_backfill() is False


# --- 12. a library race is Medium, 30 ft and one extra language ---------------------------------------------------------------

def test_library_race_gets_one_extra_language_like_the_wizard_says(lib):
    base = {**_auto_choices("human", "wizard"), "race": "", "library_race": option_id_of("Tidefolk"),
            "library_bonuses": {"dexterity": 2, "intelligence": 1}}
    one = builder.build(builder.BuildIn.model_validate({**base, "languages": ["Elvish", "Dwarvish"]}))
    assert one.languages.count("Elvish") + one.languages.count("Dwarvish") == 1 and one.speed == 30
