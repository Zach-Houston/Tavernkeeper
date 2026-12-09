"""SQLite storage for campaigns, messages and settings."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from . import maps
from .character import Character

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("AIDND_DATA_DIR", REPO_ROOT / "data"))

DEFAULT_SETTINGS: dict[str, Any] = {
    "ollama_url": "http://localhost:11434",
    "model": "gemma4:31b",
    "temperature": 0.8,
    "num_ctx": 32768,
    "think": False,
    "bookkeeper": True,
    "notebook": True,
    "audit": True,
    "auto_checks": True,
    "agency_check": True,
    "embed_model": "nomic-embed-text",
    "library_path": "",   # the user's own D&D library folder (empty = no library)
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    setting     TEXT NOT NULL DEFAULT '',  -- world and lore the DM narrates from
    dm_notes    TEXT NOT NULL DEFAULT '',  -- plot and secrets only the DM knows
    journal     TEXT NOT NULL DEFAULT '',  -- story so far
    opening     TEXT NOT NULL DEFAULT '',  -- direction for the first scene
    monsters    TEXT NOT NULL DEFAULT '[]',-- JSON list of bestiary ids
    character   TEXT NOT NULL,             -- JSON player character
    template_id TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    role        TEXT NOT NULL CHECK (role IN ('player', 'dm', 'roll')),
    content     TEXT NOT NULL DEFAULT '',
    data        TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_campaign ON messages(campaign_id, id);
-- Automatic summaries of older play. Each row is a snapshot covering every message up to
-- through_message_id, so rewinding past a summary falls back to the previous snapshot.
CREATE TABLE IF NOT EXISTS chronicles (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chronicles_campaign ON chronicles(campaign_id, id);
-- The DM's private, evolving plan (threads, off-screen moves, clocks). Snapshotted like chronicles.
CREATE TABLE IF NOT EXISTS notebooks (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notebooks_campaign ON notebooks(campaign_id, id);
-- The hero's codex: what they know or believe about people, places, creatures and lore.
CREATE TABLE IF NOT EXISTS codices (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_codices_campaign ON codices(campaign_id, id);
-- Consistency check reports (JSON), versioned so rewinding drops reports about undone turns.
CREATE TABLE IF NOT EXISTS audits (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audits_campaign ON audits(campaign_id, id);
-- The DM prompt's campaign-state snapshot (JSON); see prompts.py. through_message_id is its base.
CREATE TABLE IF NOT EXISTS prompt_snapshots (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prompt_snapshots_campaign ON prompt_snapshots(campaign_id, id);
-- Where the hero is and the physical facts of every location visited (see scene.py).
CREATE TABLE IF NOT EXISTS atlases (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_atlases_campaign ON atlases(campaign_id, id);
-- The scene's grid layout (JSON; see maps.py). Versioned like the atlas so Rewind rolls it back.
CREATE TABLE IF NOT EXISTS layouts (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_layouts_campaign ON layouts(campaign_id, id);
-- The library adventure the campaign follows: book, current chapter, sections used (JSON; see campaign_library.py).
CREATE TABLE IF NOT EXISTS adventures (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_adventures_campaign ON adventures(campaign_id, id);
-- The combat tracker's state (JSON; see combat.py).
CREATE TABLE IF NOT EXISTS encounters (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    through_message_id INTEGER NOT NULL,
    content            TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_encounters_campaign ON encounters(campaign_id, id);
-- Embedding vectors for semantic recall (see embed.py). ref is "message:<id>" or "codex:<name>".
CREATE TABLE IF NOT EXISTS embeddings (
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    ref         TEXT NOT NULL,
    model       TEXT NOT NULL,
    text_hash   TEXT NOT NULL,
    vector      BLOB NOT NULL,
    PRIMARY KEY (campaign_id, ref, model)
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

CAMPAIGN_TEXT_FIELDS = ("name", "description", "setting", "dm_notes", "journal", "opening")
CAMPAIGN_JSON_FIELDS = ("monsters", "character")

_db_path: Path | None = None


def init(path: Path | str | None = None) -> None:
    global _db_path
    _db_path = Path(path) if path else DATA_DIR / "aidnd.sqlite3"
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    if _db_path is None:
        init()
    conn = sqlite3.connect(_db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _campaign(row: sqlite3.Row) -> dict:
    d = dict(row)
    for f in CAMPAIGN_JSON_FIELDS:
        d[f] = json.loads(d[f])
    # Characters saved by older versions lack newer fields (like xp); fill in the defaults.
    d["character"] = Character.model_validate(d["character"]).dump()
    return d


def _message(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["data"] = json.loads(d["data"])
    return d


# --- campaigns ---------------------------------------------------------------

def list_campaigns() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT c.id, c.name, c.description, c.character, c.created_at, c.updated_at,
                   (SELECT COUNT(*) FROM messages m WHERE m.campaign_id = c.id) AS message_count
            FROM campaigns c ORDER BY c.updated_at DESC
            """
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        ch = json.loads(d.pop("character"))
        d["character_summary"] = f"{ch.get('name', '?')}, level {ch.get('level', 1)} {ch.get('race', '')} {ch.get('class', '')}".strip()
        out.append(d)
    return out


