"""The local D&D library: your own PDFs, indexed once into a gitignored SQLite file.

The user points the `library_path` setting at a folder with `campaigns/`, `settings/` and
`guidebooks/` subfolders. This module walks it, extracts each page's text with pypdfium2, reads the
outline (or finds chapter headings), and stores pages (FTS5), chapters and level ranges in
`library.sqlite3` next to the app database. Nothing is ever sent anywhere, and the index lives in
the data directory, which is gitignored.

Indexing is resumable: each page batch is committed with the book's progress, so a stop loses at
most one batch; a re-run skips books whose size and modification time are unchanged. A book that
can't be read (scanned pages, a zip, encrypted or corrupt) is recorded with a reason and skipped.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from . import db

KIND_BY_FOLDER = {"campaigns": "adventure", "settings": "setting", "guidebooks": "guidebook"}
BATCH_PAGES = 20
BLANK_PAGE_CHARS = 25        # a page with fewer characters than this has no usable text layer
SCANNED_RATIO = 0.9          # this share of blank pages makes a book "scanned"
EARLY_SCAN_PAGES = 50        # give up on an all-blank book after this many pages
PAGE_ROWID_SPAN = 1_000_000  # rowid in the FTS table = book id * span + page number

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path     TEXT NOT NULL UNIQUE,
    kind         TEXT NOT NULL,
    title        TEXT NOT NULL,
    size         INTEGER NOT NULL,
    mtime_ns     INTEGER NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',   -- pending | indexing | indexed | unreadable
    reason       TEXT,
    pages        INTEGER NOT NULL DEFAULT 0,
    pages_done   INTEGER NOT NULL DEFAULT 0,
    blank_pages  INTEGER NOT NULL DEFAULT 0,
    chapter_count INTEGER NOT NULL DEFAULT 0,
    has_outline  INTEGER NOT NULL DEFAULT 0,
    level_min    INTEGER,
    level_max    INTEGER,
    updated_at   REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chapters (
    book_id    INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    title      TEXT NOT NULL,
    start_page INTEGER NOT NULL,   -- 1-based
    end_page   INTEGER NOT NULL,
    level_min  INTEGER,
    level_max  INTEGER,
    PRIMARY KEY (book_id, idx)
);
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(text);
"""


# --- storage -------------------------------------------------------------------

def index_path() -> Path:
    """The library index sits beside the app database (so it follows AIDND_DATA_DIR)."""
    base = db._db_path.parent if db._db_path else db.DATA_DIR
    return Path(base) / "library.sqlite3"


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    path = index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _rowid(book_id: int, page: int) -> int:
    return book_id * PAGE_ROWID_SPAN + page


def _drop_content(conn: sqlite3.Connection, book_id: int) -> None:
    conn.execute("DELETE FROM pages_fts WHERE rowid >= ? AND rowid < ?",
                 (_rowid(book_id, 0), _rowid(book_id + 1, 0)))
    conn.execute("DELETE FROM chapters WHERE book_id = ?", (book_id,))


# --- the path setting ------------------------------------------------------------

def get_path() -> str:
    return str(db.get_settings().get("library_path") or "")


def set_path(path: str) -> str:
    """Save the library folder ('' clears it). Raises ValueError if it isn't an existing folder."""
    path = (path or "").strip().strip('"')
    if path and not Path(path).expanduser().is_dir():
        raise ValueError("That folder doesn't exist.")
    db.update_settings({"library_path": str(Path(path).expanduser()) if path else ""})
    return get_path()


def folder_counts(root: Path | str | None = None) -> dict[str, int]:
    root = Path(root or get_path() or ".")
    return {f: (sum(1 for p in (root / f).rglob("*") if p.is_file()) if (root / f).is_dir() else -1)
            for f in KIND_BY_FOLDER}


def scan_files(root: Path) -> list[tuple[str, str, Path]]:
    """(relative path with forward slashes, kind, absolute path) for every file under the three subfolders."""
    found = []
    for folder, kind in KIND_BY_FOLDER.items():
        base = root / folder
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                found.append((p.relative_to(root).as_posix(), kind, p))
    return found


