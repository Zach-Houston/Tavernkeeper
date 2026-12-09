"""Guidebook options: extraction from indexed guidebooks, the options API, the wizard, level-up, the sheet
and the DM prompt.

Both guidebooks are tiny original PDFs written by this file (invented races, subclasses, spells and feats);
no real book is ever used, and the model is never called.
"""

import pytest
from fastapi.testclient import TestClient

from app import builder, db, engine, guidebook, levelup, library, main
from app.character import Character, sheet_summary
from tests.levelup_support import hero, legal, level_to
from tests.test_table_features import _auto_choices

# --- a PDF writer with a nested outline ----------------------------------------------------------------------


def make_pdf(pages: list[list[str]], outline: list[tuple[int, str, int]] | None = None) -> bytes:
    """pages: lines of text per page. outline: (level, title, 0-based page) bookmarks, level 0 = top."""
    objs: dict[int, bytes] = {}
    n = len(pages)
    page_ids = [4 + i * 2 for i in range(n)]
    root = 4 + 2 * n
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R" + (b" /Outlines %d 0 R" % root if outline else b"") + b" >>"
    objs[2] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % i for i in page_ids) + b"] /Count %d >>" % n
    objs[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for i, lines in enumerate(pages):
        body = "BT /F1 12 Tf 14 TL 50 700 Td " + " ".join(
            "(%s) Tj T*" % ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines) + " ET"
        stream = body.encode("latin-1")
        objs[page_ids[i]] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                             b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (page_ids[i] + 1))
        objs[page_ids[i] + 1] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
    if outline:
        oid = lambda j: root + 1 + j  # noqa: E731
        parent: list[int | None] = []
        stack: list[int] = []
        for j, (level, _t, _p) in enumerate(outline):
            while stack and outline[stack[-1]][0] >= level:
                stack.pop()
            parent.append(stack[-1] if stack else None)
            stack.append(j)
        kids = lambda p: [j for j in range(len(outline)) if parent[j] == p]  # noqa: E731
        top = kids(None)
        objs[root] = b"<< /Type /Outlines /First %d 0 R /Last %d 0 R /Count %d >>" % (oid(top[0]), oid(top[-1]), len(outline))
        for j, (_level, title, pg) in enumerate(outline):
            sibs = kids(parent[j])
            at = sibs.index(j)
            parts = b"<< /Title (%s) /Parent %d 0 R /Dest [%d 0 R /Fit]" % (
                title.encode("latin-1"), root if parent[j] is None else oid(parent[j]), page_ids[pg])
            if at > 0:
                parts += b" /Prev %d 0 R" % oid(sibs[at - 1])
            if at < len(sibs) - 1:
                parts += b" /Next %d 0 R" % oid(sibs[at + 1])
            mine = kids(j)
            if mine:
                parts += b" /First %d 0 R /Last %d 0 R /Count %d" % (oid(mine[0]), oid(mine[-1]), len(mine))
            objs[oid(j)] = parts + b" >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for k in sorted(objs):
        offsets[k] = len(out)
        out += b"%d 0 obj\n" % k + objs[k] + b"\nendobj\n"
    xref = len(out)
    size = max(objs) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for k in range(1, size):
        out += b"%010d 00000 n \n" % offsets[k]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref)
    return bytes(out)


