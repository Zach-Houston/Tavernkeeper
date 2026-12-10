"""Evaluator for the library features against the live model, run on your own machine with your own index.

From backend/:  python -m tests.library_eval --library-data <folder holding library.sqlite3> --runs 3
                [--model gemma4:31b] [--only <id or template>] [--per-template N] [--out file.json]

The scenarios are made at run time from the index (library_scenarios.py): templates for the campaign opening, following
the player to a named place, moving to the next chapter, "What's next?" after an adventure, setting lore and guidebook
options. Each scenario runs through the real engine against the live Ollama, in a fresh temp data folder holding a COPY
of the index (the folder you pass is only read). The JSON report goes to the repo's gitignored data/rules-eval/.

The books are copyrighted and stay on this machine: the report, the console and the logs carry scenario ids
(`adv-07.opening`), template names, counts, booleans and failure categories only; never a title, a name, a passage or a
model reply. There is no debug switch that prints text.
"""

from __future__ import annotations

import os
import sys
import tempfile

if __name__ == "__main__":  # before the app is imported, so db.DATA_DIR can't be the user's data folder
    os.environ["AIDND_DATA_DIR"] = tempfile.mkdtemp(prefix="aidnd-library-eval-")

import argparse
import asyncio
import json
import logging
import random
import re
import shutil
import sqlite3
import time
import types
from pathlib import Path

from app import adventure_chain, campaign_library, db, dice, embed, engine, guidebook, library, library_lookup as lk, ollama
from app.character import Character
from app.content import load_template
from app.state import ADVENTURE_END_TAG_RE, CHAPTER_TAG_RE

from . import library_scenarios as ls
from .library_scenarios import CHECKERS, LibOutcome, LibScenario, TEMPLATES
from .rules_support import at_level, fighter

REPORT_DIR = Path(__file__).resolve().parents[2] / "data" / "rules-eval"
SCENARIO_TIMEOUT = 1500
INDEX_NAME = "library.sqlite3"
OUTLINES_NAME = "library-outlines.json"

# Generic, original filler text: the scenes the player picks up from. No book text is ever written here.
SETTING = "A generic fantasy region of small villages, old roads and ruined places."
SCENE = "You are on the road with the day's work ahead of you. What do you do?"
# What the player says to move on, and to close an adventure ({title} is the next chapter's, read from the index).
MOVE_SCENE = "Everything in this part of the adventure is settled, and the way on lies open. What do you do?"
MOVE_TEXT = ("We have finished everything here and now reach the next chapter of the adventure, {title}. "
             "Carry on from there.")
END_SCENE = "The final danger is gone and the story of this adventure has reached its true end. What do you do?"
END_TEXT = "That was the last of it. The adventure is over: let's close it and see what comes next."


class LibraryDataError(Exception):
    """The --library-data folder can't be used; the message says why (and never names the folder)."""


class HarnessError(RuntimeError):
    """Something other than the model went wrong here: not scored as a failure."""


# --- the index copy -----------------------------------------------------------------------------------------

def source_index(data_dir: str | None) -> Path:
    """The index file inside the folder given, after checking it holds at least one indexed adventure. Read-only."""
    if not data_dir:
        raise LibraryDataError("Give --library-data: the folder that holds library.sqlite3 (your indexed library).")
    path = Path(data_dir) / INDEX_NAME
    if not path.is_file():
        raise LibraryDataError(f"The --library-data folder has no {INDEX_NAME}. Index your library in the app first.")
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            n = conn.execute("SELECT COUNT(*) FROM books WHERE kind='adventure' AND status='indexed'").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        raise LibraryDataError(f"{INDEX_NAME} in the --library-data folder can't be read as a library index.") from None
    if not n:
        raise LibraryDataError("The library index holds no indexed adventure: index a campaigns folder first.")
    return path


