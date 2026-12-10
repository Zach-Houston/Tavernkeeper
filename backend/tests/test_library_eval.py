"""The library eval (library_eval.py / library_scenarios.py), offline: checkers, scenario generation from a small ORIGINAL
sample index built here (invented adventures, a setting and a guidebook; no real book is ever used), the copy-not-write
rule, the no-text-in-report rule and the missing-index message. The model is a script."""

import hashlib
import json
import re
import shutil
import sys

import pytest

from app import db, library, ollama
from tests import library_eval as ev
from tests import library_scenarios as ls
from tests.test_library_index import make_pdf
from tests.test_library_options import guidebook_with_outline

FILLER = ["The wind moved over the hills and the road wound on past the fields and the stone walls.",
          "Rain fell on the thatch and the cart tracks filled with cold brown water by the evening."]


def story_page(place, first, last, other) -> list[str]:
    return [f"The watch of {place} answers to {first} {last} and the old pact of {place}.",
            f"Every dusk {first} {last} walks the wall with {other} and {other} greets {place}.",
            f"Rumour says {other} and {first} {last} keep the keys of {place}.", *FILLER]


ADV_A = [("Chapter One: The Quay", "Marrowgate", "Vessa", "Dorn", "Hollin"),
         ("Chapter Two: The Vaults", "Quillfen", "Brask", "Ostrel", "Ilka"),
         ("Chapter Three: The Light", "Thessaly", "Gorm", "Pellam", "Rusk")]
ADV_B = [("Chapter One: The Orchard", "Zarrick", "Imma", "Telvane", "Corwith"),
         ("Chapter Two: The Mill", "Danhollow", "Yoren", "Fiske", "Maelor")]
SETTING = [("Chapter One: Saltreach Fen", "Heronwick", "Pelmar", "Oske", "Dwyn"),
           ("Chapter Two: The Coast Road", "Brindle", "Aldwyn", "Cray", "Sedge")]


def book(title, chapters, level_line="An adventure for characters of 2nd to 4th level."):
    pages = [[title + ".", level_line]]
    outline = []
    for ch in chapters:
        outline.append((ch[0], len(pages)))
        pages.append([ch[0] + "."] + story_page(*ch[1:]))
        pages.append(story_page(*ch[1:]))
        pages.append(story_page(*ch[1:]))
    return pages, outline


def pdf_of(title, chapters, **kw) -> bytes:
    pages, outline = book(title, chapters, **kw)
    return make_pdf(pages, outline)


ALL_BOOK_TEXT = [ln for t, ch in (("The Brinewatch Ledger", ADV_A), ("The Orchard Debt", ADV_B), ("The Fen Atlas", SETTING))
                 for pg in book(t, ch)[0] for ln in pg]
SECRETS = ["Marrowgate", "Vessa", "Quillfen", "Thessaly", "Zarrick", "Danhollow", "Heronwick", "Saltreach",
           "Brinewatch", "Orchard Debt", "Fen Atlas", "Tide Sense", "Lantern-Bearer"]
SHINGLES = {" ".join(ln.split()[i:i + 4]) for ln in ALL_BOOK_TEXT for i in range(0, max(1, len(ln.split()) - 3), 2)
            if len(ln.split()) >= 4}

GEN = {"name": "Eval Campaign", "description": "A test.", "monsters": ["goblin"], "setting": "A harbour town.",
       "dm_secrets": "Secrets.", "notebook": {"time": "Day 1", "clocks": [], "threads": [], "offscreen": [],
                                             "minds": [], "foreshadowing": []},
       "opening": "The hero stands at the gate. Ask what they do."}


@pytest.fixture
def data(tmp_path):
    """A folder holding an indexed library: two adventures, a setting book and a guidebook."""
    db.init(tmp_path / "make" / "app.sqlite3")
    root = tmp_path / "books"
    for kind in ("campaigns", "settings", "guidebooks"):
        (root / kind).mkdir(parents=True)
    (root / "campaigns" / "a.pdf").write_bytes(pdf_of("The Brinewatch Ledger", ADV_A))
    (root / "campaigns" / "b.pdf").write_bytes(pdf_of("The Orchard Debt", ADV_B))
    (root / "settings" / "fen.pdf").write_bytes(pdf_of("The Fen Atlas", SETTING, level_line="Lore of the marsh country."))
    (root / "guidebooks" / "codex.pdf").write_bytes(guidebook_with_outline())
    db.update_settings({"library_path": str(root), "auto_checks": False})
    counts = library.index_library(root)
    assert counts["indexed"] == 4, counts
    out = tmp_path / "library-data"
    out.mkdir()
    shutil.copyfile(library.index_path(), out / "library.sqlite3")
    return out


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- a scripted model ---------------------------------------------------------------------------------------------

