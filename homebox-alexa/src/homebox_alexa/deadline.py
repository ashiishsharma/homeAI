"""A monotonic wall-clock budget for one job in the worker."""

import time


class Deadline:
    """Tracks how much of a job's time budget is left.

    The worker gives each model call a Deadline built from ``job_budget_s``,
    so a wedged call can't hold the single worker slot for ever. It is a
    backstop, not a UX clock: nobody on the Alexa side waits on it.
    """

    def __init__(self, budget_s: float) -> None:
        self._end = time.monotonic() + budget_s

    def remaining(self) -> float:
        return max(0.0, self._end - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() <= 0.0
