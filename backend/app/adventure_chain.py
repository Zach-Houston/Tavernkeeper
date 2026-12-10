"""Chaining library adventures: finishing one, being offered ways on, and moving into the next.

The campaign's adventure record (`campaign_library`, a versioned `adventures` snapshot, so Rewind and
Regenerate restore all of this) grows a few keys:

  finished_adventures  every adventure finished or left: book, title, hero level, chapter reached, outcome
  suspended            the adventure a side quest interrupted (so it can be returned to)
  world                the world the campaign is in: {"id": setting-book path or None, "title": ...}
  offers               the open "What's next?" cards (see `build_cards`), or None
  bridge               set when the player picked a card: tells the DM, for one reply, to write the bridge

A record with no `book` is "the road": the DM tells its own story and no adventure is followed. The model
never decides any of this. The DM marks an adventure done with `[[adventure end]]` (accepted only in the
adventure's last real chapter); the APP picks the candidates (level fit, same world first, never a finished
one) and only the one-line hooks are the model's words (one small structured call, capped and checked
against the passages it saw). Library text never reaches a model request while `library_lookup`'s guard is
off, and none of it is stored here: cards hold titles, chapter numbers and the model's own hook words.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import sqlite3
import uuid
from collections import Counter

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import campaign_library as cl, db, library, library_lookup as lk, ollama, scene, setting_lore
from . import notebook as notebook_mod
from .state import ADVENTURE_END_TAG_RE, strip_tags

log = logging.getLogger(__name__)
router = APIRouter()

MAX_CARDS = 3                  # the road card plus up to two more
SIDE_QUEST_CHAPTERS = 2        # an adventure this short is a side quest: the one in play is kept to return to
HOOK_WORDS = 40
COPY_RUN = 8                   # a hook sharing this many words in a row with a passage is dropped
HOOK_PASSAGES = 2
HOOK_PASSAGE_WORDS = 90
WORLD_NAMES = 25               # place names of an adventure tried against the setting books
WORLD_MIN_HITS = 2             # fewer names than this found in a setting book: the world is unknown
BRIDGE_PASSAGES = 2
HINT = "No indexed adventure fits your hero's level. Index more adventures in Settings."


class ChainError(Exception):
    """A refused chain action; the message is for the player."""


# --- the record ---------------------------------------------------------------------------------------------


def _blank() -> dict:
    return {"book": "", "title": "", "chapter": 0, "chapter_title": "", "start_chapter": 0,
            "chapter_page": None, "start_page": None, "finished_adventures": [], "used": [], "note": ""}


def _resolved(adv: dict | None) -> dict | None:
    """The record with its chapter numbers brought up to date if the book was re-chaptered (see
    `campaign_library.resolve`; a record with no book, "the road", passes through unchanged)."""
    try:
        return cl.resolve(adv)
    except Exception:       # an index that is busy: the stored numbers will do
        return adv


def page_of(path: str, chapter: int) -> int | None:
    """The page a chapter starts on, kept in records so they survive a re-chaptering of the book."""
    try:
        return next((c["start_page"] for c in lk.chapter_outline(path) if c["chapter"] == chapter), None)
    except Exception:
        return None


def base_record(campaign: dict) -> dict:
    """The campaign's record, or a fresh one (the road) for a campaign that has followed no adventure."""
    return dict(_resolved(campaign.get("adventure")) or _blank())


def _edit_through(campaign_id: int) -> int:
    """The message id the player's own edits (leave, dismiss, hooks) are saved against. Regenerate deletes the DM's
    last reply and every snapshot saved against it, so an edit made on a record that came from that reply (an
    ending, a chapter move) goes with it (the record it was made from is gone). Any other edit is saved against
    the last player or player-roll message, which Regenerate keeps: it survives the new reply."""
    messages = db.list_messages(campaign_id)
    stable = 0
    for m in messages:
        if m["role"] == "player" or (m["role"] == "roll" and (m.get("data") or {}).get("by") == "player"):
            stable = m["id"]
    snap = db.latest_snapshot("adventures", campaign_id)
    if snap is not None and snap["through_message_id"] > stable:
        return max((m["id"] for m in messages), default=0)
    return stable


def _save(campaign_id: int, record: dict, through: int | None = None) -> None:
    cl._save(campaign_id, record, _edit_through(campaign_id) if through is None else through)


def _busy(campaign_id: int) -> bool:
    """A turn is streaming: chain edits wait (the engine would overwrite them with its own stale record)."""
    from . import engine           # (the engine imports this module)
    return engine.lock_for(campaign_id).locked()


def _refuse_if_busy(campaign_id: int) -> None:
    if _busy(campaign_id):
        raise HTTPException(409, "The DM is still responding")


def hero_level(campaign: dict) -> int:
    try:
        return max(1, int((campaign.get("character") or {}).get("level") or 1))
    except (TypeError, ValueError):
        return 1


def _levels_text(lo, hi) -> str | None:
    if lo is None:
        return None
    return f"{lo}" if hi in (None, lo) else f"{lo}-{hi}"


def _fits(lo, hi, level: int) -> bool:
    return lo is not None and lo <= level <= (lo if hi is None else hi)


def _outline(path: str) -> tuple[list[dict], list[dict], dict]:
    outline = lk.chapter_outline(path)
    return outline, cl._content(outline) or outline, lk.level_info(path) or {}


# --- worlds -------------------------------------------------------------------------------------------------

WORLD_PAGES = 80               # the pages of an adventure read for place names (its opening is enough)
WORLD_CANDIDATES = 8           # only this many of the best-fitting adventures get their world worked out
WORLD_TIMEOUT = 3              # seconds a busy index may hold a world lookup


