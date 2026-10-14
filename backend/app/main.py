"""FastAPI app: campaigns, messages, settings, and the streaming DM turn endpoint."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import content, db, engine, ollama, rolls
from .character import Character
from .dice import DiceError


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    yield


app = FastAPI(title="AI-DnD", lifespan=lifespan)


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
    return {
        "ollama": reachable,
        "models": models,
        "model_available": settings["model"] in models,
        "settings": settings,
    }


class SettingsIn(BaseModel):
    ollama_url: str | None = None
    model: str | None = None
    temperature: float | None = Field(None, ge=0, le=2)
    num_ctx: int | None = Field(None, ge=2048, le=262144)
    think: bool | None = None


@app.get("/api/settings")
def get_settings() -> dict:
    return db.get_settings()


@app.put("/api/settings")
def put_settings(body: SettingsIn) -> dict:
    return db.update_settings(body.model_dump(exclude_none=True))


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


@app.post("/api/campaigns", status_code=201)
def create_campaign(body: CampaignCreate) -> dict:
    try:
        fields = content.load_template(body.template_id)
    except KeyError:
        raise HTTPException(404, "Unknown campaign template")
    if body.name and body.name.strip():
        fields["name"] = body.name.strip()
    return db.create_campaign(fields)


@app.get("/api/campaigns/{campaign_id}")
def get_campaign(campaign_id: int) -> dict:
    return _campaign_or_404(campaign_id)


class CampaignPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    setting: str | None = None
    dm_notes: str | None = None
    journal: str | None = None
    opening: str | None = None
    monsters: list[str] | None = None
    character: Character | None = None


@app.patch("/api/campaigns/{campaign_id}")
def patch_campaign(campaign_id: int, body: CampaignPatch) -> dict:
    _campaign_or_404(campaign_id)
    fields = body.model_dump(exclude_none=True)
    if body.character is not None:
        fields["character"] = body.character.dump()
    return db.update_campaign(campaign_id, fields)  # type: ignore[return-value]


@app.delete("/api/campaigns/{campaign_id}", status_code=204)
def delete_campaign(campaign_id: int) -> None:
    if not db.delete_campaign(campaign_id):
        raise HTTPException(404, "Campaign not found")


# --- messages & turns ------------------------------------------------------------

@app.get("/api/campaigns/{campaign_id}/messages")
def messages(campaign_id: int) -> list[dict]:
    campaign = _campaign_or_404(campaign_id)
    return _with_request_labels(campaign, db.list_messages(campaign_id))


@app.delete("/api/campaigns/{campaign_id}/messages/{message_id}")
def rewind(campaign_id: int, message_id: int) -> dict:
    _campaign_or_404(campaign_id)
    if engine.lock_for(campaign_id).locked():
        raise HTTPException(409, "The DM is still responding")
    return {"deleted": db.delete_messages_from(campaign_id, message_id)}


class TurnIn(BaseModel):
    text: str | None = None
    resolve: dict | None = None  # {"message_id": int, "index": int}


def _stream(campaign_id: int, events: AsyncIterator[dict]) -> StreamingResponse:
    lock = engine.lock_for(campaign_id)
    if lock.locked():
        raise HTTPException(409, "The DM is still responding")

    async def body() -> AsyncIterator[str]:
        async with lock:
            campaign = db.get_campaign(campaign_id)
            try:
                async for event in events:
                    if event["type"] == "message" and campaign is not None:
                        _with_request_labels(campaign, [event["message"]])
                    yield json.dumps(event) + "\n"
            except (engine.TurnError, ollama.OllamaError) as e:
                yield json.dumps({"type": "error", "error": str(e)}) + "\n"
            yield json.dumps({"type": "done"}) + "\n"

    return StreamingResponse(body(), media_type="application/x-ndjson")


@app.post("/api/campaigns/{campaign_id}/turn")
def turn(campaign_id: int, body: TurnIn) -> StreamingResponse:
    _campaign_or_404(campaign_id)
    text = (body.text or "").strip() or None
    return _stream(campaign_id, engine.player_turn(campaign_id, text, body.resolve))


@app.post("/api/campaigns/{campaign_id}/regenerate")
def regenerate(campaign_id: int) -> StreamingResponse:
    _campaign_or_404(campaign_id)
    if engine.lock_for(campaign_id).locked():
        raise HTTPException(409, "The DM is still responding")
    engine.rewind_for_regenerate(campaign_id)
    return _stream(campaign_id, engine.run_dm(campaign_id))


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
        return FileResponse(DIST / "index.html")
