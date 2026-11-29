"""Compare reviewer settings for speed and judgement, on the game Sprite:
    uv run python scripts/time_review.py
Good cases are hand-written proven quests (should pass); bad cases have a goal
that does not match the check (should be rejected)."""

import asyncio
import json
import re
import time

import httpx

from fsck import adventure, config

settings = config.load_settings()

GOOD = [(q.goal, q.check, q.solution) for q in adventure.catalog("init")[:3]]
BAD = [
    ("Count the .log files in logs/ and write the number to count.txt.",
     '[ "$(cat count.txt)" = "$(ls logs | wc -l)" ]', "ls logs | wc -l > count.txt"),          # counts every file
    ("Find the line containing ERROR in app.log and save it to found.txt.",
     'grep -q "^ERROR 42$" found.txt', "grep ERROR app.log > found.txt"),                      # check wants one exact line
    ("Make a link called latest that points to releases/v3.",
     '[ -L latest ] && [ "$(readlink latest)" = releases/v2 ]', "ln -s releases/v3 latest"),    # check contradicts goal
]

VARIANTS = {
    "qwen3-32b thinking": {"model": "qwen/qwen3-32b"},
    "qwen3-32b no thinking": {"model": "qwen/qwen3-32b", "reasoning": {"enabled": False}},
    "qwen3-32b low effort": {"model": "qwen/qwen3-32b", "reasoning": {"effort": "low"}},
}


async def review(extra, goal, check, solution):
    user = f"Goal: {goal}\nCheck (bash):\n{check}\nIntended solution:\n{solution}"
    body = {"messages": [{"role": "system", "content": adventure.REVIEW_SYSTEM}, {"role": "user", "content": user}],
            "temperature": 0.1, "max_tokens": 1500, "response_format": {"type": "json_object"},
            "provider": {"sort": "latency"}, **extra}
    start = time.monotonic()
    async with httpx.AsyncClient(timeout=60) as http:
        r = await http.post(settings.gateway_url, json=body)
    took = time.monotonic() - start
    if r.status_code != 200:
        return None, took
    text = r.json()["choices"][0]["message"]["content"] or ""
    try:
        return bool(json.loads(re.sub(r"<think>.*?</think>", "", text, flags=re.S)).get("ok")), took
    except ValueError:
        return None, took


async def main():
    for name, extra in VARIANTS.items():
        right, times = 0, []
        for cases, want in ((GOOD, True), (BAD, False)):
            for goal, check, solution in cases:
                ok, took = await review(extra, goal, check, solution)
                times.append(took)
                right += ok is want
        print(f"{name:24} right {right}/{len(GOOD) + len(BAD)}   mean {sum(times) / len(times):5.1f}s   "
              f"max {max(times):5.1f}s", flush=True)


asyncio.run(main())