def _stamp(path: str) -> float:
    """When the book was last (re)indexed: a world is worked out again only then (or when a setting book changes)."""
    with library._connect(WORLD_TIMEOUT) as conn:
        row = conn.execute("SELECT updated_at, (SELECT COALESCE(MAX(updated_at), 0) + COUNT(*) FROM books "
                           "WHERE kind='setting' AND status='indexed') AS worlds FROM books WHERE rel_path=?",
                           (path,)).fetchone()
    return 0 if row is None else (row["updated_at"] or 0) + (row["worlds"] or 0)


@functools.lru_cache(maxsize=128)
def _world_cached(path: str, stamp: float) -> tuple[str | None, str]:
    """(setting book path, title) of the world whose distinctive place names occur most in the adventure's
    pages, or (None, "") when no setting book clearly wins. Best effort: a signal of fewer than
    WORLD_MIN_HITS names, or a tie, counts as unknown."""
    if not stamp:
        return None, ""
    with library._connect(WORLD_TIMEOUT) as conn:
        book = conn.execute("SELECT * FROM books WHERE rel_path=? AND status='indexed'", (path,)).fetchone()
        worlds = conn.execute("SELECT * FROM books WHERE status='indexed' AND kind='setting' "
                              "ORDER BY rel_path").fetchall()
        if book is None or not worlds:
            return None, ""
        rows = conn.execute("SELECT text FROM pages_fts WHERE rowid >= ? AND rowid <= ?",
                            (library._rowid(book["id"], 1),
                             library._rowid(book["id"], min(book["pages"] or 1, WORLD_PAGES)))).fetchall()
        seen: Counter = Counter()
        for r in rows:
            for name in set(setting_lore._names_in(r["text"])):
                seen[name] += 1
        chapters: dict[int, list] = {}
        for c in conn.execute("SELECT * FROM chapters WHERE book_id IN (%s) ORDER BY idx"
                              % ",".join(str(w["id"]) for w in worlds)).fetchall():
            chapters.setdefault(c["book_id"], []).append(c)
        score: Counter = Counter()
        titles = {w["rel_path"]: w["title"] for w in worlds}
        for name, _ in seen.most_common(WORLD_NAMES):
            hit = setting_lore._cover(conn, worlds, chapters, name)
            if hit:
                score[hit["path"]] += 1
    ranked = score.most_common(2)
    if not ranked or ranked[0][1] < WORLD_MIN_HITS or (len(ranked) > 1 and ranked[1][1] == ranked[0][1]):
        return None, ""
    return ranked[0][0], titles[ranked[0][0]]


def world_of(path: str) -> dict:
    """{"id": path or None, "title": str} of an adventure's world (id None: unknown). When the lookup itself
    fails (a busy index) the answer carries "error": True and counts as a jump, so the player is asked."""
    try:
        wid, title = _world_cached(path, _stamp(path))
    except Exception:       # a world label is a bonus: never fail an offer over it
        log.warning("World lookup failed", exc_info=True)
        return {"id": None, "title": "", "error": True}
    return {"id": wid, "title": title}


def _kept(world: dict | None) -> dict | None:
    """A world fit to store: a failed lookup is not stored (it is worked out again later)."""
    return None if not world or world.get("error") else world


def campaign_world(record: dict) -> dict:
    """The world the campaign is in: its first adventure's, else unknown (a premise or template campaign)."""
    if isinstance(record.get("world"), dict):
        return record["world"]
    return world_of(record["book"]) if record.get("book") else {"id": None, "title": ""}


def is_jump(here: dict, there: dict) -> bool:
    """A different known world is a jump; unknown against known is a jump; both unknown is not. A world that
    could not be looked up counts as a jump (the player is asked)."""
    if here.get("error") or there.get("error"):
        return True
    return (here.get("id") or None) != (there.get("id") or None)


# --- the cards ----------------------------------------------------------------------------------------------

def entry_chapter(path: str, level: int) -> dict | None:
    """Where a hero of `level` would join an adventure: its first real chapter whose own level range (else the
    book's) contains the level. None when no chapter states a range that fits (or the book isn't indexed)."""
    outline, content, info = _outline(path)
    if not outline:
        return None
    # the chapter a story starts at: a checked outline's start (for an anthology, the one that fits the level)
    start_no = lk.first_content(outline, level)
    start = next((c for c in content if c["chapter"] == start_no), content[0]) if content else None
    first_lo, first_hi = cl._chapter_levels(info, start["chapter"]) if content else (None, None)
    # the hero starts at the first playable chapter unless they are above its upper level (small gaps are left
    # to encounter scaling); only then is a later chapter whose range holds the level chosen
    first_top = first_lo if first_hi is None else first_hi
    if first_lo is not None and content and cl._chapter_source(info, start["chapter"]) == "estimated":
        first_top += 1          # an estimate is a guess: one level above it is still the start (encounters scale)
    start_ok = first_lo is not None and first_lo <= level <= first_top      # a hero below the book does not fit it
    for ch in content:
        lo, hi = cl._chapter_levels(info, ch["chapter"])
        if (start_ok and ch is start) or (not start_ok and _fits(lo, hi, level)):
            return {"chapter": ch["chapter"], "chapter_title": ch["title"], "first": ch is start,
                    "levels": _levels_text(lo, hi), "chapters": len(content), "lo": lo, "hi": hi, "unknown": False,
                    "est": cl._chapter_source(info, ch["chapter"]) == "estimated"}
    if content and all(cl._chapter_levels(info, ch["chapter"])[0] is None for ch in content):
        # no level stated anywhere: offered last, from its opening, tagged "level not stated"
        return {"chapter": start["chapter"], "chapter_title": start["title"], "first": True, "levels": None,
                "chapters": len(content), "lo": None, "hi": None, "unknown": True}
    return None


