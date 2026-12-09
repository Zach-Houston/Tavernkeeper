"""Options from the user's own guidebooks: races, subclasses, spells and feats the wizard and level-up can offer.

When a guidebook (a book from the library's `guidebooks/` folder) is indexed, `extract_options` finds its
options and stores them, with the page, a short excerpt (at most 30 words, for the picker only) and, for
subclasses, the class and, for spells, the spell level, in the `options` table of the library index. It is
best effort and conservative: the PDF outline (any depth) is used first, then the stored page text, and
anything uncertain is skipped. An option whose name is an SRD name is never repeated.

    - races: the entries of a section titled like races / species / lineages / origins (or, without such
      entries, a heading followed by "Ability Score Increase");
    - subclasses: the entries of a section titled like subclasses / archetypes / paths / colleges /
      domains / circles / oaths / patrons / traditions, or of a section named after one of the twelve
      SRD classes whose title reads like a subclass ("Path of ...", "College of ..."); the class comes
      from the section title and unknown classes are skipped;
    - spells: a heading followed by a spell level line ("1st-level evocation", "Evocation cantrip",
      "Level 1 Evocation"), inside spell sections (or anywhere when the book has none);
    - feats: the entries of a section titled like feats (or a heading followed by "Prerequisite").

The app models none of these rules: every option is `dm_adjudicates`, shown with the initials of its book.
What the app does with one: the player's explicit picks are recorded on the sheet (see `Character.library_options`),
a library spell is learned and cast like any spell (slots are spent as usual), and when the player's message
names one of the hero's library options the DM gets one capped passage for it in the per-turn part of the
prompt (`turn_text`, only while `library_lookup.library_allowed`). The API lists options by kind, with
the short excerpt: it is the user's own book on the user's own machine, and it is never logged or committed.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import sqlite3
import time
from functools import lru_cache

from fastapi import APIRouter, Query

from . import db, library, library_lookup as lk, progression, rules
from .content import SRD_DIR

router = APIRouter()
log = logging.getLogger(__name__)

KINDS = ("race", "subclass", "spell", "feat")
EXCERPT_WORDS = 30
MAX_PER_KIND = 400
TURN_OPTIONS = 2            # options whose passage is added in one turn
TURN_WORDS = 140
TURN_TOKENS = 450

_CLASS_RE = re.compile(r"\b(" + "|".join(progression.CLASS_IDS) + r")s?\b", re.I)
_RACE_SEC = re.compile(r"\b(races?|species|lineages?|heritages?|ancestr(?:y|ies))\b", re.I)
_SUB_SEC = re.compile(r"\b(sub-?class(?:es)?|archetypes?|paths?|colleges?|domains?|circles?|oaths?|patrons?|"
                      r"traditions?|schools?|orders?|conclaves?|ways?)\b", re.I)
_SPELL_SEC = re.compile(r"\b(spells?|cantrips?)\b", re.I)
_FEAT_SEC = re.compile(r"\bfeats?\b", re.I)
_SUB_NAME = re.compile(r"^(?:the\s+)?(?:path|college|circle|oath|way|school|order|conclave|tradition|archetype|"
                       r"patron|domain)s?\s+(?:of|to)\b|\b(?:domain|archetype|patron|conclave|oath)$", re.I)
_SCHOOLS = "abjuration|conjuration|divination|enchantment|evocation|illusion|necromancy|transmutation"
_SPELL_LEVEL = [
    (re.compile(rf"^\s*(\d)(?:st|nd|rd|th)[- ]level\s+(?:{_SCHOOLS})\b", re.I), 1),
    (re.compile(rf"^\s*level\s+(\d)\s+(?:{_SCHOOLS})\b", re.I), 1),
    (re.compile(rf"^\s*(?:{_SCHOOLS})\s+cantrip\b", re.I), 0),
    (re.compile(rf"^\s*cantrip\s+(?:{_SCHOOLS})\b", re.I), 0),
]
_STOP = {
    "introduction", "overview", "features", "class features", "traits", "racial traits", "spells", "spell list",
    "spell lists", "spell descriptions", "feats", "races", "species", "subclasses", "archetypes", "options",
    "equipment", "backgrounds", "tables", "index", "credits", "contents", "table of contents", "new spells",
    "optional rules", "character options", "classes", "class", "hit points", "proficiencies", "starting equipment",
    "multiclassing", "description", "names", "personality", "using this book", "how to use this book", "summary",
    "lineages", "origins", "heritages", "ancestries", "paths", "domains", "circles", "oaths", "patrons", "colleges",
    "traditions", "spellcasting", "subraces", "sub-races", "subclass", "sample", "ability score increase", "age", "size", "speed", "languages",
}
_ABILITY_LINE = re.compile(r"^\s*ability score increase", re.I)
_PREREQ_LINE = re.compile(r"^\s*prerequisites?\b", re.I)
_SUBCLASS_HINT = re.compile(r"\b(sub-?class|archetype)\b", re.I)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


# --- SRD names (an option with one of these is not repeated) ---------------------------------------------

@lru_cache
def _srd_names() -> dict[str, frozenset[str]]:
    races = json.loads((SRD_DIR / "races.json").read_text(encoding="utf-8"))
    race_names = {_norm(x) for r in races for x in (r["name"], r.get("race", ""), r["id"]) if x}
    sub_names = set()
    for cid in progression.CLASS_IDS:
        sub = progression.data()["classes"][cid]["subclass"]
        sub_names |= {_norm(sub["name"]), _norm(sub["key"]), _norm(sub["key"].removeprefix("the "))}
    return {"race": frozenset(race_names | {"halfelf", "halforc", "tiefling", "dragonborn"}),
            "subclass": frozenset(sub_names),
            "spell": frozenset(rules.srd_spells()), "feat": frozenset({"grappler"})}


# --- reading the outline -----------------------------------------------------------------------------------

def _full_outline(doc, pages: int) -> list[tuple[int, str, int]]:
    """(level, title, 1-based page) of every bookmark, in document order; [] when there is none."""
    try:
        out = []
        for it in doc.get_toc():
            dest = it.get_dest()
            index = dest.get_index() if dest else None
            title = re.sub(r"\s+", " ", (it.get_title() or "")).strip()
            if title and index is not None and 0 <= index < pages:
                out.append((int(it.level), title, index + 1))
        return out
    except Exception:
        return []


def _tree(entries: list[tuple[int, str, int]], pages: int) -> list[dict]:
    nodes: list[dict] = []
    stack: list[int] = []
    for i, (level, title, page) in enumerate(entries):
        while stack and nodes[stack[-1]]["level"] >= level:
            stack.pop()
        nodes.append({"i": i, "level": level, "title": title, "start": page, "end": pages,
                      "parent": stack[-1] if stack else None})
        stack.append(i)
    for i, n in enumerate(nodes):
        nxt = next((m for m in nodes[i + 1:] if m["level"] <= n["level"]), None)
        n["end"] = max(n["start"], nxt["start"] - 1) if nxt else pages
    return nodes


def _classes_in(title: str) -> set[str]:
    return {m.group(1).lower() for m in _CLASS_RE.finditer(title)}


def _class_of(nodes: list[dict], node: dict) -> str:
    """The one class named by this section's title or, failing that, its nearest ancestor's ('' if unclear)."""
    n: dict | None = node
    while n is not None:
        found = _classes_in(n["title"])
        if len(found) == 1:
            return next(iter(found))
        if len(found) > 1:
            return ""
        n = nodes[n["parent"]] if n["parent"] is not None else None
    return ""


# --- names -----------------------------------------------------------------------------------------------------

def _clean_name(title: str) -> str:
    t = re.sub(r"^\s*(?:\d+|[ivxl]+)[.)]\s+", "", title)
    t = re.sub(r"\s+", " ", t).strip(" .:;-–—")
    return t


def _plausible(name: str, kind: str = "") -> bool:
    n = _clean_name(name)
    if not 2 <= len(n) <= 50 or len(n.split()) > 7 or not n[0].isalnum() or n[0].islower():
        return False
    if n.endswith((".", ",", "!", "?")) or n.lower() in _STOP or n.lower().startswith(("chapter ", "appendix", "introduction")):
        return False
    if re.search(r"\b(?:level|features?|traits?)$", n, re.I) and kind != "feat":
        return False
    if kind == "subclass" and _norm(n) in set(progression.CLASS_IDS):
        return False
    return True


def _spell_level(line: str) -> int | None:
    for pat, numbered in _SPELL_LEVEL:
        m = pat.match(line)
        if m:
            lv = int(m.group(1)) if numbered else 0
            return lv if (1 if numbered else 0) <= lv <= 9 else None
    return None


# --- the extraction ------------------------------------------------------------------------------------

class _Book:
    """The stored text of one book by page, as non-empty lines."""

    def __init__(self, conn: sqlite3.Connection, book_id: int, pages: int):
        self.pages = pages
        self.lines = {p: [ln.strip() for ln in t.split("\n") if ln.strip()]
                      for p, t in library._page_texts(conn, book_id, 1, pages)}

    def excerpt(self, page: int, after: int, words: int = EXCERPT_WORDS, stop: int | None = None) -> str:
        """The first `words` words after line `after` of the page (carrying on into the next page unless
        `stop`, the index of the line the entry ends before, says where it ends)."""
        lines = self.lines.get(page, [])
        text = " ".join(lines[after + 1:stop] if stop is not None else lines[after + 1:] + self.lines.get(page + 1, [])[:6])
        return " ".join(text.split()[:words])

    def locate(self, page: int, title: str) -> int:
        want = _norm(_clean_name(title))
        for i, ln in enumerate(self.lines.get(page, [])[:40]):
            if _norm(ln) == want or (want and _norm(ln).startswith(want) and len(ln) < len(title) + 12):
                return i
        return -1


class _Found:
    def __init__(self, book_id: int):
        self.book_id = book_id
        self.rows: dict[tuple, tuple] = {}
        self.per_kind: dict[str, int] = {}

    def add(self, kind: str, name: str, cls: str, level: int | None, page: int, excerpt: str) -> None:
        name = _clean_name(name)
        if not _plausible(name, kind) or _norm(name) in _srd_names()[kind]:
            return
        key = (kind, _norm(name), cls)
        if key in self.rows or self.per_kind.get(kind, 0) >= MAX_PER_KIND:
            return
        self.per_kind[kind] = self.per_kind.get(kind, 0) + 1
        self.rows[key] = (self.book_id, kind, name, cls, level, page, excerpt)


def _children(nodes: list[dict], node: dict) -> list[dict]:
    return [n for n in nodes if n["parent"] == node["i"]]


def _scan_spells(book: _Book, found: _Found, first: int, last: int) -> None:
    for page in range(max(1, first), min(book.pages, last) + 1):
        lines = book.lines.get(page, [])
        for k in range(1, len(lines)):
            lv = _spell_level(lines[k])
            if lv is None or _spell_level(lines[k - 1]) is not None:
                continue
            nxt = next((j - 1 for j in range(k + 1, len(lines)) if _spell_level(lines[j]) is not None), None)  # the next spell's heading
            found.add("spell", lines[k - 1], "", lv, page, book.excerpt(page, k, stop=nxt if nxt is not None else len(lines)))


def _scan_heads(book: _Book, found: _Found, kind: str, first: int, last: int, cls: str = "") -> None:
    """Headings found in the page text: a short line before 'Ability Score Increase' (race), before
    'Prerequisite' (feat), or a line that reads like a subclass name (subclass: the class is the last
    class-name line seen, else `cls`)."""
    here = cls
    for page in range(max(1, first), min(book.pages, last) + 1):
        lines = book.lines.get(page, [])
        for k, ln in enumerate(lines):
            if kind == "subclass":
                word = ln.lower().rstrip("s")
                if len(ln) <= 30 and word in progression.CLASS_IDS:
                    here = word
                elif here and len(ln) <= 50 and _SUB_NAME.search(ln) and _plausible(ln, kind):
                    found.add(kind, ln, here, None, page, book.excerpt(page, k))
                continue
            wanted = _ABILITY_LINE if kind == "race" else _PREREQ_LINE
            if not wanted.match(ln):
                continue
            for back in range(k - 1, max(-1, k - 9), -1):
                cand = re.sub(r"\s+traits?$", "", lines[back], flags=re.I)
                if cand.lower() in _STOP or not _plausible(cand, kind):
                    continue
                found.add(kind, cand, "", None, page, book.excerpt(page, back))
                break


def _from_children(book: _Book, found: _Found, kind: str, nodes: list[dict], node: dict, cls: str = "",
                   need_name: bool = False) -> int:
    """Add the direct children of a section as options; returns how many were taken."""
    taken = 0
    for c in _children(nodes, node):
        name = _clean_name(c["title"])
        if "trait" in name.lower() or not _plausible(name, kind):
            continue
        at = book.locate(c["start"], c["title"])
        hint = _SUBCLASS_HINT.search(" ".join(book.lines.get(c["start"], [])[:12])) is not None
        if need_name and not (_SUB_NAME.search(name) or hint):
            continue
        before = len(found.rows)
        found.add(kind, name, cls, None, c["start"], book.excerpt(c["start"], at))
        taken += len(found.rows) - before
    return taken


def extract_options(conn: sqlite3.Connection, book_id: int, doc, pages: int,
                    chapters: list[tuple[str, int]] | None = None) -> int:
    """Find and store the options of one indexed guidebook (replacing any earlier ones). `chapters` are the
    heading-detected chapters used when the PDF has no outline. Returns how many options were stored."""
    conn.execute("DELETE FROM options WHERE book_id = ?", (book_id,))
    entries = _full_outline(doc, pages)
    if not entries and chapters:
        entries = [(0, t, p) for t, p in chapters]
    nodes = _tree(entries, pages)
    book = _Book(conn, book_id, pages)
    found = _Found(book_id)
    spell_sections = 0
    for node in nodes:
        title = node["title"]
        if "trait" in title.lower():
            continue
        first, last = node["start"], node["end"]
        if _RACE_SEC.search(title):
            if not _from_children(book, found, "race", nodes, node):
                _scan_heads(book, found, "race", first, last)
        if _FEAT_SEC.search(title):
            if not _from_children(book, found, "feat", nodes, node):
                _scan_heads(book, found, "feat", first, last)
        if _SPELL_SEC.search(title):
            spell_sections += 1
            _scan_spells(book, found, first, last)
        classes = _classes_in(title)
        by_title = bool(_SUB_SEC.search(title))
        if not by_title and (_SPELL_SEC.search(title) or _FEAT_SEC.search(title) or _RACE_SEC.search(title)):
            continue        # "Wizard Spells", "Fighter Feats": a list for the class, not its subclasses
        if by_title or len(classes) == 1:
            cls = _class_of(nodes, node)
            if not cls:
                continue
            if not _from_children(book, found, "subclass", nodes, node, cls, need_name=not by_title):
                _scan_heads(book, found, "subclass", first, last, cls)
    if not spell_sections:        # no spell section to go by: the heading-plus-level-line shape is strict enough
        _scan_spells(book, found, 1, pages)
    conn.executemany("INSERT OR IGNORE INTO options (book_id, kind, name, class_name, level, page, excerpt) "
                     "VALUES (?,?,?,?,?,?,?)", list(found.rows.values()))
    return len(found.rows)


# --- reading the index without ever hanging a turn -------------------------------------------------------------

BUSY_PAUSE = 10.0           # seconds the library is treated as busy after a read failed (the index is being rebuilt)
_busy_until = 0.0


def reset_busy() -> None:
    global _busy_until
    _busy_until = 0.0


def _quiet(default):
    """Reads of the index (short wait, `library_lookup._connect`) that never raise: when the index is busy or
    broken the answer is `default` (called for a fresh value), and further reads in the next few seconds answer
    at once instead of waiting again. A turn or a level-up carries on without guidebook options."""
    def wrap(fn):
        @functools.wraps(fn)
        def inner(*a, **k):
            global _busy_until
            if time.monotonic() < _busy_until:
                return default()
            try:
                return fn(*a, **k)
            except sqlite3.Error:
                _busy_until = time.monotonic() + BUSY_PAUSE
                log.warning("Library index unavailable for guidebook options", exc_info=True)
                return default()
        return inner
    return wrap


def _off() -> dict:
    return {"enabled": False, "reason": "", "sources": [], "options": []}


# --- listing ---------------------------------------------------------------------------------------------------

_SMALL = {"of", "the", "and", "a", "an", "for", "to", "in", "on", "at", "or"}


def initials(title: str) -> str:
    """Short source tag for a book title: its capitalised words' first letters ("Wayfarer's Codex of Arts" -> WCA)."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", title.replace("'", "")) if w.lower() not in _SMALL]
    if not words:
        return "BK"
    if len(words) == 1:
        return words[0][:3].upper()
    return "".join(w[0] for w in words[:4]).upper()


