"""Looking things up in the local library: the few passages the DM needs, never the whole book.

Everything here reads the index built by `library.py`. A lookup is scoped (the current chapter first,
then the rest of the book), ranked with FTS5 bm25 and hard-bounded: at most MAX_PASSAGES passages of at
most MAX_WORDS words each, and under MAX_TOKENS in total, whatever the caller asks for. Nothing here is
exposed by the API; the DM prompt builder calls it.

Library text must stay on this machine, so `library_allowed` refuses lookups while the configured
Ollama URL is not a loopback address (a model on another machine would receive the passages).
"""

from __future__ import annotations

import ipaddress
import re
import sqlite3
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import db, library

MAX_PASSAGES = 6
MAX_WORDS = 300             # one passage
DEFAULT_WORDS = 220
MAX_TOKENS = 1800           # all passages together (estimated: about 4 characters a token)
MAX_TERMS = 12
MAX_TERM_CHARS = 80
SETTING_PASSAGES = 3
CHAPTER_START_SPARE = 12    # pages beyond those wanted that chapter_start reads (pages with no text are skipped)

_STOP = {"the", "a", "an", "of", "and", "or", "to", "in", "on", "at", "for", "with", "by", "from",
         "old", "new", "this", "that", "his", "her", "its", "their", "near", "into"}


# --- the privacy guard -------------------------------------------------------------------

@dataclass(frozen=True)
class Allowed:
    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


def is_loopback_url(url: str) -> bool:
    """True when the URL's host is this machine: localhost, 127.x.x.x or ::1. Names are not resolved
    (a name that merely points at the loopback, or a LAN host, is refused)."""
    try:
        host = urlsplit((url or "").strip() if "://" in (url or "") else "//" + (url or "").strip()).hostname
    except ValueError:
        return False
    if not host:
        return False
    host = host.strip("[]").lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def library_allowed(settings: dict | None = None) -> Allowed:
    """Library lookup is allowed only while the model runs on this machine."""
    settings = settings if settings is not None else db.get_settings()
    url = str(settings.get("ollama_url") or "")
    if is_loopback_url(url):
        return Allowed(True)
    return Allowed(False, "Library lookup is off: the model's address isn't on this computer, and your "
                          "books must never be sent to another machine. Point the model URL at "
                          "localhost to turn it on.")


# --- books and chapters -------------------------------------------------------------------

LOOKUP_TIMEOUT = 3          # seconds a read waits for the index (indexing may hold it): a turn must not hang


def _connect():
    return library._connect(timeout=LOOKUP_TIMEOUT)