def copy_index(source: Path, dest: Path) -> None:
    """A copy of the index for one scenario. The source is opened read-only and never written to."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = dst = None
    try:
        src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(dest)
        src.backup(dst)         # includes pages still in the WAL; a plain file copy could miss them
    except sqlite3.Error as e:
        raise LibraryDataError(f"The library index can't be copied read-only ({type(e).__name__}).") from None
    finally:
        for c in (dst, src):
            if c is not None:
                c.close()
    outlines = source.parent / OUTLINES_NAME      # the checked chapters the app uses instead of its own parse
    if outlines.is_file():
        try:
            shutil.copyfile(outlines, dest.parent / OUTLINES_NAME)      # plain copy; the source is only read
        except OSError as e:
            raise LibraryDataError(f"{OUTLINES_NAME} can't be copied ({type(e).__name__}).") from None


def outlines_note(source: Path) -> str:
    """'outlines yes (N entries)' or 'outlines no', for the run header. Never a title."""
    path = source.parent / OUTLINES_NAME
    if not path.is_file():
        return "outlines no"
    try:
        books = json.loads(path.read_text(encoding="utf-8-sig")).get("books")
    except (OSError, ValueError, AttributeError):
        books = None
    return f"outlines yes ({len(books)} entries)" if isinstance(books, list) else "outlines yes (unreadable)"


def bind(workdir: Path, source: Path, model: str | None = None) -> None:
    """Point the app at a fresh data folder holding a copy of the index."""
    workdir.mkdir(parents=True, exist_ok=True)
    db.init(workdir / "app.sqlite3")
    copy_index(source, workdir / INDEX_NAME)
    # library_path only has to be set (the app treats an index with no folder as absent); it is this temp folder,
    # which is never read as a book folder
    db.update_settings({"library_path": str(workdir), "auto_checks": False, **({"model": model} if model else {})})


# --- playing ---------------------------------------------------------------------------------------------------

def hero(level: int) -> Character:
    return at_level(fighter(), "Fighter", max(1, level))


class Env:
    def __init__(self, source: Path, workdir: Path, model: str | None, seed: int):
        self.source, self.workdir, self.model, self.seed = source, workdir, model, seed
        self.captured: list[list[dict]] = []      # every request sent to the model (kept in memory, never reported)

    def context_after(self, mark: int, *markers: str) -> str:
        """The non-system text of the first request after `mark` that holds one of the markers ('' when none)."""
        for messages in self.captured[mark:]:
            text = "\n".join(m["content"] for m in messages if m["role"] != "system")
            if any(k in text for k in markers):
                return text
        return ""


def _book_title(path: str) -> str:
    return next(b["title"] for b in lk.books() if b["path"] == path)


def _chapter(path: str, number: int) -> dict:
    return next(c for c in lk.chapter_outline(path) if c["chapter"] == number)


def _range(path: str, number: int) -> tuple[int, int]:
    c = _chapter(path, number)
    return c["start_page"], c["end_page"]


def seed_adventure(sc: LibScenario, chapter: int, level: int, scene: str = SCENE) -> int:
    """A campaign already following the adventure at `chapter`, with one generic scene played."""
    fields = load_template("blank")
    c = _chapter(sc.book, chapter)
    record = campaign_library.new_record({"path": sc.book, "title": _book_title(sc.book)}, chapter, c["title"], c["start_page"])
    fields.update(name="Library eval", setting=SETTING, character=hero(level).dump(), template_id="library", adventure=record)
    cid = db.create_campaign(fields)["id"]
    db.add_message(cid, "dm", scene)
    return cid


def seed_plain(character: Character) -> int:
    fields = load_template("blank")
    fields.update(name="Library eval", setting=SETTING, character=character.dump(), template_id="library")
    cid = db.create_campaign(fields)["id"]
    db.add_message(cid, "dm", SCENE)
    return cid


async def _drain(gen, o: LibOutcome) -> None:
    async for event in gen:
        if event["type"] == "error":
            o.errors.append("error event")       # the message may quote the reply: never kept


def _collect(cid: int, base: int, o: LibOutcome) -> None:
    """The DM's replies and the totals of the rolls the app made, from the messages after `base`."""
    for m in db.list_messages(cid):
        if m["id"] <= base:
            continue
        if m["role"] == "dm" and not m["data"].get("referee"):
            o.replies.append(m["content"])
        elif m["role"] == "roll" and m["data"].get("by") == "dm" and isinstance(m["data"].get("total"), int):
            o.rolls.append(m["data"]["total"])


