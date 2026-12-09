"""Options from the user's own guidebooks: races, subclasses, spells and feats the wizard and level-up can offer.

When a guidebook (a book from the library's `guidebooks/` folder) is indexed, `extract_options` finds its
options and stores them, with the page, a short excerpt (at most 30 words, for the picker only) and, for
subclasses, the class and, for spells, the spell level, in the `options` table of the library index. It is
best effort and conservative: the PDF outline (any depth) is used first, then the stored page text, and
anything uncertain is skipped. An option whose name is an SRD name is never repeated.

    - races: the entries of a section titled like races / species / lineages / peoples (at any outline depth,
      or a heading-detected chapter), and, in any book, a heading followed by a block of race trait lines
      ("Ability Score Increase", "Size", "Speed", "Languages", ...: three or more of them close together);
    - subclasses: the entries of a section titled like subclasses / archetypes / paths / colleges /
      domains / circles / oaths / patrons / traditions, or of a section named after one of the twelve
      SRD classes whose title reads like a subclass ("Path of ...", "College of ..."); the class comes
      from the section title and unknown classes are skipped;
    - spells: a heading followed by a spell level line ("1st-level evocation", "Evocation cantrip",
      "Level 1 Evocation"), inside spell sections (or anywhere when the book has none);
    - feats: the entries of a section titled like feats (the bookmarks below it, or its headings), and, in any
      book, a heading directly followed by a "Prerequisite:" line (not a warlock invocation or the like).

Headings found in the page text are lines that read like a heading: a few Title Case (or ALL CAPS) words
without end punctuation, not a running head, not a label such as "Size" or "Benefits", rejoined when a
heading is split over two lines; names in capitals are written in Title Case.

The app models none of these rules: every option is `dm_adjudicates`, shown with the initials of its book.
What the app does with one: the player's explicit picks are recorded on the sheet (see `Character.library_options`),
a library spell is learned and cast like any spell (slots are spent as usual), and when the player's message
names one of the hero's library options the DM gets one capped passage for it in the per-turn part of the
prompt (`turn_text`, only while `library_lookup.library_allowed`). The API lists options by kind, with
the short excerpt: it is the user's own book on the user's own machine, and it is never logged or committed.
"""

from __future__ import annotations

import bisect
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
_PREREQ_FULL = re.compile(r"^\W*prerequisites?\s*[:.–—-]\s*\S", re.I)     # "Prerequisite: ...": a feat's, not a table's
_NOT_FEAT_PREREQ = re.compile(r"\b(warlock|pact|invocations?|maneuvers?|metamagic|fighting style|infusions?|"
                              r"eldritch|multiclass(?:ing)?)\b", re.I)
_CLASS_ONLY = re.compile(rf"^\W*prerequisites?\s*[:.–—-]\s*(?:the\s+)?(?:{'|'.join(progression.CLASS_IDS)})(?:\s+class)?\W*$"
                         r"|^\W*prerequisites?\s*[:.–—-][^.]*\bfeatures?\W*$", re.I)
_LEVEL_ONLY = re.compile(r"^\W*prerequisites?\s*[:.–—-]\s*(?:\w+\s+)?(?:\d+(?:st|nd|rd|th)[- ]level|level\s+\d+)\W*$", re.I)
# the lines that open a race's trait block (a bold label, then its text)
_TRAIT_KEYS = [(k, re.compile(rx, re.I)) for k, rx in (
    ("asi", r"^\W*ability scores?\s+(?:increase|improvement|adjustment)s?\b"),
    ("age", r"^\W*age\s*[.:–—-]|^\W*age\s*$"),
    ("alignment", r"^\W*alignment\s*[.:–—-]|^\W*alignment\s*$"),
    ("size", r"^\W*size\s*[.:–—-]|^\W*size\s+(?:tiny|small|medium|large|huge|gargantuan)\b"),
    ("speed", r"^\W*speed\s*[.:–—-]"), ("speedn", r"^\W*speed\s+\d"), ("languages", r"^\W*languages?\s*[.:–—-]"),
    ("dark", r"^\W*darkvision\b"), ("type", r"^\W*creature type\b"))]