def _book(conn: sqlite3.Connection, book: str | int) -> sqlite3.Row | None:
    """A book by id, by relative path, or by (part of its) title. Only fully indexed books."""
    if isinstance(book, int):
        row = conn.execute("SELECT * FROM books WHERE id=?", (book,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM books WHERE rel_path=?", (book,)).fetchone()
        if row is None:
            row = conn.execute("SELECT * FROM books WHERE lower(title) LIKE ? ORDER BY length(title) LIMIT 1",
                               ("%" + book.lower() + "%",)).fetchone()
    return row if row is not None and row["status"] == "indexed" else None


def _chapters(conn: sqlite3.Connection, book_id: int) -> list:
    """A book's chapters. A book with none detected counts as one chapter covering the whole book."""
    rows = conn.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY idx", (book_id,)).fetchall()
    if rows:
        return rows
    b = conn.execute("SELECT title, pages FROM books WHERE id=?", (book_id,)).fetchone()
    if b is None:
        return []
    return [{"idx": 1, "title": b["title"], "start_page": 1, "end_page": max(b["pages"], 1),
             "level_min": None, "level_max": None, "playable": None}]


# --- front and back matter -----------------------------------------------------------------
# Outline entries are numbered by position, so a cover, credits or contents page counts as a "chapter".
# These are told apart (conservatively: by title, or a one-page entry before the first real chapter) so
# a campaign starts at, and the DM moves between, real chapters only.

_MATTER_TITLE = re.compile(
    r"^(?:front\s+|back\s+)?cover(?:\s+page)?$|^title\s+page$|^credits?\b|^acknowledg(?:e)?ments?\b|^copyright\b"
    r"|^(?:table\s+of\s+)?contents?$|^foreword\b|^preface\b|^dedication\b|^about\s+the\s+authors?\b"
    r"|^legal\b|^licen[cs]e\b|^open\s+game\s+licen[cs]e\b|^index$|^appendix\b|^colophon\b"
    r"|^(?:credits?|legal|licen[cs]e)\s*(?:and|&)\s*\w+", re.I)
_BACK_ONLY = re.compile(r"^(?:back\s+cover$|appendix\b|index$|licen[cs]e\b|open\s+game\s+licen[cs]e\b|legal\b|colophon\b"
                        r"|about\s+the\s+authors?\b|credits?\b|acknowledg(?:e)?ments?\b)", re.I)
_INTRO_TITLE = re.compile(r"^(?:introduction|intro|welcome|overview|using\s+this\s+(?:book|adventure))\s*$", re.I)


def _norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w&' ]+", " ", title or "")).strip()


def classify_matter(entries: list[dict]) -> list[str | None]:
    """For each outline entry (dicts with title, start_page, end_page, in order): 'front', 'back' or None.
    Front matter is the run of entries at the start that are a cover, credits, contents, foreword and the
    like by title, a one-page entry, or a short (two pages at most) introduction; back matter is the run
    at the end of appendices, index, licence, legal and credits. At least one entry always stays a chapter."""
    n = len(entries)
    kinds: list[str | None] = [None] * n

    def span(e: dict) -> int:
        return int(e["end_page"]) - int(e["start_page"]) + 1

    front = 0
    while front < n:
        e = entries[front]
        t = _norm_title(e["title"])
        if _MATTER_TITLE.search(t) or span(e) <= 1 or (_INTRO_TITLE.match(t) and span(e) <= 2):
            front += 1
        else:
            break
    if front >= n:
        front = 0                    # nothing but front matter: treat the book as chapters rather than none
    back = 0
    while front + back < n - 1 and _BACK_ONLY.search(_norm_title(entries[n - 1 - back]["title"])):
        back += 1
    for i in range(front):
        kinds[i] = "front"
    for i in range(n - back, n):
        kinds[i] = "back"
    return kinds


def outline_matter(playable: list[bool]) -> list[str | None]:
    """A checked outline's own call: a chapter flagged not playable is front matter before the first playable
    chapter and back matter after it."""
    first = next((i for i, p in enumerate(playable) if p), 0)
    return [None if p else ("front" if i < first else "back") for i, p in enumerate(playable)]


def first_content(outline: list[dict], level: int | None = None) -> int | None:
    """The number of the chapter a story starts at (None for an empty outline). With a checked outline it is the
    outline's start chapter; for an anthology (independent adventures) it is the playable chapter whose range
    fits `level`, the lowest one otherwise. Without one, the first entry that is a real chapter."""
    real = [c for c in outline if not c.get("matter")]
    if real and real[0].get("structure") == "anthology":
        fit = next((c for c in real if c.get("level_min") is not None and level is not None
                    and c["level_min"] <= level <= (c.get("level_max") or c["level_min"])), None)
        if fit is None:
            fit = min((c for c in real), key=lambda c: (c.get("level_min") is None, c.get("level_min") or 0,
                                                       c["chapter"]))
        return fit["chapter"]
    start = next((c["chapter"] for c in real if c.get("start")), None)
    return start if start is not None else (real[0]["chapter"] if real else None)


def _chapter(chapters: list[sqlite3.Row], chapter: int | str | None) -> sqlite3.Row | None:
    """A chapter by its 1-based number or by (part of) its title."""
    if chapter is None or chapter == "":
        return None
    if isinstance(chapter, int):
        return next((c for c in chapters if c["idx"] == chapter), None)
    want = str(chapter).strip().lower()
    if m := re.fullmatch(r"#?(\d{1,6})", want, re.ASCII):
        return next((c for c in chapters if c["idx"] == int(m.group(1))), None)
    return next((c for c in chapters if c["title"].lower() == want), None) or \
        next((c for c in chapters if want in c["title"].lower()), None)


def books(kind: str | None = None) -> list[dict]:
    """Indexed books, without any text: path, title, kind, pages, levels."""
    if not library.index_path().exists():
        return []
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM books WHERE status='indexed'" + (" AND kind=?" if kind else "")
                            + " ORDER BY rel_path", (kind,) if kind else ()).fetchall()
    return [{"path": r["rel_path"], "title": r["title"], "kind": r["kind"], "pages": r["pages"],
             "level_min": r["level_min"], "level_max": r["level_max"],
             "level_src": r["level_src"] if "level_src" in r.keys() else None,
             "checked_outline": bool(r["outline"])} for r in rows]


def chapter_outline(book: str | int) -> list[dict]:
    """The chapters of a book: number (its position), title, page range and `matter` ('front', 'back' or
    None for a real chapter). No body text. A book with no chapters found is one chapter, the whole book."""
    if not library.index_path().exists():
        return []
    with _connect() as conn:
        b = _book(conn, book)
        if b is None:
            return []
        rows = _chapters(conn, b["id"])
        entries = [{"chapter": c["idx"], "title": c["title"], "start_page": c["start_page"],
                    "end_page": c["end_page"]} for c in rows]
        checked = bool(b["outline"]) and all(c["playable"] is not None for c in rows)
        kinds = outline_matter([bool(c["playable"]) for c in rows]) if checked else classify_matter(entries)
        for e, c, kind in zip(entries, rows, kinds):
            e["matter"] = kind
            if checked:
                e.update(structure=b["structure"], level_min=c["level_min"], level_max=c["level_max"],
                         start=c["idx"] == b["outline_start"])
    return entries


def level_info(book: str | int) -> dict | None:
    """The level range a book (an adventure) and each of its chapters is meant for, where the text said."""
    if not library.index_path().exists():
        return None
    with _connect() as conn:
        b = _book(conn, book)
        if b is None:
            return None
        return {"title": b["title"], "kind": b["kind"], "level_min": b["level_min"], "level_max": b["level_max"],
                "level_src": b["level_src"] if "level_src" in b.keys() else None,
                "chapters": [{"chapter": c["idx"], "title": c["title"], "level_min": c["level_min"],
                              "level_max": c["level_max"],
                              "level_src": c["level_src"] if "level_src" in c.keys() else None}
                             for c in _chapters(conn, b["id"])]}


# --- query building ---------------------------------------------------------------------------

def _clean_terms(terms) -> list[str]:
    if isinstance(terms, str):
        terms = [terms]
    out: list[str] = []
    for t in terms or []:
        t = re.sub(r"\s+", " ", re.sub(r"[^\w' -]", " ", str(t))).strip()[:MAX_TERM_CHARS]
        if t and t.lower() not in (x.lower() for x in out):
            out.append(t)
        if len(out) >= MAX_TERMS:
            break
    return out


def _fts_query(terms: list[str]) -> str:
    """Each term as an exact phrase, plus its significant words on their own (OR-ed, so a passage that
    mentions 'the mill' still matches 'the old mill'); bm25 ranks the full phrase highest."""
    parts: list[str] = []
    for t in terms:
        parts.append('"' + t.replace('"', '') + '"')
        words = [w for w in re.findall(r"[\w']+", t) if w.lower() not in _STOP and len(w) > 2]
        if len(words) > 1 or (words and words[0].lower() != t.lower()):
            parts.extend('"' + w.replace('"', '') + '"' for w in words)
    seen, uniq = set(), []
    for p in parts:
        if p.lower() not in seen:
            seen.add(p.lower())
            uniq.append(p)
    return " OR ".join(uniq)


def _tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _fit(excerpt: str, room: int) -> str:
    """The start of an excerpt cut to at most `room` estimated tokens (words are not all six characters long, so the
    cut is tightened until the estimate fits: the budget is a hard bound)."""
    words = excerpt.split()
    n = max(10, int(room * 4 / 6))
    out = " ".join(words[:n])
    while _tokens(out) > room and n > 10:
        n = max(10, n - max(1, n // 10))
        out = " ".join(words[:n])
    if _tokens(out) > room:      # even the floor of words is over: cut by characters
        out = out[:max(0, room * 4)].rstrip()
    return out


def _excerpt(text: str, terms: list[str], max_words: int) -> str:
    """About `max_words` words of the page around the first place a term occurs (the whole page if it's
    short), cut on word boundaries."""
    words = text.split()
    if len(words) <= max_words:
        return " ".join(words)
    pats = [re.compile(r"\b" + re.escape(w) + r"\b", re.I)
            for t in terms for w in ([t] + [x for x in re.findall(r"[\w']+", t) if x.lower() not in _STOP and len(x) > 2])]
    pos = None
    for p in pats:
        m = p.search(text)
        if m and (pos is None or m.start() < pos):
            pos = m.start()
    at = len(text[:pos].split()) if pos is not None else 0
    start = max(0, min(at - max_words // 4, len(words) - max_words))
    return ("... " if start else "") + " ".join(words[start:start + max_words]) + \
        (" ..." if start + max_words < len(words) else "")


def _search(conn: sqlite3.Connection, book_id: int, first: int, last: int, query: str,
            limit: int, skip: set[int]) -> list[tuple[int, str, float]]:
    rows = conn.execute(
        "SELECT rowid, text, bm25(pages_fts) AS score FROM pages_fts "
        "WHERE pages_fts MATCH ? AND rowid >= ? AND rowid <= ? ORDER BY score LIMIT ?",
        (query, library._rowid(book_id, first), library._rowid(book_id, last), limit + len(skip))).fetchall()
    out = []
    for r in rows:
        page = r["rowid"] - book_id * library.PAGE_ROWID_SPAN
        if page not in skip:
            out.append((page, r["text"], r["score"]))
    return out[:limit]


# --- passages ----------------------------------------------------------------------------------

def find_passages(book: str | int, terms, *, chapter: int | str | None = None,
                  max_passages: int = 4, max_words: int = DEFAULT_WORDS,
                  max_tokens: int = MAX_TOKENS, settings: dict | None = None) -> list[dict]:
    """A few short passages of one book for the given terms (an area key or name, NPC names, a rule term).

    Pages of `chapter` rank first (bm25 within the chapter); the rest of the book fills any free slots.
    Each passage is one page's excerpt of at most `max_words` words, one passage per page. The caps
    MAX_PASSAGES / MAX_WORDS / MAX_TOKENS apply whatever is asked. Returns [] when the library is off
    for this machine (see `library_allowed`), the book isn't indexed, or nothing matches.
    Each result: {book, chapter, chapter_title, page, scope ('chapter'|'book'), score, text}."""
    if not library_allowed(settings) or not library.index_path().exists():
        return []
    terms = _clean_terms(terms)
    query = _fts_query(terms)
    if not query:
        return []
    max_passages = max(1, min(int(max_passages), MAX_PASSAGES))
    max_words = max(20, min(int(max_words), MAX_WORDS))
    budget = max(50, min(int(max_tokens), MAX_TOKENS))
    with _connect() as conn:
        b = _book(conn, book)
        if b is None:
            return []
        chapters = _chapters(conn, b["id"])
        cur = _chapter(chapters, chapter)
        found: list[tuple[str, int, str, float]] = []
        seen: set[int] = set()
        try:
            if cur is not None:
                for page, text, score in _search(conn, b["id"], cur["start_page"], cur["end_page"], query,
                                                 max_passages, seen):
                    found.append(("chapter", page, text, score))
                    seen.add(page)
            if len(found) < max_passages:
                for page, text, score in _search(conn, b["id"], 1, max(b["pages"], 1), query,
                                                 max_passages - len(found), seen):
                    found.append(("book", page, text, score))
                    seen.add(page)
        except sqlite3.OperationalError:     # a term the FTS parser can't take: nothing found, not a crash
            return []
        out, used = [], 0
        for scope, page, text, score in found:
            excerpt = _excerpt(text, terms, max_words)
            room = budget - used
            if _tokens(excerpt) > room:
                if room < 40:
                    break
                excerpt = _fit(excerpt, room)
            used += _tokens(excerpt)
            ch = next((c for c in chapters if c["start_page"] <= page <= c["end_page"]), None)
            out.append({"book": b["title"], "chapter": ch["idx"] if ch else None,
                        "chapter_title": ch["title"] if ch else None, "page": page, "scope": scope,
                        "score": round(score, 3), "text": excerpt})
    return out


def find_setting_place(place: str, *, max_passages: int = SETTING_PASSAGES, max_words: int = DEFAULT_WORDS,
                       max_tokens: int = MAX_TOKENS, settings: dict | None = None) -> list[dict]:
    """Passages about a named place from the setting books (kind 'setting'), best matches first across
    all of them, with the same caps as `find_passages`."""
    if not library_allowed(settings) or not library.index_path().exists():
        return []
    results: list[dict] = []
    for b in books("setting"):
        results.extend(find_passages(b["path"], [place], max_passages=max_passages, max_words=max_words,
                                     max_tokens=max_tokens, settings=settings))
    results.sort(key=lambda r: r["score"])       # bm25: lower is better
    max_passages = max(1, min(int(max_passages), MAX_PASSAGES))
    out, used = [], 0
    budget = max(50, min(int(max_tokens), MAX_TOKENS))
    for r in results[:max_passages]:
        if used + _tokens(r["text"]) > budget:
            break
        used += _tokens(r["text"])
        out.append(r)
    return out


def chapter_start(book: str | int, chapter: int | str, *, max_passages: int = 3, max_words: int = DEFAULT_WORDS,
                  max_tokens: int = MAX_TOKENS, settings: dict | None = None) -> list[dict]:
    """The first pages of one chapter, in page order (what an opening scene or a catch-up needs), with the
    same caps and the same off-machine guard as `find_passages`. Pages with no text are skipped.
    Each result: {book, chapter, chapter_title, page, scope: 'chapter', score: 0.0, text}."""
    if not library_allowed(settings) or not library.index_path().exists():
        return []
    max_passages = max(1, min(int(max_passages), MAX_PASSAGES))
    max_words = max(20, min(int(max_words), MAX_WORDS))
    budget = max(50, min(int(max_tokens), MAX_TOKENS))
    with _connect() as conn:
        b = _book(conn, book)
        cur = _chapter(_chapters(conn, b["id"]), chapter) if b is not None else None
        if b is None or cur is None:
            return []
        rows = conn.execute("SELECT rowid, text FROM pages_fts WHERE rowid >= ? AND rowid <= ? ORDER BY rowid LIMIT ?",
                            (library._rowid(b["id"], cur["start_page"]),
                             library._rowid(b["id"], cur["end_page"]),
                             max_passages + CHAPTER_START_SPARE)).fetchall()
        out, used = [], 0
        for r in rows:
            if len(out) >= max_passages:
                break
            excerpt = _excerpt(r["text"], [], max_words)
            if not excerpt.strip():
                continue
            room = budget - used
            if _tokens(excerpt) > room:
                if room < 40:
                    break
                excerpt = _fit(excerpt, room)
            used += _tokens(excerpt)
            out.append({"book": b["title"], "chapter": cur["idx"], "chapter_title": cur["title"],
                        "page": r["rowid"] - b["id"] * library.PAGE_ROWID_SPAN, "scope": "chapter",
                        "score": 0.0, "text": excerpt})
    return out


CHAPTER_TEXT_PAGES = 60


def chapter_text(book: str | int, chapter: int | str, *, settings: dict | None = None) -> str:
    """All the text of one chapter (its first CHAPTER_TEXT_PAGES pages), for the app to compare names against: it is
    read at request time, never shown, quoted or stored. '' when lookup is off or the chapter is not in the index."""
    if not library_allowed(settings) or not library.index_path().exists():
        return ""
    with _connect() as conn:
        b = _book(conn, book)
        cur = _chapter(_chapters(conn, b["id"]), chapter) if b is not None else None
        if b is None or cur is None:
            return ""
        rows = conn.execute("SELECT text FROM pages_fts WHERE rowid >= ? AND rowid <= ? ORDER BY rowid LIMIT ?",
                            (library._rowid(b["id"], cur["start_page"]), library._rowid(b["id"], cur["end_page"]),
                             CHAPTER_TEXT_PAGES)).fetchall()
    return "\n".join(r["text"] or "" for r in rows)
