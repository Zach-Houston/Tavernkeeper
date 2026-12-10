"""The local D&D library: your own PDFs, indexed once into a gitignored SQLite file.

The user points the `library_path` setting at a folder with `campaigns/`, `settings/` and
`guidebooks/` subfolders. This module walks it, extracts each page's text with pypdfium2, reads the
outline (or finds chapter headings), and stores pages (FTS5), chapters and level ranges in
`library.sqlite3` next to the app database. Nothing is ever sent anywhere, and the index lives in
the data directory, which is gitignored.

Indexing is resumable: each page batch is committed with the book's progress, so a stop loses at
most one batch; a re-run skips books whose size and modification time are unchanged. A book that
can't be read (a scan OCR found nothing in, a zip, encrypted or corrupt) is recorded with a reason and
skipped.

Pages with no text layer are read by local OCR when `rapidocr-onnxruntime` is installed (Apache-2.0,
models bundled in the package, no network at run time; pages are rendered by pypdfium2). OCR is
optional: without the package a scanned book is reported as unreadable, as before.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sqlite3
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterable, Iterator

from . import db, library_outlines

log = logging.getLogger(__name__)

KIND_BY_FOLDER = {"campaigns": "adventure", "settings": "setting", "guidebooks": "guidebook"}
BATCH_PAGES = 20
BLANK_PAGE_CHARS = 25        # a page with fewer characters than this has no usable text layer
SCANNED_RATIO = 0.9          # this share of blank pages makes a book "scanned"
OCR_BOOK_RATIO = 0.5         # OCR a book only when at least this share of its pages has no text layer
OCR_MIN_SCORE = 0.5          # OCR lines the engine is less sure of than this are dropped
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
    ocr_pages    INTEGER NOT NULL DEFAULT 0,   -- pages whose text came from OCR
    garbled_pages INTEGER NOT NULL DEFAULT 0,  -- pages whose text layer was junk (see is_garbled): OCR'd, else left blank
    garbled_left INTEGER NOT NULL DEFAULT 0,   -- of those, pages still junk (blank, or kept as stored): counted across runs for the 30% rule
    garble_ver   INTEGER NOT NULL DEFAULT 0,   -- GARBLE_VERSION the stored pages were last checked with
    chapter_count INTEGER NOT NULL DEFAULT 0,
    has_outline  INTEGER NOT NULL DEFAULT 0,
    options_done INTEGER NOT NULL DEFAULT 0,   -- a guidebook's options (see guidebook.py) have been extracted
    chapters_ver INTEGER NOT NULL DEFAULT 0,   -- CHAPTERS_VERSION the chapters were last built with
    options_ver  INTEGER NOT NULL DEFAULT 0,   -- OPTIONS_VERSION a guidebook's options were last built with
    level_min    INTEGER,
    level_max    INTEGER,
    level_src    TEXT,                          -- 'stated' (the book says so), 'monsters' (estimated from its stat blocks), 'outline' (a checked outline); NULL: none
    outline      INTEGER NOT NULL DEFAULT 0,    -- a checked outline (library_outlines.py) replaced the app's own chapter parse
    outline_start INTEGER,                      -- the outline's start chapter (idx)
    structure    TEXT,                          -- the outline's 'campaign' or 'anthology'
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
    level_src  TEXT,               -- 'stated' (the chapter says so), 'estimated' (spread over the book's range) or 'outline'; NULL: none
    playable   INTEGER,            -- from a checked outline: 1 playable, 0 not; NULL: the app decides (library_lookup.classify_matter)
    PRIMARY KEY (book_id, idx)
);
CREATE TABLE IF NOT EXISTS own_parse (   -- the app's own chapters of a book while a checked outline replaces them
    book_id INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
    data    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS options (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id    INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,      -- race | subclass | spell | feat
    name       TEXT NOT NULL,
    class_name TEXT NOT NULL DEFAULT '',
    level      INTEGER,            -- a spell's level
    page       INTEGER NOT NULL,
    excerpt    TEXT NOT NULL DEFAULT '',   -- at most 30 words, for the picker
    UNIQUE (book_id, kind, name, class_name)
);
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(text);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


# --- storage -------------------------------------------------------------------

def index_path() -> Path:
    """The library index sits beside the app database (so it follows AIDND_DATA_DIR)."""
    base = db._db_path.parent if db._db_path else db.DATA_DIR
    return Path(base) / "library.sqlite3"


_migrated: set[str] = set()          # index files whose schema this process has already brought up to date
_migrate_lock = threading.Lock()


def _migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(books)")}
    if "ocr_pages" not in cols:      # an index made before OCR existed
        conn.execute("ALTER TABLE books ADD COLUMN ocr_pages INTEGER NOT NULL DEFAULT 0")
    if "options_done" not in cols:   # an index made before guidebook options existed: they are filled in on the next run
        conn.execute("ALTER TABLE books ADD COLUMN options_done INTEGER NOT NULL DEFAULT 0")
    if "chapters_ver" not in cols:   # chapters made by an older rule: rebuilt from the stored pages on the next run
        conn.execute("ALTER TABLE books ADD COLUMN chapters_ver INTEGER NOT NULL DEFAULT 0")
    if "options_ver" not in cols:    # options made by an older rule: rebuilt once from the stored pages on the next run
        conn.execute("ALTER TABLE books ADD COLUMN options_ver INTEGER NOT NULL DEFAULT 0")
    if "level_src" not in cols:      # a book range's source: stated by the book, or estimated from its monsters
        conn.executescript("BEGIN; ALTER TABLE books ADD COLUMN level_src TEXT; "
                           "UPDATE books SET level_src='stated' WHERE level_min IS NOT NULL; COMMIT;")
    for col, ddl in (("garbled_pages", "INTEGER NOT NULL DEFAULT 0"), ("garble_ver", "INTEGER NOT NULL DEFAULT 0"),
                     ("garbled_left", "INTEGER NOT NULL DEFAULT 0")):
        if col not in cols:          # an index made before the garbled-text check: its stored pages are checked once
            conn.execute(f"ALTER TABLE books ADD COLUMN {col} {ddl}")
    for col, ddl in (("outline", "INTEGER NOT NULL DEFAULT 0"), ("outline_start", "INTEGER"), ("structure", "TEXT")):
        if col not in cols:          # an index made before checked outlines existed
            conn.execute(f"ALTER TABLE books ADD COLUMN {col} {ddl}")
    if "playable" not in {r["name"] for r in conn.execute("PRAGMA table_info(chapters)")}:
        conn.execute("ALTER TABLE chapters ADD COLUMN playable INTEGER")
    if "level_src" not in {r["name"] for r in conn.execute("PRAGMA table_info(chapters)")}:
        # one transaction, so a stop in between cannot leave the column added and its backfill undone
        conn.executescript("BEGIN; ALTER TABLE chapters ADD COLUMN level_src TEXT; "      # a chapter level's source
                           "UPDATE chapters SET level_src='stated' WHERE level_min IS NOT NULL; COMMIT;")


@contextmanager
def _connect(timeout: float = 30) -> Iterator[sqlite3.Connection]:
    path = index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path)
    if not path.exists():
        _migrated.discard(key)       # a new or replaced file starts unmigrated
    conn = sqlite3.connect(path, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if key not in _migrated:         # once per process per index file, not on every read connection
        with _migrate_lock:
            if key not in _migrated:
                _migrate(conn)
                conn.commit()
                _migrated.add(key)
    try:                             # a new or changed outlines file is applied here, from the stored index alone
        library_outlines.sync(conn)
    except sqlite3.Error as e:       # busy while indexing: the next connection tries again
        conn.rollback()
        log.warning("Applying the checked outlines failed (%s)", e.__class__.__name__)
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
    conn.execute("DELETE FROM own_parse WHERE book_id = ?", (book_id,))
    conn.execute("DELETE FROM options WHERE book_id = ?", (book_id,))


# --- the path setting ------------------------------------------------------------

def get_path() -> str:
    return str(db.get_settings().get("library_path") or "")


def _norm(path: str) -> str:
    return os.path.normcase(str(Path(path).expanduser())) if path else ""


def _wipe(conn: sqlite3.Connection) -> None:
    """Drop every book, chapter and page, and compact the file so the text is really gone."""
    conn.execute("DELETE FROM pages_fts")
    conn.execute("DELETE FROM chapters")
    conn.execute("DELETE FROM own_parse")
    conn.execute("DELETE FROM options")
    conn.execute("DELETE FROM books")
    conn.execute("DELETE FROM meta")
    conn.commit()
    conn.execute("VACUUM")


def reset_index() -> None:
    """Forget everything indexed: the file is removed, so no book text stays on disk."""
    base = index_path()
    _migrated.discard(str(base))
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            Path(str(base) + suffix).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            if suffix == "":      # couldn't delete the file: empty it and compact instead
                with _connect() as conn:
                    _wipe(conn)
                return


def set_path(path: str) -> str:
    """Save the library folder ('' clears it). Raises ValueError if it isn't an existing folder.
    Changing or clearing the folder drops the old folder's index."""
    path = (path or "").strip().strip('"')
    if path and not Path(path).expanduser().is_dir():
        raise ValueError("That folder doesn't exist.")
    old = get_path()
    new = str(Path(path).expanduser()) if path else ""
    if _norm(old) != _norm(new):
        reset_index()
    db.update_settings({"library_path": new})
    return get_path()


# --- scanning the folder ------------------------------------------------------------------

ARCHIVE_EXTS = (".zip", ".rar", ".7z", ".cbz", ".epub")
JUNK_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
TEMP_EXTS = (".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload")
UNREADABLE_PATH = "Path too long or unreadable."
STRAY_KIND = "other"
STRAY_REASON = "Not in the campaigns, settings or guidebooks folder, so it isn't read. Move it into one of them."
JUNK_DIRS = {"$recycle.bin", "system volume information", "recycler", "lost+found", "__macosx"}
_WIN_HIDDEN_SYSTEM = 0x2 | 0x4   # FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM
_LONG_PREFIX = "\\\\?\\"


