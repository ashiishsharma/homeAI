"""A monotonic wall-clock budget shared across one Alexa turn."""

import time


class Deadline:
    """Tracks how much of the turn's time budget is left.

    Every slow step (search, generation) takes this object rather than a
    fixed timeout, so the pipeline degrades by returning a shorter answer
    instead of overrunning Alexa's limit and failing the invocation.
    """

    def __init__(self, budget_s: float) -> None:
        self._end = time.monotonic() + budget_s

    def remaining(self) -> float:
        return max(0.0, self._end - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() <= 0.0
