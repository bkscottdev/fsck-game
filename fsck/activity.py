"""What the game is busy with, so the screen can say so instead of seeming frozen.

Any part of the game that may make the player wait marks it:

    with ACTIVITY.doing("Init is looking at your attempt"):
        ...

The status line shows the newest thing the player is waiting on, with a
spinner and the seconds so far, once it has lasted SHOW_AFTER_S (quick work
does not flicker). Background work (the next quest being written) is shown
dimmer, only when nothing else is going on.
"""

from __future__ import annotations

import itertools
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

SHOW_AFTER_S = 0.4
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


@dataclass
class _Job:
    label: str
    background: bool
    started: float


@dataclass
class Activity:
    clock: callable = time.monotonic
    jobs: dict[int, _Job] = field(default_factory=dict)
    _ids: itertools.count = field(default_factory=itertools.count)

    @contextmanager
    def doing(self, label: str, background: bool = False):
        job_id = next(self._ids)
        self.jobs[job_id] = _Job(label, background, self.clock())
        try:
            yield
        finally:
            self.jobs.pop(job_id, None)

    def current(self) -> tuple[str, float, bool] | None:
        """(label, seconds so far, background) of what to show, or None."""
        now = self.clock()
        shown = [j for j in self.jobs.values() if now - j.started >= SHOW_AFTER_S]
        if not shown:
            return None
        foreground = [j for j in shown if not j.background]
        job = max(foreground or shown, key=lambda j: j.started)   # the newest wait
        return job.label, now - job.started, job.background

    def frame(self) -> str:
        return SPINNER[int(self.clock() * 10) % len(SPINNER)]


ACTIVITY = Activity()
