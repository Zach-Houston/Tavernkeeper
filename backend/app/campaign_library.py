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
import logging
import re
import sqlite3
from typing import AsyncIterator

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import content, db, generator, library_lookup as lk, maps, ollama, scene, setting_lore
from . import notebook as notebook_mod
from .state import CHAPTER_TAG_RE

log = logging.getLogger(__name__)
router = APIRouter()

_CHAPTER_ARG_RE = re.compile(r"#?(\d{1,6})\b", re.ASCII)      # "3", "#3", "3: The Mill" (ASCII digits only)
TURN_PASSAGES = 4
TURN_WORDS = 220
TURN_TOKENS = 1500
START_PASSAGES = 3
MAX_OUTLINE = 40                       # chapters listed to the DM
ADVENTURE_KIND = "adventure"            # the kind the library gives books from the campaigns/ folder
_WORD = re.compile(r"[A-Za-z][A-Za-z'-]{3,}")


# --- the stored record ------------------------------------------------------------------------------

def new_record(book: dict, chapter: int, chapter_title: str, page: int | None = None) -> dict:
    """`start_chapter` is where the story began (the chapters before it are told to the DM as already dealt with).
    `finished_adventures` is for chaining adventures (filled when an adventure is completed)."""
    return {"book": book["path"], "title": book["title"], "chapter": chapter, "chapter_title": chapter_title,
            "start_chapter": chapter, "chapter_page": page, "start_page": page,
            "finished_adventures": [], "used": [], "note": ""}


def resolve(adv: dict | None) -> dict | None:
    """The record with its chapter numbers brought up to date when the book was re-chaptered since they were
    stored: the chapter (and the one the story began in) is the one that now contains the page it started on.
    A record from before pages were kept is matched by its title instead. Nothing changes otherwise."""
    if not following(adv):       # nothing, or "the road" (no book: an empty name would match any book)
        return adv
    outline = lk.chapter_outline(adv["book"])
    if not outline:
        return adv
    out = dict(adv)
    for key, page_key, title_key in (("chapter", "chapter_page", "chapter_title"), ("start_chapter", "start_page", None)):
        num, page = adv.get(key), adv.get(page_key)
        if page is None and out.get(page_key) is not None:      # already remapped along with the chapter
            continue
        cur = next((c for c in outline if c["chapter"] == num), None)
        title = adv.get(title_key) if title_key else None
        if page is not None:
            if cur is not None and cur.get("start_page", 0) == page:
                continue
            new = next((c for c in outline if c["start_page"] <= page <= c["end_page"]), None)
            if new is None:      # a page no chapter covers: the nearest chapter at or below it (else the first)
                new = max((c for c in outline if c["start_page"] <= page), key=lambda c: c["start_page"],
                          default=outline[0])
        elif cur is not None and (title is None or cur["title"] == title):
            new = cur                                     # up to date: remember its page for next time
        else:
            new = next((c for c in outline if c["title"] == title), None) if title else None
        if new is None:
            continue
        out[key] = new["chapter"]
        out[page_key] = new["start_page"] if page is None else page
        if title_key:
            out[title_key] = new["title"]
            if page is None and num is not None and new["chapter"] != num:
                # a record from before pages were kept: its start chapter moves with the chapter it was found by
                # (the story began there, or the same number of chapters before it), kept inside the outline
                start = adv.get("start_chapter")
                if isinstance(start, int):
                    nums = [c["chapter"] for c in outline]
                    out["start_chapter"] = min(max(nums[0], start + new["chapter"] - num), nums[-1])                         if start != num else new["chapter"]
                    out["start_page"] = next(c["start_page"] for c in outline if c["chapter"] == out["start_chapter"])
    return out


def _save(campaign_id: int, record: dict, through_message_id: int) -> None:
    db.add_snapshot("adventures", campaign_id, through_message_id, json.dumps(record))


def following(adv: dict | None) -> bool:
    """True while a library adventure is in play. A record with no book is "the road" (see adventure_chain):
    the chain's history is kept, but no adventure is followed."""
    return bool(adv and adv.get("book"))


# --- what the DM reads --------------------------------------------------------------------------------