def _card_for(path: str, title: str, chapter: int, chapter_title: str, kind: str, here: dict,
              world: dict | None = None) -> dict:
    outline, content, info = _outline(path)
    lo, hi = cl._chapter_levels(info, chapter)
    there = world if world is not None else world_of(path)
    jump = is_jump(here, there)
    return {"id": "", "kind": kind, "book": path, "title": title, "chapter": chapter, "chapter_title": chapter_title,
            "chapter_page": page_of(path, chapter), "level_unknown": False,
            "levels": _levels_text(lo, hi), "levels_est": cl._chapter_source(info, chapter) == "estimated",
            "chapters": len(content), "entry": None,
            "jump": jump, "world": "jump" if jump else "same", "world_title": there.get("title", ""),
            "side_quest": len(content) <= SIDE_QUEST_CHAPTERS, "hook": "", "disabled": ""}


def build_cards(campaign: dict, record: dict, settings: dict | None = None) -> tuple[list[dict], str]:
    """(cards, hint): "Return to ..." for a suspended adventure first, "The road goes on" always, then up to
    two indexed adventures that are neither finished nor current and fit the hero's level (the adventure's
    range or a later chapter's: the card says which chapter to enter at), same world first."""
    settings = settings if settings is not None else db.get_settings()
    allowed = lk.library_allowed(settings)
    level = hero_level(campaign)
    here = campaign_world(record)
    finished = {f.get("book") for f in record.get("finished_adventures") or []}
    cards: list[dict] = []
    susp = record.get("suspended")
    if susp and susp.get("book") and susp["book"] not in finished and lk.chapter_outline(susp["book"]):
        card = _card_for(susp["book"], susp["title"], susp["chapter"], susp.get("chapter_title", ""), "return", here)
        card["entry"] = None
        cards.append(card)
    cards.append({"id": "road", "kind": "road", "book": "", "title": "The road goes on", "chapter": 0,
                  "chapter_title": "", "levels": None, "chapters": 0, "entry": None, "jump": False, "world": "same",
                  "world_title": "", "side_quest": False, "hook": "", "disabled": ""})
    taken = finished | {record.get("book"), (susp or {}).get("book")}
    found: list[tuple] = []
    for b in lk.books(cl.ADVENTURE_KIND):
        if b["path"] in taken:
            continue
        entry = entry_chapter(b["path"], level)
        if entry is None:
            continue
        # rank without the world first (the world costs a read of the adventure's pages): level not stated last,
        # then one that starts at the beginning, then the one whose range is nearest the hero's level
        mid = level if entry["unknown"] else ((entry["lo"] or level) + (entry["hi"] if entry["hi"] is not None else (entry["lo"] or level))) / 2
        found.append(((entry["unknown"], not entry["first"], abs(mid - level), b["title"].lower()), b, entry))
    found.sort(key=lambda t: t[0])
    ranked: list[tuple] = []
    for rank, b, entry in found[:WORLD_CANDIDATES]:       # only the best few get their world worked out
        card = _card_for(b["path"], b["title"], entry["chapter"], entry["chapter_title"], "adventure", here)
        card["entry"] = None if entry["first"] else entry["chapter"]
        card["levels"] = entry["levels"]
        card["levels_est"] = bool(entry.get("est"))
        card["level_unknown"] = entry["unknown"]
        # then same world first
        ranked.append(((rank[0], card["jump"], *rank[1:]), card))
    ranked.sort(key=lambda t: t[0])
    room = MAX_CARDS - len(cards)
    cards += [c for _, c in ranked[:max(room, 0)]]
    fitting = any(not e["unknown"] for _, _, e in found)
    for i, c in enumerate(cards):
        if c["kind"] == "adventure":
            c["id"] = f"adv:{i}"
        elif c["kind"] == "return":
            c["id"] = "return"
        if c["kind"] != "road" and not allowed:
            c["disabled"] = allowed.reason
    return cards, ("" if fitting else HINT)


def open_offers(campaign: dict, record: dict, why: str, settings: dict | None = None) -> dict:
    cards, hint = build_cards(campaign, record, settings)
    # a fresh random id (not prior + 1): after a Rewind a new offer never reuses an id a stale hook reply carries
    return {"id": uuid.uuid4().hex[:12], "open": True, "why": why, "level": hero_level(campaign),
            "from": record.get("title") or "", "hooked": False, "hint": hint, "cards": cards}


def public_offers(record: dict | None, settings: dict | None = None) -> dict:
    """The open offers for the UI (titles, numbers and the model's hook words; never book text)."""
    offers = (record or {}).get("offers")
    allowed = lk.library_allowed(settings)
    if not offers or not offers.get("open"):
        return {"open": False, "lookup_allowed": bool(allowed), "reason": allowed.reason}
    # lookup can be turned off after the cards were made: a library card is then disabled, the road card is not
    cards = [{**c, "disabled": allowed.reason} if c["kind"] != "road" and not allowed else c for c in offers["cards"]]
    return {**offers, "cards": cards, "lookup_allowed": bool(allowed), "reason": allowed.reason}


# --- hooks (the model's words) -----------------------------------------------------------------------------