def guidebook_with_outline() -> bytes:
    pages = [
        ["Optional character options", "For tables that want more choices."],                                   # 1
        ["Races", "Tidefolk", "Ability Score Increase. Your Constitution score increases by 2 and your Wisdom "
         "score increases by 1.", "Speed. Tidefolk walk 30 feet.", "Tide Sense. You know when the tide turns and "
         "where the water runs deepest, and you never lose your way along a shore.", "More about the tidefolk."],  # 2
        ["Cairnborn", "Ability Score Increase. Your Strength score increases by 2.", "Stone Memory. You recall paths."],  # 3
        ["Elf", "Ability Score Increase. Your Dexterity score increases by 2.", "Racial Traits", "Fey Ancestry."],  # 4
        ["Barbarian", "Primal Paths", "Path of the Tide", "A barbarian who channels the fury of the sea."],        # 5
        ["Path of Cairns", "Barbarians of this path carry the weight of stone."],                                  # 6
        ["Path of the Berserker", "A path the core rules already describe."],                                      # 7
        ["Wizard", "School of Tides", "Wizards of the tide school bend water to their will."],                     # 8
        ["Spells", "Tide Bolt", "Evocation cantrip", "Casting time 1 action. A lance of water strikes a creature "
         "within range and soaks it.", "Brine Ward", "1st-level abjuration", "Casting time 1 reaction."],         # 9
        ["Salt Lantern", "2nd-level conjuration", "Casting time 1 action.", "Magic Missile", "1st-level evocation",
         "Casting time 1 action."],                                                                                # 10
        ["Feats", "Lantern-Bearer", "Your light reveals hidden things within ten feet of you."],                   # 11
        ["Appendix", "Nothing of note here."],                                                                     # 12
    ]
    outline = [(0, "Races", 1), (1, "Tidefolk", 1), (1, "Cairnborn", 2), (1, "Elf", 3), (1, "Racial Traits", 3),
               (0, "Barbarian", 4), (1, "Primal Paths", 4), (2, "Path of the Tide", 4), (2, "Path of Cairns", 5),
               (2, "Path of the Berserker", 6), (0, "Wizard", 7), (1, "School of Tides", 7),
               (0, "Spells", 8), (0, "Feats", 10), (1, "Lantern-Bearer", 10), (0, "Appendix", 11)]
    return make_pdf(pages, outline)


def guidebook_without_outline() -> bytes:
    return make_pdf([
        ["Dune Roads Companion", "More options for desert campaigns."],
        ["Chapter 1: Races", "Dunewalker", "Ability Score Increase. Your Dexterity score increases by 2.",
         "Sand Stride. You ignore difficult terrain made of sand."],
        ["Chapter 2: Rogue Archetypes", "Sandrunner Archetype", "A rogue who never stops moving."],
        ["Chapter 3: New Spells", "Dust Lance", "Level 3 Evocation", "Range 120 feet. A spear of grit.",
         "Mirage Step", "Illusion cantrip", "You flicker."],
        ["Chapter 4: Feats", "Sand-Reader", "Prerequisite: Wisdom 13", "You read the dunes."],
    ])


# --- fixtures ---------------------------------------------------------------------------------------------------

@pytest.fixture
def lib(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "guidebooks").mkdir(parents=True)
    (root / "guidebooks" / "wayfarers_codex_of_arts.pdf").write_bytes(guidebook_with_outline())
    (root / "guidebooks" / "dune_roads_companion.pdf").write_bytes(guidebook_without_outline())
    db.update_settings({"library_path": str(root), "auto_checks": False})
    counts = library.index_library(root)
    assert counts["indexed"] == 2, counts
    yield root
    library.reset_index()
    db.update_settings({"library_path": ""})


@pytest.fixture
def client(lib, monkeypatch):
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        yield c


def stored(book_title_part: str) -> list[tuple]:
    with library._connect() as conn:
        rows = conn.execute("SELECT o.* FROM options o JOIN books b ON b.id = o.book_id WHERE b.title LIKE ?",
                            (f"%{book_title_part}%",)).fetchall()
    return sorted((r["kind"], r["name"], r["class_name"], r["level"], r["page"]) for r in rows)


def listed(client, kind, **params) -> list[dict]:
    resp = client.get("/api/library/options", params={"kind": kind, **params})
    assert resp.status_code == 200, resp.text
    return resp.json()["options"]


def option_id(client, kind, name) -> int:
    return next(o["id"] for o in listed(client, kind) if o["name"] == name)


def campaign_with(client, character: Character) -> dict:
    c = client.post("/api/campaigns", json={"template_id": "blank"}).json()
    client.patch(f"/api/campaigns/{c['id']}", json={"character": character.dump()})
    return c


def srd_legal(plan: dict, **choices) -> dict:
    """Legal level-up choices that take only SRD options for spells and cantrips (and no feat), plus `choices`."""
    out = legal(plan, skip=("feat", "spells", "cantrips"))
    for kind in ("spells", "cantrips"):
        if kind in plan["choices"]:
            spec = plan["choices"][kind]
            out[kind] = [o["value"] for o in spec["options"] if "source" not in o][: spec["count"]]
    return {**out, **choices}


def sheet(client, cid) -> Character:
    return Character.model_validate(client.get(f"/api/campaigns/{cid}").json()["character"])


# --- extraction ---------------------------------------------------------------------------------------------------