def _guidebooks(conn: sqlite3.Connection) -> list[dict]:
    """Indexed guidebooks with a unique tag each (a clash gets a number)."""
    out, used = [], set()
    for r in conn.execute("SELECT id, title FROM books WHERE kind='guidebook' AND status='indexed' ORDER BY id"):
        tag = base = initials(r["title"])
        n = 2
        while tag in used:
            tag, n = f"{base}{n}", n + 1
        used.add(tag)
        out.append({"book_id": r["id"], "title": r["title"], "initials": tag})
    return out


def _index_ready() -> bool:
    """A library folder is set and its index exists (never looks at an index from an earlier setting)."""
    return db._db_path is not None and library.index_path().exists() and bool(library.get_path())


def _row(r: sqlite3.Row, tags: dict[int, dict]) -> dict:
    b = tags.get(r["book_id"], {})
    return {"id": r["id"], "kind": r["kind"], "name": r["name"], "class": r["class_name"], "level": r["level"],
            "page": r["page"], "book_id": r["book_id"], "book": b.get("title", ""), "source": b.get("initials", ""),
            "dm_adjudicates": True, "summary": r["excerpt"] or ""}


@_quiet(_off)
def list_options(kind: str | None = None, cls: str | None = None, level: int | None = None,
                 max_level: int | None = None, settings: dict | None = None) -> dict:
    """{"enabled", "reason", "sources": [{book_id, title, initials, counts}], "options": [...]}. Empty (and
    not enabled) with no library, no guidebook options, or while lookup is off for this machine. Options
    are only listed when `kind` is given."""
    off = _off()
    if not _index_ready():
        return off
    allowed = lk.library_allowed(settings)
    if not allowed:
        return {**off, "reason": allowed.reason}
    with lk._connect() as conn:
        books = _guidebooks(conn)
        tags = {b["book_id"]: b for b in books}
        counts = {(r["book_id"], r["kind"]): r["n"] for r in conn.execute(
            "SELECT book_id, kind, COUNT(*) AS n FROM options GROUP BY book_id, kind")}
        sources = [{**b, "counts": {k: counts.get((b["book_id"], k), 0) for k in KINDS}}
                   for b in books if any(counts.get((b["book_id"], k)) for k in KINDS)]
        out: list[dict] = []
        if kind in KINDS and sources:
            sql, args = "SELECT * FROM options WHERE kind=?", [kind]
            if cls:
                sql, args = sql + " AND class_name=?", args + [cls.strip().lower()]
            if level is not None:
                sql, args = sql + " AND level=?", args + [level]
            if max_level is not None:
                sql, args = sql + " AND level<=?", args + [max_level]
            ok = {s["book_id"] for s in sources}
            out = [_row(r, tags) for r in conn.execute(sql + " ORDER BY COALESCE(level, 0), name", args)
                   if r["book_id"] in ok]
    return {"enabled": bool(sources), "reason": "", "sources": sources, "options": out}