STABLE_RULES = """\
This campaign follows a published adventure from the player's own library. Each turn the app adds a \
"Library adventure" block to the newest message: the current chapter, and a few reference passages for the \
current chapter, area and people. Follow the adventure's plot, locations and encounters. The passages are \
reference for you alone: narrate in your own words, never read or quote them aloud, and never reveal them \
directly. Monsters and dice work as always: put creatures on the tracker with the combat tags and let the \
app roll. When the story reaches another chapter of the adventure, write [[chapter N]] where N is the number \
in square brackets in the block's chapter list (it can differ from the number in a chapter's own title); the app \
checks it against the book and ignores one that doesn't exist. When the block has no passages, run on the \
campaign notes and the notebook. When the adventure's last chapter has been played to its true end, write [[adventure end]] on its own: the app then closes the adventure and offers the player ways on. Write it only in that last chapter, never in the same reply as a [[chapter N]], and never to leave an adventure early."""


def stable_section(campaign: dict) -> tuple[str, str] | None:
    adv = campaign.get("adventure")
    if not following(adv):
        return None
    # The book's title is book text: it goes into the stable prompt only while library lookup is allowed.
    heading = f'## Library adventure: "{adv.get("title", "")}"' if lk.library_allowed() else "## Library adventure"
    return ("Library adventure", heading + "\n" + STABLE_RULES)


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


def _content(outline: list[dict]) -> list[dict]:
    """The real chapters of an outline (front and back matter left out)."""
    return [c for c in outline if not c.get("matter")]


def _outline_line(outline: list[dict]) -> str:
    """Each real chapter as `[number] title`: the bracketed number is what [[chapter N]] takes."""
    return "; ".join(f"[{c['chapter']}] {c['title'][:60]}" for c in _content(outline)[:MAX_OUTLINE])


def _span(outline: list[dict]) -> str:
    nums = [c["chapter"] for c in _content(outline)]
    return f"{nums[0]} to {nums[-1]}" if len(nums) > 1 else str(nums[0]) if nums else "none"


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


def _chapter_source(info: dict, chapter: int) -> str | None:
    """Where `_chapter_levels` got the chapter's levels: 'stated', 'estimated' (spread over the adventure's
    range, or the range the adventure's monsters gave: its chapter has none of its own), 'book' (the adventure's
    own stated range) or None."""
    ch = next((c for c in info.get("chapters", []) if c["chapter"] == chapter), None)
    if ch and ch.get("level_min") is not None:
        return ch.get("level_src") or "stated"
    if info.get("level_min") is None:
        return None
    return "estimated" if info.get("level_src") == "monsters" else "book"


def turn_block(campaign: dict, history: list[dict], settings: dict | None = None) -> dict | None:
    """The per-turn library block: the adventure's passages (if any) plus setting-book lore for the places in
    play (`setting_lore`, a "lore" key of titles and pages; works for campaigns with no adventure too)."""
    block = chain.extend_block(_adventure_block(campaign, history, settings), campaign, history, settings)
    return setting_lore.add_to(block, campaign, history, settings)


def _adventure_block(campaign: dict, history: list[dict], settings: dict | None = None) -> dict | None:
    """The adventure block for this turn: {"text", "used": [{chapter, title, page}], "state"} or None when the
    campaign follows no adventure. state: 'ok', 'off' (library lookup is not allowed) or 'missing' (book gone)."""
    adv = campaign.get("adventure")
    if not following(adv):
        return None
    try:
        adv = resolve(adv)
    except sqlite3.Error:
        pass
    head = f'## Library adventure: "{adv["title"]}" (current for this turn)\n'
    allowed = lk.library_allowed(settings)
    if not allowed:      # the book's title is book text: not in a request that may leave this machine
        head = "## Library adventure (current for this turn)\n"
        return {"text": head + f"No passages this turn. {allowed.reason}\nRun on the campaign notes and the notebook.",
                "used": [], "state": "off"}
    try:
        return _turn_block(campaign, history, adv, head, settings)
    except sqlite3.Error:        # the index is busy (it is being rebuilt): no passages this turn, the turn goes on
        log.warning("Library index unavailable for this turn", exc_info=True)
        return {"text": head + "No passages this turn: the library index is busy.\n"
                              "Run on the campaign notes and the notebook.", "used": adv.get("used") or [],
                "state": adv.get("state") or "ok"}