HOOK_SYSTEM = """\
You write the one-line hooks on the "What's next?" cards of a solo D&D campaign. For each card give ONE \
sentence (at most 40 words) the DM could use to draw the hero toward it, written in your own words from the \
campaign's own state (the last scene, the open threads, the people the hero knows). For a card with reference \
passages, point at where that adventure begins but never copy sentences from the passages. No spoilers. \
Reply as JSON: {"hooks": [{"id": "<card id>", "hook": "<sentence>"}]}"""

HOOK_SCHEMA = {"type": "object", "required": ["hooks"], "properties": {"hooks": {"type": "array", "items": {
    "type": "object", "required": ["id", "hook"], "properties": {"id": {"type": "string"}, "hook": {"type": "string"}}}}}}


def _words(text: str) -> list[str]:
    return re.findall(r"[\w']+", (text or "").lower())


def clean_hook(hook: str, passages: list[str]) -> str:
    """The hook capped at HOOK_WORDS words, or "" when it copies COPY_RUN or more words in a row from a passage."""
    hook = " ".join(str(hook or "").split()).strip(" \"'")
    words = hook.split()
    if len(words) > HOOK_WORDS:
        hook = " ".join(words[:HOOK_WORDS]).rstrip(",;:") + "..."
    hw = _words(hook)
    if len(hw) >= COPY_RUN:
        grams = {tuple(hw[i:i + COPY_RUN]) for i in range(len(hw) - COPY_RUN + 1)}
        for p in passages:
            pw = _words(p)
            if any(tuple(pw[i:i + COPY_RUN]) in grams for i in range(len(pw) - COPY_RUN + 1)):
                return ""
    return hook


def _story_state(campaign: dict) -> str:
    here = scene.parse(campaign.get("atlas") or "")["scene"]
    nb = notebook_mod.parse(campaign.get("notebook") or "")
    lines = [f"Campaign: {campaign.get('name', '')}."]
    if here.get("location"):
        lines.append(f"Last scene: {here['location']}. {here.get('description', '')}".strip())
    if here.get("present"):
        lines.append("Present: " + "; ".join(here["present"][:5]))
    threads = [f"{k}: {v}"[:160] for k, v in list((nb.get("threads") or {}).items())[:4]]
    if threads:
        lines.append("Open threads: " + " | ".join(threads))
    if nb.get("minds"):
        lines.append("People: " + ", ".join(list(nb["minds"])[:6]))
    last = next((m["content"] for m in reversed(db.list_messages(campaign["id"])) if m["role"] == "dm"), "")
    if last:
        lines.append("The last narration ended: " + " ".join(strip_tags(last).split())[-500:])
    return "\n".join(lines)


async def write_hooks(campaign: dict, cards: list[dict], settings: dict, errors: list | None = None) -> dict[str, str]:
    """One hook per card, id -> text (a card with none is left bare). A library card's hook sees the opening
    passages of its chapter, but only while library lookup is allowed; with it off a library card gets no hook
    and its title is not in the request at all. When the call fails, a plain reason is appended to `errors`."""
    allowed = bool(lk.library_allowed(settings))
    items, passages = [], {}
    for c in cards:
        if c["kind"] == "road":
            items.append(f'Card "{c["id"]}": the road goes on (the DM continues its own story, no published adventure).')
        elif allowed:
            ps = lk.chapter_start(c["book"], c["chapter"], max_passages=HOOK_PASSAGES, max_words=HOOK_PASSAGE_WORDS,
                                  max_tokens=500, settings=settings)
            passages[c["id"]] = [p["text"] for p in ps]
            items.append(f'Card "{c["id"]}": {"return to" if c["kind"] == "return" else "enter"} the adventure '
                         f'"{c["title"]}" at "{c["chapter_title"]}".'
                         + ("\nReference passages (for you alone):\n" + "\n".join(f"- {t}" for t in passages[c["id"]])
                            if ps else ""))
    if not items:
        return {}
    messages = [{"role": "system", "content": HOOK_SYSTEM},
                {"role": "user", "content": _story_state(campaign) + "\n\n" + "\n\n".join(items)}]
    try:
        raw = await ollama.chat(settings, messages, temperature=0.8, schema=HOOK_SCHEMA)
        data = json.loads(raw)
    except (ollama.OllamaError, ValueError, TypeError) as e:
        log.warning("Writing the What's-next hooks failed", exc_info=True)
        if errors is not None:
            errors.append("the model isn't reachable" if isinstance(e, ollama.OllamaError)
                          else "the model's reply couldn't be read")
        return {}
    out: dict[str, str] = {}
    for h in data.get("hooks", []) if isinstance(data, dict) else []:
        if isinstance(h, dict) and isinstance(h.get("id"), str) and h["id"] in {c["id"] for c in cards}:
            out[h["id"]] = clean_hook(h.get("hook", ""), passages.get(h["id"], []))
    if not any(out.values()) and errors is not None:
        errors.append("the model wrote no hooks")
    return out


# --- finishing an adventure ---------------------------------------------------------------------------------

def _finished_entry(campaign: dict, adv: dict, outcome: str) -> dict:
    return {"book": adv["book"], "title": adv["title"], "level": hero_level(campaign), "chapter": adv["chapter"],
            "chapter_title": adv.get("chapter_title", ""), "outcome": outcome}


def _to_road(adv: dict, finished: list[dict], **over) -> dict:
    """The record once an adventure is over: no book, the finished list longer, the rest of the chain kept."""
    keep = {k: adv[k] for k in ("world", "suspended") if k in adv}
    if "world" in over:
        over["world"] = _kept(over["world"])
    return {**_blank(), **keep, "finished_adventures": finished, "offers": None, "bridge": None, **over}


