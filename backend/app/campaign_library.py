"""Campaigns that follow a published adventure from the user's local library.

The campaign stores which adventure it follows and the current chapter as a versioned scene snapshot
(`adventures`, so Rewind and Regenerate roll the chapter back like the rest of the scene). Each DM turn
the app looks up a few passages for the current chapter, area and people (`library_lookup`, which
hard-bounds them and refuses while the model is not on this machine) and hands them to the DM in the
per-turn part of the request, never the stable prefix. The DM moves the story along with a validated
`[[chapter N]]` tag. The API only ever carries titles, chapter numbers and page numbers, never book text.
"""

from __future__ import annotations

import json
import re
from typing import AsyncIterator

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import db, generator, library_lookup as lk, maps, ollama, scene, setting_lore
from . import notebook as notebook_mod

router = APIRouter()

CHAPTER_TAG_RE = re.compile(r"\[\[\s*chapter\b\s*(.*?)\]\]", re.IGNORECASE | re.DOTALL)
TURN_PASSAGES = 4
TURN_WORDS = 220
TURN_TOKENS = 1500
START_PASSAGES = 3
MAX_OUTLINE = 40                       # chapters listed to the DM
ADVENTURE_KIND = "adventure"            # the kind the library gives books from the campaigns/ folder
_WORD = re.compile(r"[A-Za-z][A-Za-z'-]{3,}")


# --- the stored record ------------------------------------------------------------------------------

def new_record(book: dict, chapter: int, chapter_title: str) -> dict:
    """`finished_adventures` is for chaining adventures (filled when an adventure is completed)."""
    return {"book": book["path"], "title": book["title"], "chapter": chapter, "chapter_title": chapter_title,
            "finished_adventures": [], "used": [], "note": ""}


def _save(campaign_id: int, record: dict, through_message_id: int) -> None:
    db.add_snapshot("adventures", campaign_id, through_message_id, json.dumps(record))


# --- what the DM reads --------------------------------------------------------------------------------

STABLE_RULES = """\
## Library adventure: "{title}"
This campaign follows a published adventure from the player's own library. Each turn the app adds a \
"Library adventure" block to the newest message: the current chapter, and a few reference passages for the \
current chapter, area and people. Follow the adventure's plot, locations and encounters. The passages are \
reference for you alone: narrate in your own words, never read or quote them aloud, and never reveal them \
directly. Monsters and dice work as always: put creatures on the tracker with the combat tags and let the \
app roll. When the story reaches another chapter of the adventure, write [[chapter N]] (a number from the \
block's chapter list); the app checks it against the book and ignores one that doesn't exist. When the \
block has no passages, run on the campaign notes and the notebook."""


def stable_section(campaign: dict) -> tuple[str, str] | None:
    adv = campaign.get("adventure")
    if not adv:
        return None
    return ("Library adventure", STABLE_RULES.format(title=adv.get("title", "")))


def _name(entry: str) -> str:
    return re.sub(r"\s*\(.*?\)\s*", " ", entry).strip(" ,.;")


def lookup_terms(campaign: dict, history: list[dict]) -> list[str]:
    """What to look up this turn: the scene's place, the area the hero stands in, the people present and
    the notebook's NPCs the story just touched, then the significant words of the player's message."""
    terms: list[str] = []
    here = scene.parse(campaign.get("atlas") or "")["scene"]
    if here.get("location"):
        terms.append(here["location"])
        if "," in here["location"]:
            terms.append(here["location"].split(",")[0])
    layout = campaign.get("layout")
    if layout and not maps.is_empty(layout):
        hero = maps.hero(layout, campaign["character"].get("name", ""))
        area = maps.area_at(layout, hero["x"], hero["y"]) if hero else None
        if area:
            terms.append(area.get("name") or "")
            if area.get("id") and len(area["id"]) <= 4:
                terms.append(area["id"])
    for p in here.get("present") or []:
        n = _name(p)
        if n[:1].isupper():
            terms.append(n)
    latest = next((m["content"] for m in reversed(history) if m["role"] == "player"), "")
    recent = " ".join(m["content"] for m in history[-4:] if m["role"] in ("player", "dm")).lower()
    for npc in notebook_mod.parse(campaign.get("notebook") or "").get("minds", {}):
        if npc and npc.lower() in recent:
            terms.append(npc)
    words = [w for w in _WORD.findall(re.sub(r"\[[^\]]*\]", " ", latest)) if w.lower() not in _CHAT_WORDS]
    terms += list(dict.fromkeys(w for w in words))[:6]
    return [t for t in terms if t.strip()]