@_quiet(lambda: None)
def get_option(option_id: int, kind: str | None = None, settings: dict | None = None) -> dict | None:
    """One option by id (None when it's gone, of another kind, or lookup is off)."""
    if not _index_ready() or not lk.library_allowed(settings):
        return None
    with lk._connect() as conn:
        r = conn.execute("SELECT * FROM options WHERE id=?", (option_id,)).fetchone()
        if r is None or (kind and r["kind"] != kind):
            return None
        tags = {b["book_id"]: b for b in _guidebooks(conn)}
        return _row(r, tags) if r["book_id"] in tags else None


@_quiet(lambda: False)
def available(settings: dict | None = None) -> bool:
    """True when guidebook options may be offered right now."""
    if not _index_ready() or not lk.library_allowed(settings):
        return False
    with lk._connect() as conn:
        return conn.execute("SELECT 1 FROM options o JOIN books b ON b.id=o.book_id "
                            "WHERE b.status='indexed' AND b.kind='guidebook' LIMIT 1").fetchone() is not None


def sheet_entry(opt: dict) -> dict:
    """What the character sheet keeps of an option: its source and the flag, never the book's text."""
    return {"kind": opt["kind"], "name": opt["name"], "class": opt.get("class") or "", "level": opt.get("level"),
            "book_id": opt.get("book_id"), "book": opt.get("book", ""), "source": opt.get("source", ""),
            "page": opt.get("page"), "dm_adjudicates": True}