def get_campaign(campaign_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
    if not row:
        return None
    campaign = _campaign(row)
    for table, key in SNAPSHOT_TABLES.items():
        snap = latest_snapshot(table, campaign_id)
        campaign[key] = snap["content"] if snap else ""
        campaign[f"{key}_through"] = snap["through_message_id"] if snap else 0
    combat = latest_snapshot("encounters", campaign_id)
    campaign["combat"] = json.loads(combat["content"]) if combat else None
    layout = latest_snapshot("layouts", campaign_id)
    campaign["layout"] = maps.load(layout["content"] if layout else "")
    adventure = latest_snapshot("adventures", campaign_id)
    campaign["adventure"] = json.loads(adventure["content"]) if adventure else None  # a library adventure in play
    return campaign


def revision(campaign_id: int) -> str | None:
    """A cheap change stamp for one campaign: it changes whenever the sheet (or any other campaign field),
    a scene snapshot (atlas, layout, combat, notebook ...) or the messages change, however they changed
    (the app, the API, another tab or a hand edit of the database), and stays the same otherwise.
    None when the campaign does not exist."""
    h = hashlib.sha1()
    with connect() as conn:
        row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        if not row:
            return None
        h.update(json.dumps({k: row[k] for k in row.keys() if k != "updated_at"}, default=str, sort_keys=True).encode())
        for table in (*SNAPSHOT_TABLES, *INTERNAL_SNAPSHOT_TABLES):
            if table == "prompt_snapshots":
                continue  # the DM's own prompt cache: nothing the player sees
            snap = conn.execute(
                f"SELECT id, through_message_id, created_at, LENGTH(content) FROM {table} WHERE campaign_id = ? ORDER BY id DESC LIMIT 1",
                (campaign_id,),
            ).fetchone()
            h.update(json.dumps([table, *(tuple(snap) if snap else ())]).encode())
        msgs = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(SUM(LENGTH(content)), 0), COALESCE(SUM(LENGTH(data)), 0) "
            "FROM messages WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()
        h.update(json.dumps(list(tuple(msgs))).encode())
    return h.hexdigest()[:16]


def create_campaign(fields: dict) -> dict:
    now = _now()
    values = {f: fields.get(f, "") for f in CAMPAIGN_TEXT_FIELDS}
    values["monsters"] = json.dumps(fields.get("monsters", []))
    values["character"] = json.dumps(fields["character"])
    values["template_id"] = fields.get("template_id")
    cols = list(values) + ["created_at", "updated_at"]
    with connect() as conn:
        cur = conn.execute(
            f"INSERT INTO campaigns ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            [*values.values(), now, now],
        )
        campaign_id = cur.lastrowid
    for table, key in SNAPSHOT_TABLES.items():
        if fields.get(key):
            add_snapshot(table, campaign_id, 0, fields[key])
    if fields.get("adventure"):
        add_snapshot("adventures", campaign_id, 0, json.dumps(fields["adventure"]))
    return get_campaign(campaign_id)  # type: ignore[return-value]


def update_campaign(campaign_id: int, fields: dict) -> dict | None:
    sets: dict[str, Any] = {}
    for f in CAMPAIGN_TEXT_FIELDS:
        if f in fields and fields[f] is not None:
            sets[f] = fields[f]
    for f in CAMPAIGN_JSON_FIELDS:
        if f in fields and fields[f] is not None:
            sets[f] = json.dumps(fields[f])
    sets["updated_at"] = _now()
    with connect() as conn:
        conn.execute(
            f"UPDATE campaigns SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
            [*sets.values(), campaign_id],
        )
    return get_campaign(campaign_id)


def touch_campaign(campaign_id: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE campaigns SET updated_at = ? WHERE id = ?", (_now(), campaign_id))


def delete_campaign(campaign_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM campaigns WHERE id = ?", (campaign_id,))
    return cur.rowcount > 0


# --- messages ----------------------------------------------------------------

def list_messages(campaign_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE campaign_id = ? ORDER BY id", (campaign_id,)
        ).fetchall()
    return [_message(r) for r in rows]


def get_message(message_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
    return _message(row) if row else None


def add_message(campaign_id: int, role: str, content: str, data: dict | None = None) -> dict:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO messages (campaign_id, role, content, data, created_at) VALUES (?, ?, ?, ?, ?)",
            (campaign_id, role, content, json.dumps(data or {}), _now()),
        )
        message_id = cur.lastrowid
    touch_campaign(campaign_id)
    return get_message(message_id)  # type: ignore[return-value]


def update_message_data(message_id: int, data: dict) -> None:
    with connect() as conn:
        conn.execute("UPDATE messages SET data = ? WHERE id = ?", (json.dumps(data), message_id))


def embedding_hashes(campaign_id: int, model: str) -> dict[str, str]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT ref, text_hash FROM embeddings WHERE campaign_id = ? AND model = ?", (campaign_id, model)
        ).fetchall()
    return {r["ref"]: r["text_hash"] for r in rows}


def save_embeddings(campaign_id: int, model: str, rows: list[tuple[str, str, bytes]]) -> None:
    with connect() as conn:
        conn.executemany(
            "INSERT INTO embeddings (campaign_id, ref, model, text_hash, vector) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(campaign_id, ref, model) DO UPDATE SET text_hash = excluded.text_hash, vector = excluded.vector",
            [(campaign_id, ref, model, h, v) for ref, h, v in rows],
        )


def load_embeddings(campaign_id: int, model: str) -> list[tuple[str, bytes]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT ref, vector FROM embeddings WHERE campaign_id = ? AND model = ?", (campaign_id, model)
        ).fetchall()
    return [(r["ref"], r["vector"]) for r in rows]


def update_message(message_id: int, content: str | None = None, data: dict | None = None) -> None:
    with connect() as conn:
        if content is not None:
            conn.execute("UPDATE messages SET content = ? WHERE id = ?", (content, message_id))
        if data is not None:
            conn.execute("UPDATE messages SET data = ? WHERE id = ?", (json.dumps(data), message_id))


def delete_messages_from(campaign_id: int, message_id: int) -> int:
    """Delete a message and everything after it (rewind the campaign to before it)."""
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM messages WHERE campaign_id = ? AND id >= ?", (campaign_id, message_id)
        )
    return cur.rowcount


# --- snapshots: chronicle, DM notebook and hero codex --------------------------------
# Both are versioned per campaign. Each row covers play up to through_message_id, so
# rewinding before that message drops the row and falls back to the previous version.

SNAPSHOT_TABLES = {"chronicles": "chronicle", "notebooks": "notebook", "codices": "codex", "audits": "audit", "atlases": "atlas"}


# Versioned like the others but internal: the DM prompt's state snapshot (JSON). Not loaded onto
# the campaign, since it's large and only the prompt builder needs it.
INTERNAL_SNAPSHOT_TABLES = ("prompt_snapshots", "encounters", "layouts", "adventures")


def _table(table: str) -> str:
    if table not in SNAPSHOT_TABLES and table not in INTERNAL_SNAPSHOT_TABLES:
        raise ValueError(f"Unknown snapshot table {table!r}")
    return table


def latest_snapshot(table: str, campaign_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            f"SELECT * FROM {_table(table)} WHERE campaign_id = ? ORDER BY id DESC LIMIT 1", (campaign_id,)
        ).fetchone()
    return dict(row) if row else None


def add_snapshot(table: str, campaign_id: int, through_message_id: int, content: str) -> None:
    with connect() as conn:
        conn.execute(
            f"INSERT INTO {_table(table)} (campaign_id, through_message_id, content, created_at) VALUES (?, ?, ?, ?)",
            (campaign_id, through_message_id, content, _now()),
        )


def set_snapshot_text(table: str, campaign_id: int, content: str) -> None:
    """Edit the current version in place (or start one if none exists yet)."""
    snap = latest_snapshot(table, campaign_id)
    if snap is None:
        add_snapshot(table, campaign_id, 0, content)
        return
    with connect() as conn:
        conn.execute(f"UPDATE {_table(table)} SET content = ?, created_at = ? WHERE id = ?",
                     (content, datetime.now(timezone.utc).isoformat(), snap["id"]))  # created_at moves too: the revision stamp reads ids, not content


def delete_snapshots_from(campaign_id: int, message_id: int) -> None:
    """Drop every snapshot that covers messages being deleted (rewinding before them)."""
    with connect() as conn:
        for table in (*SNAPSHOT_TABLES, *INTERNAL_SNAPSHOT_TABLES):
            conn.execute(
                f"DELETE FROM {table} WHERE campaign_id = ? AND through_message_id >= ?",
                (campaign_id, message_id),
            )


# --- settings ----------------------------------------------------------------

def get_settings() -> dict:
    with connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    settings = dict(DEFAULT_SETTINGS)
    settings.update({r["key"]: json.loads(r["value"]) for r in rows if r["key"] in DEFAULT_SETTINGS})
    return settings


def update_settings(values: dict) -> dict:
    with connect() as conn:
        for k, v in values.items():
            if k in DEFAULT_SETTINGS and v is not None:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, json.dumps(v)),
                )
    return get_settings()
