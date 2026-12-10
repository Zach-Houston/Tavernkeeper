"""Checked adventure outlines: the chapters and levels a person checked against a book, kept in a local
`library-outlines.json` beside the app's database (never committed), used in place of the app's own chapter parse.

An entry applies to a book only when its `rel_path`, `size` and `pages` all equal the indexed book's, so a changed
file falls back to the app's own parse. Applying works on the stored index alone (no PDF is read again). The app's own
parse is set aside in `own_parse` when an outline replaces it, and put back when the entry goes away.

Nothing here logs a title or any book text: entries are named by their position in the file, with a reason.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path

log = logging.getLogger("aidnd.library")

FILE_NAME = "library-outlines.json"
OUTLINE_SRC = "outline"
STRUCTURES = ("campaign", "anthology")
_lock = threading.Lock()
_logged: set[str] = set()      # file signatures already reported in the log (once per change)


def outlines_path() -> Path:
    from . import library
    return library.index_path().parent / FILE_NAME


def _sig() -> str:
    try:
        st = outlines_path().stat()
    except OSError:
        return ""
    return f"{st.st_mtime_ns}:{st.st_size}"


def _norm(rel: str) -> str:
    return rel.replace("\\", "/").strip().lower()


def _int(v, lo: int = 0, hi: int = 10**9):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def _levels(d: dict, what: str) -> tuple[tuple[int | None, int | None], str | None]:
    """((level_min, level_max), problem): both absent is fine; one alone, out of 1-20 or reversed is not."""
    lo, hi = d.get("level_min"), d.get("level_max")
    if lo is None and hi is None:
        return (None, None), None
    if _int(lo, 1, 20) is None or _int(hi, 1, 20) is None or lo > hi:
        return (None, None), f"{what} levels must be whole numbers from 1 to 20, lowest first"
    return (lo, hi), None


def validate_entry(e) -> tuple[dict | None, str | None]:
    """(clean entry, None) or (None, reason). The reason never repeats book text."""
    if not isinstance(e, dict):
        return None, "not an object"
    m = e.get("match")
    if not isinstance(m, dict) or not isinstance(m.get("rel_path"), str) or not m["rel_path"].strip():
        return None, "no match.rel_path"
    size, pages = _int(m.get("size"), 0), _int(m.get("pages"), 1)
    if size is None or pages is None:
        return None, "match.size and match.pages must be whole numbers (pages at least 1)"
    book_lv, bad = _levels(e, "the adventure's")
    if bad:
        return None, bad
    structure = e.get("structure", "campaign")
    if structure not in STRUCTURES:
        return None, "structure must be campaign or anthology"
    raw = e.get("chapters")
    if not isinstance(raw, list) or not raw:
        return None, "no chapters"
    chapters: list[dict] = []
    last_idx = 0
    for n, c in enumerate(raw, 1):
        if not isinstance(c, dict):
            return None, f"chapter {n} is not an object"
        idx = _int(c.get("idx"), 1, 10**6)
        if idx is None or idx <= last_idx:
            return None, f"chapter {n}: idx must be a whole number above the one before"
        last_idx = idx
        title = c.get("title")
        if not isinstance(title, str) or not title.strip():
            return None, f"chapter idx {idx}: no title"
        sp, ep = _int(c.get("start_page"), 1), _int(c.get("end_page"), 1)
        if sp is None or ep is None or sp > ep or ep > pages:
            return None, f"chapter idx {idx}: pages must run within 1 to {pages}, start before end"
        lv, bad = _levels(c, f"chapter idx {idx}")
        if bad:
            return None, bad
        play = c.get("playable", True)
        if not isinstance(play, bool):
            return None, f"chapter idx {idx}: playable must be true or false"
        chapters.append({"idx": idx, "title": title.strip()[:200], "start_page": sp, "end_page": ep,
                         "level_min": lv[0], "level_max": lv[1], "playable": play})
    playable = [c["idx"] for c in chapters if c["playable"]]
    if not playable:
        return None, "no playable chapter"
    start = e.get("start_chapter", playable[0])
    if isinstance(start, bool) or start not in playable:
        return None, "start_chapter is not a playable idx"
    return {"rel_path": m["rel_path"], "size": size, "pages": pages, "level_min": book_lv[0],
            "level_max": book_lv[1], "structure": structure, "start_chapter": start, "chapters": chapters}, None


def load() -> tuple[dict[str, dict], list[str]]:
    """({normalised rel_path: clean entry}, skip reasons). A missing, unreadable or malformed file gives no
    entries; it is never an error."""
    path = outlines_path()
    if not path.exists():
        return {}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}, ["the file could not be read as JSON"]
    books = data.get("books") if isinstance(data, dict) else None
    if not isinstance(books, list):
        return {}, ["the file has no 'books' list"]
    out: dict[str, dict] = {}
    reasons: list[str] = []
    for n, e in enumerate(books, 1):
        clean, why = validate_entry(e)
        if clean is None:
            reasons.append(f"entry {n} skipped: {why}")
            continue
        key = _norm(clean["rel_path"])
        if key in out:
            reasons.append(f"entry {n} skipped: its book is listed twice")
            continue
        out[key] = clean
    return out, reasons


def _unapply(conn: sqlite3.Connection, book_id: int) -> None:
    """Put back the app's own parse (with none kept, ask for a rebuild on the next indexing run)."""
    row = conn.execute("SELECT data FROM own_parse WHERE book_id=?", (book_id,)).fetchone()
    conn.execute("DELETE FROM chapters WHERE book_id=?", (book_id,))
    if row is None:
        conn.execute("UPDATE books SET outline=0, outline_start=NULL, structure=NULL, chapters_ver=0, level_min=NULL, "
                     "level_max=NULL, level_src=NULL WHERE id=?", (book_id,))
        return
    d = json.loads(row["data"])
    for c in d["chapters"]:
        conn.execute("INSERT INTO chapters (book_id, idx, title, start_page, end_page, level_min, level_max, level_src, "
                     "playable) VALUES (?,?,?,?,?,?,?,?,?)",
                     (book_id, c["idx"], c["title"], c["start_page"], c["end_page"], c["level_min"], c["level_max"],
                      c["level_src"], c["playable"]))
    b = d["book"]
    conn.execute("UPDATE books SET outline=0, outline_start=NULL, structure=NULL, level_min=?, level_max=?, "
                 "level_src=?, chapter_count=? WHERE id=?",
                 (b["level_min"], b["level_max"], b["level_src"], b["chapter_count"], book_id))
    conn.execute("DELETE FROM own_parse WHERE book_id=?", (book_id,))