def _add_note(message_id: int, notes: list[dict]) -> None:
    msg = db.get_message(message_id)
    if notes and msg is not None:
        db.update_message_data(message_id, {**msg["data"], "adventure_notes": [*msg["data"].get("adventure_notes", []), *notes]})


def after_reply(campaign_id: int, text: str, message_id: int) -> list[dict]:
    """Run after each saved DM reply: an `[[adventure end]]` tag (accepted only in the adventure's last real
    chapter; otherwise refused with a note the DM reads next turn) and the end of a pending bridge. Everything
    is a snapshot against this message, so Rewind and Regenerate undo it. Returns the notes written."""
    campaign = db.get_campaign(campaign_id)
    adv = _resolved(campaign.get("adventure")) if campaign else None
    if not adv:
        return []
    notes: list[dict] = []
    if ADVENTURE_END_TAG_RE.search(text or "") and cl.following(adv):
        outline, content, _ = _outline(adv["book"])
        last = content[-1]["chapter"] if content else None
        msg = db.get_message(message_id)
        moved = any(n.get("moved") for n in ((msg or {}).get("data") or {}).get("adventure_notes", []))
        if not outline:
            notes.append({"text": "Ignored [[adventure end]]: the adventure's book is no longer in the index.", "ok": False,
                          "tell": "The app ignored [[adventure end]]: the adventure's book is no longer in the library "
                                  "index. Run on the campaign notes."})
        elif adv.get("bridge") or moved:
            why = "this reply is the bridge into the adventure" if adv.get("bridge") else "this reply also moved the story to another chapter"
            notes.append({"text": f"Ignored [[adventure end]]: {why}.", "ok": False,
                          "tell": f"The app ignored [[adventure end]]: {why}. Write it in a later reply, once the "
                                  "adventure's last chapter has really been played."})
        elif adv["chapter"] != last:
            notes.append({"text": f"Ignored [[adventure end]]: the adventure ends in chapter {last}.", "ok": False,
                          "tell": f"The app ignored [[adventure end]]: the adventure only ends in its last chapter, "
                                  f"[{last}]. The story is in chapter {adv['chapter']}."})
        else:
            fin = [*adv.get("finished_adventures", []), _finished_entry(campaign, adv, "finished")]
            road = _to_road(adv, fin, title="", ended=adv["title"], world=campaign_world(adv))
            road["offers"] = open_offers(campaign, {**road, "title": adv["title"]}, "ended")
            _save(campaign_id, road, message_id)
            # the book's title is book text: this note reaches the DM next turn, so it is generic (the title goes
            # into the per-turn block from the record, only while library lookup is allowed)
            notes.append({"text": "The adventure is finished.", "ok": True})
            adv = road
    if adv.get("bridge"):       # the bridge was written: it must not be asked for again
        _save(campaign_id, {**adv, "bridge": None}, message_id)
    _add_note(message_id, notes)
    return notes


# --- the per-turn block -------------------------------------------------------------------------------------

def _range_text(info: dict) -> str:
    lo, hi = info.get("level_min"), info.get("level_max")
    return f"level {lo}" if hi in (None, lo) else f"levels {lo}-{hi}"


def level_note(info: dict, chapter: int, level: int) -> str:
    """The current chapter's level range (else the book's) and the hero's level, and what to do when the hero
    is outside it. Never says which monsters: stats come from the app's combat tags."""
    lo, hi = cl._chapter_levels(info, chapter)
    if lo is None:
        return f"The hero is level {level}. This chapter states no level range."
    rng = f"level {lo}" if hi in (None, lo) else f"levels {lo}-{hi}"
    if cl._chapter_source(info, chapter) == "estimated":
        if info.get("level_src") == "monsters":
            base = (f"This chapter is written for {rng} (estimated from the adventure's monsters, a range of "
                    f"{_range_text(info)}); the hero is level {level}.")
        else:
            base = (f"This chapter is written for {rng} (estimated from the adventure's range of "
                    f"{_range_text(info)}); the hero is level {level}.")
    else:
        base = f"This chapter is written for {rng}; the hero is level {level}."
    top = lo if hi is None else hi
    if level < lo:
        return (base + " The hero is below that range: scale the encounters down (fewer monsters, or weaker ones "
                       "with a lower challenge rating) from the SRD bestiary the app knows, and let the app's "
                       "[[spawn]] tags give their stats.")
    if level > top:
        return (base + " The hero is above that range: scale the encounters up (more monsters, or stronger ones "
                       "with a higher challenge rating) from the SRD bestiary the app knows, and let the app's "
                       "[[spawn]] tags give their stats.")
    return base + " That is in range: use the encounters as written."


RECAP_CHARS = 420
RECAP_PART_CHARS = 200      # a model-written place, cast or thread is cut to this
RECAP_TOTAL_CHARS = 1200   # the whole recap


