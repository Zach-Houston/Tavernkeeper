"""FastAPI app: campaigns, messages, settings, and the streaming DM turn endpoint."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import adventure_chain, builder, campaign_library, consistency, content, db, embed, engine, generator, guidebook, levelup, library, maps, memory, notebook, ollama, prompts, rolls, rules
from .character import XP_THRESHOLDS, Character
from .dice import DiceError

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    try:
        library.start_options_backfill()      # an index made before guidebook options existed gets them now
    except Exception:  # noqa: BLE001  (never stop the app from starting)
        log.exception("Guidebook options backfill failed to start")
    yield
    if library.is_running():        # let a running index pass finish its page batch, not die inside pdfium
        library.request_stop()
        await asyncio.to_thread(library.wait, 15)
    await engine.wait_all_background()


app = FastAPI(title="AI-DnD", lifespan=lifespan)
app.include_router(campaign_library.router)  # library adventures: before the catch-all page route
app.include_router(adventure_chain.router)    # chaining adventures: What's next?, leave
app.include_router(guidebook.router)  # guidebook options for the wizard and level-up


def _campaign_or_404(campaign_id: int) -> dict:
    campaign = db.get_campaign(campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")
    return campaign


def _with_request_labels(campaign: dict, messages: list[dict]) -> list[dict]:
    """Attach button labels (with the character's modifiers) to pending roll requests."""
    c = Character.model_validate(campaign["character"])
    for m in messages:
        for req in m["data"].get("requests", []):
            req["button"] = rolls.describe_request(req, c)
    return messages


# --- status & settings ---------------------------------------------------------

@app.get("/api/status")
async def status() -> dict:
    settings = db.get_settings()
    try:
        models = await ollama.list_models(settings["ollama_url"])
        reachable = True
    except httpx.HTTPError:
        models, reachable = [], False
    embed_base = (settings.get("embed_model") or "").split(":")[0]
    return {
        "ollama": reachable,
        "models": models,
        "model_available": settings["model"] in models,
        "embed_available": bool(embed_base) and any(m.split(":")[0] == embed_base for m in models),
        "settings": settings,
    }


class SettingsIn(BaseModel):
    ollama_url: str | None = None
    model: str | None = None
    temperature: float | None = Field(None, ge=0, le=2)
    num_ctx: int | None = Field(None, ge=2048, le=262144)
    think: bool | None = None
    bookkeeper: bool | None = None
    notebook: bool | None = None
    audit: bool | None = None
    auto_checks: bool | None = None
    agency_check: bool | None = None
    embed_model: str | None = Field(None, max_length=200)


@app.get("/api/settings")
def get_settings() -> dict:
    return db.get_settings()


@app.put("/api/settings")
def put_settings(body: SettingsIn) -> dict:
    embed.forget_availability()  # the embedding model or Ollama URL may have changed
    return db.update_settings(body.model_dump(exclude_none=True))


# --- the local D&D library -------------------------------------------------------------

class LibraryPathIn(BaseModel):
    path: str = Field("", max_length=1000)


class LibraryIndexIn(BaseModel):
    reindex: bool = False
    book: str | None = Field(None, max_length=1000)


@app.get("/api/library")
def get_library() -> dict:
    return library.status()


@app.put("/api/library")
def put_library_path(body: LibraryPathIn) -> dict:
    if library.is_running():
        raise HTTPException(409, "Indexing is running. Wait for it to finish or stop it first.")
    try:
        library.set_path(body.path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return library.status()


@app.post("/api/library/index")
def index_library(body: LibraryIndexIn | None = None) -> dict:
    body = body or LibraryIndexIn()
    if not library.get_path():
        raise HTTPException(400, "Set the library folder first.")
    if not Path(library.get_path()).is_dir():
        raise HTTPException(400, "The library folder doesn't exist.")
    started = library.start_background(reindex=body.reindex, only=body.book)
    return {"started": started, "already_running": not started}


@app.post("/api/library/stop")
def stop_library() -> dict:
    library.request_stop()
    return {"stopping": library.is_running()}

# --- campaigns -----------------------------------------------------------------

@app.get("/api/templates")
def templates() -> list[dict]:
    return content.list_templates()


@app.get("/api/campaigns")
def campaigns() -> list[dict]:
    return db.list_campaigns()


class CampaignCreate(BaseModel):
    template_id: str = content.BLANK_TEMPLATE_ID
    name: str | None = None
    character: dict | None = None     # the hero from the creation wizard; without one the template's own hero is used


def _hero_or_400(data: dict | None):
    try:
        return content.parse_hero(data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/campaigns", status_code=201)
def create_campaign(body: CampaignCreate) -> dict:
    hero = _hero_or_400(body.character)
    try:
        fields = content.load_template(body.template_id, hero)
    except KeyError:
        raise HTTPException(404, "Unknown campaign template")
    if body.name and body.name.strip():
        fields["name"] = body.name.strip()
    return db.create_campaign(fields)


@app.get("/api/srd/creation")
def creation_data() -> dict:
    """Races, classes, spells and rules the character creation wizard offers."""
    return builder.creation_data()


@app.post("/api/character/build")
def build_character(body: builder.BuildIn) -> dict:
    """Validate the wizard's choices and return the finished level 1 sheet (not saved)."""
    try:
        return builder.build(body).dump()
    except builder.BuildError as e:
        raise HTTPException(400, str(e))


class DraftLevelIn(BaseModel):
    character: dict
    choices: dict = Field(default_factory=dict)  # see levelup.py for the shapes


@app.post("/api/character/level-plan")
async def draft_level_plan(body: DraftLevelIn) -> dict:
    """The level-up plan (the same shape as GET /campaigns/{id}/level-up) for a hero that isn't saved yet: the
    New campaign dialog walks a starting level above 1 through it. Changes nothing."""
    hero = _hero_or_400(body.character)
    return await asyncio.to_thread(levelup.overview, hero)


@app.post("/api/character/level-up")
async def draft_level_up(body: DraftLevelIn) -> dict:
    """Take the next level on an unsaved hero with the player's choices (validated like a saved hero's). Returns
    {"ok", "text", "character"}; a refusal is ok false with the reason. XP is raised to the new level's threshold."""
    hero = _hero_or_400(body.character)
    try:
        new, notes = await asyncio.to_thread(levelup.apply, hero, body.choices)
    except levelup.LevelUpError as e:
        return {"ok": False, "text": str(e), "character": hero.dump()}
    new.xp = max(new.xp, XP_THRESHOLDS[new.level - 2])
    return {"ok": True, "text": f"{new.name} reaches level {new.level}. " + " ".join(notes), "character": new.dump()}


class BackstoryIn(BaseModel):
    race: str = Field("", max_length=100)
    char_class: str = Field("", alias="class", max_length=100)
    background: str = Field("", max_length=200)
    name: str = Field("", max_length=80)
    alignment: str = Field("", max_length=60)
    premise: str = Field("", max_length=1500)    # the campaign or adventure the hero is starting, when known
    current: str = Field("", max_length=content.MAX_BACKSTORY)

    model_config = {"populate_by_name": True}


@app.post("/api/character/backstory")
async def suggest_backstory(body: BackstoryIn) -> dict:
    """A short backstory draft from the local model for the wizard's Backstory step. The player edits it."""
    try:
        return {"backstory": await builder.suggest_backstory(db.get_settings(), body)}
    except ollama.OllamaError as e:
        raise HTTPException(503, f"The model couldn't write a backstory: {e}")


class GenerateIn(BaseModel):
    premise: str = Field(min_length=3, max_length=4000)
    level: int = Field(1, ge=1, le=20)
    name: str | None = None
    character: dict | None = None


@app.post("/api/campaigns/generate")
def generate_campaign(body: GenerateIn) -> StreamingResponse:
    """Design a new campaign from a premise. Streams progress, then the created campaign."""

    hero = _hero_or_400(body.character)

    async def stream() -> AsyncIterator[str]:
        try:
            async for event in generator.generate(body.premise, hero.level if hero else body.level, body.name,
                                                  character=hero):
                yield json.dumps(event) + "\n"
        except ollama.OllamaError as e:
            yield json.dumps({"type": "error", "error": str(e)}) + "\n"
        yield json.dumps({"type": "done"}) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@app.get("/api/campaigns/{campaign_id}")
def get_campaign(campaign_id: int) -> dict:
    return _campaign_or_404(campaign_id)


@app.get("/api/campaigns/{campaign_id}/revision")
def get_revision(campaign_id: int) -> dict:
    """A change stamp the UI polls: when it differs from the last one, something (the sheet, the map, the
    scene or the messages) changed, possibly outside the app, and the UI refetches the campaign."""
    rev = db.revision(campaign_id)
    if rev is None:
        raise HTTPException(404, "Campaign not found")
    return {"revision": rev}


def _map_payload(campaign: dict) -> dict:
    return maps.to_json(campaign.get("layout"), campaign["character"].get("name", ""))


@app.get("/api/campaigns/{campaign_id}/map")
def get_map(campaign_id: int) -> dict:
    return _map_payload(_campaign_or_404(campaign_id))


@app.put("/api/campaigns/{campaign_id}/map")
async def put_map(campaign_id: int, body: dict) -> dict:
    """A hand edit of the whole layout. Refused with the reasons (and nothing changed) if invalid;
    recorded as a scene snapshot, so Rewind undoes it."""
    _campaign_or_404(campaign_id)
    layout, errors = maps.set_layout(body)
    if layout is None:
        raise HTTPException(422, {"errors": errors})
    await engine.wait_background(campaign_id)
    last = max((m["id"] for m in db.list_messages(campaign_id)), default=0)
    db.add_snapshot("layouts", campaign_id, last, maps.dumps(layout))
    return _map_payload(_campaign_or_404(campaign_id))


class CampaignPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    setting: str | None = None
    dm_notes: str | None = None
    journal: str | None = None
    opening: str | None = None
    chronicle: str | None = None
    notebook: str | None = None
    codex: str | None = None
    atlas: str | None = None
    monsters: list[str] | None = None
    character: Character | None = None


@app.patch("/api/campaigns/{campaign_id}")
async def patch_campaign(campaign_id: int, body: CampaignPatch) -> dict:
    _campaign_or_404(campaign_id)
    fields = body.model_dump(exclude_none=True)
    notes: list[str] = []
    if body.character is not None:
        stored = Character.model_validate(_campaign_or_404(campaign_id)["character"])
        edited = body.character
        if (edited.level, edited.char_class) != (stored.level, stored.char_class):
            # features, subclass, resources, slots, hit dice and spells follow a hand-edited level or class
            notes = levelup.change_class_or_level(edited, stored)
        fields["character"] = edited.dump()
    if any(key in fields for key in db.SNAPSHOT_TABLES.values()):
        await engine.wait_background(campaign_id)  # don't let a pending update overwrite the edit
    campaign = db.get_campaign(campaign_id)
    for table, key in db.SNAPSHOT_TABLES.items():
        text = fields.pop(key, None)
        if text is not None and text != campaign[key]:
            db.set_snapshot_text(table, campaign_id, text)
    updated = db.update_campaign(campaign_id, fields)
    if notes and updated is not None:
        updated = {**updated, "notes": notes}  # what a hand-edited class or level changed on the sheet
    return updated  # type: ignore[return-value]


@app.post("/api/campaigns/{campaign_id}/condense")
async def condense(campaign_id: int) -> dict:
    """Fold everything but the latest few messages into the chronicle right now."""
    _campaign_or_404(campaign_id)
    lock = engine.lock_for(campaign_id)
    if lock.locked():
        raise HTTPException(409, "The DM is still responding")
    async with lock:
        await engine.wait_background(campaign_id)
        try:
            await memory.fold(campaign_id, force=True)
        except ollama.OllamaError as e:
            raise HTTPException(502, str(e))
    return db.get_campaign(campaign_id)  # type: ignore[return-value]


@app.post("/api/campaigns/{campaign_id}/audit")
async def audit(campaign_id: int) -> dict:
    """Run the consistency check now and return the updated campaign."""
    _campaign_or_404(campaign_id)
    lock = engine.lock_for(campaign_id)
    if lock.locked():
        raise HTTPException(409, "The DM is still responding")
    async with lock:
        await engine.wait_background(campaign_id)
        try:
            await consistency.run(campaign_id)
        except ollama.OllamaError as e:
            raise HTTPException(502, str(e))
    return db.get_campaign(campaign_id)  # type: ignore[return-value]


@app.delete("/api/campaigns/{campaign_id}", status_code=204)
def delete_campaign(campaign_id: int) -> None:
    if not db.delete_campaign(campaign_id):
        raise HTTPException(404, "Campaign not found")


# --- messages & turns ------------------------------------------------------------

@app.get("/api/campaigns/{campaign_id}/settled")
async def settled(campaign_id: int) -> dict:
    """Wait for this campaign's background work (notebook, codex, sheet fixes) to finish, then
    return the campaign so the UI can show the updated sheet and change chips."""
    _campaign_or_404(campaign_id)
    await engine.wait_background(campaign_id)
    return db.get_campaign(campaign_id)  # type: ignore[return-value]


@app.get("/api/campaigns/{campaign_id}/context")
def context(campaign_id: int) -> dict:
    """What the next DM request will contain, part by part, plus the last reply's Ollama stats."""
    campaign = _campaign_or_404(campaign_id)
    history = db.list_messages(campaign_id)
    settings = db.get_settings()
    block = campaign_library.turn_block(campaign, history, settings)    # (a sync endpoint: FastAPI runs it in a thread)
    report = prompts.context_report(campaign, history, int(settings["num_ctx"]),
                                    engine.load_prompt_snapshot(campaign_id), adventure=engine.library_turn_text(campaign, history, block, settings))
    last = next((m for m in reversed(history) if m["role"] == "dm" and m["data"].get("stats")), None)
    report["last_reply"] = last["data"]["stats"] if last else None
    return report


@app.get("/api/campaigns/{campaign_id}/messages")
def messages(campaign_id: int) -> list[dict]:
    campaign = _campaign_or_404(campaign_id)
    return _with_request_labels(campaign, db.list_messages(campaign_id))


@app.delete("/api/campaigns/{campaign_id}/messages/{message_id}")
async def rewind(campaign_id: int, message_id: int) -> dict:
    _campaign_or_404(campaign_id)
    if engine.lock_for(campaign_id).locked():
        raise HTTPException(409, "The DM is still responding")
    await engine.wait_background(campaign_id)
    return {"deleted": engine.rewind(campaign_id, message_id)}


class TurnIn(BaseModel):
    text: str | None = None
    resolve: dict | None = None  # {"message_id": int, "index": int}


def _stream(campaign_id: int, events: AsyncIterator[dict]) -> StreamingResponse:
    lock = engine.lock_for(campaign_id)
    if lock.locked():
        raise HTTPException(409, "The DM is still responding")

    async def body() -> AsyncIterator[str]:
        async with lock:
            await engine.wait_background(campaign_id)  # finish the last turn's notebook update
            campaign = db.get_campaign(campaign_id)
            start_id = max((m["id"] for m in db.list_messages(campaign_id)), default=0)

            def line(event: dict) -> str:
                if event["type"] == "message" and campaign is not None:
                    _with_request_labels(campaign, [event["message"]])
                return json.dumps(event) + "\n"

            try:
                async for event in events:
                    yield line(event)
            except (engine.TurnError, ollama.OllamaError) as e:
                yield line({"type": "error", "error": str(e)})
            # After the narration: condense old history if needed.
            async for event in memory.maybe_fold(campaign_id):
                yield line(event)
            # One background call updates the notebook, NPC minds and codex and catches untagged
            # sheet changes while the player reads; the UI refreshes via /settled. It runs every
            # turn, since improvised hints need a decided truth before the player follows them up.
            engine.run_in_background(campaign_id, notebook.update(campaign_id, start_id))
            # Every ten DM turns (or after the chronicle condenses), check memory for contradictions.
            engine.run_in_background(campaign_id, consistency.maybe_run(campaign_id))
            # Embed new messages and codex entries for semantic recall (no-op without an embedding model).
            engine.run_in_background(campaign_id, embed.index_campaign(campaign_id))
            yield line({"type": "done"})

    return StreamingResponse(body(), media_type="application/x-ndjson")


@app.post("/api/campaigns/{campaign_id}/turn")
def turn(campaign_id: int, body: TurnIn) -> StreamingResponse:
    _campaign_or_404(campaign_id)
    text = (body.text or "").strip() or None
    return _stream(campaign_id, engine.player_turn(campaign_id, text, body.resolve))


@app.post("/api/campaigns/{campaign_id}/regenerate")
async def regenerate(campaign_id: int) -> StreamingResponse:
    _campaign_or_404(campaign_id)
    if engine.lock_for(campaign_id).locked():
        raise HTTPException(409, "The DM is still responding")
    await engine.wait_background(campaign_id)
    engine.rewind_for_regenerate(campaign_id)
    return _stream(campaign_id, engine.run_dm(campaign_id))


class ChooseIn(BaseModel):
    card: str = Field(min_length=1, max_length=40)
    confirm_jump: bool = False  # the player's explicit OK for a card in a different world


async def _choice_then_dm(campaign_id: int, message: dict) -> AsyncIterator[dict]:
    yield {"type": "message", "message": message}
    async for event in engine.run_dm(campaign_id):
        yield event


@app.post("/api/campaigns/{campaign_id}/adventure/choose")
async def adventure_choose(campaign_id: int, body: ChooseIn) -> StreamingResponse:
    """Pick a "What's next?" card: set the new adventure (or the road) and stream the DM's bridge turn."""
    _campaign_or_404(campaign_id)
    if engine.lock_for(campaign_id).locked():
        raise HTTPException(409, "The DM is still responding")
    await engine.wait_background(campaign_id)
    try:
        message = adventure_chain.choose(campaign_id, body.card, body.confirm_jump)
    except adventure_chain.ChainError as e:
        raise HTTPException(400, str(e))
    return _stream(campaign_id, _choice_then_dm(campaign_id, message))


class SheetActionIn(BaseModel):
    action: str  # short_rest | long_rest | spend_hit_die | use | restore | end_concentration | arcane_recovery
    name: str = ""  # the feature for use / restore
    amount: int = Field(1, ge=1, le=999)
    level: int | None = Field(None, ge=1, le=9)  # restore: a spell slot level
    levels: list[int] = Field(default_factory=list, max_length=9)  # arcane_recovery (or a short rest): slot levels to recover


@app.post("/api/campaigns/{campaign_id}/sheet-action")
async def sheet_action(campaign_id: int, body: SheetActionIn) -> dict:
    """Rests, hit dice, feature use and concentration from the character sheet. The app does the
    rules; the result is recorded in the story so the DM sees it. A refused action returns ok false
    and changes nothing."""
    _campaign_or_404(campaign_id)
    lock = engine.lock_for(campaign_id)
    if lock.locked():
        raise HTTPException(409, "The DM is still responding")
    async with lock:
        await engine.wait_background(campaign_id)
        try:
            return engine.sheet_action(db.get_campaign(campaign_id), body.action, body.name, body.amount, body.level, levels=body.levels)
        except engine.TurnError as e:
            raise HTTPException(400, str(e))


class LevelUpIn(BaseModel):
    choices: dict = Field(default_factory=dict)  # see levelup.py for the shapes


@app.get("/api/campaigns/{campaign_id}/level-up")
def level_up_plan(campaign_id: int) -> dict:
    """What the next level brings and the choices it needs (`plan`), the levels the DM granted whose choices are
    still open (`pending`, each with its options) and XP progress. Changes nothing."""
    campaign = _campaign_or_404(campaign_id)
    return levelup.overview(Character.model_validate(campaign["character"]))


async def _level_up(campaign_id: int, body: LevelUpIn, mode: str) -> dict:
    _campaign_or_404(campaign_id)
    lock = engine.lock_for(campaign_id)
    if lock.locked():
        raise HTTPException(409, "The DM is still responding")
    async with lock:
        await engine.wait_background(campaign_id)
        try:     # off the event loop: the level-up reads the library index for guidebook options
            return await asyncio.to_thread(engine.level_up, db.get_campaign(campaign_id), body.choices, mode)
        except engine.TurnError as e:
            raise HTTPException(400, str(e))


@app.post("/api/campaigns/{campaign_id}/level-up")
async def level_up(campaign_id: int, body: LevelUpIn) -> dict:
    """Take the next level with the player's choices. Every choice is validated first; a refusal returns
    ok false with the reason and changes nothing. The result is recorded in the story (Rewind undoes it)."""
    return await _level_up(campaign_id, body, "apply")


@app.post("/api/campaigns/{campaign_id}/level-up/resolve")
async def level_up_resolve(campaign_id: int, body: LevelUpIn) -> dict:
    """Settle choices a DM-granted level left open (`pending`); `choices.level` picks the level (default the oldest)."""
    return await _level_up(campaign_id, body, "resolve")


class RollIn(BaseModel):
    expression: str


@app.post("/api/campaigns/{campaign_id}/roll")
def free_roll(campaign_id: int, body: RollIn) -> dict:
    campaign = _campaign_or_404(campaign_id)
    name = campaign["character"].get("name", "The player")
    try:
        result = rolls.roll_free(body.expression, name)
    except DiceError as e:
        raise HTTPException(400, str(e))
    return db.add_message(campaign_id, "roll", result["summary"], result)


# --- frontend ----------------------------------------------------------------------

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        file = (DIST / path).resolve()
        if path and file.is_file() and DIST in file.parents:
            return FileResponse(file)
        # Never cache the page itself: after a rebuild it must point at the new hashed bundle.
        return FileResponse(DIST / "index.html", headers={"Cache-Control": "no-cache"})