def test_library_options_outline_book_gives_races_subclasses_spells_and_feats(lib):
    assert stored("wayfarers") == [
        ("feat", "Lantern-Bearer", "", None, 11),
        ("race", "Cairnborn", "", None, 3),
        ("race", "Tidefolk", "", None, 2),
        ("spell", "Brine Ward", "", 1, 9),
        ("spell", "Salt Lantern", "", 2, 10),
        ("spell", "Tide Bolt", "", 0, 9),
        ("subclass", "Path of Cairns", "barbarian", None, 6),
        ("subclass", "Path of the Tide", "barbarian", None, 5),
        ("subclass", "School of Tides", "wizard", None, 8),
    ]


def test_library_options_srd_names_and_section_titles_are_not_options(lib):
    names = {row[1] for row in stored("wayfarers")}
    assert not names & {"Elf", "Racial Traits", "Path of the Berserker", "Magic Missile", "Appendix", "Primal Paths"}


def test_library_options_without_an_outline_use_the_chapter_headings(lib):
    assert stored("dune_roads") == [
        ("feat", "Sand-Reader", "", None, 5),
        ("race", "Dunewalker", "", None, 2),
        ("spell", "Dust Lance", "", 3, 4),
        ("spell", "Mirage Step", "", 0, 4),
        ("subclass", "Sandrunner Archetype", "rogue", None, 3),
    ]


def test_library_options_excerpts_are_short_and_start_after_the_heading(lib):
    with library._connect() as conn:
        rows = {r["name"]: r["excerpt"] for r in conn.execute("SELECT name, excerpt FROM options")}
    assert rows["Tidefolk"].startswith("Ability Score Increase")
    assert all(len(text.split()) <= 30 for text in rows.values())


def test_library_options_only_guidebooks_are_read(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "settings").mkdir(parents=True)
    (root / "settings" / "wayfarers_codex_of_arts.pdf").write_bytes(guidebook_with_outline())
    library.index_library(root)
    assert stored("wayfarers") == []


def test_library_options_are_rebuilt_on_reindex_and_filled_in_for_an_older_index(lib):
    with library._connect() as conn:
        conn.execute("DELETE FROM options")
        conn.execute("UPDATE books SET options_done = 0")
    assert stored("wayfarers") == []
    library.index_library(lib)               # an index made before options existed: filled in on the next run
    assert len(stored("wayfarers")) == 9 and len(stored("dune_roads")) == 5
    library.index_library(lib, reindex=True)
    assert len(stored("wayfarers")) == 9


# --- the API ------------------------------------------------------------------------------------------------------

def test_library_options_api_lists_with_source_tags_and_the_badge_flag(client):
    got = client.get("/api/library/options", params={"kind": "race"}).json()
    assert got["enabled"] is True
    assert {(s["initials"], s["title"]) for s in got["sources"]} == {("WCA", "wayfarers codex of arts"), ("DRC", "dune roads companion")}
    by_name = {o["name"]: o for o in got["options"]}
    assert set(by_name) == {"Cairnborn", "Dunewalker", "Tidefolk"}
    assert by_name["Tidefolk"]["source"] == "WCA" and by_name["Dunewalker"]["source"] == "DRC"
    assert all(o["dm_adjudicates"] is True and o["page"] for o in got["options"])


def test_library_options_api_filters_by_class_and_spell_level(client):
    assert [o["name"] for o in listed(client, "subclass", **{"class": "wizard"})] == ["School of Tides"]
    assert [o["name"] for o in listed(client, "subclass", **{"class": "barbarian"})] == ["Path of Cairns", "Path of the Tide"]
    assert [o["name"] for o in listed(client, "spell", level=0)] == ["Mirage Step", "Tide Bolt"]
    assert [o["name"] for o in listed(client, "spell", max_level=1)] == ["Mirage Step", "Tide Bolt", "Brine Ward"]
    assert [o["level"] for o in listed(client, "spell")] == [0, 0, 1, 2, 3]


def test_library_options_api_without_a_kind_gives_only_the_sources(client):
    got = client.get("/api/library/options").json()
    assert got["options"] == [] and len(got["sources"]) == 2
    assert got["sources"][0]["counts"]["spell"] + got["sources"][1]["counts"]["spell"] == 5


