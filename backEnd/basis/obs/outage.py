"""How a polling loop logs a failure that repeats (EVAL_REPORT 113).

A loop that polls a dependency every second or two (the outbox relay, the heartbeat monitor)
fails on every pass while the dependency is down. Logging each failure with its traceback
turned a two-day database outage into 11.5 million lines and a gigabyte, on the disk whose
fullness had stopped the database (live run 8). The practice this follows is the one
rate-limited loggers and alert managers use: say everything once when the state changes,
remind at a fixed interval while it lasts, and say when it ends.

:class:`RepeatedFailure` holds that state for one loop:

* the first failure of a run is logged at ``ERROR`` with the traceback (``exc_info``);
* later failures in the same run are counted and logged as one ``WARNING`` line without a
  traceback, at most every ``remind_every`` seconds, with the count and how long it has lasted;
* the first success after a run logs one ``INFO`` line with the same two figures.

It also gives the loop's next wait (:meth:`delay`): the loop's own interval doubled per
consecutive failure up to ``max_delay`` (never below the interval), back to the interval on
success, so an outage is polled every ``max_delay`` seconds, not every interval.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Final

REMIND_EVERY_S: Final = 300.0
MAX_DELAY_S: Final = 30.0


class RepeatedFailure:
    """One loop's run of consecutive failures (module doc). Not thread-safe: one loop owns it."""

    def __init__(
        self,
        logger: logging.Logger,
        what: str,
        *,
        remind_every: float = REMIND_EVERY_S,
        max_delay: float = MAX_DELAY_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if remind_every <= 0 or max_delay <= 0:
            raise ValueError("remind_every and max_delay must be positive")
        self._logger = logger
        self._what = what
        self._remind_every = remind_every
        self._max_delay = max_delay
        self._clock = clock
        self.failures = 0
        self._since = 0.0
        self._last_logged = 0.0

    def failed(self, exc: BaseException) -> None:
        """Record one failed pass; logs as the module doc says."""
        now = self._clock()
        self.failures += 1
        if self.failures == 1:
            self._since = self._last_logged = now
            self._logger.error(
                "%s failed",
                self._what,
                exc_info=(type(exc), exc, exc.__traceback__),
                extra={"exception_type": type(exc).__name__},
            )
            return
        if now - self._last_logged >= self._remind_every:
            self._last_logged = now
            self._logger.warning(
                "%s still failing",
                self._what,
                extra={
                    "failures": self.failures,
                    "failing_seconds": round(now - self._since),
                    "exception_type": type(exc).__name__,
                },
            )

    def succeeded(self) -> None:
        """Record one good pass; logs the recovery once after a run of failures."""
        if not self.failures:
            return
        self._logger.info(
            "%s recovered",
            self._what,
            extra={
                "failures": self.failures,
                "failing_seconds": round(self._clock() - self._since),
            },
        )
        self.failures = 0

    def delay(self, interval: float) -> float:
        """The loop's next wait: ``interval`` when healthy, doubled per consecutive failure up
        to ``max_delay`` while failing (never below ``interval``)."""
        if not self.failures:
            return interval
        backed_off = interval * float(2 ** min(self.failures, 16))
        return max(interval, min(self._max_delay, backed_off))