def old_story_recap(campaign: dict, history: list[dict]) -> str:
    """A short, names-bearing recap of the story that has just ended, from the campaign's own record (the scene's
    place and people, the notebook's people and open threads, the end of the last narration): no book text.
    '' when the campaign has none of these yet."""
    here = scene.parse(campaign.get("atlas") or "")["scene"]
    nb = notebook_mod.parse(campaign.get("notebook") or "")
    parts: list[str] = []
    if here.get("location"):
        parts.append(f"the last place was {here['location']}")
    if here.get("present"):
        parts.append("present: " + "; ".join(here["present"][:4]))
    if nb.get("minds"):
        parts.append("people: " + ", ".join(list(nb["minds"])[:5]))
    threads = [f"{k}: {v}"[:100] for k, v in list((nb.get("threads") or {}).items())[:2]]
    if threads:
        parts.append("threads: " + " | ".join(threads))
    last = next((m["content"] for m in reversed(history) if m["role"] == "dm" and not (m.get("data") or {}).get("referee")), "")
    last = " ".join(strip_tags(last).split())
    parts = [p[:RECAP_PART_CHARS] for p in parts]
    if last:
        parts.append("the story ended: " + ("..." if len(last) > RECAP_CHARS else "") + last[-RECAP_CHARS:])
    return "; ".join(parts)[:RECAP_TOTAL_CHARS]


def _bridge_text(record: dict, bridge: dict, allowed: bool, level: int, recap: str = "") -> str:
    kind = bridge.get("kind")
    who = f'"{bridge["title"]}"' if allowed and bridge.get("title") else "the adventure the player chose"
    where = f'chapter [{bridge["chapter"]}] "{bridge["chapter_title"]}"' if allowed and bridge.get("chapter_title") else "its opening"
    finished = [f["title"] for f in record.get("finished_adventures") or [] if f.get("title")]
    never = (f" These adventures are finished: {'; '.join(finished[:12])}. Never replay, retell or restart them."
             if allowed and finished else " Never replay or restart an adventure that is already finished.")
    head = ("## Moving on (this turn only)\nThe player chose what comes next and the app has already set it. "
            "Write a bridge in your own words, from where the story stands now (the scene, the notebook, the last "
            "events) into ")
    if kind == "road":
        body = ("your own story again, with no published adventure: weave the notebook's open threads into a new "
                "situation for the hero, in this campaign's world.")
    elif kind == "return":
        body = (f"the adventure {who} the hero left unfinished, picking it up at {where}. The side quest is over; "
                "explain the way back.")
    else:
        body = f"the start of {who}, at {where}."
    world = ""
    if kind in ("adventure", "return"):
        if bridge.get("jump"):
            world = (" The player has allowed a jump to another world: the hero, their items and gold come along, "
                     "the old world's places and people stay behind (the chronicle keeps them); make the crossing "
                     "part of the bridge.")
        else:
            world = " Stay in this campaign's world: use its places, people and tone."
    elif kind == "road":
        world = " Stay in this campaign's world."
    scale = f" The hero is level {level}: scale the encounters to them."
    old = f" Recap of the story that just ended (the campaign's own record): {recap}." if recap else ""
    close = (" Open the bridge by closing the story that just ended: refer by name to the adventure that ended "
             "(when its title is listed above) and to at least one person or place from it, in your own words.")
    if kind in ("adventure", "return"):
        close += (" Then arrive in the new adventure at once, naming its first place or person from the opening "
                  "passage below (or, if that names none, calling the new adventure by its title).")
    return (head + body + world + never + scale + old + close + " Do not write [[chapter N]] for this move; the app "
            "has already set it. Then carry on playing.")


BRIDGE_OLD_NAMES = 4
BRIDGE_NEW_NAMES = 4


def old_story_names(recap: str, old_chapter: str = "") -> list[str]:
    """The old story's names for the bridge's closing line: the names the story used (the recap) that the old
    adventure's current chapter also has first, then the recap's other names. Never ordinary words. `old_chapter` is
    that chapter's text from the index (request time only, '' while lookup is off)."""
    used = cl.passage_names(re.sub(r"^the last place was\s*", "", recap or "", flags=re.I), 16)
    if old_chapter:
        known = set(cl.passage_names(old_chapter, 200))
        used = [n for n in used if n in known] + [n for n in used if n not in known]
    return used[:BRIDGE_OLD_NAMES]


def _old_chapter_text(rec: dict, allowed: bool, settings: dict | None) -> str:
    fin = (rec.get("finished_adventures") or [])[-1:]
    if not (allowed and fin and fin[0].get("book") and fin[0].get("chapter")):
        return ""
    try:
        return lk.chapter_text(fin[0]["book"], fin[0]["chapter"], settings=settings)
    except Exception:       # a busy index: the recap's own names stand
        log.warning("old chapter unavailable for the bridge", exc_info=True)
        return ""


def bridge_names(bridge: dict, allowed: bool, recap: str, opening: str, old_chapter: str = "") -> str:
    """The closing line of the bridge block: the names the bridge reply must use, read from this turn's own text
    (the old story's recap, the new adventure's opening passages, its title while the library is allowed): nothing
    stored. It sits after the passages so it is the last thing the DM reads."""
    old = old_story_names(recap, old_chapter)
    lines = ["Your bridge must name:"]
    if old:
        lines.append("- from the story that just ended, at least one of these, spelled exactly so: " + ", ".join(old) + ".")
    if bridge.get("kind") in ("adventure", "return"):
        new = cl.passage_names(opening, BRIDGE_NEW_NAMES, mid_only=True) if opening else []
        title = bridge.get("title") if allowed else ""
        if new:
            lines.append("- in the new adventure, at least one of these, spelled exactly so: " + ", ".join(new)
                         + (f" (or its title, \"{title}\")" if title else "") + ".")
        elif title:
            lines.append(f"- the new adventure, by its title: \"{title}\".")
    if len(lines) == 1:
        return ""
    return "\n".join(lines) + "\nInvent no other names for them."