def test_library_options_api_is_empty_without_a_library(tmp_path, monkeypatch):
    db.init(tmp_path / "app.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        got = c.get("/api/library/options", params={"kind": "race"}).json()
    assert got == {"enabled": False, "reason": "", "sources": [], "options": []}


def test_library_options_api_is_empty_while_the_model_is_off_this_machine(client):
    db.update_settings({"ollama_url": "http://192.168.1.50:11434"})
    got = client.get("/api/library/options", params={"kind": "race"}).json()
    assert got["enabled"] is False and got["options"] == [] and got["sources"] == [] and "localhost" in got["reason"]
    assert guidebook.available() is False and guidebook.spell_map() != {}   # (the map stays for names already on a sheet)


# --- the wizard ---------------------------------------------------------------------------------------------------

def wizard_choices(client, **over) -> dict:
    c = _auto_choices("human", "wizard")
    c.update({"race": "", "library_race": option_id(client, "race", "Tidefolk"),
              "library_bonuses": {"dexterity": 2, "intelligence": 1}, "bonus_choices": []})
    c.update(over)
    return c


def test_library_options_wizard_builds_a_library_race_with_the_players_picks(client):
    c = builder.build(builder.BuildIn.model_validate(wizard_choices(client, library_speed=35)))
    plain = builder.build(builder.BuildIn.model_validate(_auto_choices("human", "wizard")))
    assert c.race == "Tidefolk" and c.speed == 35
    assert c.abilities["dexterity"] == plain.abilities["dexterity"] - 1 + 2        # human +1 replaced by the picked +2
    assert c.abilities["intelligence"] == plain.abilities["intelligence"]          # picked +1, as human's was
    [race] = c.library_options
    assert (race.kind, race.name, race.source, race.page, race.dm_adjudicates) == ("race", "Tidefolk", "WCA", 2, True)
    assert race.book == "wayfarers codex of arts" and race.book_id


def test_library_options_wizard_speed_defaults_to_30_and_the_picks_are_checked(client):
    assert builder.build(builder.BuildIn.model_validate(wizard_choices(client))).speed == 30
    for bad in ({"dexterity": 2, "intelligence": 2}, {"dexterity": 1, "intelligence": 1}, {"dexterity": 3},
                {"dexterity": 1, "intelligence": 1, "wisdom": 1, "strength": 1}, {"luck": 2, "dexterity": 1}):
        with pytest.raises(builder.BuildError):
            builder.build(builder.BuildIn.model_validate(wizard_choices(client, library_bonuses=bad)))
    with pytest.raises(builder.BuildError):
        builder.build(builder.BuildIn.model_validate(wizard_choices(client, library_speed=33)))
    three = builder.build(builder.BuildIn.model_validate(wizard_choices(client, library_bonuses={"strength": 1, "dexterity": 1, "wisdom": 1})))
    assert three.race == "Tidefolk"


def test_library_options_wizard_refuses_an_unknown_or_unavailable_race(client):
    with pytest.raises(builder.BuildError):
        builder.build(builder.BuildIn.model_validate(wizard_choices(client, library_race=9999)))
    with pytest.raises(builder.BuildError):       # a spell id is not a race
        builder.build(builder.BuildIn.model_validate(wizard_choices(client, library_race=option_id(client, "spell", "Tide Bolt"))))
    choices = wizard_choices(client)
    db.update_settings({"ollama_url": "http://192.168.1.50:11434"})
    with pytest.raises(builder.BuildError):
        builder.build(builder.BuildIn.model_validate(choices))


def test_library_options_wizard_library_spells_count_toward_the_known_spells(client):
    base = _auto_choices("human", "wizard")
    cantrip, level1 = option_id(client, "spell", "Tide Bolt"), option_id(client, "spell", "Brine Ward")
    choices = {**base, "cantrips": base["cantrips"][:-1], "spells": base["spells"][:-1], "library_spells": [cantrip, level1]}
    c = builder.build(builder.BuildIn.model_validate(choices))
    lines = {s.split(" (")[0]: s for s in c.spells}
    assert "(cantrip, WCA, DM adjudicates)" in lines["Tide Bolt"]
    assert "(level 1, in spellbook, WCA, DM adjudicates)" in lines["Brine Ward"]
    assert {(o.kind, o.name, o.level) for o in c.library_options} == {("spell", "Tide Bolt", 0), ("spell", "Brine Ward", 1)}
    assert not any(a.name in ("Tide Bolt", "Brine Ward") for a in c.attacks)            # the app models no effect
    with pytest.raises(builder.BuildError):                                              # too many cantrips now
        builder.build(builder.BuildIn.model_validate({**base, "library_spells": [cantrip]}))
    with pytest.raises(builder.BuildError):                                              # level 2 isn't a level 1 spell
        builder.build(builder.BuildIn.model_validate({**choices, "library_spells": [option_id(client, "spell", "Salt Lantern")]}))
    with pytest.raises(builder.BuildError):                                              # a fighter casts nothing
        builder.build(builder.BuildIn.model_validate({**_auto_choices("human", "fighter"), "library_spells": [cantrip]}))


def test_library_options_creation_data_is_unchanged_and_srd_only(client):
    data = client.get("/api/srd/creation").json()
    assert all(r["id"] != "library" for r in data["races"]) and "Tidefolk" not in str(data["races"])


# --- level-up ------------------------------------------------------------------------------------------------------

def test_library_options_levelup_offers_a_library_subclass_at_the_subclass_level(client):
    wiz = hero("wizard")
    plan = levelup.plan(wiz)
    options = plan["choices"]["subclass"]["options"]
    assert [o["label"] for o in options] == ["School of Evocation", "School of Tides"]
    assert "source" not in options[0] and "dm_adjudicates" not in options[0]              # SRD options stay untagged
    assert options[1]["source"] == "WCA" and options[1]["dm_adjudicates"] is True
    assert "subclass" not in levelup.plan(hero("barbarian"))["choices"]                   # a barbarian chooses at level 3
    barb = level_to(hero("barbarian"), 2)
    assert [o["label"] for o in levelup.plan(barb)["choices"]["subclass"]["options"]][1:] == ["Path of Cairns", "Path of the Tide"]


def test_library_options_levelup_applies_a_library_subclass_without_inventing_its_rules(client):
    wiz = hero("wizard")
    choices = srd_legal(levelup.plan(wiz), subclass="School of Tides")
    new, notes = levelup.apply(wiz, choices)
    assert new.subclass == "School of Tides" and new.level == 2
    assert [(o.kind, o.name, o.char_class, o.source) for o in new.library_options] == [("subclass", "School of Tides", "wizard", "WCA")]
    assert not any("Evocation" in f for f in new.features)                              # no SRD subclass features
    assert any("School of Tides (WCA, DM adjudicates)" in n for n in notes)
    assert levelup.plan(new)["can_level"]                                                # and it levels on from there
    with pytest.raises(levelup.LevelUpError):
        levelup.apply(wiz, srd_legal(levelup.plan(wiz), subclass="School of Cairns"))
    with pytest.raises(levelup.LevelUpError):                                            # a barbarian path isn't a wizard's
        levelup.apply(wiz, srd_legal(levelup.plan(wiz), subclass="Path of the Tide"))


def test_library_options_levelup_offers_a_feat_at_an_asi_level_instead_of_the_asi(client):
    fighter = level_to(hero("fighter"), 3)
    plan = levelup.plan(fighter)
    assert plan["level"] == 4 and "asi" in plan["choices"]
    feat = plan["choices"]["feat"]
    assert {(o["label"], o["source"], o["dm_adjudicates"]) for o in feat["options"]} == {
        ("Lantern-Bearer", "WCA", True), ("Sand-Reader", "DRC", True)}
    new, notes = levelup.apply(fighter, {"hp": "average", "feat": "Lantern-Bearer"})
    assert new.level == 4 and new.abilities == fighter.abilities                          # a feat replaces the +2
    assert [(o.kind, o.name, o.source, o.page) for o in new.library_options] == [("feat", "Lantern-Bearer", "WCA", 11)]
    assert any("Feat: Lantern-Bearer (WCA, DM adjudicates)" in n for n in notes)
    with pytest.raises(levelup.LevelUpError):                                            # not both
        levelup.apply(fighter, {"hp": "average", "feat": "Lantern-Bearer", "asi": {"strength": 2}})
    with pytest.raises(levelup.LevelUpError):                                            # neither
        levelup.apply(fighter, {"hp": "average"})
    with pytest.raises(levelup.LevelUpError):
        levelup.apply(fighter, {"hp": "average", "feat": "Alert"})
    assert "feat" not in levelup.plan(hero("fighter"))["choices"]                         # no ASI at level 2


def test_library_options_levelup_a_dm_granted_asi_can_be_settled_with_a_feat(client):
    fighter = level_to(hero("fighter"), 3)
    deferred, _ = levelup.apply(fighter, {}, defer=True)
    [entry] = deferred.pending_levelup
    assert "asi" in entry["open"]
    view = levelup.overview(deferred)["pending"][0]["choices"]
    assert "feat" in view and "asi" in view
    done, notes = levelup.resolve(deferred, {"feat": "Sand-Reader"})
    assert [o.name for o in done.library_options] == ["Sand-Reader"] and done.abilities == fighter.abilities
    assert "asi" not in done.pending_levelup[0]["open"]                                   # only the HP choice stays open
    with pytest.raises(levelup.LevelUpError):
        levelup.resolve(deferred, {"feat": "Sand-Reader", "asi": {"strength": 2}})


def test_library_options_levelup_a_library_spell_is_learnable_and_listed_with_its_level(client):
    wiz = hero("wizard")
    plan = levelup.plan(wiz)
    spells = {o["label"]: o for o in plan["choices"]["spells"]["options"]}
    assert spells["Brine Ward"]["source"] == "WCA" and spells["Brine Ward"]["dm_adjudicates"] is True
    assert "Dust Lance" not in spells and "Tide Bolt" not in spells                       # level 3 / a cantrip
    srd_pick = next(o["value"] for o in plan["choices"]["spells"]["options"] if "source" not in o)
    new, _ = levelup.apply(wiz, {**legal(plan), "spells": [spells["Brine Ward"]["value"], srd_pick]})
    line = next(s for s in new.spells if s.startswith("Brine Ward"))
    assert line.startswith("Brine Ward (level 1, in spellbook, WCA, DM adjudicates)")
    assert any(o.kind == "spell" and o.name == "Brine Ward" for o in new.library_options)
    assert not any(a.name == "Brine Ward" for a in new.attacks)                           # a spell attack row isn't invented
    with pytest.raises(levelup.LevelUpError):
        levelup.apply(wiz, {**legal(plan), "spells": ["tide-bolt", srd_pick]})            # a cantrip isn't a level 1 spell


def test_library_options_levelup_library_cantrips_join_a_casters_cantrip_choices(client):
    wiz = level_to(hero("wizard"), 3)                       # a wizard gains a cantrip at level 4
    cantrips = levelup.plan(wiz)["choices"]["cantrips"]
    tide = next(o for o in cantrips["options"] if o["label"] == "Tide Bolt")
    assert tide["source"] == "WCA" and tide["dm_adjudicates"] is True and tide["level"] == 0
    new, _ = levelup.apply(wiz, srd_legal(levelup.plan(wiz), cantrips=[tide["value"]], asi={"intelligence": 2}))
    assert any(s.startswith("Tide Bolt (cantrip, WCA, DM adjudicates)") for s in new.spells)
    assert not any(o["label"] == "Tide Bolt" for o in levelup._class_spell_options("wizard", 0, 0, set()))   # never unasked


def test_library_options_levelup_without_a_library_nothing_is_offered(tmp_path):
    db.init(tmp_path / "plain.sqlite3")
    db.update_settings({"library_path": ""})
    plan = levelup.plan(hero("wizard"))
    assert [o["label"] for o in plan["choices"]["subclass"]["options"]] == ["School of Evocation"]
    assert all("source" not in o for o in plan["choices"]["spells"]["options"])
    assert "feat" not in levelup.plan(level_to(hero("fighter"), 3))["choices"]


def test_library_options_levelup_off_machine_model_offers_none(client):
    db.update_settings({"ollama_url": "http://192.168.1.50:11434"})
    plan = levelup.plan(hero("wizard"))
    assert [o["label"] for o in plan["choices"]["subclass"]["options"]] == ["School of Evocation"]
    assert all("source" not in o for o in plan["choices"]["spells"]["options"])


# --- the sheet: saved, loaded, rewound --------------------------------------------------------------------------

def test_library_options_sheet_keeps_source_and_flag_through_save_load_and_rewind(client):
    wiz = hero("wizard")
    c = campaign_with(client, wiz)
    choices = srd_legal(levelup.plan(wiz), subclass="School of Tides")
    out = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": choices}).json()
    assert out["ok"], out
    saved = sheet(client, c["id"])
    [opt] = saved.library_options
    assert (opt.name, opt.kind, opt.source, opt.page, opt.dm_adjudicates, opt.char_class) == ("School of Tides", "subclass", "WCA", 8, True, "wizard")
    raw = client.get(f"/api/campaigns/{c['id']}").json()["character"]["library_options"][0]
    assert raw["class"] == "wizard" and raw["dm_adjudicates"] is True and raw["book"] == "wayfarers codex of arts"
    again = client.patch(f"/api/campaigns/{c['id']}", json={"character": saved.dump()}).json()["character"]
    assert again["library_options"] == client.get(f"/api/campaigns/{c['id']}").json()["character"]["library_options"] == [raw]
    client.delete(f"/api/campaigns/{c['id']}/messages/{out['message']['id']}")
    back = sheet(client, c["id"])
    assert back.library_options == [] and back.subclass in ("", "School of Evocation") and back.level == 1


def test_library_options_sheet_drops_a_library_spell_whose_line_was_removed(client):
    base = _auto_choices("human", "wizard")
    choices = {**base, "cantrips": base["cantrips"][:-1], "library_spells": [option_id(client, "spell", "Tide Bolt")]}
    c = builder.build(builder.BuildIn.model_validate(choices))
    assert [o.name for o in c.library_options] == ["Tide Bolt"]
    dump = c.dump()
    dump["spells"] = [s for s in dump["spells"] if not s.startswith("Tide Bolt")]
    assert Character.model_validate(dump).library_options == []


# --- the DM ---------------------------------------------------------------------------------------------------------

def tidefolk_wizard(client) -> Character:
    base = _auto_choices("human", "wizard")
    choices = wizard_choices(client, cantrips=base["cantrips"][:-1], library_spells=[option_id(client, "spell", "Tide Bolt")])
    return builder.build(builder.BuildIn.model_validate(choices))


def request_for(campaign_id: int, text: str) -> list[dict]:
    db.add_message(campaign_id, "player", text, {})
    campaign = db.get_campaign(campaign_id)
    return engine.prepare_request(campaign, db.list_messages(campaign_id), 8192)


def test_library_options_dm_sheet_lists_the_options_with_their_source(client):
    hero_ = tidefolk_wizard(client)
    text = sheet_summary(hero_)
    assert "Race: Tidefolk (WCA, DM adjudicates)" in text and "Spell: Tide Bolt (WCA, DM adjudicates)" in text
    assert "not SRD 5.1" in text and "you adjudicate" in text


def test_library_options_dm_gets_one_capped_passage_only_when_the_player_names_an_option(client):
    c = campaign_with(client, tidefolk_wizard(client))
    quiet = request_for(c["id"], "I look around the harbour")
    named = request_for(c["id"], "I cast Tide Bolt at the gull")
    assert "lance of water" not in quiet[-1]["content"]
    last = named[-1]["content"]
    assert "Guidebook options named this turn" in last and "lance of water" in last
    assert last.count("[Tide Bolt, WCA p. 9]") == 1                                       # one passage, with its page
    passage = last.split("[Tide Bolt, WCA p. 9]", 1)[1]
    assert len(passage.split()) <= guidebook.TURN_WORDS + 5
    assert "lance of water" not in named[0]["content"]                                    # never the stable prompt
    assert quiet[0] == named[0]                                                           # so the cached prefix holds
    assert sum("lance of water" in m["content"] for m in named[1:]) == 1                  # only the newest message


def test_library_options_dm_race_and_subclass_names_also_bring_their_passage(client):
    c = campaign_with(client, tidefolk_wizard(client))
    last = request_for(c["id"], "As a Tidefolk I sniff the air")[-1]["content"]
    assert "[Tidefolk, WCA p. 2]" in last and "tide turns" in last


def test_library_options_dm_gets_no_passage_while_the_model_is_off_this_machine(client):
    c = campaign_with(client, tidefolk_wizard(client))
    db.update_settings({"ollama_url": "http://192.168.1.50:11434"})
    last = request_for(c["id"], "I cast Tide Bolt at the gull")[-1]["content"]
    assert "lance of water" not in last and "Guidebook options named" not in last


def test_library_options_dm_hero_without_options_is_unchanged(client):
    c = campaign_with(client, hero("wizard"))
    last = request_for(c["id"], "I cast Tide Bolt")[-1]["content"]
    assert "Guidebook options" not in last
    assert "Guidebook options" not in sheet_summary(hero("wizard"))
