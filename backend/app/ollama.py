"""Minimal async client for the Ollama HTTP API."""

from __future__ import annotations

import json
from typing import AsyncIterator

import httpx


class OllamaError(RuntimeError):
    pass


_capabilities: dict[tuple[str, str], list[str]] = {}


async def list_models(base_url: str) -> list[str]:
    async with httpx.AsyncClient(timeout=5) as client:
        resp = await client.get(f"{base_url.rstrip('/')}/api/tags")
        resp.raise_for_status()
        return sorted(m["name"] for m in resp.json().get("models", []))


async def capabilities(base_url: str, model: str) -> list[str]:
    key = (base_url, model)
    if key not in _capabilities:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(f"{base_url.rstrip('/')}/api/show", json={"model": model})
                resp.raise_for_status()
                _capabilities[key] = resp.json().get("capabilities", [])
        except httpx.HTTPError:
            return []
    return _capabilities[key]


_TIMEOUT = httpx.Timeout(connect=5, read=600, write=30, pool=5)


async def _payload(settings: dict, messages: list[dict], stream: bool, temperature: float | None, think: bool | None) -> dict:
    payload: dict = {
        "model": settings["model"],
        "messages": messages,
        "stream": stream,
        "options": {
            "temperature": float(settings["temperature"] if temperature is None else temperature),
            "num_ctx": int(settings["num_ctx"]),
        },
    }
    # Only thinking-capable models accept the "think" flag; others reject it.
    if "thinking" in await capabilities(settings["ollama_url"].rstrip("/"), settings["model"]):
        payload["think"] = bool(settings.get("think") if think is None else think)
    return payload


async def chat(
    settings: dict, messages: list[dict], temperature: float | None = None, schema: dict | None = None
) -> str:
    """One non-streaming completion for background work. `schema` forces JSON output matching it."""
    base_url = settings["ollama_url"].rstrip("/")
    payload = await _payload(settings, messages, False, temperature, think=False)
    if schema is not None:
        payload["format"] = schema
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(f"{base_url}/api/chat", json=payload)
            if resp.status_code != 200:
                raise OllamaError(f"Ollama returned {resp.status_code}: {resp.text[:300]}")
            return resp.json().get("message", {}).get("content", "")
    except httpx.ConnectError as e:
        raise OllamaError(f"Can't reach Ollama at {base_url}. Is it running?") from e
    except httpx.HTTPError as e:
        raise OllamaError(f"Ollama request failed: {e}") from e


STAT_KEYS = ("prompt_eval_count", "prompt_eval_cached_count", "prompt_eval_duration", "eval_count",
             "eval_duration", "total_duration")


async def chat_stream(
    settings: dict,
    messages: list[dict],
    temperature: float | None = None,
    schema: dict | None = None,
    stats: dict | None = None,
) -> AsyncIterator[str]:
    """Stream assistant content chunks from /api/chat. `schema` forces JSON output matching it.

    If `stats` is given, it's filled with Ollama's timing and prompt-cache counts when the reply
    finishes (not if the caller stops reading early).
    """
    base_url = settings["ollama_url"].rstrip("/")
    payload = await _payload(settings, messages, True, temperature, None if schema is None else False)
    if schema is not None:
        payload["format"] = schema
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            async with client.stream("POST", f"{base_url}/api/chat", json=payload) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode(errors="replace")
                    raise OllamaError(f"Ollama returned {resp.status_code}: {body[:300]}")
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise OllamaError(chunk["error"])
                    content = chunk.get("message", {}).get("content", "")
                    if content:
                        yield content
                    if chunk.get("done"):
                        if stats is not None:
                            stats.update({k: chunk[k] for k in STAT_KEYS if k in chunk})
                        break
    except httpx.ConnectError as e:
        raise OllamaError(f"Can't reach Ollama at {base_url}. Is it running?") from e
    except httpx.HTTPError as e:
        raise OllamaError(f"Ollama request failed: {e}") from e