# --- level heuristics ---------------------------------------------------------------

_ORD = r"(?:st|nd|rd|th)"
_SEP = r"\s*(?:to|through|and|-|Ã¢â‚¬â€œ|Ã¢â‚¬â€)\s*"
_RANGE_PATTERNS = [
    re.compile(rf"\b(\d{{1,2}}){_ORD}?(?:[- ]level)?{_SEP}(\d{{1,2}}){_ORD}?[- ]levels?\b", re.I),
    re.compile(rf"\bcharacters?\s+(?:of|at)\s+(\d{{1,2}}){_ORD}?(?:[- ]level)?{_SEP}(\d{{1,2}}){_ORD}?(?:[- ]levels?)?\b", re.I),
    re.compile(rf"\blevels?\s+(\d{{1,2}}){_SEP}(\d{{1,2}})\b", re.I),
]
_SINGLE_PATTERNS = [
    re.compile(rf"\b(\d{{1,2}}){_ORD}[- ]level\s+(?:characters?|party|adventurers|heroes|player characters)\b", re.I),
    re.compile(rf"\bcharacters?\s+(?:of|at)\s+(\d{{1,2}}){_ORD}[- ]level\b", re.I),
    re.compile(r"\baverage\s+party\s+level\s*(?:\(apl\))?\s*(?:is|of|:)?\s*(\d{1,2})\b", re.I),
    re.compile(r"^\s*levels?\s*[:.]?\s*(\d{1,2})\s*$", re.I | re.M),
]


def find_levels(text: str) -> tuple[int, int] | None:
    """The first level (or level range) a text says its characters should be, or None."""
    for pat in _RANGE_PATTERNS:
        for m in pat.finditer(text):
            lo, hi = int(m.group(1)), int(m.group(2))
            if 1 <= lo <= hi <= 20:
                return lo, hi
    for pat in _SINGLE_PATTERNS:
        for m in pat.finditer(text):
            lv = int(m.group(1))
            if 1 <= lv <= 20:
                return lv, lv
    return None


_HEADING = re.compile(r"^\s*(chapter|part|appendix|act)\s+([0-9ivxlc]+|[a-z]+)\b[^\n]{0,80}$", re.I)


def detect_headings(first_lines: list[tuple[int, str]]) -> list[tuple[str, int]]:
    """Fallback chapters for a book with no outline: pages that open with 'Chapter N ...' style lines."""
    out: list[tuple[str, int]] = []
    for page, text in first_lines:
        for line in text.splitlines()[:4]:
            if _HEADING.match(line):
                out.append((line.strip()[:120], page))
                break
    return out


# --- PDF reading -----------------------------------------------------------------------

class Unreadable(Exception):
    """A book that can't be indexed; the message is the reason shown to the user."""


def _open_pdf(path: Path):
    import pypdfium2 as pdfium
    try:
        with open(path, "rb") as fh:
            head = fh.read(2048)
            if head.find(b"%PDF-") < 0:
                if head.lstrip().lower().startswith((b"<!doctype", b"<html")):
                    raise Unreadable("Not a PDF: this is a saved web page (HTML), probably a failed download. "
                                     "Download the book again.")
                raise Unreadable("Not a PDF file.")
        return pdfium.PdfDocument(str(path))
    except Unreadable:
        raise
    except pdfium.PdfiumError as e:
        msg = str(e).lower()
        if "password" in msg:
            raise Unreadable("Encrypted PDF (password protected).") from None
        raise Unreadable("Corrupt or damaged PDF, couldn't be opened.") from None
    except OSError as e:
        raise Unreadable(f"Couldn't read the file ({e.__class__.__name__}).") from None


def _page_text(doc, index: int) -> str:
    page = doc[index]
    try:
        tp = page.get_textpage()
        try:
            return tp.get_text_range() or ""
        finally:
            tp.close()
    finally:
        page.close()