_NAME_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_NAME_SKIP = set("""
armor class hit points speed challenge rating damage melee ranged weapon attack actions action reactions reaction
skills senses languages perception passive saving throws strength dexterity constitution intelligence wisdom charisma
proficiency bonus initiative advantage disadvantage turn round range reach target hit
chapter part page area room appendix table sidebar map figure introduction contents summary background hook
encounter treasure monster creature trap development tactics feature
dungeon master dungeons dragons player players character characters dm gm pc pcs npc npcs
january february march april june july august september october november december
monday tuesday wednesday thursday friday saturday sunday
""".split())


_OPENERS = set("""
that with this they then there when where what while after before once each some many most other from into upon over
under here such both only even also still however though because since until their these those were have been will
would could should about every never always often sometimes within without between around through during against along
across behind beyond inside outside again another anyone several suddenly finally meanwhile inside beyond below above nearby later soon perhaps although unless whenever wherever
lastly firstly secondly eventually instead otherwise afterward afterwards therefore thus hence moreover furthermore nearly anyway besides slowly quickly quietly carefully eventually normally usually anything everyone nothing someone something should must
if the and but for not you your she her him his its our yet nor than whom whose which whether either neither
""".split())


def passage_names(text: str, limit: int = 8, mid_only: bool = False) -> list[str]:
    """The proper names a passage uses, most frequent first: capitalised words of four letters or more (a sentence's
    first word only when it is not an ordinary one), never appear in lower case in the text, and are not a
    stat-block or heading word.
    `mid_only` keeps only words seen capitalised inside a sentence (a word that only ever opens a sentence may be an
    ordinary word).
    Generic: read from whatever text the DM was given this turn, nothing is stored."""
    text = re.sub(r"\[[^\]]*\]", " ", text or "")
    lower: set[str] = set()
    caps: dict[str, int] = {}
    mid: set[str] = set()
    for m in _NAME_TOKEN.finditer(text):
        w = re.sub(r"['’]s$", "", m.group().strip("'’-"))
        if w.islower():
            lower.add(w)
        elif len(w) >= 4 and w[0].isupper() and w[1:].islower():
            before = text[:m.start()].rstrip()
            opener = not before or before[-1] in ".!?:;\"“”•*|#"
            if not opener:
                mid.add(w)
            if not opener or w.lower() not in _OPENERS:       # a sentence opener counts unless it is an ordinary word
                caps[w] = caps.get(w, 0) + 1
    names = [w for w in caps if (not mid_only or w in mid) and w not in lower and w.lower() not in _NAME_SKIP and w.lower().rstrip("s") not in _NAME_SKIP]
    return sorted(names, key=lambda w: (-caps[w], w))[:limit]


CLOSING_PAGES = 3         # passages this close to a chapter's last page mean the chapter is nearly played out


def names_chapter(title: str, message: str) -> bool:
    """Does the player's message name this chapter by its title? Every significant word of the title (four letters
    or more, no stat-block or ordinary word), or all but one for a title of four or more such words, occurs in the
    message as a whole word. A title with no significant word never matches."""
    words = [w.lower() for w in _NAME_TOKEN.findall(re.sub(r"^\s*(?:chapter|part|section|area)?\s*[\dIVXLC]+\s*[.:)\-–—]\s*", "", title or "", flags=re.I))
             if len(w) >= 4 and w.lower() not in _NAME_SKIP and w.lower() not in _OPENERS]
    if not words:
        return False
    if len(set(words)) < 2:      # one word is often an ordinary word: only when the player names it as a title
        phrase = re.sub(r"^\s*(?:chapter|part|section|area)?\s*[\dIVXLC]+\s*[.:)\-–—]\s*", "", title or "", flags=re.I).strip()
        m = re.search(r"(?<![A-Za-z])" + re.escape(phrase) + r"(?![A-Za-z])", message or "", re.I) if phrase else None
        if not m:
            return False
        return m.group()[:1].isupper() or bool(re.search(r"\bchapter\b", message or "", re.I))
    have = {w.lower() for w in _NAME_TOKEN.findall(message or "")}
    missing = sum(1 for w in set(words) if w not in have)
    return missing <= (1 if len(set(words)) >= 4 else 0)