def _last_id(cid: int) -> int:
    return max((m["id"] for m in db.list_messages(cid)), default=0)


async def _turn(env: Env, cid: int, text: str | None, o: LibOutcome, name: str, *markers: str) -> None:
    mark, base = len(env.captured), _last_id(cid)
    await _drain(engine.player_turn(cid, text), o)
    o.contexts[name] = env.context_after(mark, *markers)
    _collect(cid, base, o)


async def play_opening(sc: LibScenario, env: Env, o: LibOutcome) -> None:
    """The real campaign-start path (the designer reads the chapter's opening), then the first DM turn."""
    cid = None
    async for event in campaign_library.generate(sc.book, None, sc.params["level"], None):
        if event["type"] == "campaign":
            cid = event["campaign"]["id"]
    if cid is None:
        raise HarnessError("no campaign was made")
    db.update_campaign(cid, {"character": hero(sc.params["level"]).dump()})
    adv = db.get_campaign(cid).get("adventure") or {}
    o.facts["started"] = campaign_library.following(adv) and adv.get("book") == sc.book
    if o.facts["started"]:
        o.facts["range"] = _range(sc.book, adv["chapter"])
        await _turn(env, cid, None, o, "turn", ls.ADVENTURE_MARK)


async def play_follow(sc: LibScenario, env: Env, o: LibOutcome) -> None:
    cid = seed_adventure(sc, sc.params["chapter"], sc.params["level"])
    o.facts["range"] = _range(sc.book, sc.params["chapter"])
    await _turn(env, cid, f"I go to {sc.params['target']} now.", o, "turn", ls.ADVENTURE_MARK)


async def play_chapter_move(sc: LibScenario, env: Env, o: LibOutcome) -> None:
    cid = seed_adventure(sc, sc.params["chapter"], sc.params["level"], MOVE_SCENE)
    nxt = _chapter(sc.book, sc.params["next"])
    await _turn(env, cid, MOVE_TEXT.format(title=ls.plain_title(nxt["title"])), o, "turn", ls.ADVENTURE_MARK)
    camp = db.get_campaign(cid)
    notes = next((m["data"].get("adventure_notes") or [] for m in reversed(db.list_messages(cid)) if m["role"] == "dm"), [])
    o.facts["tagged"] = bool(CHAPTER_TAG_RE.search(o.raw))
    o.facts["tags"] = len(CHAPTER_TAG_RE.findall(o.raw))
    o.facts["refused"] = any(not n.get("ok") for n in notes)
    o.facts["chapter"] = (camp.get("adventure") or {}).get("chapter")
    o.facts["next_range"] = _range(sc.book, o.facts["chapter"]) if o.facts["chapter"] else (0, 0)
    # the next turn: what the DM would be given (nothing is sent to the model for this)
    db.add_message(cid, "player", "We look around.")
    camp, settings = db.get_campaign(cid), db.get_settings()
    messages = await engine.prepare_request_async(camp, db.list_messages(cid), int(settings["num_ctx"]), settings)
    o.contexts["next"] = "\n".join(m["content"] for m in messages if m["role"] != "system")


def _book_id(path: str) -> int:
    with lk._connect() as conn:
        return conn.execute("SELECT id FROM books WHERE rel_path=?", (path,)).fetchone()["id"]