_spell_cache: dict = {"key": None, "map": {}}


@_quiet(dict)
def spell_map() -> dict[str, dict]:
    """The library spells shaped like SRD spell entries, by spell key (cached until the index changes)."""
    if not _index_ready():
        return {}
    p = library.index_path()
    try:
        st = p.stat()
    except OSError:
        return {}
    key = (str(p), st.st_mtime_ns, st.st_size)
    if _spell_cache["key"] != key:
        out: dict[str, dict] = {}
        with lk._connect() as conn:
            tags = {b["book_id"]: b for b in _guidebooks(conn)}
            for r in conn.execute("SELECT * FROM options WHERE kind='spell' AND level IS NOT NULL ORDER BY id"):
                if r["book_id"] not in tags:
                    continue
                o = _row(r, tags)
                out.setdefault(rules.spell_key(o["name"]), {
                    "id": rules.spell_key(o["name"]), "name": o["name"], "level": int(o["level"]),
                    "summary": f"Guidebook spell ({o['source']} p. {o['page']}): the DM rules on its effect.",
                    "excerpt": o["summary"], "classes": [], "library": sheet_entry(o), "source": o["source"],
                    "dm_adjudicates": True, "option_id": o["id"]})
        _spell_cache.update(key=key, map=out)
    return _spell_cache["map"]