def _outline(doc, pages: int) -> list[tuple[str, int]]:
    """(title, 1-based start page) of the top outline level, or two levels when the top is too short."""
    try:
        items = []
        for it in doc.get_toc():
            dest = it.get_dest()
            items.append((it.level, (it.get_title() or "").strip(), dest.get_index() if dest else None))
    except Exception:
        return []
    items = [(lv, t, pi) for lv, t, pi in items if t and pi is not None and 0 <= pi < pages]
    for max_level in (0, 1):
        picked = [(t, pi + 1) for lv, t, pi in items if lv <= max_level]
        if len(picked) >= 2:
            return picked
    return [(t, pi + 1) for _, t, pi in items][:1] if len(items) == 1 else []


def _reason_for_non_pdf(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".zip", ".rar", ".7z", ".cbz"):
        return "Archive file, not a PDF. Unzip it and put the PDFs in the folder."
    return "Not a PDF file."


# --- progress state ---------------------------------------------------------------------

_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()
_progress: dict = {"running": False, "current": None, "current_page": 0, "current_pages": 0,
                   "started_at": None, "finished_at": None, "error": None}


def progress() -> dict:
    return dict(_progress)


def is_running() -> bool:
    return bool(_thread and _thread.is_alive())


def request_stop() -> None:
    _stop.set()


def wait(timeout: float | None = None) -> None:
    t = _thread
    if t:
        t.join(timeout)


# --- indexing ---------------------------------------------------------------------------

def _sync_books(conn: sqlite3.Connection, root: Path) -> list[sqlite3.Row]:
    """Make the books table match the folder: new files added, changed files reset, gone files dropped."""
    seen = set()
    for rel, kind, path in scan_files(root):
        seen.add(rel)
        st = path.stat()
        row = conn.execute("SELECT * FROM books WHERE rel_path = ?", (rel,)).fetchone()
        title = re.sub(r"\s+", " ", re.sub(r"[_]+", " ", path.stem)).strip()
        if row is None:
            conn.execute("INSERT INTO books (rel_path, kind, title, size, mtime_ns) VALUES (?,?,?,?,?)",
                         (rel, kind, title, st.st_size, st.st_mtime_ns))
        elif (row["size"], row["mtime_ns"]) != (st.st_size, st.st_mtime_ns) or row["kind"] != kind:
            _drop_content(conn, row["id"])
            conn.execute("UPDATE books SET kind=?, size=?, mtime_ns=?, status='pending', reason=NULL, pages=0, "
                         "pages_done=0, blank_pages=0, chapter_count=0, has_outline=0, level_min=NULL, "
                         "level_max=NULL WHERE id=?", (kind, st.st_size, st.st_mtime_ns, row["id"]))
    for row in conn.execute("SELECT id, rel_path FROM books").fetchall():
        if row["rel_path"] not in seen:
            _drop_content(conn, row["id"])
            conn.execute("DELETE FROM books WHERE id = ?", (row["id"],))
    conn.commit()
    return conn.execute("SELECT * FROM books ORDER BY rel_path").fetchall()


def _mark_unreadable(conn: sqlite3.Connection, book_id: int, reason: str, pages: int = 0) -> None:
    _drop_content(conn, book_id)
    conn.execute("UPDATE books SET status='unreadable', reason=?, pages=?, pages_done=0, updated_at=? WHERE id=?",
                 (reason, pages, time.time(), book_id))
    conn.commit()


def _page_texts(conn: sqlite3.Connection, book_id: int, first: int, last: int) -> list[tuple[int, str]]:
    rows = conn.execute("SELECT rowid, text FROM pages_fts WHERE rowid >= ? AND rowid <= ? ORDER BY rowid",
                        (_rowid(book_id, first), _rowid(book_id, last))).fetchall()
    return [(r["rowid"] - book_id * PAGE_ROWID_SPAN, r["text"]) for r in rows]