def extend_block(block: dict | None, campaign: dict, history: list[dict], settings: dict | None = None) -> dict | None:
    """The per-turn block plus the chaining text: the bridge instruction (with the opening passages of the
    new adventure's chapter, only while library lookup is allowed) and the finished adventures' titles."""
    rec = campaign.get("adventure")
    if not rec:
        return block
    allowed = bool(lk.library_allowed(settings))
    parts: list[str] = []
    closing = ""
    bridge = rec.get("bridge")
    if bridge:
        recap = old_story_recap(campaign, history)
        parts.append(_bridge_text(rec, bridge, allowed, hero_level(campaign), recap))
        opening: list[str] = []
        if allowed and bridge.get("book"):
            try:
                passages = lk.chapter_start(bridge["book"], bridge["chapter"], max_passages=BRIDGE_PASSAGES,
                                            max_words=140, max_tokens=600, settings=settings)
            except sqlite3.Error as e:      # a busy or locked index: no passages this turn, the turn goes on
                log.warning("Reading the bridge's opening passages failed (%s)", e.__class__.__name__)
                passages = []
            for p in passages:
                parts.append(f"[page {p['page']}] {p['text']}")
                opening.append(p["text"])
        # kept apart: engine.library_turn_text puts it after the lore and guidebook text, so it is the last thing
        # the DM reads on a bridge turn
        closing = bridge_names(bridge, allowed, recap, "\n".join(opening), _old_chapter_text(rec, allowed, settings))
    elif allowed and rec.get("finished_adventures") and not cl.following(rec):
        parts.append("## Finished adventures\nThe hero has finished these published adventures: "
                     + "; ".join(f["title"] for f in rec["finished_adventures"][:12] if f.get("title"))
                     + ". Never replay or retell them as new.")
    if not parts:
        return block
    parts = [p for p in parts if p]
    text = parts[0] + ("\n" + "\n".join(parts[1:]) if bridge and len(parts) > 1 else "")
    extra = {"closing": closing} if closing else {}
    if block is None:
        return {"text": text, "used": [], "state": "none", **extra}
    return {**block, "text": block["text"] + "\n\n" + text, **extra}


# --- status for the Campaign tab -----------------------------------------------------------------------------

def status_extra(adv: dict | None) -> dict:
    """The chain keys the Adventure block shows (titles and numbers only)."""
    if not adv:
        return {}
    susp = adv.get("suspended") or {}
    return {"finished_adventures": adv.get("finished_adventures") or [],
            "offer_open": bool((adv.get("offers") or {}).get("open")), "suspended": susp.get("title") or None,
            "world": (adv.get("world") or {}).get("title") or None, "ended": adv.get("ended") or None}


# --- the API ------------------------------------------------------------------------------------------------

def _campaign(campaign_id: int) -> dict:
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")
    return campaign


@router.get("/api/campaigns/{campaign_id}/adventure/offers")
def get_offers(campaign_id: int) -> dict:
    """The open "What's next?" cards, as stored (no model call)."""
    return public_offers(_campaign(campaign_id).get("adventure"))


class OffersIn(BaseModel):
    request: bool = False      # open a "What's next?" now, when none is open
    hooks: bool = True         # False: only build the cards (the hooks come in a later call, so opening never waits on the model)
    retry: bool = False        # ask again for hooks after a failed call


@router.post("/api/campaigns/{campaign_id}/adventure/offers")
async def make_offers(campaign_id: int, body: OffersIn) -> dict:
    """Open "What's next?" on request (when none is open), and write the cards' hooks if they have none yet."""
    campaign = _campaign(campaign_id)
    settings = db.get_settings()
    record = base_record(campaign)
    if not (record.get("offers") or {}).get("open"):
        if not body.request:
            return public_offers(record, settings)
        _refuse_if_busy(campaign_id)
        offers = await asyncio.to_thread(open_offers, campaign, record, "request", settings)      # reads the index
        _refuse_if_busy(campaign_id)
        record = {**record, "offers": offers, "world": _kept(campaign_world(record))}
        _save(campaign_id, record)
    offers = record["offers"]
    # (a Retry asks again but leaves the stored failure in place until the call has finished)
    if not offers.get("hooked") and body.hooks and (body.retry or not offers.get("hook_error")):
        errors: list[str] = []
        hooks = await write_hooks(campaign, offers["cards"], settings, errors)
        if _busy(campaign_id):          # a turn started while the hooks were written: the cards stay as they were
            return public_offers(record, settings)
        latest = db.get_campaign(campaign_id)
        record = base_record(latest)
        cur = record.get("offers") or {}
        if cur.get("open") and cur.get("id") == offers["id"]:
            # (still the same offer: not dismissed or rewound.) Only marked hooked when a hook was written; a failed
            # call is recorded as hook_error (the cards stay pickable, the UI offers Retry)
            if any(hooks.values()):
                cards = [{**c, "hook": hooks.get(c["id"], "")} for c in cur["cards"]]
                record = {**record, "offers": {**cur, "cards": cards, "hooked": True, "hook_error": ""}}
                _save(campaign_id, record)
            elif errors:
                record = {**record, "offers": {**cur, "hook_error": errors[0]}}
                _save(campaign_id, record)
    return public_offers(record, settings)


@router.post("/api/campaigns/{campaign_id}/adventure/offers/dismiss")
def dismiss_offers(campaign_id: int) -> dict:
    """"Not now": close the cards (the Campaign tab's What's next? opens them again)."""
    campaign = _campaign(campaign_id)
    _refuse_if_busy(campaign_id)
    record = base_record(campaign)
    if (record.get("offers") or {}).get("open"):
        _save(campaign_id, {**record, "offers": {**record["offers"], "open": False}})
    return {"open": False}


