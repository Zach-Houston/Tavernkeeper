"""Semantic recall with an Ollama embedding model, alongside the keyword recall in prompts.py.

Keyword recall finds old moments that share rare words with the player's latest message. It misses
paraphrases ("the herbalist" vs "Corwin's shop"). Embeddings catch those: every player and DM
message, and every codex entry, gets a vector; at turn time the player's message is embedded and
compared by cosine similarity. prompts.recall and the codex filter take the scores as a boost.

Everything is optional: with no embedding model installed (settings "embed_model", default
nomic-embed-text), the app silently uses keyword recall alone.
"""

from __future__ import annotations

import hashlib
import math
from array import array

import httpx

from . import db, notebook, ollama, rolls, state

BATCH = 32
MAX_CHARS = 2000  # long DM turns are truncated before embedding; the start carries the scene

_available: dict[tuple[str, str], bool] = {}


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _pack(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def _unpack(blob: bytes) -> array:
    a = array("f")
    a.frombytes(blob)
    return a


def cosine(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _prefixed(model: str, text: str, query: bool) -> str:
    # nomic-embed-text is trained with task prefixes and scores noticeably better with them.
    if "nomic" in model:
        return ("search_query: " if query else "search_document: ") + text
    return text


async def available(settings: dict) -> bool:
    model = settings.get("embed_model") or ""
    if not model:
        return False
    key = (settings["ollama_url"], model)
    if key not in _available:
        try:
            names = await ollama.list_models(settings["ollama_url"])
        except httpx.HTTPError:
            return False
        base = model.split(":")[0]
        _available[key] = any(n == model or n.split(":")[0] == base for n in names)
    return _available[key]


def forget_availability() -> None:
    _available.clear()


async def embed(settings: dict, texts: list[str]) -> list[list[float]]:
    base_url = settings["ollama_url"].rstrip("/")
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=5, read=120, write=30, pool=5)) as client:
        resp = await client.post(f"{base_url}/api/embed", json={"model": settings["embed_model"], "input": texts})
        resp.raise_for_status()
        return resp.json().get("embeddings", [])


def _documents(campaign: dict, messages: list[dict]) -> dict[str, str]:
    """ref -> text for everything worth embedding."""
    docs: dict[str, str] = {}
    for m in messages:
        if m["role"] in ("player", "dm") and not m["data"].get("referee"):
            text = state.strip_tags(rolls.TAG_RE.sub("", m["content"])).strip()
            if text:
                docs[f"message:{m['id']}"] = text[:MAX_CHARS]
    codex = notebook.parse_codex(campaign.get("codex") or "")
    for section in notebook.CODEX_SECTIONS:
        for name, entry in (codex.get(section) or {}).items():
            docs[f"codex:{name}"] = f"{name}: {notebook.codex_text(entry)}"[:MAX_CHARS]
    return docs


async def index_campaign(campaign_id: int) -> int:
    """Embed anything new or changed. Returns how many vectors were written."""
    settings = db.get_settings()
    if not await available(settings):
        return 0
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        return 0
    model = settings["embed_model"]
    docs = _documents(campaign, db.list_messages(campaign_id))
    known = db.embedding_hashes(campaign_id, model)
    todo = [(ref, text) for ref, text in docs.items() if known.get(ref) != _hash(text)]
    written = 0
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        vectors = await embed(settings, [_prefixed(model, t, query=False) for _, t in chunk])
        rows = [(ref, _hash(text), _pack(vec)) for (ref, text), vec in zip(chunk, vectors)]
        db.save_embeddings(campaign_id, model, rows)
        written += len(rows)
    return written


async def scores(campaign_id: int, query: str) -> dict[str, float]:
    """Cosine similarity of the query to every embedded document of the campaign ({} if unavailable)."""
    settings = db.get_settings()
    if not query.strip() or not await available(settings):
        return {}
    model = settings["embed_model"]
    try:
        vecs = await embed(settings, [_prefixed(model, query[:MAX_CHARS], query=True)])
    except httpx.HTTPError:
        return {}
    if not vecs:
        return {}
    q = vecs[0]
    return {ref: cosine(q, _unpack(blob)) for ref, blob in db.load_embeddings(campaign_id, model)}