def _finish_book(conn: sqlite3.Connection, book: sqlite3.Row, doc, pages: int) -> None:
    """Chapters, level ranges and the final status, from the stored pages. Safe to repeat."""
    book_id = book["id"]
    chapters = _outline(doc, pages)
    has_outline = bool(chapters)
    if not chapters:
        firsts = [(p, t[:400]) for p, t in _page_texts(conn, book_id, 1, pages)]
        chapters = detect_headings(firsts)
    chapters = sorted(dict.fromkeys(chapters), key=lambda c: c[1])
    conn.execute("DELETE FROM chapters WHERE book_id = ?", (book_id,))
    adventure = book["kind"] == "adventure"
    lows, highs = [], []
    for i, (title, start) in enumerate(chapters):
        end = (chapters[i + 1][1] - 1) if i + 1 < len(chapters) else pages
        end = max(end, start)
        lv = None
        if adventure:
            text = "\n".join(t for _, t in _page_texts(conn, book_id, start, min(end, start + 3)))
            lv = find_levels(text)
            if lv:
                lows.append(lv[0])
                highs.append(lv[1])
        conn.execute("INSERT INTO chapters (book_id, idx, title, start_page, end_page, level_min, level_max) "
                     "VALUES (?,?,?,?,?,?,?)", (book_id, i + 1, title[:200], start, end,
                                                lv[0] if lv else None, lv[1] if lv else None))
    book_lv = None
    if adventure:
        front = "\n".join(t for _, t in _page_texts(conn, book_id, 1, min(pages, 12)))
        book_lv = find_levels(front)
        if book_lv is None and lows:
            book_lv = (min(lows), max(highs))
    conn.execute("UPDATE books SET status='indexed', reason=NULL, chapter_count=?, has_outline=?, level_min=?, "
                 "level_max=?, updated_at=? WHERE id=?",
                 (len(chapters), int(has_outline), book_lv[0] if book_lv else None,
                  book_lv[1] if book_lv else None, time.time(), book_id))
    conn.commit()


def index_book(conn: sqlite3.Connection, root: Path, book: sqlite3.Row,
               stop: Callable[[], bool] | None = None) -> str:
    """Index one book, resuming from its last committed page. Returns its status ('indexed',
    'unreadable', or 'stopped' when `stop` fired between page batches)."""
    book_id = book["id"]
    path = root / book["rel_path"]
    if path.suffix.lower() != ".pdf":
        _mark_unreadable(conn, book_id, _reason_for_non_pdf(path))
        return "unreadable"
    try:
        doc = _open_pdf(path)
    except Unreadable as e:
        _mark_unreadable(conn, book_id, str(e))
        return "unreadable"
    try:
        pages = len(doc)
        if pages == 0:
            _mark_unreadable(conn, book_id, "The PDF has no pages.")
            return "unreadable"
        done, blank = book["pages_done"], book["blank_pages"]
        if book["pages"] != pages:   # a half-done book from a different run of the file: start over
            _drop_content(conn, book_id)
            done = blank = 0
        conn.execute("UPDATE books SET status='indexing', pages=?, updated_at=? WHERE id=?",
                     (pages, time.time(), book_id))
        conn.commit()
        while done < pages:
            if stop and stop():
                return "stopped"
            end = min(pages, done + BATCH_PAGES)
            batch = []
            for i in range(done, end):
                try:
                    text = _page_text(doc, i)
                except Exception:
                    text = ""
                text = re.sub(r"[ \t]+", " ", text.replace("\r", "")).strip()
                if len(text) < BLANK_PAGE_CHARS:
                    blank += 1
                batch.append((_rowid(book_id, i + 1), text))
            conn.executemany("INSERT OR REPLACE INTO pages_fts (rowid, text) VALUES (?, ?)", batch)
            done = end
            conn.execute("UPDATE books SET pages_done=?, blank_pages=?, updated_at=? WHERE id=?",
                         (done, blank, time.time(), book_id))
            conn.commit()
            _progress.update(current_page=done)
            if done >= min(pages, EARLY_SCAN_PAGES) and blank >= done:
                break    # nothing but blank pages so far: scanned, no point reading on
        if pages and blank / max(done, 1) >= SCANNED_RATIO:
            _mark_unreadable(conn, book_id,
                             "Scanned pages with no text layer. Run it through OCR, then re-index.", pages)
            return "unreadable"
        _finish_book(conn, book, doc, pages)
        return "indexed"
    except sqlite3.Error:
        raise
    except Exception as e:  # anything odd inside a book is that book's problem, not the run's
        _mark_unreadable(conn, book_id, f"Couldn't read this PDF ({e.__class__.__name__}).")
        return "unreadable"
    finally:
        doc.close()