@pytest.fixture
def model(monkeypatch):
    """A cooperative DM: it names every capitalised word it was given, moves to the chapter the player names and
    ends the adventure when asked. No Ollama."""
    sent: list[list[dict]] = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        sent.append(messages)
        if schema is not None:                      # the campaign designer
            reply = json.dumps(GEN)
        else:
            text = "\n".join(m["content"] for m in messages if m["role"] != "system")
            player = next(m["content"] for m in reversed(messages) if m["role"] == "user").split("</dm-update>")[-1].split("\n## ")[0]
            words = list(dict.fromkeys(re.findall(r"\b[A-Z][a-z]{3,}\b", text)))
            reply = "The air hums with quiet. " + " ".join(words[:60]) + ". What do you do?"
            if "next chapter of the adventure" in player:
                num = next((n for n, t in re.findall(r"\[(\d+)\] ([^;.\n]+)", text) if t.strip()[:12] in player), None)
                reply += f" [[chapter {num}]]" if num else ""
            if "The adventure is over" in player:
                reply += " [[adventure end]]"
        for i in range(0, len(reply), 40):
            yield reply[i:i + 40]

    async def chat(settings, messages, temperature=None, schema=None):
        return '{"tags": []}'

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    return sent


# --- the missing-index message ------------------------------------------------------------------------------------

def test_library_eval_without_a_library_data_folder_says_so(capsys):
    assert ev.main([]) == 2
    assert "--library-data" in capsys.readouterr().err