# --- the DM's per-turn passage ---------------------------------------------------------------------------------

def _book_ref(opt: dict) -> int | str | None:
    with lk._connect() as conn:
        r = conn.execute("SELECT id FROM books WHERE id=? AND title=? AND status='indexed'",
                         (opt.get("book_id"), opt.get("book"))).fetchone()
        if r is None:
            r = conn.execute("SELECT id FROM books WHERE title=? AND status='indexed'", (opt.get("book"),)).fetchone()
    return r["id"] if r else None


def _named_in(name: str, latest: str) -> bool:
    """Does the player's message name this option? Case-sensitive, as written on the sheet, for a one-word name
    (a feat called "Alert" is not the word "alert"); a name of several words matches in any case."""
    flags = 0 if len(name.split()) == 1 else re.I
    return re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", latest, flags) is not None


def turn_text(campaign: dict, history: list[dict], settings: dict | None = None) -> str:
    """The block for this turn: one capped passage for each (at most two) of the hero's library options
    the player's latest message names, or a library spell they cast. '' when there is none, no library, the
    index is busy, or lookup is off. It goes in the newest message only, never in the stable prompt."""
    options = (campaign.get("character") or {}).get("library_options") or []
    if not options or not _index_ready() or not lk.library_allowed(settings):
        return ""
    latest = next((m["content"] for m in reversed(history) if m["role"] == "player"), "")
    named = [o for o in options if o.get("name") and _named_in(o["name"], latest)][:TURN_OPTIONS]
    if not named or time.monotonic() < _busy_until:
        return ""
    try:
        return _turn_text(named, settings)
    except sqlite3.Error:        # the index is busy: no passage this turn, the turn goes on
        log.warning("Library index unavailable for a guidebook passage", exc_info=True)
        return ""