_CHAT_WORDS = {"what", "with", "that", "this", "then", "they", "them", "there", "have", "from", "your", "about",
               "would", "could", "should", "look", "walk", "move", "talk", "tell", "ask", "want", "head", "going",
               "check", "open", "take", "make", "does", "into", "over", "back", "away", "next", "while"}


def _outline_line(outline: list[dict]) -> str:
    return "; ".join(f"{c['chapter']} {c['title'][:60]}" for c in outline[:MAX_OUTLINE])


def _levels(lo, hi) -> str:
    if lo is None:
        return ""
    return f"level {lo}" if hi in (None, lo) else f"levels {lo}-{hi}"


def _chapter_levels(info: dict, chapter: int) -> tuple:
    """A chapter's own level range, else the book's (many chapters state none), else (None, None)."""
    ch = next((c for c in info.get("chapters", []) if c["chapter"] == chapter), None)
    if ch and ch.get("level_min") is not None:
        return ch["level_min"], ch["level_max"]
    return info.get("level_min"), info.get("level_max")


def turn_block(campaign: dict, history: list[dict], settings: dict | None = None) -> dict | None:
    """The per-turn library block: the adventure's passages (if any) plus setting-book lore for the places in
    play (`setting_lore`, a "lore" key of titles and pages; works for campaigns with no adventure too)."""
    return setting_lore.add_to(_adventure_block(campaign, history, settings), campaign, history, settings)


def _adventure_block(campaign: dict, history: list[dict], settings: dict | None = None) -> dict | None:
    """The adventure block for this turn: {"text", "used": [{chapter, title, page}], "state"} or None when the
    campaign follows no adventure. state: 'ok', 'off' (library lookup is not allowed) or 'missing' (book gone)."""
    adv = campaign.get("adventure")
    if not adv:
        return None
    head = f'## Library adventure: "{adv["title"]}" (current for this turn)\n'
    allowed = lk.library_allowed(settings)
    if not allowed:
        return {"text": head + f"No passages this turn. {allowed.reason}\nRun on the campaign notes and the notebook.",
                "used": [], "state": "off"}
    outline = lk.chapter_outline(adv["book"])
    if not outline:
        return {"text": head + "No passages this turn: the adventure's book is no longer in the library index.\n"
                              "Run on the campaign notes and the notebook.", "used": [], "state": "missing"}
    chapter = int(adv.get("chapter") or 1)
    cur = next((c for c in outline if c["chapter"] == chapter), outline[0])
    info = lk.level_info(adv["book"]) or {}
    lv = _levels(*_chapter_levels(info, cur["chapter"]))
    passages = [p for p in lk.find_passages(adv["book"], lookup_terms(campaign, history), chapter=cur["chapter"],
                                            max_passages=TURN_PASSAGES, max_words=TURN_WORDS,
                                            max_tokens=TURN_TOKENS, settings=settings) if p["scope"] == "chapter"]
    if not passages:
        passages = lk.chapter_start(adv["book"], cur["chapter"], max_passages=2, max_words=TURN_WORDS,
                                    max_tokens=TURN_TOKENS, settings=settings)
    lines = [head + f'Now in chapter {cur["chapter"]} of {len(outline)}: "{cur["title"]}"' + (f" ({lv})" if lv else ""),
             "Chapters: " + _outline_line(outline) + ". Move on with [[chapter N]] when the story gets there."]
    if passages:
        lines.append("Reference passages for this chapter's current place and people (for you alone: follow "
                     "their plot, locations and encounters, narrate in your own words, never read them out):")
        lines += [f"[page {p['page']}] {p['text']}" for p in passages]
    else:
        lines.append("No passage matched this turn: run on the campaign notes and the notebook.")
    used = [{"chapter": p["chapter"], "title": p["chapter_title"], "page": p["page"]} for p in passages]
    return {"text": "\n".join(lines), "used": used, "state": "ok"}