def _move_cue(nxt: dict, cur: dict, passages: list[dict], latest: str = "") -> str:
    """The chapter-move cue: the next chapter's number (the one [[chapter N]] takes) and when to write it."""
    n = nxt["chapter"]
    cue = (f'Next chapter: [{n}] "{nxt["title"][:60]}". Decide before you write: does this turn bring the hero into '
           f'it (they reach a place that belongs to it, this chapter\'s business is done, or the player says they go '
           f'on to it)? If yes, the first line of your reply is [[chapter {n}]] on its own, then narrate from the new '
           f'chapter. If not, write no chapter tag. The app moves the chapter only when it reads this tag; without '
           f'it you keep getting this chapter\'s passages.')
    if (passages and cur["end_page"] - cur.get("start_page", 0) > CLOSING_PAGES
            and max(p["page"] for p in passages) > cur.get("start_page", 0)
            and max(p["page"] for p in passages) >= cur["end_page"] - CLOSING_PAGES):
        cue += " The passages above come from this chapter's closing pages: it is nearly played out."
    if names_chapter(nxt["title"], latest):
        cue += (f' The player\'s message names this chapter: the story goes there now, so begin your reply with '
                f'[[chapter {n}]].')
    return cue


def next_chapter(content: list[dict], cur: dict) -> dict | None:
    """The chapter after `cur`: the smallest chapter number above it, whatever order the outline lists them in."""
    return min((c for c in content if c["chapter"] > cur["chapter"]), key=lambda c: c["chapter"], default=None)


def _turn_block(campaign: dict, history: list[dict], adv: dict, head: str, settings: dict | None) -> dict:
    outline = lk.chapter_outline(adv["book"])
    if not outline:
        return {"text": head + "No passages this turn: the adventure's book is no longer in the library index.\n"
                              "Run on the campaign notes and the notebook.", "used": [], "state": "missing"}
    chapter = int(adv.get("chapter") or 1)
    content = _content(outline) or outline
    cur = next((c for c in content if c["chapter"] == chapter), content[0])
    info = lk.level_info(adv["book"]) or {}
    lv = _levels(*_chapter_levels(info, cur["chapter"]))
    passages = [p for p in lk.find_passages(adv["book"], lookup_terms(campaign, history), chapter=cur["chapter"],
                                            max_passages=TURN_PASSAGES, max_words=TURN_WORDS,
                                            max_tokens=TURN_TOKENS, settings=settings) if p["scope"] == "chapter"]
    if not passages:
        passages = lk.chapter_start(adv["book"], cur["chapter"], max_passages=2, max_words=TURN_WORDS,
                                    max_tokens=TURN_TOKENS, settings=settings)
    lines = [head + f'Now in [{cur["chapter"]}] "{cur["title"]}" (chapter {content.index(cur) + 1} of {len(content)})'
             + (f" ({lv})" if lv else ""),
             chain.level_note(info, cur["chapter"], chain.hero_level(campaign)),
             "Chapters (write the number in brackets in [[chapter N]]; it can differ from the number in a chapter's "
             "own title): " + _outline_line(outline) + ". Move on with [[chapter N]] when the story gets there."]
    nxt = next_chapter(content, cur)
    if cur is content[-1]:
        lines.append("This is the adventure's last chapter: when the adventure is truly over, write [[adventure end]] "
                     "(on a later turn than any [[chapter N]]).")
    start = int(adv.get("start_chapter") or 0)
    earlier = [c for c in content if c["chapter"] < start]
    if earlier:     # book text, so it is here (guarded, this turn only) and not in the campaign's pinned notes
        lines.append("The story began partway in; these chapters are treated as already dealt with: "
                     + "; ".join(c["title"][:60] for c in earlier[:MAX_OUTLINE]) + ".")
    if passages:
        lines.append("Reference passages for this chapter's current place and people (for you alone: follow "
                     "their plot, locations and encounters, narrate in your own words, never read them out):")
        lines += [f"[page {p['page']}] {p['text']}" for p in passages]
        if names := passage_names("\n".join(p["text"] for p in passages)):
            lines.append("Names these passages use: " + ", ".join(names) + ". Use the adventure's own names for the "
                         "places and people you bring into the scene (at least one of them), not invented stand-ins.")
    else:
        lines.append("No passage matched this turn: run on the campaign notes and the notebook.")
    if nxt is not None:      # last, so it is the freshest thing the DM reads
        latest = next((m["content"] for m in reversed(history) if m["role"] == "player"), "")
        lines.append(_move_cue(nxt, cur, passages, latest))
    used = [{"chapter": p["chapter"], "title": p["chapter_title"], "page": p["page"]} for p in passages]
    # `passages` is only the reference passages (what setting lore checks, so a place named in a chapter title
    # of the outline is not taken as "already covered")
    return {"text": "\n".join(lines), "used": used, "state": "ok",
            "passages": "\n".join(p["text"] for p in passages)}