def _long(path: Path) -> Path:
    """On Windows the \\\\?\\ prefix lets paths past 260 characters be opened."""
    s = str(path)
    if os.name == "nt" and len(s) >= 240 and not s.startswith(_LONG_PREFIX):
        s = os.path.abspath(s)
        if s.startswith("\\\\"):
            return Path(_LONG_PREFIX + "UNC\\" + s[2:])
        return Path(_LONG_PREFIX + s)
    return path


def _is_junk(name: str) -> bool:
    low = name.lower()
    return (name.startswith(".") or name.startswith("~$") or low in JUNK_NAMES
            or low.endswith(TEMP_EXTS) or low.endswith("~"))


def _is_junk_dir(entry) -> bool:
    """Recycle bin, volume metadata and other hidden or system folders: never book folders."""
    low = entry.name.lower()
    return low in JUNK_DIRS or entry.name.startswith("$") or _hidden_attr(Path(entry.path))


def _hidden_attr(path: Path) -> bool:
    try:
        return bool(getattr(os.stat(path), "st_file_attributes", 0) & _WIN_HIDDEN_SYSTEM)
    except OSError:
        return False


def _is_book_name(name: str) -> bool:
    return name.lower().endswith((".pdf",) + ARCHIVE_EXTS)


def scan_files(root: Path) -> list[tuple[str, str, Path]]:
    """(relative path with forward slashes, kind, absolute path) for every PDF (and archive or ebook,
    which are reported as unreadable) under the three subfolders. Hidden, system, temporary and
    partly downloaded files, other non-book files and links pointing outside the folder are ignored."""
    return [(rel, kind, p) for rel, kind, p, _err in _scan(root)]


def _kind_folders(root_l: Path) -> list[tuple[str, str]]:
    """(folder name as it is on disk, kind) for each of the three folders, matched case-insensitively
    (on Windows `Campaigns` is the same folder as `campaigns`)."""
    out: list[tuple[str, str]] = []
    try:
        with os.scandir(root_l) as it:
            for e in sorted(it, key=lambda e: e.name):
                try:
                    if e.name.lower() in KIND_BY_FOLDER and e.is_dir():
                        out.append((e.name, KIND_BY_FOLDER[e.name.lower()]))
                except OSError:
                    continue
    except OSError:
        pass
    return out


def _scan(root: Path) -> list[tuple[str, str, Path, str | None]]:
    """Like scan_files, plus a reason for entries that couldn't be looked at (or None)."""
    found: list[tuple[str, str, Path, str | None]] = []
    root_l = _long(root)
    try:
        real_root = Path(os.path.realpath(root))
    except OSError:
        return found
    for folder, kind in _kind_folders(root_l):

        def on_error(err: OSError, _kind=kind) -> None:
            fn = getattr(err, "filename", None)
            if fn:
                try:
                    found.append((Path(fn).relative_to(root_l).as_posix(), _kind, Path(fn), UNREADABLE_PATH))
                except ValueError:
                    pass

        for dirpath, dirnames, filenames in os.walk(root_l / folder, onerror=on_error):
            dirnames[:] = sorted(d for d in dirnames if not _is_junk(d))
            for name in sorted(filenames):
                if _is_junk(name) or not _is_book_name(name):
                    continue
                p = Path(dirpath) / name
                try:
                    rel = p.relative_to(root_l).as_posix()
                except ValueError:
                    continue
                try:
                    if p.is_symlink():
                        try:
                            Path(os.path.realpath(p)).relative_to(real_root)
                        except ValueError:
                            continue   # a link leading out of the library folder
                    if _hidden_attr(p):
                        continue
                except OSError:
                    found.append((rel, kind, p, UNREADABLE_PATH))
                    continue
                found.append((rel, kind, p, None))
    _scan_strays(root_l, real_root, found)
    found.sort(key=lambda e: e[0])
    return found


def _scan_strays(root_l: Path, real_root: Path, found: list) -> None:
    """Book-like files in the library root, or one level down in a folder other than the three, are
    reported as unreadable (they would otherwise be silently ignored). Cheap: no deeper walk."""
    def book_files(folder: Path):
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            try:
                if _is_junk(e.name) or not _is_book_name(e.name) or not e.is_file():
                    continue
                p = Path(e.path)
                if e.is_symlink():
                    try:
                        Path(os.path.realpath(p)).relative_to(real_root)
                    except ValueError:
                        continue
                if _hidden_attr(p):
                    continue
                yield p
            except OSError:
                continue

    folders = [root_l]
    try:
        with os.scandir(root_l) as it:
            folders += sorted((Path(e.path) for e in it
                               if e.is_dir() and not _is_junk(e.name) and not _is_junk_dir(e)
                               and e.name.lower() not in KIND_BY_FOLDER),
                              key=lambda p: p.name)
    except OSError:
        pass
    for folder in folders:
        for p in book_files(folder):
            try:
                found.append((p.relative_to(root_l).as_posix(), STRAY_KIND, p, STRAY_REASON))
            except ValueError:
                pass


def folder_counts(root: Path | str | None = None) -> dict[str, int]:
    root_s = str(root or get_path())
    if not root_s:
        return {}
    root = Path(root_s)
    counts = {}
    present = {name.lower() for name, _k in _kind_folders(_long(root))}
    for f in KIND_BY_FOLDER:
        counts[f] = 0 if f in present else -1
    for rel, _kind, _p, _err in _scan(root):
        top = rel.split("/")[0].lower()
        if counts.get(top, -1) >= 0:
            counts[top] += 1
    return counts


# --- level heuristics ---------------------------------------------------------------

_ORD = r"(?:st|nd|rd|th)"
_SEP = r"\s*(?:to|through|and|[-\u2010-\u2015\u2212])\s*"
# a dungeon's levels, spell levels and page ranges are not hero levels
_NOT_LEVELS = r"(?!\s+(?:of\s+(?:the\s+)?(?:dungeon|castle|tower|mine|keep)\b|spell|slot))"
# rules text ("Level 3 characters have...") is not an adventure's statement: a single level needs adventure context
_RULES_VERB = r"(?!\s+(?:must|can|cannot|may|have|has|gain|gains|get|gets|receive|start|need|do|does|will|make|take|are|should\s+avoid)\b)"
_FOR = r"\b(?:for|of|with|recommended|designed|intended|suitable|ideal|written|meant|made)\s+(?:[\w-]+\s+){0,3}?"
_HEROES = r"(?:characters?|party|adventurers|heroes|player characters)"
_RANGE_PATTERNS = [
    re.compile(rf"(?<!page )(?<!pages )\b(\d{{1,2}}){_ORD}?(?:[- ]level)?{_SEP}(\d{{1,2}}){_ORD}?[- ]levels?\b{_NOT_LEVELS}", re.I),
    re.compile(rf"\bcharacters?\s+(?:of|at)\s+(\d{{1,2}}){_ORD}?(?:[- ]level)?{_SEP}(\d{{1,2}}){_ORD}?(?:[- ]levels?)?\b{_NOT_LEVELS}", re.I),
    re.compile(rf"(?<!page )(?<!pages )\blevels?\s+(\d{{1,2}}){_ORD}?{_SEP}(\d{{1,2}}){_ORD}?\b{_NOT_LEVELS}", re.I),
]
_SINGLE_PATTERNS = [
    re.compile(rf"{_FOR}(\d{{1,2}}){_ORD}[- ]level\s+{_HEROES}\b{_RULES_VERB}", re.I),
    re.compile(rf"\bcharacters?\s+(?:of|at)\s+(\d{{1,2}}){_ORD}[- ]level\b", re.I),
    re.compile(rf"{_FOR}level\s+(\d{{1,2}})\s+{_HEROES}\b{_RULES_VERB}", re.I),
    re.compile(rf"\bshould\s+be\s+(?:at\s+least\s+|about\s+|around\s+)?(\d{{1,2}}){_ORD}[- ]level\b(?=[^.\n]{{0,60}}\b(?:characters?|party|adventurers|heroes)\b|[^.\n]{{0,60}}\bto\s+(?:play|attempt|take|run|begin|start|tackle|face))", re.I),
    re.compile(r"\b(?:characters?|party|adventurers|heroes)\s+(?:who\s+are\s+|that\s+are\s+|should\s+be\s+|are\s+|is\s+|of\s+|at\s+)?level\s+(\d{1,2})\b(?!\s*(?:spell|slot|feature|(?:and|or|to|through|[-\u2010-\u2015])\s*\d))" + _RULES_VERB, re.I),
    re.compile(r"\bAPL\s*[:=]?\s*(\d{1,2})\b"),
    re.compile(r"\baverage\s+party\s+level\s*(?:\(apl\))?\s*(?:is|of|:|=)?\s*(\d{1,2})\b", re.I),
    re.compile(r"^\s*levels?\s*[:.]?\s*(\d{1,2})\s*$", re.I | re.M),
]


def find_levels(text: str, strict: bool = False) -> tuple[int, int] | None:
    """The first level (or level range) a text says its characters should be, or None. `strict` (for a
    whole chapter, where a stray "Level 5" line is more likely a table) leaves out the bare "Level N" line."""
    if strict:      # a whole chapter: the statement nearest its start wins (a sidebar further down is not its range)
        best = None
        for pats, ranged in ((_RANGE_PATTERNS, True), (_SINGLE_PATTERNS[:-1], False)):
            for pat in pats:
                for m in pat.finditer(text):
                    lo, hi = (int(m.group(1)), int(m.group(2))) if ranged else (int(m.group(1)),) * 2
                    if 1 <= lo <= hi <= 20 and (best is None or m.start() < best[0]):
                        best = (m.start(), lo, hi)
        return (best[1], best[2]) if best else None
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


