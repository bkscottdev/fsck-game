"""One call to a language model: OpenRouter, through the Sprites connector.

The game Sprite never holds the OpenRouter key. The connector gateway
(https://api.sprites.dev/v1/gateway/openrouter/<connector>/...) recognises the
calling Sprite and attaches the stored key. Groq is the first provider, for
speed (spec); if it is busy (HTTP 429), the call waits and tries again, and
OpenRouter may use another provider allowed by the key. On any failure the
caller falls back to a hand-written challenge.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass

import httpx

from fsck import config


class LLMError(RuntimeError):
    """Why a model call failed. `short` is a plain phrase for the player."""

    def __init__(self, message: str, short: str = "the antagonist's model failed", retryable: bool = False,
                 retry_after: float | None = None):
        super().__init__(message)
        self.short = short
        self.retryable = retryable
        self.retry_after = retry_after


BUSY = (429, 502, 503, 529)   # rate limited or overloaded: worth waiting and trying again


@dataclass(frozen=True)
class Reply:
    text: str
    model: str
    provider: str
    seconds: float


async def chat(messages: list[dict], *, settings: config.Settings, model: str | None = None,
               timeout: float = 30.0, json_mode: bool = True, temperature: float = 0.9,
               max_tokens: int = 1800, provider: dict | None = None, think: bool | None = None) -> Reply:
    """Send a chat to the model. Raises LLMError with the reason on any failure.

    provider: OpenRouter routing; by default Groq first (see below).
    think: False turns a reasoning model's thinking off (qwen3 took 15-30 s
    thinking, and judged no better than without)."""
    if not settings.connector_id:
        raise LLMError("no OpenRouter connector configured (FSCK_CONNECTOR_ID)")
    body = {
        "model": model or settings.model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        # Groq first, for speed. If Groq is busy, OpenRouter may use another
        # provider of the same model; the key's own limits (zero data
        # retention) still decide which providers are allowed.
        "provider": provider or {"order": ["Groq"], "allow_fallbacks": True},
    }
    if think is not None:
        body["reasoning"] = {"enabled": think}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            r = await http.post(settings.gateway_url, json=body)
    except httpx.TimeoutException as exc:
        raise LLMError(f"timed out after {timeout:.0f}s", "the antagonist's model was too slow", retryable=True) from exc
    except httpx.HTTPError as exc:
        raise LLMError(f"{type(exc).__name__}: {exc}", "the antagonist's model could not be reached",
                       retryable=True) from exc
    took = time.monotonic() - start
    if r.status_code in BUSY:
        after = r.headers.get("retry-after")
        raise LLMError(f"HTTP {r.status_code}: {r.text[:200]}", "the antagonist's model was busy", retryable=True,
                       retry_after=float(after) if after and after.replace(".", "", 1).isdigit() else None)
    if r.status_code != 200:
        raise LLMError(f"HTTP {r.status_code}: {r.text[:300]}")
    try:
        data = r.json()
        text = data["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"unexpected reply: {r.text[:300]}") from exc
    return Reply(text=text, model=data.get("model", ""), provider=data.get("provider", ""), seconds=took)


async def chat_with_retries(messages: list[dict], *, settings: config.Settings, attempts: int = 4,
                            budget_s: float = 60.0, **kw) -> Reply:
    """chat(), waiting and trying again when the model is busy or slow.
    Used in the background, minutes before a challenge is needed."""
    deadline = time.monotonic() + budget_s
    wait = 2.0
    for attempt in range(attempts):
        try:
            return await chat(messages, settings=settings, **kw)
        except LLMError as exc:
            if not exc.retryable or attempt == attempts - 1:
                raise
            pause = min(exc.retry_after or wait, 20.0)
            if time.monotonic() + pause > deadline:
                raise
            await asyncio.sleep(pause)
            wait *= 2
    raise LLMError("no attempts made")


def json_from(text: str) -> dict:
    """The JSON object in a model's reply, tolerating code fences and chatter."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise LLMError("the reply has no JSON object")
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"the reply's JSON is broken: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise LLMError("the reply's JSON is not an object")
    return value