def record_used(campaign: dict, block: dict | None, through_message_id: int) -> None:
    """Remember which sections the DM was given for this turn (titles and pages only), for the Campaign tab:
    the adventure's passages on the adventure record, the setting lore on the newest message."""
    _record_lore(campaign, block, through_message_id)
    adv = campaign.get("adventure")
    if following(adv):
        try:
            adv = resolve(adv)
        except sqlite3.Error:
            pass
    if not following(adv) or block is None or (adv.get("used") == block["used"] and adv.get("state") == block["state"]
                                    and not adv.get("note")):
        return
    # the invalid-chapter note was shown for a turn already: it is cleared once this turn is built
    _save(campaign["id"], {**adv, "used": block["used"], "state": block["state"], "note": ""}, through_message_id)


def _record_lore(campaign: dict, block: dict | None, message_id: int) -> None:
    """The setting lore of this turn (book initials, section title, page: never text) goes on the message the
    request was built for, so the Campaign tab shows what the DM really got, and Rewind drops it with the message."""
    if not message_id:
        return
    lore = (block or {}).get("lore") or []
    msg = db.get_message(message_id)
    if msg is not None and (lore or "lore" in msg["data"]) and msg["data"].get("lore") != lore:
        db.update_message_data(message_id, {**msg["data"], "lore": lore})


def recorded_lore(campaign_id: int) -> list[dict]:
    """The lore the DM got for the latest request (what `record_used` stored on the newest player or dice
    message), [] when there was none."""
    for m in reversed(db.list_messages(campaign_id)):
        if m["role"] != "dm":
            return m["data"].get("lore") or []
    return []


# --- chapter progress ----------------------------------------------------------------------------------

def apply_chapter_tags(campaign_id: int, text: str, message_id: int) -> list[dict]:
    """Apply the DM's [[chapter N]] tags, each checked against the book's outline. A chapter that doesn't
    exist changes nothing and comes back as a note the DM reads next turn. Returns the notes (and stores them on
    the message); the new chapter is a snapshot against that message, so Rewind and Regenerate undo it."""
    tags = [" ".join(m.group(1).split()) for m in CHAPTER_TAG_RE.finditer(text or "")]
    campaign = db.get_campaign(campaign_id)
    adv = resolve(campaign.get("adventure")) if campaign else None
    if not tags or not following(adv):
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
        if m := _CHAPTER_ARG_RE.match(arg):
            want = int(m.group(1))
        else:
            want = next((c["chapter"] for c in outline if c["title"].lower() == arg.lower()), None)
        target = next((c for c in outline if c["chapter"] == want), None)
        if target is None or target.get("matter"):      # missing, or a cover, credits, index...: not a chapter
            span = _span(outline)
            notes.append({"text": f"Ignored [[chapter {arg}]]: the adventure has chapters {span}.", "ok": False,
                          "tell": f"The app ignored [[chapter {arg}]]: the adventure has chapters {span}. "
                                  f"The story stays in chapter {record['chapter']}."})
            record = {**record, "note": notes[-1]["text"]}
        elif target["chapter"] != record["chapter"]:
            record = {**record, "chapter": target["chapter"], "chapter_title": target["title"],
                      "chapter_page": target["start_page"], "used": [], "note": ""}
            notes.append({"text": f"The adventure moves to chapter {target['chapter']}: {target['title']}.",
                          "ok": True, "moved": True})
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


def _catch_up(chapter: int) -> str:
    """Pinned notes go into the stable prompt, so no book text here (the earlier chapters' titles reach the
    DM in the guarded per-turn block instead)."""
    return (f"Catch-up note (edit freely): the story starts at chapter {chapter}; earlier chapters are treated as "
            "already dealt with. Recap them if the player asks.")