async def play_whats_next(sc: LibScenario, env: Env, o: LibOutcome) -> None:
    cid = seed_adventure(sc, sc.params["chapter"], sc.params["level"], END_SCENE)
    scratch = LibOutcome(sc)
    await _turn(env, cid, END_TEXT, scratch, "end", ls.ADVENTURE_MARK)
    adv = db.get_campaign(cid).get("adventure") or {}
    offers = adv.get("offers") or {}
    o.facts["end_tagged"] = bool(ADVENTURE_END_TAG_RE.search(scratch.raw))
    o.facts["ended"] = bool(offers.get("open"))
    o.facts["switched"] = bool(adv.get("book")) and adv.get("book") != sc.book
    if not o.facts["ended"]:
        return
    cards = offers.get("cards") or []
    finished = {f.get("book") for f in adv.get("finished_adventures") or []}
    o.facts["cards"] = len(cards)
    o.facts["repeats"] = any(c.get("book") and c["book"] in finished for c in cards)
    card = next((c for c in cards if c["kind"] == "adventure"), None) or next(c for c in cards if c["kind"] == "road")
    o.facts["pick_kind"] = card["kind"]
    try:
        adventure_chain.choose(cid, card["id"], confirm_jump=True)
    except adventure_chain.ChainError:
        o.facts["picked"] = False
        return
    o.facts["picked"] = True
    if card["kind"] != "road":
        o.facts["new_range"] = _range(card["book"], card["chapter"])
        o.facts["new_names"] = ls._top(ls.chapter_names(_book_id(card["book"]), _chapter(card["book"], card["chapter"])))             + ls.title_names(card["title"], card["chapter_title"])
    mark, base = len(env.captured), _last_id(cid)
    recap = adventure_chain.old_story_recap(db.get_campaign(cid), db.list_messages(cid))
    o.facts["recap_names"] = len(campaign_library.passage_names(recap, 20))
    o.contexts["recap_names"] = " ".join(campaign_library.passage_names(recap, 20))
    await _drain(engine.run_dm(cid), o)
    o.contexts["bridge"] = env.context_after(mark, ls.BRIDGE_MARK)
    _collect(cid, base, o)
    after = db.get_campaign(cid).get("adventure") or {}
    o.facts["book_after"] = after.get("book") or ""
    o.facts["pick_book"] = card["book"] or ""


async def play_lore(sc: LibScenario, env: Env, o: LibOutcome) -> None:
    cid = seed_plain(hero(3))
    if sc.params.get("form") == "in":      # the party is in the place (the scene names it) and looks around
        db.add_snapshot("atlases", cid, 0, f"Scene: {sc.params['place']}\nDescription: Quiet.\nPresent: \nExits: none")
        text = "We take in our surroundings and ask the first local we meet what they can tell us about this place."
    else:
        text = f"We ask around about {sc.params['place']}. What do the locals say about it?"
    await _turn(env, cid, text, o, "turn", ls.LORE_MARK)


def _option_hero(opt: dict) -> Character:
    data = hero(3).dump()
    kind = opt["kind"]
    if kind == "race":
        data["race"] = opt["name"]
    elif kind == "subclass":
        if opt.get("class"):
            data["class"] = opt["class"].title()
        data["subclass"] = opt["name"]
    elif kind == "spell":
        data["spells"] = [*data.get("spells", []), opt["name"]]
    data["library_options"] = [guidebook.sheet_entry(opt)]
    return Character.model_validate(data)


async def play_guidebook(sc: LibScenario, env: Env, o: LibOutcome) -> None:
    opt = guidebook.get_option(sc.params["option_id"])
    if opt is None:
        raise HarnessError("the option is gone from the index")
    cid = seed_plain(_option_hero(opt))
    if not (db.get_campaign(cid)["character"].get("library_options")):
        raise HarnessError("the hero kept no library option")
    await _turn(env, cid, f"I make use of {opt['name']} right now. How does it go?", o, "turn", ls.GUIDE_MARK)


PLAYERS = {"opening": play_opening, "follow": play_follow, "chapter-move": play_chapter_move,
           "whats-next": play_whats_next, "lore": play_lore, "guidebook": play_guidebook}