_WORDS = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
          "seventeen eighteen nineteen twenty").split()
_NUM = (r"(?:\d{1,3}|[IVXLC]{1,6}|(?i:" + "|".join(_WORDS) + r"))")
_HEADING = re.compile(r"^\W{0,3}(?:(?i:(chapter|part|episode|act))(\s*)(" + _NUM + r")|(?i:(appendix))\s+(" + _NUM
                      + r"|[A-Z]))\b\s*[:.\-–—]?\s*([^\n]{0,70})$")
HEAD_LINES = 5                  # how far down a page a chapter heading may sit (a running header comes first)
MIN_CHAPTER_PAGES = 2


def _roman(s: str) -> int | None:
    vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
    if not s or any(c not in vals for c in s):
        return None
    total = 0
    for i, c in enumerate(s):
        total += -vals[c] if i + 1 < len(s) and vals[c] < vals[s[i + 1]] else vals[c]
    return total


def _num_value(token: str):
    if token.isdigit():
        return int(token)
    if token.lower() in _WORDS:
        return _WORDS.index(token.lower()) + 1
    return _roman(token) or token.lower()


def _heading_at(lines: list[str], i: int):
    """(keyword, number value, title) when line i is a chapter heading, else None."""
    m = _HEADING.match(lines[i].strip())
    if not m:
        return None
    rest = m.group(6).strip()
    glued = m.group(3) is not None and not m.group(2)
    if glued and m.group(3).lower() in _WORDS and not m.group(3)[0].isupper():
        return None                                  # "Partone" is not a heading; "PartI", "Chapter1", "ChapterOne" are
    if rest.endswith(".") and len(rest.split()) > 6:
        return None                                  # a sentence that happens to start with "Part 2 ..."
    if not rest and i + 1 < len(lines):              # "CHAPTER THREE" with the title on the next line
        nxt = lines[i + 1].strip()
        if nxt and len(nxt) <= 60 and not nxt.endswith(".") and not _HEADING.match(nxt):
            rest = nxt
    kw = (m.group(1) or m.group(4)).lower()
    raw = m.group(3) or m.group(5)
    token = raw.capitalize() if raw.lower() in _WORDS else raw
    title = f"{kw.capitalize()} {token}" + (f": {rest}" if rest else "")
    return kw, _num_value(raw), title


def detect_headings(first_lines: list[tuple[int, str]]) -> list[tuple[str, int]]:
    return [(t, p) for t, p, _k in _detect(first_lines)]


def _detect(first_lines: list[tuple[int, str]]) -> list[tuple[str, int, tuple]]:
    """Fallback chapters for a book with no usable outline: pages that open with 'Chapter N ...', 'CHAPTER
    THREE', 'Part 2', 'Episode 1', 'Act II' style lines. A heading repeated as a running header or footer
    (on half the pages, or again on later pages of its own chapter) starts a chapter only once."""
    found: list[tuple[int, tuple, str]] = []
    pages_with: dict[tuple, int] = {}
    for page, text in first_lines:
        lines = [ln for ln in text.splitlines() if ln.strip()][:HEAD_LINES]
        keys_here = set()
        for i in range(len(lines)):
            h = _heading_at(lines, i)
            if h:
                kv = (h[0], h[1])
                if kv not in keys_here:
                    keys_here.add(kv)
                    found.append((page, kv, h[2]))
                break
        for kv in keys_here:
            pages_with[kv] = pages_with.get(kv, 0) + 1
    total = max(len(first_lines), 1)
    out: list[tuple[str, int, tuple]] = []
    seen: set = set()
    for page, kv, title in found:
        if kv in seen or (pages_with[kv] >= 5 and pages_with[kv] * 2 >= total):
            continue                                  # a header or footer, not a chapter start
        seen.add(kv)
        out.append((title[:120], page, kv))
    return out


def merge_short(chapters: list[tuple[str, int, tuple]], pages: int,
                min_pages: int = MIN_CHAPTER_PAGES) -> list[tuple[str, int]]:
    """Drop chapters shorter than `min_pages` into the one before (a heading that isn't a real chapter start).
    A short one that numbers on from the one before it ("Chapter 4" after "Chapter 3") is a real, brief chapter."""
    out: list[tuple[str, int]] = []
    last: tuple | None = None
    for i, (title, start, key) in enumerate(chapters):
        end = (chapters[i + 1][1] - 1) if i + 1 < len(chapters) else pages
        follows = (last is not None and last[0] == key[0] and isinstance(last[1], int)
                   and isinstance(key[1], int) and key[1] == last[1] + 1)
        if out and end - start + 1 < min_pages and not follows:
            continue
        out.append((title, start))
        last = key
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
        if str(path).startswith(_LONG_PREFIX):   # pdfium can't take the long-path prefix: hand it the open file
            return pdfium.PdfDocument(open(path, "rb"), autoclose=True)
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


# --- garbled text layers ---------------------------------------------------------------------------------
# A font with a custom encoding makes the PDF's text layer junk: symbols and random letters. Such a page is treated
# like a page with no text layer: read by OCR when it is available, otherwise left blank and counted.

GARBLE_VERSION = 1             # bump when is_garbled changes: indexed books' stored pages are checked once more
GARBLE_MIN_CHARS = 80          # a shorter page is too little to judge
GARBLE_ODD_SHARE = 0.2         # this share of non-space characters outside Latin letters, digits and ordinary punctuation
GARBLE_MIN_WORDS = 25          # words (3+ characters with letters and no digits, not ALL CAPS) needed for the word tests
GARBLE_RUN_LENGTH = 15          # an unbroken run of letters this long is rarely a word
GARBLE_RUN_SHARE = 0.2         # this share of a page's letters inside such runs: words glued together without spaces (clean pages sit near 0.00-0.01)
GARBLE_NOVOWEL_MIN_WORDS = 30  # words of 3+ letters needed for the no-vowel test
GARBLE_NOVOWEL_SHARE = 0.15    # this share of them with no vowel (a e i o u y, either case): junk pseudo-words
GARBLE_MIN_LETTERS = 120      # letters needed for the vowel test
GARBLE_VOWEL_SHARE = 0.26      # below this share of vowels among the letters

GARBLE_WEIRD_SHARE = 0.4       # ... of which this share look unlike any word
GARBLE_COMMON_SHARE = 0.03     # ... and fewer than this share are everyday English words
GARBLE_PAGES_SHARE = 0.3       # a book with this share of its pages garbled and not fixed by OCR is reported, not indexed
_COMMON = frozenset("the and of to in is it you that was for on are with as his they at be this have from or one had "
                    "by not but what all were when we there can an your which their said if do will each about how up "
                    "out them then she many some so these would other into has more her two like him see time could no "
                    "make than first been its who now people my made over did down only way find use may water long "
                    "little very after words called just where most know get through back much before go good new "
                    "write our me man too any day same right look think also around another came come work three".split())
_ODD_OK = frozenset("""!"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~""")
_VOWELS = frozenset("aeiouyAEIOUY\u00c0\u00c1\u00c2\u00c3\u00c4\u00c5\u00c6\u00c8\u00c9\u00ca\u00cb\u00cc\u00cd\u00ce\u00cf"
                    "\u00d2\u00d3\u00d4\u00d5\u00d6\u00d8\u00d9\u00da\u00db\u00dc\u00e0\u00e1\u00e2\u00e3\u00e4\u00e5"
                    "\u00e6\u00e8\u00e9\u00ea\u00eb\u00ec\u00ed\u00ee\u00ef\u00f2\u00f3\u00f4\u00f5\u00f6\u00f8\u00f9"
                    "\u00fa\u00fb\u00fc")
_WORDISH = re.compile(r"[^\W\d_]+")
_LETTER_RUN = re.compile(r"[^\W\d_]+")
_CONSONANTS6 = re.compile(r"[^aeiouyAEIOUY\W\d_]{6,}")


_LATIN_END = 0x250


def _odd_char(c: str) -> bool:
    """A character only a broken encoding produces: private-use, control, unassigned, surrogate or replacement.
    Other scripts (Greek, Cyrillic, CJK, accented Latin) and the box-drawing, checkbox and arrow glyphs that
    handouts and tables use are ordinary."""
    return c == "\ufffd" or unicodedata.category(c) in ("Co", "Cc", "Cs", "Cn") and not c.isspace()


def _symbol_char(c: str) -> bool:
    """A symbol or punctuation mark that is neither ASCII, typographic (U+2000-206F), nor in the arrows/maths/
    box/geometric/dingbat blocks (U+2190-2BFF); runs of these are what a broken Latin-1 mapping looks like."""
    o = ord(c)
    if o < 128 or 0x2000 <= o <= 0x206F or 0x2190 <= o <= 0x2BFF or c.isalnum():
        return False
    return unicodedata.category(c)[0] in "SPM"


def _odd_count(chars: list[str]) -> int:
    n = sum(1 for c in chars if _odd_char(c))
    run = 0
    for c in chars + [" "]:
        if _symbol_char(c):
            run += 1
            continue
        if run >= 3:
            n += run
        run = 0
    return n


def _is_latin(c: str) -> bool:
    o = ord(c)
    return o < _LATIN_END or 0x1E00 <= o <= 0x1EFF or 0xFB00 <= o <= 0xFB06


