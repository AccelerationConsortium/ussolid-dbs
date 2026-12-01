"""
Retrying to open the balance while it is not available.

A balance gets switched off, unplugged or is not plugged in yet. The server keeps trying for as long as it
runs, waits longer after every failed attempt up to a ceiling, and logs a summary now and then instead of a
line per attempt.
"""

import asyncio
import collections.abc
import dataclasses
import time
import typing

from .errors import BalanceError

DEFAULT_REPORT_INTERVAL = 600.0
"""Seconds between the log lines saying that the balance is still not available."""


@dataclasses.dataclass(frozen=True)
class ReconnectPolicy:
    """
    How to retry opening the balance.

    The first attempt waits `initial_delay` seconds, and every failed attempt doubles the wait up to
    `max_delay`. Retrying never gives up on its own: it ends when an attempt succeeds or the caller stops it.

    Attributes:
      initial_delay: Seconds to wait before the first attempt.
      max_delay: Longest wait in seconds between two attempts.
      report_interval: Seconds between the log lines saying that the balance is still not available.
    """

    initial_delay: float = 5.0
    max_delay: float = 60.0
    report_interval: float = DEFAULT_REPORT_INTERVAL

    def __post_init__(self) -> None:
        """
        Reject waits the retry loop cannot use.

        Raises:
          ValueError: If the first wait is not positive, the longest wait is shorter than the first one,
            or the report interval is negative.
        """

        if self.initial_delay <= 0:
            msg = f"The first wait must be positive, got {self.initial_delay} s."
            raise ValueError(msg)
        if self.max_delay < self.initial_delay:
            msg = f"The longest wait ({self.max_delay} s) must be at least the first wait ({self.initial_delay} s)."
            raise ValueError(msg)
        if self.report_interval < 0:
            msg = f"The report interval must not be negative, got {self.report_interval} s."
            raise ValueError(msg)

    def delays(self) -> collections.abc.Iterator[float]:
        """
        Yield the wait before every attempt, without end.

        Yields:
          The seconds to wait before the next attempt.
        """

        delay = self.initial_delay
        while True:
            yield delay
            delay = min(delay * 2, self.max_delay)


class RetryLogger(typing.Protocol):
    """What the retry loop logs through: a standard `logging.Logger` or a structlog logger."""

    def debug(self, msg: str, /, *args: object) -> object:
        """Log a message at debug level."""

    def info(self, msg: str, /, *args: object) -> object:
        """Log a message at info level."""


def _keep_going() -> bool:
    """
    Never stop retrying.

    Returns:
      Always True.
    """

    return True


async def retry_until_open(
    attempt: collections.abc.Callable[[], collections.abc.Awaitable[None]],
    policy: ReconnectPolicy,
    logger: RetryLogger,
    *,
    keep_going: collections.abc.Callable[[], bool] = _keep_going,
) -> bool:
    """
    Call `attempt` until it succeeds, waiting longer after every failure.

    Every failure is logged at debug level. At most one line per `policy.report_interval` says, at info
    level, that the balance is still not available.

    Args:
      attempt: Opens the connection once and raises `BalanceError` or `OSError` if that fails.
      policy: The waits between attempts.
      logger: Where progress is reported.
      keep_going: Checked after every wait; retrying stops when it returns False.

    Returns:
      True once an attempt succeeded, False if `keep_going` stopped the retrying.
    """

    attempts = 0
    last_report = time.monotonic()
    delays = policy.delays()
    delay = next(delays)
    while True:
        await asyncio.sleep(delay)
        if not keep_going():
            return False

        attempts += 1
        try:
            await attempt()
        except (BalanceError, OSError) as error:
            delay = next(delays)
            logger.debug("Attempt %d to open the balance failed: %s", attempts, error)
            now = time.monotonic()
            if now - last_report >= policy.report_interval:
                last_report = now
                logger.info(
                    "The balance is still not available after %d attempts, next attempt in %.0f s: %s",
                    attempts,
                    delay,
                    error,
                )
            continue

        return True