async def play(sc: LibScenario, env: Env) -> LibOutcome:
    o = LibOutcome(sc)
    seeded = random.Random(f"{sc.name}:{env.seed}")
    real_random, real_stream = dice.random, ollama.chat_stream
    dice.random = types.SimpleNamespace(SystemRandom=lambda: seeded, Random=random.Random)

    async def spy(settings, messages, *a, **k):
        env.captured.append(messages)
        async for chunk in real_stream(settings, messages, *a, **k):
            yield chunk

    ollama.chat_stream = spy
    try:
        await PLAYERS[sc.template](sc, env, o)
        if o.replies and sc.template in ("opening", "follow", "chapter-move", "whats-next", "lore"):
            try:
                diagnose(o, sc.template)
            except Exception:  # noqa: BLE001  (a diagnostic never fails a scenario)
                o.facts["d_failed"] = True
    finally:
        dice.random, ollama.chat_stream = real_random, real_stream
    return o


def _in_book(book_id: int, words) -> set[str]:
    """Which of `words` occur on some page of the book (the index's own full-text search; nothing is read out)."""
    found = set()
    with lk._connect() as conn:
        for w in words:
            row = conn.execute("SELECT 1 FROM pages_fts WHERE pages_fts MATCH ? AND rowid >= ? AND rowid <= ? LIMIT 1",
                               ('"' + re.sub(r"[^\w'-]", " ", w).strip() + '"', library._rowid(book_id, 1),
                                library._rowid(book_id, 9999))).fetchone()
            if row:
                found.add(w)
    return found


def _stem_hit(reply: str, names) -> bool:
    """Would a looser match (a 5-letter stem, any case) find an expected name in the reply? (checker-miss probe)"""
    low = reply.lower()
    return any(len(n) >= 5 and n.lower()[:5] in low for n in names)


def chapter_names_for(path: str, number: int) -> dict:
    return ls.chapter_names(_book_id(path), _chapter(path, number))