_LABELS = {
    "ability score increase", "age", "alignment", "size", "speed", "languages", "language", "darkvision", "prerequisite",
    "prerequisites", "benefit", "benefits", "special", "racial traits", "traits", "subrace", "subraces", "description",
    "physical description", "society", "relations", "names", "lore", "history", "culture", "variants", "variant", "notes",
    "example", "examples", "background", "backgrounds", "personality", "adventurers", "abilities", "creature type",
    "feat", "feats", "race", "races", "species", "table", "tables", "sidebar", "playing", "optional", "choices",
    "choice", "contents", "foreword", "preface", "credits", "chapter", "part", "section", "level", "levels", "cantrips",
}
_RULES_HEAD = re.compile(r"\b(feats?|gaining|using|multiple|rules?|choosing|taking|optional)\b", re.I)
_PUNCT_END = (".", ",", ";", ":", "!", "?", ")", "]", "”", '"', "…")
_SMALL_WORDS = {"of", "the", "and", "a", "an", "for", "to", "in", "on", "at", "or", "with", "from", "by"}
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
    return {"race": frozenset(race_names | {"halfelf", "halforc", "tiefling", "dragonborn", "lightfoot", "stout",
                                            "varianthuman", "forestgnome", "rockgnome", "hilldwarf", "highelf"}),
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
    t = re.sub(r"\s+", " ", t).strip(" .:;-–—|*•»«_~·")
    if len(t) > 3 and (t.isupper() or any(w.isupper() and len(w) > 2 for w in t.split())):
        # an ALL CAPS heading (or small-caps words in one) is written in Title Case
        t = " ".join(w.lower() if i and w.lower() in _SMALL_WORDS else w.capitalize() if w.isupper() else w
                     for i, w in enumerate(t.split()))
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

def _tidy(line: str) -> str:
    """Undo two text-extraction habits of display headings: letter spacing ("H e a l e r", a new word at each capital)
    and a drop cap split from its word ("T he")."""
    parts = line.split()
    if len(parts) >= 4 and sum(len(p) == 1 and p.isalpha() for p in parts) * 10 >= len(parts) * 7:
        return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", "".join(parts))
    if len(parts) <= 7 and not line.rstrip().endswith(_PUNCT_END):      # (only a line that could be a heading)
        return re.sub(r"^([B-HJ-WYZ])\s([a-z]{2,8})\b", r"\1\2", line)
    return line


class _Book:
    """The stored text of one book by page, as non-empty lines."""

    def __init__(self, conn: sqlite3.Connection, book_id: int, pages: int):
        self.pages = pages
        self.lines = {p: [_tidy(ln.strip()) for ln in t.split("\n") if ln.strip()]
                      for p, t in library._page_texts(conn, book_id, 1, pages)}
        seen: dict[str, set[int]] = {}
        for p, ls in self.lines.items():          # a running head: the same top or bottom line on several pages
            for ln in ls[:2] + ls[-2:]:
                seen.setdefault(re.sub(r"[^a-z]", "", ln.lower()), set()).add(p)
        self.running = {k for k, v in seen.items() if k and len(v) >= 3}
        self.stream = [(p, i, ln) for p in sorted(self.lines) for i, ln in enumerate(self.lines[p])]
        self._keys = [(p, i) for p, i, _ in self.stream]

    def is_running(self, page: int, index: int) -> bool:
        """Is this line a running head or foot (a repeated line at the top or bottom of its page)?"""
        ls = self.lines.get(page, [])
        return (index < 2 or index >= len(ls) - 2) and re.sub(r"[^a-z]", "", ls[index].lower()) in self.running

    def excerpt(self, page: int, after: int, start: tuple[int, int] | None = None) -> tuple:
        """A reference to an entry's text: it starts after line `after` of the page; `start` is where the entry's
        heading begins (default: `after`). The words themselves are cut by `resolve`, once every entry is known,
        so that an excerpt ends where the next entry, outline entry or chapter begins."""
        s = start or (page, after)
        return (page, after, s[0], s[1])

    def resolve(self, ref: tuple, bounds: set[tuple[int, int]], words: int = EXCERPT_WORDS) -> str:
        """The first `words` words of the entry's own text: after its heading, skipping running heads and page
        numbers, across a page break, and stopping at the next boundary (a heading position in `bounds`)."""
        page, after, sp, si = ref
        keys = self._keys
        out: list[str] = []
        n = bisect.bisect_right(keys, (page, after))
        while n < len(keys) and len(out) < words and keys[n][0] <= page + 2:
            p, i = keys[n]
            if (p, i) in bounds and (p, i) != (sp, si) and not (si < 0 and (p, i) == (sp, 0)):
                break
            if not self.is_running(p, i):
                out += self.lines[p][i].split()
            n += 1
        return " ".join(out[:words])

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

    def add(self, kind: str, name: str, cls: str, level: int | None, page: int, excerpt: tuple) -> None:
        name = _clean_name(name)
        if not _plausible(name, kind) or _norm(name) in _srd_names()[kind]:
            return
        key = (kind, _norm(name), cls)
        if key in self.rows or self.per_kind.get(kind, 0) >= MAX_PER_KIND:
            return
        if kind == "subclass" and any(k[0] == kind and k[1] == key[1] for k in self.rows):
            return          # the same subclass found twice (by its bookmark and by its heading) is one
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
            found.add("spell", lines[k - 1], "", lv, page, book.excerpt(page, k, (page, k - 1)))


def _scan_sub_heads(book: _Book, found: _Found, first: int, last: int, cls: str = "") -> None:
    """Subclass headings found in the page text: a line that reads like a subclass name; the class is the last
    class-name line seen, else `cls`."""
    here = cls
    for page in range(max(1, first), min(book.pages, last) + 1):
        lines = book.lines.get(page, [])
        for k, ln in enumerate(lines):
            word = ln.lower().rstrip("s")
            if len(ln) <= 30 and word in progression.CLASS_IDS:
                here = word
            elif here and len(ln) <= 50 and _SUB_NAME.search(ln) and _plausible(ln, "subclass"):
                found.add("subclass", ln, here, None, page, book.excerpt(page, k))


# --- headings in the page text ---------------------------------------------------------------------------------

def _headlike(line: str, max_words: int = 6) -> bool:
    """Does this line read like a heading: a few Title Case (or ALL CAPS) words, no end punctuation, no
    trailing number, not a label ("Size", "Benefits")?"""
    t = re.sub(r"^[^A-Za-z0-9]+|[\s|*•~_]+$", "", line.strip())        # (OCR bullets and stray marks at either end)
    words = t.split()
    if not 1 <= len(words) <= max_words or not 3 <= len(t) <= 50 or t.endswith(_PUNCT_END) or re.search(r"\d\s*$", t):
        return False
    if sum(c.isalpha() for c in t) < 0.75 * len(t.replace(" ", "")) or ". " in t or ".." in t:
        return False
    if (len(words[0]) == 1 and words[0] not in ("A", "I")) or (len(words) == 1 and words[0].isupper() and len(t) <= 4):
        return False          # a stray letter or an acronym
    for i, w in enumerate(words):
        core = w.strip("'’\"-()")
        if not core:
            return False
        if i and core.lower() in _SMALL_WORDS:
            continue
        if not core[0].isupper() or any(ch.isdigit() for ch in core):
            return False
    low = re.sub(r"\s+traits?$", "", t.lower())
    return low not in _LABELS and low not in _STOP and t.lower() not in _LABELS and t.lower() not in _STOP


def _prose(line: str) -> bool:
    """A line of running text (five or more words, mostly lower case)."""
    words = line.split()
    return len(words) >= 5 and sum(w[:1].islower() for w in words) * 2 >= len(words)


def _head_ending_at(book: _Book, j: int) -> tuple[str, int] | None:
    """(text, index of its first line) of the heading whose last line is `book.stream[j]`, with a heading split
    over two lines ("Path of the" / "Ancient Guardian", or "Ancient" / "of the Wood") joined; None if it is
    not a heading or is a running head."""
    page, idx, line = book.stream[j]
    if book.is_running(page, idx):
        return None
    text, start = line, j
    own = _headlike(line)
    lead = line.split()[0].lower() if line.split() else ""
    if not own and not (lead in _SMALL_WORDS and len(line.split()) <= 5 and not line.endswith(_PUNCT_END)):
        return None
    for _ in range(2):
        if start == 0 or book.stream[start - 1][0] != page:
            break
        prev = book.stream[start - 1][2]
        first_small = text.split()[0].lower() in _SMALL_WORDS
        if (_headlike(prev) and (prev.split()[-1].lower() in _SMALL_WORDS or first_small)
                and not book.is_running(page, book.stream[start - 1][1])):
            text, start = prev + " " + text, start - 1
        else:
            break
    if start == j and not own:
        return None
    return (text, start) if _headlike(text, 7) else None


def _trait_key(line: str) -> str | None:
    return next((k for k, rx in _TRAIT_KEYS if rx.match(line)), None)


def _scan_race_traits(book: _Book, found: _Found, race_pages: list[tuple[int, int]]) -> None:
    """A race's heading is the nearest heading above a block of its trait lines (Ability Score Increase, Age,
    Alignment, Size, Speed, Languages, Darkvision): at least three of them close together, or, inside a race
    section (`race_pages`), the ability line alone with a heading just above it. A repeated trait starts a
    new block (a subrace after its race)."""
    st = book.stream
    keys = [_trait_key(ln) for _, _, ln in st]
    at = [n for n, k in enumerate(keys) if k]
    blocks: list[list[int]] = []
    for n in at:
        if (blocks and n - blocks[-1][-1] <= 14 and keys[n] not in {keys[m] for m in blocks[-1]}
                and not (keys[n] in ("asi", "age", "alignment", "type")        # a block opener after its later lines
                         and {keys[m] for m in blocks[-1]} & {"size", "speed", "dark", "languages"})):
            blocks[-1].append(n)
        else:
            blocks.append([n])
    for blk in blocks:
        have = {keys[n] for n in blk}
        solo_asi = have == {"asi"} and any(a <= st[blk[0]][0] <= b for a, b in race_pages)
        if not (len(have) >= 3 and have & {"asi", "size", "speed"}) and not solo_asi:      # ("Speed 30 ft." alone is a monster's)
            continue
        top = blk[0]
        for n in range(top - 1, max(-1, top - (9 if solo_asi else 31)), -1):
            if keys[n]:
                break
            h = _head_ending_at(book, n)
            if h is None:
                continue
            page, idx = st[n][0], st[n][1]          # (the heading's last line)
            found.add("race", re.sub(r"\s+traits?$", "", h[0], flags=re.I), "", None, st[h[1]][0],
                      book.excerpt(page, idx, (st[h[1]][0], st[h[1]][1])))
            break


def _scan_feat_prereqs(book: _Book, found: _Found, feat_pages: list[tuple[int, int]]) -> None:
    """A feat's heading is the line directly above its "Prerequisite: ..." line (not a warlock invocation, a
    maneuver or the multiclassing table's; and, outside a feat section, not an option whose only prerequisite
    is a character level, which is how class options such as invocations are gated)."""
    st = book.stream
    for n, (page, idx, ln) in enumerate(st):
        if n == 0 or not _PREREQ_FULL.match(ln) or _NOT_FEAT_PREREQ.search(ln):
            continue
        if (_LEVEL_ONLY.match(ln) or _CLASS_ONLY.match(ln)) and not any(a <= page <= b for a, b in feat_pages):
            continue
        h = _head_ending_at(book, n - 1)
        if h is not None:
            hp, hi = st[h[1]][0], st[h[1]][1]
            found.add("feat", h[0], "", None, hp, book.excerpt(page, idx, (hp, hi)))


def _scan_feat_heads(book: _Book, found: _Found, first: int, last: int) -> None:
    """Feats of a feat section that has no bookmarks of its own: a heading followed by a Prerequisite line or by a
    line of running text, and not itself part of a run of heading-like lines (a table or a list of names)."""
    st = book.stream
    sure, plain = [], []
    for j, (page, idx, ln) in enumerate(st):
        if not first <= page <= last or j + 1 >= len(st):
            continue
        h = _head_ending_at(book, j)
        if h is None:
            continue
        before = st[h[1] - 1][2] if h[1] > 0 else ""
        nxt = st[j + 1][2]
        prereq = bool(_PREREQ_FULL.match(nxt)) and not _NOT_FEAT_PREREQ.search(nxt)
        if (prereq or _prose(nxt)) and not _headlike(before):
            (sure if prereq else plain).append((h, page, idx))
    # a heading followed by prose alone is also the chapter's own subheading ("Gaining a Feat"): such a heading is taken
    # only when the section's feats keep that shape (three or more of them, or a Prerequisite entry among them)
    plain = [x for x in plain if not _RULES_HEAD.search(x[0][0])]
    if sure or len(plain) >= 3:
        for h, page, idx in sure + plain:
            found.add("feat", h[0], "", None, st[h[1]][0], book.excerpt(page, idx, (st[h[1]][0], st[h[1]][1])))


SUB_NAMES_PAGES = 1         # pages a bare class line is trusted for
_NAME_CLASS = {"domain": "cleric", "oath": "paladin", "patron": "warlock", "conclave": "ranger", "college": "bard",
               "circle": "druid", "way": "monk"}


def _name_class(name: str) -> str:
    """The class a subclass name says it belongs to by its keyword ("... Domain" is a cleric's), or ''
    when the word is used by several classes ("Path of", "Archetype", "Tradition")."""
    words = re.findall(r"[a-z]+", name.lower())
    for w in (words[0], words[-1]) if words else ():
        if w in _NAME_CLASS and (w == words[-1] or (len(words) > 1 and words[1] in ("of", "to"))):
            return _NAME_CLASS[w]
    return ""


def _scan_sub_names(book: _Book, found: _Found) -> None:
    """Subclass names anywhere in the text: a heading that reads like a subclass ("Path of ...") followed by running
    text, under a class heading or a "Barbarian Paths"-style section heading. A bare class line ("Wizard", which an
    NPC's heading or a sentence's first word can be) is trusted only for the next few pages, only for names that do
    not belong to another class by their keyword, and only when two or more are found under it."""
    st = book.stream
    here, here_page, sectioned = "", 0, False
    pending: list[tuple] = []

    def flush() -> None:
        for args in pending:
            if sectioned or len(pending) >= 2 or _name_class(args[1]) == here:
                found.add(*args)
        pending.clear()

    for j, (page, idx, ln) in enumerate(st):
        if len(ln) <= 30 and ln.lower().rstrip("s") in progression.CLASS_IDS:
            if ln.lower().rstrip("s") == here:      # (a repeated class line: a page head, the same class goes on)
                here_page = page
                continue
            flush()
            here, here_page, sectioned = ln.lower().rstrip("s"), page, False
            continue
        if len(ln.split()) <= 4 and _SUB_SEC.search(ln) and _headlike(ln):      # "Barbarian Paths", "Cleric Domains"
            named = _classes_in(ln)
            if len(named) == 1:
                flush()
                here, here_page, sectioned = next(iter(named)), page, True
                continue
        if not here or j + 1 >= len(st):
            continue
        if not sectioned and page - here_page > SUB_NAMES_PAGES:
            flush()
            here = ""
            continue
        h = _head_ending_at(book, j)
        if h is not None and _SUB_NAME.search(h[0]) and _prose(st[j + 1][2]):
            owner = _name_class(h[0])
            if not sectioned and owner and owner != here:
                continue
            pending.append(("subclass", h[0], owner or here, None, st[h[1]][0],
                            book.excerpt(page, idx, (st[h[1]][0], st[h[1]][1]))))
    flush()


def _from_children(book: _Book, found: _Found, kind: str, nodes: list[dict], node: dict, cls: str = "",
                   need_name: bool = False) -> int:
    """Add the direct children of a section as options (the grandchildren when no child will do: a grouping
    level such as "Core Races"); returns how many were taken."""
    taken = 0
    kids = _children(nodes, node)
    for level in (kids, [g for k in kids for g in _children(nodes, k)]):
        candidates = 0
        for c in level:
            name = _clean_name(c["title"])
            if "trait" in name.lower() or not _plausible(name, kind):
                continue
            at = book.locate(c["start"], c["title"])
            hint = _SUBCLASS_HINT.search(" ".join(book.lines.get(c["start"], [])[:12])) is not None
            if need_name and not (_SUB_NAME.search(name) or hint):
                continue
            candidates += 1
            before = len(found.rows)
            found.add(kind, name, cls, None, c["start"], book.excerpt(c["start"], at))
            taken += len(found.rows) - before
        if candidates:
            break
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
    race_pages: list[tuple[int, int]] = []
    feat_pages: list[tuple[int, int]] = []
    for node in nodes:
        title = node["title"]
        if "trait" in title.lower():
            continue
        first, last = node["start"], node["end"]
        if _RACE_SEC.search(title):
            race_pages.append((first, last))
            _from_children(book, found, "race", nodes, node)      # (a race with no bookmark is found by its traits, below)
        if _FEAT_SEC.search(title):
            feat_pages.append((first, last))
            if not _from_children(book, found, "feat", nodes, node):
                _scan_feat_heads(book, found, first, last)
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
                _scan_sub_heads(book, found, first, last, cls)
    _scan_race_traits(book, found, race_pages)      # whatever the outline held, the text may name more
    _scan_feat_prereqs(book, found, feat_pages)
    _scan_sub_names(book, found)
    if not spell_sections:       # no spell section to go by: the heading-plus-level-line shape is strict enough
        _scan_spells(book, found, 1, pages)
    # an excerpt is the entry's own text: it starts after its heading and ends where the next option, outline
    # entry or chapter begins
    bounds = {(r[6][2], r[6][3]) for r in found.rows.values()}
    for n in nodes:
        at = book.locate(n["start"], n["title"])
        bounds.add((n["start"], max(at, 0)))
    rows = [(*r[:6], book.resolve(r[6], bounds)) for r in found.rows.values()]
    conn.executemany("INSERT OR IGNORE INTO options (book_id, kind, name, class_name, level, page, excerpt) "
                     "VALUES (?,?,?,?,?,?,?)", rows)
    return len(rows)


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