def record_used(campaign: dict, block: dict | None, through_message_id: int) -> None:
    """Remember which sections the DM was given for this turn (titles and pages only), for the Campaign tab."""
    adv = campaign.get("adventure")
    if not adv or block is None or adv.get("used") == block["used"] and adv.get("state") == block["state"]:
        return
    _save(campaign["id"], {**adv, "used": block["used"], "state": block["state"]}, through_message_id)


# --- chapter progress ----------------------------------------------------------------------------------

def apply_chapter_tags(campaign_id: int, text: str, message_id: int) -> list[dict]:
    """Apply the DM's [[chapter N]] tags, each checked against the book's outline. A chapter that doesn't
    exist changes nothing and comes back as a note the DM reads next turn. Returns the notes (and stores them on
    the message); the new chapter is a snapshot against that message, so Rewind and Regenerate undo it."""
    tags = [" ".join(m.group(1).split()) for m in CHAPTER_TAG_RE.finditer(text or "")]
    campaign = db.get_campaign(campaign_id)
    adv = campaign.get("adventure") if campaign else None
    if not tags or not adv:
        return []
    outline = lk.chapter_outline(adv["book"])
    notes: list[dict] = []
    record = adv
    for arg in tags:
        if not outline:
            notes.append({"text": f"Ignored [[chapter {arg}]]: the adventure's book is no longer in the index.",
                          "ok": False, "tell": "The app ignored [[chapter]]: the adventure's book is no longer in "
                                               "the library index. Run on the campaign notes."})
            break
        want = int(arg) if arg.isdigit() else next(
            (c["chapter"] for c in outline if c["title"].lower() == arg.lower()), None)
        target = next((c for c in outline if c["chapter"] == want), None)
        if target is None:
            span = f"1 to {len(outline)}"
            notes.append({"text": f"Ignored [[chapter {arg}]]: the adventure has chapters {span}.", "ok": False,
                          "tell": f"The app ignored [[chapter {arg}]]: the adventure has chapters {span}. "
                                  f"The story stays in chapter {record['chapter']}."})
            record = {**record, "note": notes[-1]["text"]}
        elif target["chapter"] != record["chapter"]:
            record = {**record, "chapter": target["chapter"], "chapter_title": target["title"], "used": [],
                      "note": ""}
            notes.append({"text": f"The adventure moves to chapter {target['chapter']}: {target['title']}.",
                          "ok": True})
    if record is not adv:
        _save(campaign_id, record, message_id)
    msg = db.get_message(message_id)
    if notes and msg is not None:
        db.update_message_data(message_id, {**msg["data"], "adventure_notes": notes})
    return notes


# --- starting a campaign from an adventure ---------------------------------------------------------------

DESIGNER = """\
You are a veteran D&D 5th Edition adventure designer adapting a published adventure from the player's own \
library for ONE level {level} hero (a solo game). The reference passages below open chapter {chapter}, \
"{chapter_title}", of "{title}", and the player starts the campaign there. Keep the adventure's own places, \
people, plot and encounters (use its names), but write everything in your own words: never copy sentences \
from the passages. Scale the encounters for a solo hero.

Fill in these fields:""" + generator.DESIGNER.split("Fill in these fields:", 1)[1].replace(
    "an evocative campaign title.", "a campaign title (the adventure's own title is fine).").replace(
    "opening: 3 to 5 sentences directing the DM's first scene: where the hero is, the hook, and a situation",
    "opening: 3 to 5 sentences directing the DM's first scene, following the start of chapter {chapter} as the "
    "passages describe it: where the hero is, the hook, and a situation")


def _catch_up(outline: list[dict], chapter: int, title: str) -> str:
    earlier = [c["title"] for c in outline if c["chapter"] < chapter]
    return (f"Catch-up note (edit freely): the hero joins \"{title}\" at chapter {chapter}. The earlier chapters "
            f"({'; '.join(earlier)}) are already behind the hero; assume they went the way that suits the story so far "
            "and don't replay them.")


def adventure_or_error(path: str, chapter: int) -> tuple[dict, list[dict], dict]:
    """(book, outline, chapter entry) of an indexed adventure, or ValueError with the reason."""
    book = next((b for b in lk.books(ADVENTURE_KIND) if b["path"] == path), None)
    if book is None:
        raise ValueError("That adventure isn't in your library index (any more). Index the library in Settings.")
    outline = lk.chapter_outline(path)
    target = next((c for c in outline if c["chapter"] == chapter), None)
    if target is None:
        raise ValueError("That chapter isn't in the adventure.")
    return book, outline, target