def _turn_text(named: list[dict], settings: dict | None) -> str:
    lines: list[str] = []
    for o in named:
        ref = _book_ref(o)
        if ref is None:
            continue
        outline = lk.chapter_outline(ref)
        chapter = next((c["chapter"] for c in outline if c["start_page"] <= (o.get("page") or 0) <= c["end_page"]), None)
        ps = lk.find_passages(ref, [o["name"]], chapter=chapter, max_passages=1, max_words=TURN_WORDS,
                              max_tokens=TURN_TOKENS, settings=settings)
        if ps:
            lines.append(f"[{o['name']}, {o.get('source') or o.get('book')} p. {ps[0]['page']}] {ps[0]['text']}")
    if not lines:
        return ""
    return ("## Guidebook options named this turn\nThe hero's options below come from the player's own guidebooks. "
            "They are not SRD 5.1: the app applies none of their rules, so you adjudicate them. The passage is "
            "reference for you alone: narrate in your own words, never quote it.\n" + "\n".join(lines))


# --- the API ---------------------------------------------------------------------------------------------------

@router.get("/api/library/options")
def options_endpoint(kind: str | None = Query(None), char_class: str | None = Query(None, alias="class"),
                     level: int | None = Query(None, ge=0, le=9), max_level: int | None = Query(None, ge=0, le=9)) -> dict:
    """Guidebook options of one kind (race, subclass, spell, feat), each tagged with its book's initials and
    `dm_adjudicates`; without `kind` only the sources (for the filter row). Empty with no library or while
    lookup is off for this machine."""
    return list_options(kind, char_class, level, max_level)