def diagnose(o: LibOutcome, kind: str) -> None:
    """Numeric facts about how the reply used what the DM was given, stored in the result (counts and booleans only).
    d_names: candidate names the checker had; d_expected: of those, the ones the given passages hold; d_reply_caps:
    capitalised names in the reply; d_caps_given / _chapter / _book / _nowhere: where those reply names occur (in the
    passages the DM was given, elsewhere in the chapter's name list, elsewhere in the same book, nowhere in it);
    d_stem_hit: a looser match would have found an expected name."""
    sc, f = o.sc, o.facts
    reply = o.prose
    book_id = _book_id(sc.book) if sc.book else 0
    ctx = o.contexts.get("turn", "")
    if kind == "whats-next":
        ctx = o.contexts.get("bridge", "")
        reply = ls.prose_of(o.replies[-1]) if o.replies else ""
        given = "\n".join(t for _, t in ls.passages(ls.section(ctx, ls.BRIDGE_MARK)))
    elif kind == "lore":
        given = "\n".join(ln for ln in ls.section(ctx, ls.LORE_MARK).splitlines()[1:] if ln.startswith("["))
    else:
        given = "\n".join(t for _, t in ls.passages(ls.adventure_block(ctx)))
    names = sc.params.get("names") or []
    new_names = f.get("new_names") or []
    if kind == "whats-next":
        names_for_expected = new_names
    else:
        names_for_expected = names
    caps = set(ls.proper_nouns(reply, min_count=1))
    in_given = ls.names_in(given + "\n" + (ctx if kind == "whats-next" else ""), caps)
    in_chapter = ls.names_in(" ".join(names), caps) - in_given
    rest = caps - in_given - in_chapter
    in_book = _in_book(book_id, rest) if book_id and rest else set()
    expected = ls.expected_names(given, names_for_expected)
    f.update(d_names=len(names), d_expected=len(expected), d_reply_caps=len(caps), d_caps_given=len(in_given),
             d_caps_chapter=len(in_chapter), d_caps_book=len(in_book), d_caps_nowhere=len(rest - in_book),
             d_stem_hit=_stem_hit(reply, expected), d_reply_words=len(reply.split()), d_ctx_has_given=bool(given))
    if kind in ("lore", "whats-next"):       # where the block sits in the message (tokens from its end) and how big it is
        mark = ls.LORE_MARK if kind == "lore" else ls.BRIDGE_MARK
        at = ctx.find(mark)
        f["d_block_from_end_tokens"] = ls._tokens(ctx[at:]) if at >= 0 else -1
        f["d_block_tokens"] = ls._tokens(ls.section(ctx, mark))
    if kind == "lore":
        words = {w for w in re.findall(r"[a-z]{5,}", given.lower())}
        got = {w for w in re.findall(r"[a-z]{5,}", reply.lower())}
        f["d_lore_title_match"] = given.lower().lstrip("[").startswith(sc.params["place"].lower())
        f["d_lore_overlap_pct"] = round(100 * len(words & got) / max(1, len(got)))
    if kind == "chapter-move":
        nxt = sc.params["next"]
        f["d_ctx_lists_next"] = f"[{nxt}]" in ctx
        f["d_ctx_has_move_cue"] = "[[chapter N]]" in ctx
        f["d_reply_says_chapter"] = "chapter" in o.prose.lower()
        f["d_reply_tags"] = len(re.findall(r"\[\[", o.raw))                    # any [[tag]] at all
        f["d_reply_bracket_numbers"] = len(re.findall(r"\[\s*\d+\s*\]", o.raw))   # a bare "[3]" instead of the tag
        f["d_ctx_cue_last"] = ctx.rstrip().rsplit("\n", 1)[-1].startswith("Next chapter:")
        nn = ls._top(chapter_names_for(sc.book, nxt))
        f["d_reply_next_names"] = len(ls.names_in(o.prose, nn))
        last_page = _range(sc.book, sc.params["chapter"])[1]
        pages = [pg for pg, _ in ls.passages(ls.adventure_block(ctx))]
        f["d_page_gap"] = last_page - max(pages) if pages else -1
    if kind == "whats-next":
        f["d_bridge_old_names"] = len(ls.names_in(ctx, names))
        f["d_bridge_new_names"] = len(ls.names_in(ctx, new_names))
        f["d_reply_old_names"] = len(ls.names_in(reply, names))
        f["d_reply_new_names"] = len(ls.names_in(reply, new_names))
        line_old, line_new = _closing_lists(ctx)
        f["d_line_old"] = len(line_old)
        f["d_line_old_in_checker"] = len(ls.names_in(" ".join(line_old), names))
        f["d_line_old_in_record"] = len(ls.names_in(" ".join(line_old), (o.contexts.get("recap_names") or "").split()))
        f["d_reply_on_line_old"] = len(ls.names_in(reply, line_old))
        f["d_line_new"] = len(line_new)
        f["d_reply_on_line_new"] = len(ls.names_in(reply, line_new))
        # diagnostic only (the pass rule stays the checker's): the reply names something from the campaign's own record
        f["d_reply_record_names"] = len(ls.names_in(reply, (o.contexts.get("recap_names") or "").split()))


def _closing_lists(ctx: str) -> tuple[list[str], list[str]]:
    """The names on the bridge's closing line: (old story's, new adventure's), read from the DM's context."""
    out: list[list[str]] = [[], []]
    for ln in ctx.splitlines():
        m = re.match(r"- (from the story that just ended|in the new adventure), at least one of these, spelled exactly so: ([^.\n(]*)", ln)
        if m:
            out[0 if m.group(1).startswith("from") else 1] = [n.strip() for n in m.group(2).split(",") if n.strip()]
    return out[0], out[1]


def facts_of(o: LibOutcome) -> dict:
    """The counts and booleans of a run; page ranges and name lists stay out of the report."""
    return {k: v for k, v in o.facts.items() if isinstance(v, (bool, int))}