async def generate(path: str, chapter: int, level: int, name: str | None) -> AsyncIterator[dict]:
    """Stream progress, then {"type": "campaign"}: the world, plot, NPCs and opening written from the
    chosen chapter's first pages."""
    book, outline, target = adventure_or_error(path, chapter)
    settings = db.get_settings()
    allowed = lk.library_allowed(settings)
    if not allowed:
        raise ollama.OllamaError(allowed.reason)
    passages = lk.chapter_start(path, chapter, max_passages=START_PASSAGES, settings=settings)
    if not passages:
        raise ollama.OllamaError("The library has no text for that chapter.")
    system = DESIGNER.format(level=level, chapter=chapter, chapter_title=target["title"], title=book["title"],
                             bestiary=generator._bestiary())
    user = (f'Adventure: "{book["title"]}". Chapter {chapter}: "{target["title"]}".\n'
            + "\n\n".join(f"[page {p['page']}] {p['text']}" for p in passages))
    extra = {"template_id": "library", "adventure": new_record(book, chapter, target["title"])}
    if chapter > 1:
        extra["journal"] = _catch_up(outline, chapter, book["title"])
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    async for event in generator.generate("", level, name, messages=messages, extra=extra):
        yield event


# --- the API ----------------------------------------------------------------------------------------------

@router.get("/api/library/adventures")
def adventures() -> dict:
    """The indexed adventures with their chapters and level ranges (no text), for the New campaign dialog."""
    allowed = lk.library_allowed()
    out = []
    for b in lk.books(ADVENTURE_KIND):
        info = lk.level_info(b["path"]) or {}
        outline = {c["chapter"]: c for c in lk.chapter_outline(b["path"])}
        out.append({**b, "chapters": [
            {**c, "level_min": _chapter_levels(info, c["chapter"])[0], "level_max": _chapter_levels(info, c["chapter"])[1],
             "start_page": outline.get(c["chapter"], {}).get("start_page"),
             "end_page": outline.get(c["chapter"], {}).get("end_page")} for c in info.get("chapters", [])]})
    return {"adventures": out, "lookup_allowed": bool(allowed), "reason": allowed.reason}


class FromLibraryIn(BaseModel):
    book: str = Field(min_length=1, max_length=1000)
    chapter: int = Field(1, ge=1, le=500)
    level: int = Field(1, ge=1, le=20)
    name: str | None = Field(None, max_length=200)


@router.post("/api/campaigns/from-library")
def from_library(body: FromLibraryIn) -> StreamingResponse:
    """Design a campaign from one chapter of a library adventure. Streams progress, then the campaign."""
    try:
        adventure_or_error(body.book, body.chapter)
    except ValueError as e:
        raise HTTPException(400, str(e))
    allowed = lk.library_allowed()
    if not allowed:
        raise HTTPException(400, allowed.reason)

    async def stream() -> AsyncIterator[str]:
        try:
            async for event in generate(body.book, body.chapter, body.level, body.name):
                yield json.dumps(event) + "\n"
        except ollama.OllamaError as e:
            yield json.dumps({"type": "error", "error": str(e)}) + "\n"
        yield json.dumps({"type": "done"}) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@router.get("/api/campaigns/{campaign_id}/adventure")
def adventure_status(campaign_id: int) -> dict:
    """The Campaign tab's Adventure block: titles, chapter numbers and page numbers only."""
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")
    adv = campaign.get("adventure")
    lore = (turn_block(campaign, db.list_messages(campaign_id)) or {}).get("lore") or []
    if not adv:
        return {"active": False, **({"lore": lore} if lore else {})}
    outline = lk.chapter_outline(adv["book"])
    info = lk.level_info(adv["book"]) or {}
    lo, hi = _chapter_levels(info, adv["chapter"])
    allowed = lk.library_allowed()
    return {"active": True, "title": adv["title"], "chapter": adv["chapter"], "chapter_title": adv["chapter_title"],
            "chapters": len(outline), "available": bool(outline),
            "level_min": lo, "level_max": hi,
            "used": adv.get("used") or [], "note": adv.get("note") or "", "lookup_allowed": bool(allowed),
            "reason": allowed.reason, "finished_adventures": adv.get("finished_adventures") or [], "lore": lore}
