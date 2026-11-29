"""Time each stage of writing one quest, on the game Sprite:
    uv run python scripts/time_quest.py [count]
Prints model, provider and seconds for every model call and test run."""

import asyncio
import random
import sys
import time

from fsck import adventure, config, llm
from fsck.controller import connect

real_chat = llm.chat


async def timed_chat(messages, **kw):
    start = time.monotonic()
    try:
        r = await real_chat(messages, **kw)
        print(f"  chat {kw.get('model') or 'main':28} {r.provider:12} {r.seconds:5.1f}s", flush=True)
        return r
    except Exception as exc:
        print(f"  chat {kw.get('model') or 'main':28} FAILED after {time.monotonic() - start:.1f}s: {exc}", flush=True)
        raise


llm.chat = timed_chat


async def main(count: int) -> None:
    settings = config.load_settings()
    controller, _client = connect(settings)
    backend = controller.backend

    async def prover(q):
        start = time.monotonic()
        problems = await adventure.prove(backend, q)
        print(f"  prove {'ok' if not problems else 'FAILED':6} {time.monotonic() - start:5.1f}s", flush=True)
        return problems

    for i in range(count):
        skill = random.choice(adventure.SKILLS)
        print(f"quest {i + 1}: {skill}", flush=True)
        start = time.monotonic()
        try:
            q = await adventure.write_quest(settings, skill, [], example=adventure.catalog("init")[0], prover=prover)
            print(f"  -> {q.title!r} in {time.monotonic() - start:.1f}s", flush=True)
        except adventure.QuestError as exc:
            print(f"  -> rejected after {time.monotonic() - start:.1f}s: {exc}", flush=True)


asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 3))