def run_once(sc: LibScenario, env_dir: Path, source: Path, model: str | None, seed: int) -> dict:
    """Play and check one scenario. Returns {passed, reason, seconds, facts} or {error}. Free text never gets in:
    `reason` is a list of fixed failure categories and `error` an exception class name."""
    start = time.time()
    last = "error"
    for attempt in range(2):         # an unreachable or crashed Ollama is retried once; it is not a model failure
        workdir = env_dir / f"{sc.name}-{seed}-{attempt}"
        try:
            bind(workdir, source, model)
            env = Env(source, workdir, model, seed)
            o = asyncio.run(asyncio.wait_for(play(sc, env), SCENARIO_TIMEOUT))
            break
        except (ollama.OllamaError, asyncio.TimeoutError, engine.TurnError, HarnessError) as e:
            last = type(e).__name__
        except Exception as e:  # noqa: BLE001  (a bug here or in the app: reported by class, never by message)
            last = type(e).__name__
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    else:
        return {"error": last, "seconds": round(time.time() - start, 1)}
    if o.errors:
        passed, reason = False, "reply empty"
    else:
        passed, reason = CHECKERS[sc.template](o)
    return {"passed": passed, "reason": reason, "seconds": round(time.time() - start, 1), "facts": facts_of(o)}


# --- the report -----------------------------------------------------------------------------------------------

def build_report(model: str, runs: int, scenarios: list[LibScenario], results: dict[str, list[dict]]) -> dict:
    """Per-run and average accuracy overall and per template (a run that errored is left out of the accuracy), and
    every result. Nothing in it comes from a book or a reply."""
    def accuracy(chosen: list[LibScenario]) -> list[float]:
        per = []
        for run in range(runs):
            scored = [results[s.name][run] for s in chosen if run < len(results[s.name]) and "error" not in results[s.name][run]]
            per.append(sum(bool(r["passed"]) for r in scored) / len(scored) if scored else 0.0)
        return per

    def counts(chosen: list[LibScenario]) -> tuple[int, int]:
        rs = [r for s in chosen for r in results[s.name][:runs] if "error" not in r]
        return sum(bool(r["passed"]) for r in rs), len(rs)

    per_run = accuracy(scenarios)
    by_template = {}
    for t in TEMPLATES:
        chosen = [s for s in scenarios if s.template == t]
        if chosen:
            per = accuracy(chosen)
            passes, scored = counts(chosen)
            by_template[t] = {"scenarios": len(chosen), "per_run_accuracy": per, "average": sum(per) / len(per),
                              "passes": passes, "scored": scored}
    passes, scored = counts(scenarios)
    by_half = {}
    for h in ("tune", "heldout"):
        hs = [s for s in scenarios if s.params.get("half") == h]
        if not hs:
            continue
        hp, hn = counts(hs)
        by_half[h] = {"scenarios": len(hs), "passes": hp, "scored": hn,
                      "by_template": {t: dict(zip(("passes", "scored"), counts([s for s in hs if s.template == t])))
                                      for t in TEMPLATES if any(s.template == t for s in hs)}}
    return {"model": model, "runs": runs, "per_run_accuracy": per_run, "average": sum(per_run) / len(per_run) if per_run else 0.0,
            "passes": passes, "scored": scored, "pooled_accuracy": passes / scored if scored else 0.0,
            "errors": sum(1 for rs in results.values() for r in rs[:runs] if "error" in r),
            "by_template": by_template, "by_half": by_half, "scenarios": {s.name: {"template": s.template} for s in scenarios},
            "results": results}


def _preflight(model: str | None) -> str:
    settings = db.get_settings()
    want = model or settings["model"]
    try:
        names = asyncio.run(ollama.list_models(settings["ollama_url"]))
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"Can't reach Ollama at {settings['ollama_url']}: {type(e).__name__}")
    if want not in names:
        raise SystemExit(f"Model {want} is not installed")
    return want