def _apply(conn: sqlite3.Connection, book: sqlite3.Row, entry: dict) -> None:
    book_id = book["id"]
    if not book["outline"]:                       # keep the app's own parse so it can come back
        rows = conn.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY idx", (book_id,)).fetchall()
        keep = {"chapters": [{k: r[k] for k in ("idx", "title", "start_page", "end_page", "level_min", "level_max",
                                                "level_src", "playable")} for r in rows],
                "book": {k: book[k] for k in ("level_min", "level_max", "level_src", "chapter_count")}}
        conn.execute("INSERT OR REPLACE INTO own_parse (book_id, data) VALUES (?,?)", (book_id, json.dumps(keep)))
        own = keep["book"]
    else:                                         # already applied: the book's range falls back to the app's own
        row = conn.execute("SELECT data FROM own_parse WHERE book_id=?", (book_id,)).fetchone()
        own = json.loads(row["data"])["book"] if row is not None else {"level_min": None, "level_max": None,
                                                                      "level_src": None}
    conn.execute("DELETE FROM chapters WHERE book_id=?", (book_id,))
    for c in entry["chapters"]:
        has = c["level_min"] is not None
        conn.execute("INSERT INTO chapters (book_id, idx, title, start_page, end_page, level_min, level_max, level_src, "
                     "playable) VALUES (?,?,?,?,?,?,?,?,?)",
                     (book_id, c["idx"], c["title"], c["start_page"], c["end_page"], c["level_min"], c["level_max"],
                      OUTLINE_SRC if has else None, 1 if c["playable"] else 0))
    has_range = entry["level_min"] is not None
    lo, hi, src = ((entry["level_min"], entry["level_max"], OUTLINE_SRC) if has_range
                   else (own["level_min"], own["level_max"], own["level_src"]))
    conn.execute("UPDATE books SET outline=1, outline_start=?, structure=?, chapter_count=?, level_min=?, level_max=?, "
                 "level_src=? WHERE id=?",
                 (entry["start_chapter"], entry["structure"], len(entry["chapters"]), lo, hi, src, book_id))


def _matches(book: sqlite3.Row, entries: dict[str, dict]) -> dict | None:
    e = entries.get(_norm(book["rel_path"]))
    if e is None or book["status"] != "indexed" or book["kind"] != "adventure":
        return None
    return e if e["size"] == book["size"] and e["pages"] == book["pages"] else None


def apply_book(conn: sqlite3.Connection, book_id: int) -> None:
    """Bring one book in line with the outlines file (after it was indexed or re-chaptered)."""
    book = conn.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
    if book is None or book["status"] != "indexed":
        return
    entry = _matches(book, load()[0])
    if entry is not None:
        _apply(conn, book, entry)
    elif book["outline"]:
        _unapply(conn, book_id)


def sync(conn: sqlite3.Connection) -> None:
    """Apply the file to every indexed book when it is new or changed (modified time and size are the stamp),
    and take the outline off books whose entry is gone or no longer matches. Cheap when nothing changed."""
    sig = _sig()
    row = conn.execute("SELECT value FROM meta WHERE key='outlines_sig'").fetchone()
    if (row["value"] if row is not None else "") == sig and (row is not None or not sig):
        return
    with _lock:
        entries, reasons = load()
        if sig and sig not in _logged:
            _logged.add(sig)
            log.info("Checked outlines: %d usable%s", len(entries), "".join("; " + r for r in reasons))
        for b in conn.execute("SELECT * FROM books WHERE kind='adventure'").fetchall():
            if b["status"] != "indexed":
                continue
            entry = _matches(b, entries)
            if entry is not None:
                _apply(conn, b, entry)
            elif b["outline"]:
                _unapply(conn, b["id"])
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('outlines_sig', ?)", (sig,))
        conn.commit()


def count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM books WHERE outline=1").fetchone()[0]