@router.post("/api/campaigns/{campaign_id}/adventure/leave")
def leave_adventure(campaign_id: int) -> dict:
    """Leave the adventure in play (recorded as left, never offered again) and open "What's next?"."""
    campaign = _campaign(campaign_id)
    _refuse_if_busy(campaign_id)
    adv = _resolved(campaign.get("adventure"))
    if not cl.following(adv):
        raise HTTPException(400, "No library adventure is in play.")
    fin = [*adv.get("finished_adventures", []), _finished_entry(campaign, adv, "left")]
    road = _to_road(adv, fin, ended=adv["title"], world=campaign_world(adv))
    settings = db.get_settings()
    road["offers"] = open_offers(campaign, {**road, "title": adv["title"]}, "left", settings)
    _save(campaign_id, road)
    return public_offers(road, settings)


def choose(campaign_id: int, card_id: str, confirm_jump: bool = False) -> dict:
    """The player picked a card: refuse a bad pick, otherwise set the new adventure (or the road) on the record,
    with a pending bridge, and add the player's choice to the story. The caller then runs a normal DM turn.
    Returns the player's message. Nothing here reads or stores book text."""
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        raise ChainError("Campaign not found.")
    adv = base_record(campaign)
    offers = adv.get("offers") or {}
    if not offers.get("open"):
        raise ChainError("There is no open \"What's next?\" to choose from.")
    card = next((c for c in offers.get("cards", []) if c["id"] == card_id), None)
    if card is None:
        raise ChainError("That isn't one of the offered ways on.")
    if card["kind"] != "road":
        allowed = lk.library_allowed()
        if not allowed:
            raise ChainError(allowed.reason)
        if card["book"] in {f.get("book") for f in adv.get("finished_adventures", [])}:
            raise ChainError("That adventure is already finished; a finished adventure is never started again.")
        if card["book"] == adv.get("book"):
            raise ChainError("That adventure is already in play.")
        if card["kind"] == "return" and not adv.get("suspended"):
            raise ChainError("There is no adventure waiting to be returned to.")
        if card["kind"] == "adventure":
            # the book may have been re-chaptered since the card was made: the chapter is the one holding its page
            fresh = _resolved({**_blank(), "book": card["book"], "chapter": card["chapter"],
                               "chapter_title": card["chapter_title"], "chapter_page": card.get("chapter_page"),
                               "start_chapter": card["chapter"], "start_page": card.get("chapter_page")})
            card = {**card, "chapter": fresh["chapter"], "chapter_title": fresh["chapter_title"]}
        try:
            cl.adventure_or_error(card["book"], card["chapter"])
        except ValueError as e:
            raise ChainError(str(e))
        if card.get("jump") and not confirm_jump:
            raise ChainError("That adventure is set in a different world (a world jump). Confirm the jump to go there.")
    finished = list(adv.get("finished_adventures", []))
    suspended = adv.get("suspended")
    leaving = adv if cl.following(adv) else None
    bridge = {"kind": card["kind"], "title": card["title"] if card["kind"] != "road" else "", "book": card["book"],
                  "chapter": card["chapter"], "chapter_title": card["chapter_title"], "jump": bool(card.get("jump"))}
    if leaving is not None:
        # a side quest, or a "What's next?" the player asked for (the adventure was never ended): the adventure in
        # play waits (a "Return to..." card later) instead of being recorded as left for good
        if not suspended and ((card["kind"] == "adventure" and card.get("side_quest")) or offers.get("why") == "request"):
            suspended = {k: leaving.get(k, "") for k in ("book", "title", "chapter", "chapter_title", "start_chapter")}
            suspended.update({k: leaving.get(k) for k in ("chapter_page", "start_page")})
        else:
            finished.append(_finished_entry(campaign, leaving, "left"))
    world = adv.get("world") if isinstance(adv.get("world"), dict) else _kept(campaign_world(adv))
    if card["kind"] == "return":
        new = {**_blank(), "book": suspended["book"], "title": suspended["title"], "chapter": suspended["chapter"],
               "chapter_title": suspended.get("chapter_title", ""), "start_chapter": suspended.get("start_chapter", suspended["chapter"]),
               "chapter_page": suspended.get("chapter_page"), "start_page": suspended.get("start_page")}
        new = _resolved(new)            # the book may have been re-chaptered while it waited
        suspended = None
        world = _kept(world_of(new["book"]))
    elif card["kind"] == "adventure":
        if suspended and not card.get("side_quest") and leaving is None:      # something else instead of going back
            finished.append({"book": suspended["book"], "title": suspended["title"], "level": hero_level(campaign),
                             "chapter": suspended["chapter"], "chapter_title": suspended.get("chapter_title", ""),
                             "outcome": "left"})
            suspended = None
        new = {**_blank(), "book": card["book"], "title": card["title"], "chapter": card["chapter"],
               "chapter_title": card["chapter_title"], "start_chapter": card["chapter"],
               "chapter_page": (pg := page_of(card["book"], card["chapter"])), "start_page": pg}
        world = _kept(world_of(card["book"]))
    else:
        new = _blank()
    record = {**new, "finished_adventures": finished, "suspended": suspended, "world": world, "offers": None,
              "bridge": bridge}
    msg = db.add_message(campaign_id, "player", "[Next] Move on to the chosen path.",
                         {"kind": "adventure_choice", "card": card_id, "card_kind": card["kind"]})
    _save(campaign_id, record, msg["id"])
    return msg