def adventure_or_error(path: str, chapter: int | None = None, level: int | None = None) -> tuple[dict, list[dict], dict]:
    """(book, outline, chapter entry) of an indexed adventure, or ValueError with the reason. No `chapter`
    means where a story starts: the first real chapter (not the cover, credits or contents), or a checked outline's
    start (an anthology's: the chapter that fits `level`)."""
    book = next((b for b in lk.books(ADVENTURE_KIND) if b["path"] == path), None)
    if book is None:
        raise ValueError("That adventure isn't in your library index (any more). Index the library in Settings.")
    outline = lk.chapter_outline(path)
    if chapter is None:
        chapter = lk.first_content(outline, level)
    target = next((c for c in outline if c["chapter"] == chapter), None)
    if target is None:
        raise ValueError("That chapter isn't in the adventure.")
    return book, outline, target


async def generate(path: str, chapter: int | None, level: int, name: str | None,
                   character=None) -> AsyncIterator[dict]:
    """Stream progress, then {"type": "campaign"}: the world, plot, NPCs and opening written from the
    chosen chapter's first pages."""
    try:
        book, outline, target = adventure_or_error(path, chapter, level)
    except ValueError as e:      # the book left the index between the endpoint's check and this stream
        raise ollama.OllamaError(str(e)) from e
    chapter = target["chapter"]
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
    extra = {"template_id": "library", "adventure": new_record(book, chapter, target["title"], target["start_page"])}
    if chapter > (lk.first_content(outline, level) or 1):
        extra["journal"] = _catch_up(chapter)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    async for event in generator.generate("", level, name, messages=messages, extra=extra,
                                             settings=settings, character=character):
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
             "level_src": _chapter_source(info, c["chapter"]),
             "start_page": outline.get(c["chapter"], {}).get("start_page"),
             "end_page": outline.get(c["chapter"], {}).get("end_page"),
             "matter": outline.get(c["chapter"], {}).get("matter")} for c in info.get("chapters", [])],
            "first_chapter": lk.first_content(list(outline.values()))})
    return {"adventures": out, "lookup_allowed": bool(allowed), "reason": allowed.reason}


class FromLibraryIn(BaseModel):
    book: str = Field(min_length=1, max_length=1000)
    chapter: int | None = Field(None, ge=1, le=500)       # None: the first real chapter
    level: int = Field(1, ge=1, le=20)
    name: str | None = Field(None, max_length=200)
    character: dict | None = None


@router.post("/api/campaigns/from-library")
def from_library(body: FromLibraryIn) -> StreamingResponse:
    """Design a campaign from one chapter of a library adventure. Streams progress, then the campaign."""
    try:
        hero = content.parse_hero(body.character)
        level = hero.level if hero else body.level
        adventure_or_error(body.book, body.chapter, level)
    except ValueError as e:
        raise HTTPException(400, str(e))
    allowed = lk.library_allowed()
    if not allowed:
        raise HTTPException(400, allowed.reason)

    chapter = body.chapter
    if chapter is None and level > 1:     # no chapter named: a hero above the first chapter's levels joins where they fit
        entry = chain.entry_chapter(body.book, level)
        chapter = entry["chapter"] if entry else None

    async def stream() -> AsyncIterator[str]:
        try:
            async for event in generate(body.book, chapter, level, body.name, hero):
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
    adv = resolve(campaign.get("adventure"))
    lore = recorded_lore(campaign_id)       # what the DM got for the latest request: never recomputed here
    if not following(adv):
        return {"active": False, **chain.status_extra(adv), **({"lore": lore} if lore else {})}
    outline = lk.chapter_outline(adv["book"])
    info = lk.level_info(adv["book"]) or {}
    lo, hi = _chapter_levels(info, adv["chapter"])
    allowed = lk.library_allowed()
    return {"active": True, "title": adv["title"], "chapter": adv["chapter"], "chapter_title": adv["chapter_title"],
            "chapters": len(_content(outline)), "available": bool(outline),
            "level_min": lo, "level_max": hi, "level_est": _chapter_source(info, adv["chapter"]) == "estimated",
            "used": adv.get("used") or [], "note": adv.get("note") or "", "lookup_allowed": bool(allowed),
            "reason": allowed.reason, "finished_adventures": adv.get("finished_adventures") or [], "lore": lore,
            **chain.status_extra(adv)}


from . import adventure_chain as chain  # noqa: E402  (circular by design: the chain calls back into this module)