def is_garbled(text: str) -> bool:
    """True when a page's text layer looks like junk, not language. Clean pages, tables and stat blocks (numbers,
    ALL-CAPS labels such as STR or HP, short words, punctuation) are far from all three tests; a page is junk when
    (1) at least GARBLE_ODD_SHARE of its non-space characters are control, private-use or replacement characters or
    runs of unusual symbols (other scripts and table or handout glyphs do not count); or (2) of at least GARBLE_MIN_WORDS words, GARBLE_WEIRD_SHARE look unlike words (no
    vowel, six consonants in a row, a capital inside a lowercase run, or a symbol between letters) while fewer than
    GARBLE_COMMON_SHARE are everyday English words; or (3) GARBLE_RUN_SHARE of the letters sit in unbroken runs of GARBLE_RUN_LENGTH or more (at least 200 letters) (words glued together with no
    spaces); or (4) there are at least GARBLE_MIN_LETTERS letters outside
    ALL-CAPS words and under GARBLE_VOWEL_SHARE of them are vowels (English runs near 0.38, random letters 0.23; a catch for the
    worst junk, the other tests carry the rest) and
    fewer than GARBLE_COMMON_SHARE of the words are everyday ones."""
    t = text.strip()
    if len(t) < GARBLE_MIN_CHARS:
        return False
    chars = [c for c in t if not c.isspace()]
    if _odd_count(chars) / len(chars) >= GARBLE_ODD_SHARE:
        return True
    letters_all = sum(1 for c in chars if c.isalpha())
    if letters_all and sum(1 for c in chars if c.isalpha() and _is_latin(c)) / letters_all < 0.8:
        return False                     # a page written in one real script (Greek, Cyrillic, CJK ...): the English-shaped word tests don't apply
    glued = sum(len(r) for r in _LETTER_RUN.findall(t) if len(r) >= GARBLE_RUN_LENGTH)
    if letters_all >= 200 and glued / letters_all >= GARBLE_RUN_SHARE:
        return True                      # "Youbeganyouradventuringcareer...": a layer with no spaces is as useless as junk
    allw = [w for w in (tok.strip(".,;:!?()\"'[]") for tok in t.split()) if len(w) >= 3 and w.isalpha()]
    if (len(allw) >= GARBLE_NOVOWEL_MIN_WORDS
            and sum(1 for w in allw if not any(unicodedata.normalize("NFD", c)[0] in "aeiouyAEIOUY" for c in w)) / len(allw) >= GARBLE_NOVOWEL_SHARE):
        return True                      # capital consonant-only pseudo-words ("PMPFE EFKP"): clean books sit at 0.05 or less
    words: list[str] = []
    for tok in t.split():
        w = tok.strip(".,;:!?()\"'[]")
        if len(w) >= 3 and any(c.isalpha() for c in w) and not any(c.isdigit() for c in w) and not w.isupper():
            words.append(w)
    if len(words) < GARBLE_MIN_WORDS:
        return False
    common = sum(1 for w in words if w.lower() in _COMMON) / len(words)
    if common >= GARBLE_COMMON_SHARE:
        return False
    weird = sum(1 for w in words if not any(c in _VOWELS for c in w) or _CONSONANTS6.search(w)
                or re.search(r"[a-z][A-Z]|[^\W\d_][^\w\s\-'/.][^\W\d_]", w))
    if weird / len(words) >= GARBLE_WEIRD_SHARE:
        return True
    letters = [c for w in words for c in w if c.isalpha()]
    return (len(letters) >= GARBLE_MIN_LETTERS
            and sum(1 for c in letters if c in _VOWELS) / len(letters) < GARBLE_VOWEL_SHARE)


_ocr_engine = None
_ocr_lock = threading.Lock()
_ocr_missing = False
_ocr_failed = ""         # why the engine couldn't be built ('' while it hasn't failed)
OCR_MAX_SIDE = 2400      # longest side, in pixels, of a page image handed to OCR


def ocr_available() -> bool:
    """True when the optional local OCR package can be imported."""
    global _ocr_missing
    if _ocr_engine is not None:
        return True
    if _ocr_missing:
        return False
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except Exception:
        _ocr_missing = True
        return False


def _get_ocr():
    """The OCR engine, built once. A failure to build it is remembered, not retried on every page."""
    global _ocr_engine, _ocr_failed
    with _ocr_lock:
        if _ocr_failed:
            raise RuntimeError(_ocr_failed)
        if _ocr_engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _ocr_engine = RapidOCR()
            except Exception as e:
                _ocr_failed = f"OCR engine failed to start ({e.__class__.__name__})"
                raise RuntimeError(_ocr_failed) from None
        return _ocr_engine


def _score(item) -> float:
    try:
        return float(item[2])
    except (IndexError, TypeError, ValueError):
        return 1.0      # no score given: keep the line


def _ocr_page(doc, index: int) -> str:
    """Render one page to an image and read it with the local OCR engine ('' if nothing is found)."""
    page = doc[index]
    try:
        w, h = page.get_size()
        scale = max(1.0, min(2.5, OCR_MAX_SIDE / max(w, h, 1)))
        image = page.render(scale=scale).to_numpy()
    finally:
        page.close()
    result, _ = _get_ocr()(image)
    return "\n".join(str(item[1]) for item in (result or [])
                     if len(item) > 1 and item[1] and _score(item) >= OCR_MIN_SCORE)


# --- chapters from the outline ---------------------------------------------------------------
# Real PDFs put the wrong level on top: a wrapper entry holding the whole book, a bookmark per page,
# parts above the chapters. The outline is read as a tree and the level whose entries look like chapters
# is chosen; an outline that can't give chapters falls back to headings in the page text.

OPTIONS_VERSION = 3           # bump when the guidebook option rules change: indexed guidebooks' options are rebuilt once
CHAPTERS_VERSION = 5          # bump when the chapter rules change: indexed books are rebuilt from their stored pages
LEVELS_ONLY_FROM = 2           # an index at this chapters version up to CHAPTERS_VERSION-1 needs only its levels redone
                               # (no PDF, same chapters)
WRAPPER_SHARE = 0.8           # one entry covering this much of the book (besides its siblings) is a wrapper
MAX_CHAPTERS = 60
PLAUSIBLE_COUNT = (3, 40)
PLAUSIBLE_MEDIAN = 3          # pages
class _TitleRe:
    """A heading regex whose match() also refuses a glued lowercase number word ("Bookone", "Sceneten"): the
    same guard as _heading_at ("ChapterOne", "PartI" and "Chapter1" are fine)."""

    def __init__(self, keywords: str):
        self._re = re.compile(r"^\W{0,3}(?i:(?:" + keywords + r")(\s*)(?:\d{1,3}|[IVXLC]{1,6}|((?i:" + "|".join(_WORDS) + r")))\b)")

    def match(self, text: str):
        m = self._re.match(text)
        if m is None:
            return None
        word = m.group(2)
        if word and not m.group(1) and not word[0].isupper():
            return None
        return m


_KEYWORD_TITLE = _TitleRe("chapter|part|episode|act|session|book|adventure|scene")
_PART_TITLE = _TitleRe("part|book|act")
_NUMBERED_TITLE = re.compile(r"^\d{1,2}[.:)]?\s+[A-Za-z]")
_NUMERIC_TITLE = re.compile(r"^(?:(?i:p|pg|page|pp)\.?\s*)?[\dIVXLC]{1,5}$")


def _toc_entries(doc, pages: int) -> list[tuple[int, str, int]]:
    """(level, title, 1-based page) of every bookmark in document order; [] when there are none."""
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


def _outline_tree(entries: list[tuple[int, str, int]], pages: int) -> list[dict]:
    roots: list[dict] = []
    stack: list[tuple[int, dict]] = []
    for level, title, page in entries:
        node = {"title": title, "page": page, "children": [], "end": pages}
        while stack and stack[-1][0] >= level:
            stack.pop()
        (stack[-1][1]["children"] if stack else roots).append(node)
        stack.append((level, node))

    def ends(siblings: list[dict], parent_end: int) -> None:
        for i, n in enumerate(siblings):
            n["end"] = max(n["page"], (siblings[i + 1]["page"] - 1) if i + 1 < len(siblings) else parent_end)
            ends(n["children"], n["end"])
    ends(roots, pages)
    return roots


def _span(n: dict) -> int:
    return n["end"] - n["page"] + 1


def _unwrap(nodes: list[dict], pages: int, depth: int = 0) -> list[dict]:
    """A single top entry (or one covering most of the book besides its siblings) that has children is the
    book's wrapper: its children are the chapters (again, if they too are wrapped)."""
    if depth >= 3 or not nodes:
        return nodes
    for i, n in enumerate(nodes):
        # a wrapper covers most of the WHOLE book, so its siblings are only front and back matter. Parts that
        # share the book between them (Part One, Part Two, ...) are not wrappers: their children are the chapters.
        if n["children"] and _span(n) >= WRAPPER_SHARE * pages:
            return nodes[:i] + _unwrap(n["children"], pages, depth + 1) + nodes[i + 1:]
    return nodes


def _cut(nodes: list[dict], depth: int) -> list[dict]:
    """The entries `depth` levels down; an entry with nothing below it stays as it is."""
    if depth == 0:
        return nodes
    out: list[dict] = []
    for n in nodes:
        out += _cut(n["children"], depth - 1) if n["children"] else [n]
    return out


def _candidate(nodes: list[dict]) -> list[tuple[str, int]]:
    """(title, start page) in page order, one entry per start page (the first)."""
    out: list[tuple[str, int]] = []
    for n in sorted(nodes, key=lambda n: n["page"]):
        if not out or n["page"] != out[-1][1]:
            out.append((n["title"], n["page"]))
    return out


def _spans(chap: list[tuple[str, int]], pages: int) -> list[int]:
    return [((chap[i + 1][1] - 1) if i + 1 < len(chap) else pages) - chap[i][1] + 1 for i in range(len(chap))]