def index_library(root: Path | str | None = None, *, reindex: bool = False, only: str | None = None,
                  stop: Callable[[], bool] | None = None) -> dict:
    """Index every book under the library folder that isn't already done. Resumable and never raises
    for a bad book. `reindex` forgets earlier results first (all books, or just `only`)."""
    root = Path(root or get_path())
    if not root.is_dir():
        raise ValueError("The library folder doesn't exist.")
    stopper = lambda: _stop.is_set() or bool(stop and stop())  # noqa: E731
    counts = {"indexed": 0, "unreadable": 0, "skipped": 0, "stopped": 0}
    with _connect() as conn:
        books = _sync_books(conn, root)
        if reindex:
            for b in books:
                if only is None or b["rel_path"] == only:
                    _drop_content(conn, b["id"])
                    conn.execute("UPDATE books SET status='pending', reason=NULL, pages=0, pages_done=0, "
                                 "blank_pages=0, chapter_count=0, has_outline=0, level_min=NULL, level_max=NULL "
                                 "WHERE id=?", (b["id"],))
            conn.commit()
            books = conn.execute("SELECT * FROM books ORDER BY rel_path").fetchall()
        for b in books:
            if b["status"] in ("indexed", "unreadable"):
                counts["skipped"] += 1
                continue
            if only is not None and b["rel_path"] != only:
                continue
            if stopper():
                counts["stopped"] += 1
                break
            _progress.update(current=b["rel_path"], current_page=b["pages_done"], current_pages=b["pages"])
            result = index_book(conn, root, b, stopper)
            if result == "stopped":
                counts["stopped"] += 1
                break
            counts[result] += 1
    return counts


# --- background run (for the API) -------------------------------------------------------

def start_background(*, reindex: bool = False, only: str | None = None) -> bool:
    """Start indexing in a thread. False if a run is already going."""
    global _thread
    with _lock:
        if is_running():
            return False
        _stop.clear()
        _progress.update(running=True, current=None, current_page=0, current_pages=0,
                         started_at=time.time(), finished_at=None, error=None)

        def run():
            try:
                index_library(reindex=reindex, only=only)
            except Exception as e:   # surfaced in the progress, never a crash
                _progress["error"] = str(e)
            finally:
                _progress.update(running=False, current=None, finished_at=time.time())

        _thread = threading.Thread(target=run, name="library-index", daemon=True)
        _thread.start()
        return True


def status() -> dict:
    """Per-book results and progress. Never any book text, and no chapter titles."""
    path = get_path()
    books: list[dict] = []
    if index_path().exists() or path:
        with _connect() as conn:
            for r in conn.execute("SELECT * FROM books ORDER BY kind, rel_path").fetchall():
                books.append({
                    "path": r["rel_path"], "title": r["title"], "kind": r["kind"], "status": r["status"],
                    "reason": r["reason"], "pages": r["pages"], "pages_done": r["pages_done"],
                    "chapters": r["chapter_count"], "has_outline": bool(r["has_outline"]),
                    "level_min": r["level_min"], "level_max": r["level_max"],
                })
    total = len(books)
    done = sum(1 for b in books if b["status"] in ("indexed", "unreadable"))
    prog = progress()
    prog["running"] = is_running()
    return {
        "path": path,
        "path_exists": bool(path) and Path(path).is_dir(),
        "folders": folder_counts(path) if path and Path(path).is_dir() else {},
        "books": books,
        "total": total,
        "done": done,
        "indexed": sum(1 for b in books if b["status"] == "indexed"),
        "unreadable": sum(1 for b in books if b["status"] == "unreadable"),
        "progress": prog,
    }