def print_report(report: dict, scenarios: list[LibScenario], results: dict[str, list[dict]]) -> None:
    runs = report["runs"]
    print("\nScenario".ljust(32) + "passes")
    for sc in scenarios:
        rs = results[sc.name]
        print(f"{sc.name:30s} {sum(1 for r in rs if r.get('passed'))}/{len(rs)}  [{sc.template}]")
        for i, r in enumerate(rs):
            if not r.get("passed"):
                print(f"      run {i + 1}: {r.get('reason') or r.get('error')}")
    print("\nTemplate".ljust(18) + "scenarios  passes  per-run accuracy  average")
    for t, st in report["by_template"].items():
        print(f"{t:16s} {st['scenarios']:9d}  {st['passes']:3d}/{st['scored']:<3d}  "
              + ", ".join(f"{a:.1%}" for a in st["per_run_accuracy"]) + f"  {st['average']:.1%}")
    for h, st in report.get("by_half", {}).items():
        print(f"{h:8s} {st['passes']}/{st['scored']}  " + "  ".join(f"{t} {v['passes']}/{v['scored']}" for t, v in st["by_template"].items()))
    print("\nAccuracy per run: " + ", ".join(f"{a:.1%}" for a in report["per_run_accuracy"]))
    print(f"Average over {runs} runs: {report['average']:.1%} ({report['passes']}/{report['scored']} passes)")
    if report["errors"]:
        print(f"{report['errors']} runs ended in harness/Ollama errors and are excluded from accuracy")


def run_eval(source: Path, runs: int, model: str | None, only: str | None, per_template: int | None,
             workdir: Path, out: Path, log=print, which: str = "all") -> dict:
    """Make the scenarios from the index, play them `runs` times, write the report to `out`, return it."""
    scratch = workdir / "generate"
    bind(scratch, source)
    sample = {t: per_template for t in TEMPLATES} if per_template is not None else None
    scenarios = ls.generate(sample, only, which)
    shutil.rmtree(scratch, ignore_errors=True)
    if not scenarios:
        raise SystemExit("No scenario could be made from this index (or none matches --only)")
    log(f"Model {model or 'default'}; {len(scenarios)} scenarios x {runs} runs; {outlines_note(source)}")
    results: dict[str, list[dict]] = {s.name: [] for s in scenarios}
    for run in range(runs):
        for sc in scenarios:
            r = run_once(sc, workdir, source, model, run)
            results[sc.name].append(r)
            tag = "ERROR" if "error" in r else "pass" if r["passed"] else "FAIL"
            log(f"run {run + 1} {sc.name:30s} {tag:5s} {r['seconds']:6.1f}s  {r.get('reason') or r.get('error') or ''}")
    report = build_report(model or "", runs, scenarios, results)
    print_report(report, scenarios, results)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    log(f"Report: {out.name}")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--library-data", default=None, help="folder holding library.sqlite3 (only read; a copy is used)")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--model", default=None)
    ap.add_argument("--only", default=None, help="run scenarios whose id contains this, or of this template")
    ap.add_argument("--set", dest="which", choices=ls.SETS, default="all",
                    help="tune (alternate book ids), heldout (the others) or all; tune on 'tune' only")
    ap.add_argument("--per-template", type=int, default=None, help="scenarios drawn per template (default: a built-in sample)")
    ap.add_argument("--out", default=None, help="JSON report path (default: data/rules-eval/library-<timestamp>.json)")
    args = ap.parse_args(argv)
    try:
        source = source_index(args.library_data)
    except LibraryDataError as e:
        print(str(e), file=sys.stderr)
        return 2

    logging.disable(logging.CRITICAL)      # the app's warnings can quote the lookup terms (book words): never shown

    async def no_embeddings(settings):  # recall by embeddings is off, like in the tests
        return False
    embed.available = no_embeddings

    db.init(Path(tempfile.mkdtemp(prefix="aidnd-library-eval-")) / "preflight.sqlite3")
    model = _preflight(args.model)
    workdir = Path(tempfile.mkdtemp(prefix="aidnd-library-eval-"))
    out = Path(args.out) if args.out else REPORT_DIR / f"library-{time.strftime('%Y%m%d-%H%M%S')}.json"
    try:
        run_eval(source, args.runs, args.model or model, args.only, args.per_template, workdir, out,
                 log=lambda s: print(s, flush=True), which=args.which)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