def _median(values: list[int]) -> float:
    v = sorted(values)
    return (v[len(v) // 2] + v[(len(v) - 1) // 2]) / 2 if v else 0


def _rejected(chap: list[tuple[str, int]], pages: int) -> bool:
    """A page-per-bookmark or numeric outline is not chapters."""
    n = len(chap)
    if n == 0 or n > 400:
        return True
    if sum(1 for t, _ in chap if _NUMERIC_TITLE.match(t.strip())) * 2 >= n:
        return True
    return n >= 8 and sum(1 for s in _spans(chap, pages) if s <= 1) >= 0.6 * n


def _all_parts(chap: list[tuple[str, int]]) -> bool:
    return len(chap) >= 2 and all(_PART_TITLE.match(t) for t, _ in chap)


def _named_score(chap: list[tuple[str, int]]) -> int:
    """How many entries look like chapters by their titles ('Chapter 3', 'Part II', '4. The Mill'); 0 when too few."""
    n = len(chap)
    kw = sum(1 for t, _ in chap if _KEYWORD_TITLE.match(t))
    if kw >= 2 and kw * 5 >= n * 2:
        return kw
    nums = sum(1 for t, _ in chap if _NUMBERED_TITLE.match(t))
    return nums if nums >= 3 and nums * 5 >= n * 3 else 0


def _content_spans(chap: list[tuple[str, int]], pages: int) -> list[int]:
    """Page spans of the entries that are not front or back matter (a cover and credits are one page each)."""
    from . import library_lookup
    spans = _spans(chap, pages)
    entries = [{"title": t, "start_page": p, "end_page": p + s - 1} for (t, p), s in zip(chap, spans)]
    return [s for s, k in zip(spans, library_lookup.classify_matter(entries)) if k is None]


def choose_outline_chapters(entries: list[tuple[int, str, int]], pages: int) -> tuple[list[tuple[str, int]], bool]:
    """(chapters, good): the outline level that looks like chapters. `good` is False when the best that
    could be found is only a guess (few or short entries); [] when every level is page-per-bookmark or numeric."""
    roots = _unwrap(_outline_tree(entries, pages), pages)
    cands: list[list[tuple[str, int]]] = []
    for depth in range(3):
        c = _candidate(_cut(roots, depth))
        if c and c not in cands:
            cands.append(c)
    ok = [c for c in cands if not _rejected(c, pages) and len(c) <= MAX_CHAPTERS]
    # "Part One / Part Two / Part Three" above the chapters group them: they are not the chapters themselves
    # while a deeper level with more entries exists (all the Parts' children are then the chapters)
    ok = [c for c in ok if not (_all_parts(c) and any(len(d) > len(c) for d in ok))]
    named = [(_named_score(c), -i, c) for i, c in enumerate(ok) if _named_score(c)]
    if named:
        return max(named, key=lambda t: t[:2])[2], True
    plausible = [c for c in ok if PLAUSIBLE_COUNT[0] <= len(c) <= PLAUSIBLE_COUNT[1]
                 and _median(_content_spans(c, pages)) >= PLAUSIBLE_MEDIAN]
    if plausible:
        pick = plausible[0]
        if len(_content_spans(pick, pages)) < 5:
            deeper = [c for c in plausible[1:] if len(_content_spans(c, pages)) >= 5]
            pick = deeper[0] if deeper else pick
        return pick, True
    several = [c for c in ok if len(c) >= 2]
    if several:
        return max(several, key=lambda c: _median(_spans(c, pages))), False
    return (ok[0], False) if ok else ([], False)


def _outline(doc, pages: int) -> list[tuple[str, int]]:
    """(title, 1-based start page) of the outline level that holds the chapters ([] if it has none)."""
    return choose_outline_chapters(_toc_entries(doc, pages), pages)[0]


def pick_chapters(doc, pages: int, first_lines: list[tuple[int, str]]) -> tuple[list[tuple[str, int]], bool]:
    """(chapters, from_outline): the outline's chapters when it gives some, else headings found in the
    page text (short ones merged into the one before), else whatever the outline could offer."""
    chap, good = choose_outline_chapters(_toc_entries(doc, pages), pages)
    if good:
        return chap, True
    heads = merge_short(_detect(first_lines), pages)
    if len(heads) >= 2 and len(heads) > len(chap) or (heads and not chap):
        return heads, False
    return chap, bool(chap)


def _reason_for_non_pdf(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".epub":
        return "E-book file (EPUB), not a PDF. Export or download it as a PDF."
    if ext in ARCHIVE_EXTS:
        return "Archive file, not a PDF. Unzip it and put the PDFs in the folder."
    return "Not a PDF file."


# --- progress state ---------------------------------------------------------------------

_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()
_progress: dict = {"running": False, "current": None, "current_page": 0, "current_pages": 0,
                   "started_at": None, "finished_at": None, "error": None, "phase": None}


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

def _claim_index(conn: sqlite3.Connection, root: Path) -> None:
    """The index belongs to one folder. If it was built for another, forget it before starting."""
    row = conn.execute("SELECT value FROM meta WHERE key='root'").fetchone()
    if row is None and conn.execute("SELECT 1 FROM books LIMIT 1").fetchone():
        _wipe(conn)      # books with no known folder (an older index): start clean
    elif row is not None and row["value"] != _norm(str(root)):
        _wipe(conn)
        row = None
    if row is None:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('root', ?)", (_norm(str(root)),))
        conn.commit()


def _sync_books(conn: sqlite3.Connection, root: Path) -> list[sqlite3.Row]:
    """Make the books table match the folder: new files added, changed files reset, gone files dropped."""
    seen = set()
    for rel, kind, path, err in _scan(root):
        seen.add(rel)
        st_size = st_mtime = -1
        if err is None:
            try:
                st = os.stat(path)
                st_size, st_mtime = st.st_size, st.st_mtime_ns
            except OSError:
                err = UNREADABLE_PATH
        if err is None and path.suffix.lower() != ".pdf":
            err = _reason_for_non_pdf(path)      # reported at once, not when the run reaches it
        row = conn.execute("SELECT * FROM books WHERE rel_path = ?", (rel,)).fetchone()
        title = re.sub(r"\s+", " ", re.sub(r"[_]+", " ", path.stem)).strip()
        if row is None:
            conn.execute("INSERT INTO books (rel_path, kind, title, size, mtime_ns, status, reason) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (rel, kind, title, st_size, st_mtime, "unreadable" if err else "pending", err))
        elif (row["size"], row["mtime_ns"]) != (st_size, st_mtime) or row["kind"] != kind:
            _drop_content(conn, row["id"])
            conn.execute("UPDATE books SET kind=?, size=?, mtime_ns=?, status=?, reason=?, pages=0, "
                         "pages_done=0, blank_pages=0, ocr_pages=0, garbled_pages=0, garbled_left=0, chapter_count=0, has_outline=0, outline=0, outline_start=NULL, structure=NULL, options_done=0, "
                         "level_min=NULL, level_max=NULL, level_src=NULL WHERE id=?",
                         (kind, st_size, st_mtime, "unreadable" if err else "pending", err, row["id"]))
    for row in conn.execute("SELECT id, rel_path FROM books").fetchall():
        if row["rel_path"] not in seen:
            _drop_content(conn, row["id"])
            conn.execute("DELETE FROM books WHERE id = ?", (row["id"],))
    conn.commit()
    return conn.execute("SELECT * FROM books ORDER BY rel_path").fetchall()


def _scan_reasons(root: Path) -> dict[str, str]:
    """Why each file that can't be indexed at all (stray, archive, unreachable) is unreadable, by relative path."""
    out: dict[str, str] = {}
    for rel, kind, path, err in _scan(root):
        if err is None and path.suffix.lower() != ".pdf":
            err = _reason_for_non_pdf(path)
        if err:
            out[rel] = err
    return out


def _mark_unreadable(conn: sqlite3.Connection, book_id: int, reason: str, pages: int = 0) -> None:
    _drop_content(conn, book_id)
    conn.execute("UPDATE books SET status='unreadable', reason=?, pages=?, pages_done=0, updated_at=? WHERE id=?",
                 (reason, pages, time.time(), book_id))
    conn.commit()


def _page_texts(conn: sqlite3.Connection, book_id: int, first: int, last: int,
                chars: int | None = None) -> list[tuple[int, str]]:
    """Stored page texts; `chars` keeps only the start of each page (cut in SQL, not in Python)."""
    col = "substr(text, 1, ?)" if chars else "text"
    args = ((chars,) if chars else ()) + (_rowid(book_id, first), _rowid(book_id, last))
    rows = conn.execute(f"SELECT rowid, {col} AS text FROM pages_fts WHERE rowid >= ? AND rowid <= ? "
                        "ORDER BY rowid", args).fetchall()
    return [(r["rowid"] - book_id * PAGE_ROWID_SPAN, r["text"]) for r in rows]


CHAPTER_LEVEL_PAGES = 4        # a chapter's own level range is looked for in its first pages, then in all of it


def _chapter_levels(conn: sqlite3.Connection, book_id: int, start: int, end: int):
    first = "\n".join(t for _, t in _page_texts(conn, book_id, start, min(end, start + CHAPTER_LEVEL_PAGES - 1)))
    lv = find_levels(first)
    if lv is None and end >= start + CHAPTER_LEVEL_PAGES:
        lv = find_levels("\n".join(t for _, t in _page_texts(conn, book_id, start, end)), strict=True)
    return lv


def _spread(n: int, lo: int, hi: int, stated: dict[int, int]) -> list[int]:
    """Whole expected levels for n playable chapters in order: the range's `lo` at the first and `hi` at the last
    spread evenly between, pinned to the chapters that state their level, never going down, kept inside lo..hi."""
    pins = {i: min(max(v, lo), hi) for i, v in stated.items()}
    pts = ([(0, lo)] if 0 not in pins else []) + sorted(pins.items()) + ([(n - 1, hi)] if n - 1 not in pins else [])
    out = [lo] * n
    for (a, va), (b, vb) in zip(pts, pts[1:]):
        for i in range(a, b + 1):
            out[i] = int(va + (vb - va) * (i - a) / (b - a) + 0.5) if b > a else va
    for i, v in pins.items():
        out[i] = v
    for i in range(1, n):                       # an estimated chapter never goes below the one before it...
        if i not in pins:
            out[i] = max(out[i], out[i - 1])
    for i in range(n - 2, -1, -1):              # ...nor above the one after it (unless stated levels contradict)
        if i not in pins and out[i] > out[i + 1] and (i == 0 or out[i + 1] >= out[i - 1]):
            out[i] = out[i + 1]
    return out


MONSTER_MAX_SPAN = 4           # the estimated range is at most this many levels wide


def _cr_value(cr) -> float:
    s = str(cr)
    if "/" in s:
        a, b = s.split("/", 1)
        return int(a) / int(b)
    return float(s)


_CHALLENGE = re.compile(r"\bChallenge\s*(\d{1,2}(?:\s*/\s*\d)?)\s*\(\s*[\d,.]+\s*XP", re.I)   # PDF text may run "Challenge3 (700XP)" together
MONSTER_MIN_BLOCKS = 5         # stat blocks ("Challenge N (X XP)") needed to trust the book's own monsters


def _percentile_range(ranked: list[tuple[float, int]]) -> tuple[int, int]:
    """The party-level range for challenge ratings with how often each occurs (see `monster_levels`)."""
    ranked = sorted(ranked)
    total = sum(c for _, c in ranked)

    def percentile(q: float) -> float:
        run = 0
        for cr, c in ranked:
            run += c
            if run >= q * total:
                return cr
        return ranked[-1][0]

    lo = max(1, math.ceil(percentile(0.25)))
    hi = max(lo, math.ceil(percentile(0.90)) + 1)
    mid = max(1, math.ceil(percentile(0.5)))
    if hi - lo + 1 > MONSTER_MAX_SPAN:
        lo = max(lo, min(mid - 1, hi - MONSTER_MAX_SPAN + 1))
        hi = lo + MONSTER_MAX_SPAN - 1
    return min(lo, 20), min(hi, 20)


def monster_levels(texts: Iterable[str]) -> tuple[int, int, str] | None:
    """A party-level range (and its source) for an adventure that states none, estimated from its monsters.

    Rule: a party of four heroes of level L meets monsters of challenge rating up to about L, and most of an
    adventure's monsters are easier than its toughest, so the range runs from the 25th to the 90th percentile of
    the challenge ratings, each rounded up (a CR 1/4 monster is a level 1 foe), plus one level at the top. It is
    clamped to 1-20 and narrowed around the median to MONSTER_MAX_SPAN levels (at most four wide).
    Source "monsters": the book's own stat blocks, every "Challenge N (X XP)" line (fractions too, spacing as the
    PDF gives it) counting once. Needs at least MONSTER_MIN_BLOCKS of them, else None: the adventure keeps "no
    range" (ordinary words such as "guard" or "wolf" are never taken for stat blocks)."""
    blocks: dict[float, int] = {}
    for text in texts:
        for m in _CHALLENGE.finditer(text):
            try:
                cr = _cr_value(m.group(1).replace(" ", ""))
            except (ValueError, ZeroDivisionError):
                continue
            if cr <= 30:
                blocks[cr] = blocks.get(cr, 0) + 1
    if sum(blocks.values()) >= MONSTER_MIN_BLOCKS:
        return (*_percentile_range(list(blocks.items())), "monsters")
    return None


def _level_pass(conn: sqlite3.Connection, book_id: int, pages: int) -> tuple[int, int] | None:
    """An adventure's levels, from its stored chapters and pages alone (the chapters themselves are never
    touched): each chapter's stated level range, else (when the adventure has a range) its expected level,
    estimated by spreading the range over the playable chapters in order around the stated ones. Returns the
    adventure's own range: the front pages' statement, else the union of the chapters' stated ranges, else one
    estimated from the Challenge lines its pages hold (`monster_levels`; the book's `level_src` says which)."""
    from . import library_lookup
    rows = conn.execute("SELECT idx, title, start_page, end_page FROM chapters WHERE book_id=? ORDER BY idx",
                        (book_id,)).fetchall()
    stated: dict[int, tuple[int, int]] = {}
    for r in rows:
        lv = _chapter_levels(conn, book_id, r["start_page"], r["end_page"])
        if lv:
            stated[r["idx"]] = lv
    front = "\n".join(t for _, t in _page_texts(conn, book_id, 1, min(pages, 12)))
    book_lv = find_levels(front)
    if book_lv is None and stated:             # the book says none: the union of its chapters' ranges
        book_lv = (min(v[0] for v in stated.values()), max(v[1] for v in stated.values()))
    src = "stated" if book_lv is not None else None
    if book_lv is None:                        # no statement anywhere: estimate from the monsters it uses
        est = monster_levels(t for _, t in _page_texts(conn, book_id, 1, pages))
        book_lv, src = ((est[0], est[1]), est[2]) if est else (None, None)
    conn.execute("UPDATE books SET level_src=? WHERE id=?", (src, book_id))
    conn.execute("UPDATE chapters SET level_min=NULL, level_max=NULL, level_src=NULL WHERE book_id=?", (book_id,))
    for idx, (lo, hi) in stated.items():
        conn.execute("UPDATE chapters SET level_min=?, level_max=?, level_src='stated' WHERE book_id=? AND idx=?",
                     (lo, hi, book_id, idx))
    if book_lv is not None and rows:
        entries = [{"title": r["title"], "start_page": r["start_page"], "end_page": r["end_page"]} for r in rows]
        matter = library_lookup.classify_matter(entries)
        play = [r["idx"] for r, m in zip(rows, matter) if m is None] or [r["idx"] for r in rows]
        lo, hi = book_lv
        levels = _spread(len(play), lo, hi, {i: stated[idx][0] for i, idx in enumerate(play) if idx in stated})
        for i, idx in enumerate(play):
            if idx in stated:
                continue
            top = max(levels[i], (levels[i + 1] - 1) if i + 1 < len(play) else hi)    # until the next chapter's level
            conn.execute("UPDATE chapters SET level_min=?, level_max=?, level_src='estimated' "
                         "WHERE book_id=? AND idx=?", (levels[i], top, book_id, idx))
    return book_lv


def _relevel_from_pages(conn: sqlite3.Connection, book: sqlite3.Row) -> None:
    """Redo an indexed book's chapter levels from its stored pages, leaving the chapters (their order, numbers,
    titles and pages) exactly as they are, so a campaign's current chapter still points at the same one."""
    if book["kind"] == "adventure" and not book["outline"]:       # a checked outline's levels are not estimated again
        lv = _level_pass(conn, book["id"], book["pages"])
        conn.execute("UPDATE books SET level_min=?, level_max=? WHERE id=?",
                     (lv[0] if lv else None, lv[1] if lv else None, book["id"]))
    conn.execute("UPDATE books SET chapters_ver=? WHERE id=?", (CHAPTERS_VERSION, book["id"]))
    conn.commit()


def _finish_book(conn: sqlite3.Connection, book: sqlite3.Row, doc, pages: int, options: bool = True) -> None:
    """Chapters, level ranges and the final status, from the stored pages. Safe to repeat. `options=False`
    leaves a guidebook's stored options alone (a chapters-only rebuild)."""
    book_id = book["id"]
    firsts = _page_texts(conn, book_id, 1, pages, chars=600)
    chapters, has_outline = pick_chapters(doc, pages, firsts)
    chapters = sorted(dict.fromkeys(chapters), key=lambda c: c[1])
    conn.execute("DELETE FROM chapters WHERE book_id = ?", (book_id,))
    adventure = book["kind"] == "adventure"
    for i, (title, start) in enumerate(chapters):
        end = (chapters[i + 1][1] - 1) if i + 1 < len(chapters) else pages
        end = max(end, start)
        conn.execute("INSERT INTO chapters (book_id, idx, title, start_page, end_page) VALUES (?,?,?,?,?)",
                     (book_id, i + 1, title[:200], start, end))
    book_lv = _level_pass(conn, book_id, pages) if adventure else None
    if book["kind"] == "guidebook" and options:      # races, subclasses, spells and feats for the wizard and level-up
        try:
            from . import guidebook
            guidebook.extract_options(conn, book_id, doc, pages, None if has_outline else chapters)
        except sqlite3.Error:
            raise
        except Exception as e:           # an odd book never costs its pages: it just offers no options
            log.warning("Extracting guidebook options failed (%s)", e.__class__.__name__)
            if book["options_done"]:     # a rebuild keeps the options the book had (the caller undoes the delete)
                raise
            conn.execute("DELETE FROM options WHERE book_id = ?", (book_id,))
    conn.execute("UPDATE books SET garble_ver=?, status='indexed', reason=NULL, chapter_count=?, has_outline=?, level_min=?, "
                 "level_max=?, options_done=?, options_ver=?, chapters_ver=?, updated_at=?, outline=0, outline_start=NULL, "
                 "structure=NULL WHERE id=?",
                 (GARBLE_VERSION, len(chapters), int(has_outline), book_lv[0] if book_lv else None,
                  book_lv[1] if book_lv else None, 1 if options else book["options_done"],
                  OPTIONS_VERSION if options else book["options_ver"], CHAPTERS_VERSION, time.time(), book_id))
    library_outlines.apply_book(conn, book_id)      # a checked outline for this book replaces the parse just made
    conn.commit()


def _clean(text: str) -> str:
    return re.sub(r"[ \t]+", " ", text.replace("\r", "")).strip()


def _safe_page_text(doc, index: int) -> str:
    try:
        return _page_text(doc, index)
    except Exception:
        return ""


BLANK_SAMPLE_PAGES = 60      # pages looked at to decide whether a book is scanned


class _StopIndexing(Exception):
    """The run was asked to stop while a book was being looked at."""


def _blank_share(doc, pages: int, stop: Callable[[], bool] | None = None) -> float:
    """Share of pages with no usable text layer (a quick pass: no OCR) among up to BLANK_SAMPLE_PAGES
    evenly spaced pages, so the answer is the same on every run. Checks `stop` between pages."""
    picks = range(pages) if pages <= BLANK_SAMPLE_PAGES else sorted(
        {i * pages // BLANK_SAMPLE_PAGES for i in range(BLANK_SAMPLE_PAGES)})
    blank = looked = 0
    for i in picks:
        if stop and stop():
            raise _StopIndexing
        looked += 1
        if len(_clean(_safe_page_text(doc, i))) < BLANK_PAGE_CHARS:
            blank += 1
    return blank / max(looked, 1)


def index_book(conn: sqlite3.Connection, root: Path, book: sqlite3.Row,
               stop: Callable[[], bool] | None = None) -> str:
    """Index one book, resuming from its last committed page. Returns its status ('indexed',
    'unreadable', or 'stopped' when `stop` fired between page batches)."""
    book_id = book["id"]
    path = _long(root / book["rel_path"])
    if book["kind"] == STRAY_KIND:        # a file outside the three folders is never read
        _mark_unreadable(conn, book_id, STRAY_REASON)
        return "unreadable"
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
        done, blank, ocr_done = book["pages_done"], book["blank_pages"], book["ocr_pages"]
        garbled, garbled_left = book["garbled_pages"], book["garbled_left"]   # garbled_left: counted across runs
        if book["pages"] != pages:   # a half-done book from a different run of the file: start over
            _drop_content(conn, book_id)
            done = blank = ocr_done = garbled = garbled_left = 0
        conn.execute("UPDATE books SET status='indexing', pages=?, ocr_pages=?, updated_at=? WHERE id=?",
                     (pages, ocr_done, time.time(), book_id))
        conn.commit()
        # OCR only a scanned book: decided from the text layer alone, so a resumed run decides the same
        # (looked at only when the first blank page turns up, and then once per run)
        ocr_wanted: list[bool] = []

        def use_ocr_now() -> bool:
            if not ocr_wanted:
                ocr_wanted.append(ocr_available() and _blank_share(doc, pages, stop) >= OCR_BOOK_RATIO)
            return ocr_wanted[0]
        ocr_failed = 0
        while done < pages:
            if stop and stop():
                return "stopped"
            end = min(pages, done + BATCH_PAGES)
            batch = []
            for i in range(done, end):
                text = _clean(_safe_page_text(doc, i))
                if is_garbled(text):             # a junk text layer counts as no text layer
                    garbled += 1
                    fixed = ""
                    if ocr_available():
                        if batch and stop and stop():     # OCR is slow: keep what's read, stop between pages
                            garbled -= 1
                            break
                        try:
                            fixed = _clean(_ocr_page(doc, i))
                        except Exception:
                            ocr_failed += 1
                    if fixed and not is_garbled(fixed):
                        ocr_done += 1
                    else:
                        garbled_left += 1
                    text = fixed if fixed and not is_garbled(fixed) else ""
                elif len(text) < BLANK_PAGE_CHARS and use_ocr_now():
                    if batch and stop and stop():     # OCR is slow: keep what's read, stop between pages
                        break
                    try:
                        ocr_text = _clean(_ocr_page(doc, i))
                    except Exception:
                        ocr_text = ""
                        ocr_failed += 1
                    if len(ocr_text) > len(text):
                        text = ocr_text
                        ocr_done += 1
                if len(text) < BLANK_PAGE_CHARS:
                    blank += 1
                batch.append((_rowid(book_id, i + 1), text))
            conn.executemany("INSERT OR REPLACE INTO pages_fts (rowid, text) VALUES (?, ?)", batch)
            done += len(batch)
            conn.execute("UPDATE books SET pages_done=?, blank_pages=?, ocr_pages=?, garbled_pages=?, garbled_left=?, "
                         "updated_at=? WHERE id=?", (done, blank, ocr_done, garbled, garbled_left, time.time(), book_id))
            conn.commit()
            _progress.update(current_page=done)
            if done >= min(pages, EARLY_SCAN_PAGES) and blank >= done:
                break    # nothing but blank pages so far: scanned, no point reading on
        if garbled_left and (garbled_left >= GARBLE_PAGES_SHARE * pages or blank / max(done, 1) >= SCANNED_RATIO):
            _mark_unreadable(conn, book_id, _garbled_reason(garbled_left, ocr_failed), pages)
            return "unreadable"
        if pages and blank / max(done, 1) >= SCANNED_RATIO:
            if not use_ocr_now():
                if ocr_available():
                    why = (f"The first {done} pages have no text layer, but the book isn't mostly scanned, so OCR "
                           "wasn't used. Run it through OCR, then re-index.")
                else:
                    why = ("Scanned pages with no text layer, and OCR isn't installed. "
                           "Install rapidocr-onnxruntime or run it through OCR, then re-index.")
            elif ocr_failed and ocr_done == 0:
                why = (f"Scanned, and OCR failed on {ocr_failed} page{'s' if ocr_failed != 1 else ''} "
                       "(the OCR engine is unavailable or broke). Check rapidocr-onnxruntime, then re-index.")
            else:
                why = "Scanned, OCR found no text."
            _mark_unreadable(conn, book_id, why, pages)
            return "unreadable"
        _finish_book(conn, book, doc, pages)
        return "indexed"
    except sqlite3.Error:
        raise
    except _StopIndexing:
        return "stopped"
    except Exception as e:  # anything odd inside a book is that book's problem, not the run's
        _mark_unreadable(conn, book_id, f"Couldn't read this PDF ({e.__class__.__name__}).")
        return "unreadable"
    finally:
        doc.close()


def _garbled_reason(left: int, ocr_failed: int) -> str:
    if not ocr_available():
        return (f"Garbled text: {left} page{'s' if left != 1 else ''} have a broken text layer. "
                "Install OCR (rapidocr-onnxruntime), then re-index.")
    if ocr_failed:
        return (f"Garbled text, and OCR failed on {ocr_failed} page{'s' if ocr_failed != 1 else ''} "
                "(the OCR engine is unavailable or broke). Check rapidocr-onnxruntime, then re-index.")
    return f"Garbled text: OCR found no readable text on {left} page{'s' if left != 1 else ''}."


def _recheck_garbled(conn: sqlite3.Connection, root: Path, book: sqlite3.Row,
                     stop: Callable[[], bool] | None = None) -> None:
    """One-time check of an already indexed book's stored pages for junk text (the text is tested first, so a
    clean book costs no PDF read). It never destroys text: a junk page is replaced only by OCR text that is itself
    readable; otherwise the stored text stays and the page is counted in `garbled_left` (the book shows
    "garbled pages, install OCR"; it is never marked unreadable from this check alone). Resumable: a fixed page no
    longer tests as junk, the count is rebuilt from the stored pages, and the book is stamped only when the pass is
    complete."""
    book_id = book["id"]
    bad = [p for p, t in _page_texts(conn, book_id, 1, book["pages"]) if is_garbled(t)]
    if not bad:
        conn.execute("UPDATE books SET garble_ver=?, garbled_left=0 WHERE id=?", (GARBLE_VERSION, book_id))
        conn.commit()
        return
    conn.execute("UPDATE books SET garbled_left=? WHERE id=?", (len(bad), book_id))
    conn.commit()
    doc = None
    fixed = 0
    complete = True
    try:
        if ocr_available():
            try:
                doc = _open_pdf(_long(root / book["rel_path"]))
            except Unreadable:
                doc = None
        for page in bad if doc is not None else []:
            if stop and stop():
                complete = False
                break
            try:
                text = _clean(_ocr_page(doc, page - 1))
            except Exception:
                continue
            if text and not is_garbled(text):
                conn.execute("DELETE FROM pages_fts WHERE rowid=?", (_rowid(book_id, page),))
                conn.execute("INSERT INTO pages_fts (rowid, text) VALUES (?, ?)", (_rowid(book_id, page), text))
                fixed += 1
                conn.execute("UPDATE books SET ocr_pages=ocr_pages+1, garbled_pages=garbled_pages+1, garbled_left=? "
                             "WHERE id=?", (len(bad) - fixed, book_id))
                conn.commit()
        if complete:
            conn.execute("UPDATE books SET garble_ver=?, garbled_pages=garbled_pages+?, garbled_left=? WHERE id=?",
                         (GARBLE_VERSION, len(bad) - fixed, len(bad) - fixed, book_id))
            conn.commit()
            if fixed:
                _rebuild_from_pages(conn, root, conn.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone(),
                                    False)           # chapters and levels again from the repaired pages
    finally:
        if doc is not None:
            doc.close()


def _rebuild_from_pages(conn: sqlite3.Connection, root: Path, book: sqlite3.Row, options: bool) -> None:
    """Redo an already indexed book's chapters (and, for a guidebook, its options when `options`) from its
    stored pages. The PDF is opened for its outline only; no page text is read again."""
    try:
        doc = _open_pdf(_long(root / book["rel_path"]))
    except Unreadable:
        return
    conn.execute("SAVEPOINT rebuild_book")
    try:
        _finish_book(conn, book, doc, book["pages"], options)
        try:
            conn.execute("RELEASE rebuild_book")      # (the book's own commit may have closed it already)
        except sqlite3.OperationalError:
            pass
    except sqlite3.Error:
        raise
    except Exception as e:
        # the book keeps the chapters it had (the delete inside _finish_book is undone), the failure is logged
        # without any book text, and the book is marked as tried so the next run doesn't repeat it
        log.warning("Rebuilding chapters failed (%s)", e.__class__.__name__)
        conn.execute("ROLLBACK TO rebuild_book")
        conn.execute("RELEASE rebuild_book")
        conn.execute("UPDATE books SET chapters_ver=?, reason=?, options_done=?, options_ver=? WHERE id=?",
                     (CHAPTERS_VERSION, f"Chapters couldn't be rebuilt ({e.__class__.__name__}); reindex this book to retry.",
                      1 if options else book["options_done"], OPTIONS_VERSION if options else book["options_ver"],
                      book["id"]))
        conn.commit()
    finally:
        doc.close()


def _extract_options_again(conn: sqlite3.Connection, root: Path, book: sqlite3.Row) -> None:
    """Fill in the options of an already indexed guidebook from its stored pages (chapters are redone too)."""
    _rebuild_from_pages(conn, root, book, True)


def index_library(root: Path | str | None = None, *, reindex: bool = False, only: str | None = None,
                  stop: Callable[[], bool] | None = None) -> dict:
    """Index every book under the library folder that isn't already done. Resumable and never raises
    for a bad book. `reindex` forgets earlier results first (all books, or just `only`)."""
    root_s = str(root or get_path() or "").strip()
    if not root_s:
        raise ValueError("No library folder is set. Choose one in Settings first.")
    root = Path(root_s)
    if not root.is_dir():
        raise ValueError("The library folder doesn't exist.")
    global _ocr_failed
    with _ocr_lock:
        _ocr_failed = ""          # a new run tries the OCR engine again
    stopper = lambda: _stop.is_set() or bool(stop and stop())  # noqa: E731
    counts = {"indexed": 0, "unreadable": 0, "skipped": 0, "stopped": 0}
    with _connect() as conn:
        _claim_index(conn, root)
        books = _sync_books(conn, root)
        _progress["phase"] = "reading"
        if reindex:
            fixed = _scan_reasons(root)
            for b in books:
                if only is None or b["rel_path"] == only:
                    _drop_content(conn, b["id"])
                    if b["rel_path"] in fixed:        # not readable by nature: keep the scan's reason
                        conn.execute("UPDATE books SET status='unreadable', reason=?, pages=0, pages_done=0 "
                                     "WHERE id=?", (fixed[b["rel_path"]], b["id"]))
                        continue
                    conn.execute("UPDATE books SET status='pending', reason=NULL, pages=0, pages_done=0, "
                                 "blank_pages=0, ocr_pages=0, garbled_pages=0, garbled_left=0, chapter_count=0, has_outline=0, outline=0, outline_start=NULL, structure=NULL, options_done=0, "
                                 "level_min=NULL, level_max=NULL, level_src=NULL WHERE id=?", (b["id"],))
            conn.commit()
            books = conn.execute("SELECT * FROM books ORDER BY rel_path").fetchall()
        for b in books:
            if (b["status"] == "indexed" and b["garble_ver"] < GARBLE_VERSION
                    and (only is None or b["rel_path"] == only) and not stopper()):
                _recheck_garbled(conn, root, b, stopper)             # stored pages made before the junk-text check
                b = conn.execute("SELECT * FROM books WHERE id=?", (b["id"],)).fetchone()
            if b["status"] == "indexed" and (only is None or b["rel_path"] == only) and not stopper():
                if b["kind"] == "guidebook" and (not b["options_done"] or b["options_ver"] < OPTIONS_VERSION):
                    _extract_options_again(conn, root, b)        # indexed before options existed, or by an older rule
                elif LEVELS_ONLY_FROM <= b["chapters_ver"] < CHAPTERS_VERSION:
                    _relevel_from_pages(conn, b)                 # only the levels changed: chapters stay as they are
                elif b["chapters_ver"] < CHAPTERS_VERSION:
                    _rebuild_from_pages(conn, root, b, False)    # chapters made by an older rule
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
        _progress.update(running=True, current=None, current_page=0, current_pages=0, phase="scanning",
                         started_at=time.time(), finished_at=None, error=None)

        def run():
            try:
                index_library(reindex=reindex, only=only)
            except Exception as e:   # surfaced in the progress, never a crash
                _progress["error"] = str(e)
            finally:
                _progress.update(running=False, current=None, phase=None, finished_at=time.time())

        _thread = threading.Thread(target=run, name="library-index", daemon=True)
        _thread.start()
        return True


def _options_missing(conn: sqlite3.Connection, root: Path) -> list[sqlite3.Row]:
    """The indexed guidebooks (of this folder's index) whose options were never extracted, or were by an older rule."""
    owner = conn.execute("SELECT value FROM meta WHERE key='root'").fetchone()
    if owner is None or owner["value"] != _norm(str(root)):
        return []
    return conn.execute("SELECT * FROM books WHERE status='indexed' AND kind='guidebook' AND "
                        "(options_done=0 OR options_ver<?) ORDER BY rel_path", (OPTIONS_VERSION,)).fetchall()


def backfill_options(stop: Callable[[], bool] | None = None) -> int:
    """Fill in the options of guidebooks indexed before options existed, from their stored pages (nothing else
    is indexed or re-read). Returns how many books were done."""
    root_s = get_path()
    if not root_s or not Path(root_s).is_dir() or not index_path().exists():
        return 0
    root = Path(root_s)
    done = 0
    with _connect() as conn:
        for b in _options_missing(conn, root):
            if _stop.is_set() or (stop and stop()):
                break
            _extract_options_again(conn, root, b)
            done += 1
    return done


def start_options_backfill() -> bool:
    """On start-up: fill in the guidebook options of an index made before they existed, in a background thread,
    once (no more work once every guidebook has them). False when there was nothing to do or a run is going."""
    global _thread
    root_s = get_path()
    if not root_s or not Path(root_s).is_dir() or not index_path().exists():
        return False
    try:
        with _connect(timeout=3) as conn:
            if not _options_missing(conn, Path(root_s)):
                return False
    except sqlite3.Error:
        return False
    with _lock:
        if is_running():
            return False
        _stop.clear()
        _progress.update(running=True, current=None, current_page=0, current_pages=0, phase="options",
                         started_at=time.time(), finished_at=None, error=None)

        def run():
            try:
                backfill_options()
            except Exception as e:   # surfaced in the progress, never a crash
                _progress["error"] = str(e)
            finally:
                _progress.update(running=False, current=None, phase=None, finished_at=time.time())

        _thread = threading.Thread(target=run, name="library-options", daemon=True)
        _thread.start()
        return True


def _lookup_guard() -> dict:
    """Whether the DM may look things up in the library (not while the model is off this machine)."""
    from . import library_lookup
    a = library_lookup.library_allowed()
    return {"allowed": a.ok, "reason": a.reason}


def _playable_count(conn: sqlite3.Connection, book: sqlite3.Row) -> int:
    """The book's chapters without its front and back matter (the count the New-campaign dialog shows too)."""
    from . import library_lookup
    rows = conn.execute("SELECT title, start_page, end_page, playable FROM chapters WHERE book_id=? ORDER BY idx",
                        (book["id"],)).fetchall()
    if not rows:
        return book["chapter_count"]
    if book["outline"]:
        return sum(1 for r in rows if r["playable"])
    kinds = library_lookup.classify_matter([dict(r) for r in rows])
    return sum(1 for k in kinds if k is None)


def status() -> dict:
    """Per-book results and progress. Never any book text, and no chapter titles."""
    path = get_path()
    books: list[dict] = []
    if path and index_path().exists():
        with _connect() as conn:
            owner = conn.execute("SELECT value FROM meta WHERE key='root'").fetchone()
            rows_ = (conn.execute("SELECT * FROM books ORDER BY kind, rel_path").fetchall()
                     if owner is not None and owner["value"] == _norm(path) else [])
            for r in rows_:
                books.append({
                    "path": r["rel_path"], "title": r["title"], "kind": r["kind"], "status": r["status"],
                    "reason": r["reason"], "pages": r["pages"], "pages_done": r["pages_done"],
                    "ocr_pages": r["ocr_pages"], "garbled_pages": r["garbled_pages"], "garbled_left": r["garbled_left"], "ocr": r["ocr_pages"] > 0 and r["status"] == "indexed",
                    "options": conn.execute("SELECT COUNT(*) FROM options WHERE book_id=?", (r["id"],)).fetchone()[0],
                    "chapters": _playable_count(conn, r), "has_outline": bool(r["has_outline"]),
                    "checked_outline": bool(r["outline"]),
                    "level_min": r["level_min"], "level_max": r["level_max"], "level_src": r["level_src"],
                    "chapters_stated": conn.execute("SELECT COUNT(*) FROM chapters WHERE book_id=? AND level_src='stated'",
                                                    (r["id"],)).fetchone()[0],
                    "chapters_estimated": conn.execute("SELECT COUNT(*) FROM chapters WHERE book_id=? "
                                                       "AND level_src='estimated'", (r["id"],)).fetchone()[0],
                })
    total = len(books)
    done = sum(1 for b in books if b["status"] in ("indexed", "unreadable"))
    prog = progress()
    prog["running"] = is_running()
    return {
        "ocr_available": ocr_available(),
        "lookup": _lookup_guard(),
        "path": path,
        "path_exists": bool(path) and Path(path).is_dir(),
        "folders": folder_counts(path) if path and Path(path).is_dir() else {},
        "books": books,
        "outlines": sum(1 for b in books if b["checked_outline"]),
        "total": total,
        "done": done,
        "indexed": sum(1 for b in books if b["status"] == "indexed"),
        "unreadable": sum(1 for b in books if b["status"] == "unreadable"),
        "progress": prog,
    }