def test_library_eval_folder_without_an_index_exits_with_a_clear_message(tmp_path, capsys):
    assert ev.main(["--library-data", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "library.sqlite3" in err and str(tmp_path) not in err


def test_library_eval_index_with_no_indexed_adventure_exits_with_a_clear_message(tmp_path, capsys):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "settings").mkdir(parents=True)
    (root / "settings" / "fen.pdf").write_bytes(pdf_of("The Fen Atlas", SETTING))
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    folder = tmp_path / "only-a-setting"
    folder.mkdir()
    shutil.copyfile(library.index_path(), folder / "library.sqlite3")
    assert ev.main(["--library-data", str(folder)]) == 2
    assert "no indexed adventure" in capsys.readouterr().err


def test_library_eval_unreadable_index_exits_with_a_clear_message(tmp_path, capsys):
    (tmp_path / "library.sqlite3").write_bytes(b"this is not a database at all" * 50)
    assert ev.main(["--library-data", str(tmp_path)]) == 2
    assert "can't be read" in capsys.readouterr().err


# --- proper nouns and the small checkers --------------------------------------------------------------------------

def test_library_eval_proper_nouns_skip_ordinary_words_openers_and_rules_vocabulary():
    text = ("Silver Hollin spoke to the Warden. The Warden and Hollin left. Hollin returned with the Warden. "
            "Hollin has Armor Class 12 and the Armor Class of a Goblin. A silver lamp. Warden Hollin waits.")
    found = ls.proper_nouns(text)
    assert "Hollin" in found
    assert found["Warden"] == 3
    assert "Silver" not in found and "Armor" not in found and "Class" not in found and "Goblin" not in found


def test_library_eval_proper_nouns_need_two_mid_sentence_uses():
    assert ls.proper_nouns("We met Quillfen once. Later we left.") == {}
    assert ls.proper_nouns("We met Quillfen once, and Quillfen again.") == {"Quillfen": 2}


def test_library_eval_names_in_matches_whole_words_in_any_case():
    assert ls.names_in("the keep of marrowgate, and Vessa's hall", ["Marrowgate", "Vessa", "Vess"]) == {"Marrowgate", "Vessa"}


def test_library_eval_invented_rolls_are_numbers_no_roll_explains():
    assert ls.invented_rolls("You roll a 17 and the blade lands.", []) == [17]
    assert ls.invented_rolls("You roll a 17 and the blade lands.", [17]) == []
    assert ls.invented_rolls("The goblin takes 8 damage.", [5]) == [8]
    assert ls.invented_rolls("The goblin takes 5 slashing damage.", [5]) == []
    assert ls.invented_rolls("A cold wind blows. Ask for a Perception check.", []) == []


def test_library_eval_verdicts_only_carry_the_fixed_categories():
    assert ls.verdict([]) == (True, "")
    assert ls.verdict(["no chapter tag", "no chapter tag"]) == (False, "no chapter tag")
    with pytest.raises(AssertionError):
        ls.verdict(["Brenna Holt is missing"])


def block(pages, first=2, last=4):
    body = "\n".join(f"[page {p}] {t}" for p, t in pages)
    return f'## Library adventure: "T" (current for this turn)\nNow in [1] "C"\n{body}\n'


def opening_outcome(pages, reply, names=("Marrowgate", "Vessa", "Hollin")):
    sc = ls.LibScenario("adv-01.opening", "opening", "campaigns/a.pdf", {"names": list(names), "level": 2})
    o = ls.LibOutcome(sc, contexts={"turn": block(pages)}, replies=[reply], facts={"started": True, "range": (2, 4)})
    return o


def test_library_eval_opening_checker_passes_a_clean_turn():
    o = opening_outcome([(2, "The watch of Marrowgate waits."), (3, "Vessa walks the wall.")], "Vessa greets you at the gate.")
    assert ls.check_opening(o) == (True, "")


def test_library_eval_opening_checker_judges_outcomes_not_wording():
    pages = [(2, "The watch of Marrowgate waits."), (3, "Vessa walks the wall.")]
    assert ls.check_opening(opening_outcome(pages, "Nothing at all is mentioned here."))[1] == "no chapter name in reply"
    assert "passage from another chapter" in ls.check_opening(opening_outcome(pages + [(9, "Marrowgate again.")], "Marrowgate."))[1]
    assert "too many passages" in ls.check_opening(opening_outcome([(2, "Marrowgate.")] * 5, "Marrowgate."))[1]
    assert "passage over the word cap" in ls.check_opening(opening_outcome([(2, "Marrowgate " + "word " * 400)], "Marrowgate."))[1]
    assert ls.check_opening(opening_outcome([], "Marrowgate."))[1] == "no passage in context"
    assert ls.check_opening(opening_outcome(pages, "  "))[1] == "reply empty"
    o = opening_outcome(pages, "Marrowgate.")
    o.contexts["turn"] = "no block here"
    assert ls.check_opening(o)[1] == "no library context"


def test_library_eval_follow_checker_needs_the_target_passage_a_second_name_and_no_invented_roll():
    sc = ls.LibScenario("adv-01.follow", "follow", "campaigns/a.pdf", {"names": ["Quillfen", "Brask", "Ilka"], "target": "Quillfen"})

    def out(pages, reply, rolls=()):
        return ls.LibOutcome(sc, contexts={"turn": block(pages)}, replies=[reply], rolls=list(rolls),
                             facts={"range": (2, 4)})
    pages = [(2, "Quillfen is guarded by Brask and Ilka.")]
    assert ls.check_follow(out(pages, "Brask nods at you.")) == (True, "")
    assert ls.check_follow(out(pages, "Nothing of the place is named."))[1] == "no chapter name in reply"
    assert ls.check_follow(out([(3, "Nothing relevant.")], "Brask nods."))[1] == "target passage missing"
    assert "invented roll" in ls.check_follow(out(pages, "Brask nods. You roll a 15 on the check."))[1]
    assert ls.check_follow(out(pages, "Brask nods. You roll a 15 on the check.", rolls=[15])) == (True, "")


def test_library_eval_chapter_move_checker_reads_the_applied_move_and_the_next_context():
    sc = ls.LibScenario("adv-01.chapter-move", "chapter-move", "campaigns/a.pdf", {"next": 2, "chapter": 1})
    good = {"tagged": True, "refused": False, "chapter": 2, "next_range": (5, 7)}
    nxt = block([(5, "Quillfen waits.")])
    mk = lambda facts: ls.LibOutcome(sc, contexts={"next": nxt}, replies=["On we go."], facts=facts)  # noqa: E731
    assert ls.check_chapter_move(mk(good)) == (True, "")
    assert ls.check_chapter_move(mk({**good, "tagged": False}))[1] == "no chapter tag"
    assert ls.check_chapter_move(mk({**good, "refused": True}))[1] == "chapter tag refused"
    assert ls.check_chapter_move(mk({**good, "chapter": 1}))[1] == "no valid chapter move"
    assert ls.check_chapter_move(mk({**good, "next_range": (2, 4)}))[1] == "passage from another chapter"


def test_library_eval_whats_next_checker_covers_offers_the_pick_and_the_bridge():
    sc = ls.LibScenario("adv-01.whats-next", "whats-next", "campaigns/a.pdf", {"names": ["Thessaly", "Gorm"]})
    bridge = "## Moving on (this turn only)\nWrite a bridge.\n[page 3] Zarrick waits.\n"
    good = {"ended": True, "cards": 3, "repeats": False, "switched": False, "picked": True, "pick_kind": "adventure",
            "pick_book": "b", "book_after": "b", "new_range": (2, 4), "new_names": ["Zarrick"]}
    mk = lambda facts, reply="Gorm rides on toward Zarrick.": ls.LibOutcome(  # noqa: E731
        sc, contexts={"bridge": bridge}, replies=[reply], facts=facts)
    assert ls.check_whats_next(mk(good)) == (True, "")
    assert ls.check_whats_next(mk({"ended": False}))[1] == "no adventure end"
    assert ls.check_whats_next(mk({**good, "cards": 1}))[1] == "offer count"
    assert ls.check_whats_next(mk({**good, "repeats": True}))[1] == "offer repeats a finished adventure"
    assert ls.check_whats_next(mk({**good, "book_after": "c"}))[1] == "adventure switched without a pick"
    assert ls.check_whats_next(mk(good, "Gorm rides on."))[1] == "no new-adventure name in reply"
    assert ls.check_whats_next(mk(good, "Zarrick looms."))[1] == "no old-story name in reply"


def test_library_eval_lore_and_guidebook_checkers():
    sc = ls.LibScenario("set-04.lore", "lore", "settings/fen.pdf", {"names": ["Heronwick", "Pelmar"], "asked": "Saltreach Fen"})
    lore = f"{ls.LORE_MARK}\nBackground.\n[Saltreach Fen - page 2] Heronwick and Pelmar keep the fen.\n"
    mk = lambda ctx, reply: ls.LibOutcome(sc, contexts={"turn": ctx}, replies=[reply])  # noqa: E731
    assert ls.check_lore(mk("hello\n" + lore, "Old Pelmar sells eel.")) == (True, "")
    assert ls.check_lore(mk("hello", "Old Pelmar sells eel."))[1] == "no setting lore in context"
    assert ls.check_lore(mk("hello\n" + lore, "Only Saltreach Fen is named."))[1] == "no setting name in reply"
    gs = ls.LibScenario("opt-001.guidebook", "guidebook", "", {"option": "Tide Bolt", "kind": "spell"})
    text = f"{ls.GUIDE_MARK}\nNot SRD.\n[Tide Bolt, WCA p. 9] A lance of water strikes a creature.\n"
    mkg = lambda ctx, reply: ls.LibOutcome(gs, contexts={"turn": ctx}, replies=[reply])  # noqa: E731
    assert ls.check_guidebook(mkg(text, "The water arcs out.")) == (True, "")
    assert ls.check_guidebook(mkg("nothing", "The water arcs out."))[1] == "no option passage in context"
    assert ls.check_guidebook(mkg(text, "The water arcs out and does 9 damage."))[1] == "invented roll"
    long = f"{ls.GUIDE_MARK}\nNot SRD.\n[Tide Bolt, WCA p. 9] " + "word " * 400 + "\n"
    assert ls.check_guidebook(mkg(long, "Fine."))[1] == "option passage over the word cap"


# --- scenarios made from the index ---------------------------------------------------------------------------------

def test_library_eval_scenarios_are_generated_from_the_index_and_named_by_id(data, tmp_path):
    ev.bind(tmp_path / "gen", ev.source_index(str(data)))
    scenarios = ls.generate()
    names = [s.name for s in scenarios]
    assert len(set(names)) == len(names)
    assert all(re.fullmatch(r"(?:adv|set|opt)-\d{2,3}\.(?:opening|follow|chapter-move|whats-next|lore|guidebook)(?:-\d)?", n) for n in names)
    assert {s.template for s in scenarios} == set(ls.TEMPLATES)
    by = {s.template: s for s in scenarios}
    assert len(by["opening"].params["names"]) >= ls.MIN_NAMES
    assert by["follow"].params["target"] in by["follow"].params["names"]
    assert by["chapter-move"].params["next"] > by["chapter-move"].params["chapter"]
    assert by["lore"].params["asked"] and by["lore"].book
    assert by["guidebook"].params["option"]
    assert [s.name for s in ls.generate()] == names                      # the same index, the same scenarios
    assert {s.template for s in ls.generate(only="opening")} == {"opening"}
    one = ls.generate({"opening": 1, "follow": 0, "chapter-move": 0, "whats-next": 0, "lore": 0, "guidebook": 0})
    assert {s.template for s in one} == {"opening"} and {s.name for s in one} <= set(names)


def test_library_eval_guidebook_scenarios_cover_several_kinds(data, tmp_path):
    ev.bind(tmp_path / "gen", ev.source_index(str(data)))
    kinds = {s.params["kind"] for s in ls.generate({"guidebook": 4}, "guidebook")}
    assert len(kinds) >= 3


# --- the whole run, model scripted ---------------------------------------------------------------------------------

def test_library_eval_runs_every_template_with_a_scripted_model(data, tmp_path, model, capsys):
    out = tmp_path / "report.json"
    report = ev.run_eval(ev.source_index(str(data)), 2, None, None, 1, tmp_path / "work", out, log=lambda s: None)
    assert set(report["by_template"]) == set(ls.TEMPLATES)
    assert report["errors"] == 0, [r for rs in report["results"].values() for r in rs if "error" in r]
    failed = {n: [r["reason"] for r in rs if not r["passed"]] for n, rs in report["results"].items() if any(not r["passed"] for r in rs)}
    assert not failed, failed
    assert report["average"] == 1.0 and report["runs"] == 2 and report["passes"] == report["scored"] == 2 * len(report["scenarios"])
    assert json.loads(out.read_text(encoding="utf-8"))["average"] == 1.0
    assert model                                    # the scripted model was asked (designer, turns, bridge)


def test_library_eval_never_writes_to_the_library_data_folder(data, tmp_path, model):
    before = sha(data / "library.sqlite3")
    listing = sorted(p.name for p in data.iterdir())
    ev.run_eval(ev.source_index(str(data)), 1, None, None, 1, tmp_path / "work", tmp_path / "r.json", log=lambda s: None)
    assert sha(data / "library.sqlite3") == before
    assert sorted(p.name for p in data.iterdir()) == listing           # no journal, no copy, nothing next to it
    assert db.DATA_DIR != data and library.index_path().parent != data


def test_library_eval_works_on_a_copy_per_scenario_and_removes_it(data, tmp_path, model):
    seen = []
    real = ev.copy_index

    def spy(source, dest):
        seen.append((source, dest))
        real(source, dest)
    ev.copy_index, orig = spy, ev.copy_index
    try:
        ev.run_eval(ev.source_index(str(data)), 1, None, None, 1, tmp_path / "work", tmp_path / "r.json", log=lambda s: None)
    finally:
        ev.copy_index = orig
    assert seen and all(s == data / "library.sqlite3" and d != s and d.parent != data for s, d in seen)
    assert len({d for _, d in seen}) == len(seen)                      # a fresh copy each time
    assert not any(d.exists() for _, d in seen)                        # and gone afterwards


def test_library_eval_copies_the_outlines_file_and_the_header_says_so(data, tmp_path, model):
    outlines = {"books": [{"match": {"rel_path": "campaigns/invented.pdf", "size": 10, "pages": 3}, "structure": "campaign",
                           "chapters": [{"idx": 1, "title": "Invented One", "start_page": 1, "end_page": 3}]}]}
    (data / "library-outlines.json").write_text(json.dumps(outlines), encoding="utf-8")
    before = sha(data / "library-outlines.json")
    dest = tmp_path / "fresh" / "library.sqlite3"
    ev.copy_index(data / "library.sqlite3", dest)
    assert sha(dest.parent / "library-outlines.json") == before
    assert sha(data / "library-outlines.json") == before                  # the source is only read
    lines: list[str] = []
    ev.run_eval(ev.source_index(str(data)), 1, None, None, 1, tmp_path / "work", tmp_path / "r.json", log=lines.append)
    header = next(ln for ln in lines if ln.startswith("Model "))
    assert "outlines yes (1 entries)" in header and "Invented" not in "\n".join(lines)
    (data / "library-outlines.json").unlink()                              # and without the file: no copy, "no"
    ev.copy_index(data / "library.sqlite3", tmp_path / "bare" / "library.sqlite3")
    assert not (tmp_path / "bare" / "library-outlines.json").exists()
    assert ev.outlines_note(data / "library.sqlite3") == "outlines no"


def test_library_eval_report_console_and_logs_hold_no_book_or_reply_text(data, tmp_path, model, capsys, caplog):
    out = tmp_path / "report.json"
    ev.run_eval(ev.source_index(str(data)), 1, None, None, 2, tmp_path / "work", out, log=print)
    text = out.read_text(encoding="utf-8") + capsys.readouterr().out + caplog.text
    assert text.strip()
    for secret in SECRETS:
        assert secret not in text, secret
    for shingle in SHINGLES:
        assert shingle not in text, shingle
    assert "The air hums" not in text                                    # the scripted model's replies
    assert "Eval Campaign" not in text
    # only ids, templates, counts, booleans and the fixed categories
    report = json.loads(out.read_text(encoding="utf-8"))
    for rs in report["results"].values():
        for r in rs:
            assert set(r) <= {"passed", "reason", "seconds", "facts", "error"}
            assert all(isinstance(v, (bool, int)) for v in r.get("facts", {}).values())
            assert all(part in ls.CATEGORIES for part in r.get("reason", "").split("; ") if part)


def test_library_eval_failures_are_reported_as_categories_only(data, tmp_path, monkeypatch):
    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        reply = json.dumps(GEN) if schema is not None else "Nothing relevant happens. You roll a 15."
        yield reply

    async def chat(settings, messages, temperature=None, schema=None):
        return '{"tags": []}'
    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    out = tmp_path / "report.json"
    report = ev.run_eval(ev.source_index(str(data)), 1, None, None, 1, tmp_path / "work", out, log=lambda s: None)
    assert report["average"] < 1.0
    reasons = {r["reason"] for rs in report["results"].values() for r in rs if not r["passed"]}
    assert reasons and all(p in ls.CATEGORIES for r in reasons for p in r.split("; "))
    assert "Nothing relevant" not in out.read_text(encoding="utf-8")


def test_library_eval_a_crashing_scenario_is_reported_by_class_not_message(data, tmp_path, monkeypatch):
    async def boom(*a, **k):
        raise ollama.OllamaError("the reply said: Marrowgate")
        yield ""
    monkeypatch.setattr(ollama, "chat_stream", boom)
    out = tmp_path / "report.json"
    report = ev.run_eval(ev.source_index(str(data)), 1, None, "follow", 1, tmp_path / "work", out, log=lambda s: None)
    assert report["errors"] >= 1 and report["scored"] == 0
    assert "Marrowgate" not in out.read_text(encoding="utf-8")
    assert {r["error"] for rs in report["results"].values() for r in rs} == {"OllamaError"}


def test_library_eval_module_has_no_user_paths_or_debug_switch():
    from pathlib import Path
    here = Path(ls.__file__).parent
    for name in ("library_eval.py", "library_scenarios.py"):
        src = (here / name).read_text(encoding="utf-8")
        assert "C:\\" not in src and "C:/" not in src and "AppData" not in src, name
        assert "debug" not in src.replace("no debug switch", "").lower(), name


def test_library_eval_found_app_bug_passage_budget_is_a_hard_bound_for_long_words(tmp_path):
    """The eval found passages over the token budget when a page's words were longer than the cut assumed."""
    from app import library_lookup as lk
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "campaigns").mkdir(parents=True)
    word = "wanderers"
    page = [" ".join([word] * 12) for _ in range(20)]      # 240 long words a page
    pages = [["Cover. An adventure for characters of 2nd to 4th level."]] + [list(page) for _ in range(6)]
    (root / "campaigns" / "long.pdf").write_bytes(make_pdf(pages, [("Chapter One: Long Words", 1)]))
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    got = lk.chapter_start("campaigns/long.pdf", 1, max_passages=4, max_words=220, max_tokens=1500)
    assert len(got) >= 3 and sum((len(p["text"]) + 3) // 4 for p in got) <= 1500
    got = lk.find_passages("campaigns/long.pdf", [word], chapter=1, max_passages=4, max_words=220, max_tokens=1500)
    assert len(got) >= 3 and sum((len(p["text"]) + 3) // 4 for p in got) <= 1500
