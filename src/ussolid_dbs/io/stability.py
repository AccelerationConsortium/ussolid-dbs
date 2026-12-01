"""
Software stability detection.

The frame of a USS-DBS balance carries no stability flag, so stability is derived from the stream: a
reading is stable when the last `window` readings agree within `tolerance`, span at least `min_span`
seconds and are recent.
"""

import collections
import dataclasses
import decimal
import time

from .reading import Reading

MIN_STABILITY_WINDOW = 2
"""The fewest readings that can agree with each other."""


@dataclasses.dataclass(frozen=True)
class StabilityConfig:
    """
    Criteria for calling a reading stable.

    The defaults suit the USS-DBS51: 0.1 g resolution, about ten frames per second, roughly 1.5 s to
    settle. Ten agreeing frames cover about 0.9 s.

    Attributes:
      window: How many consecutive readings must agree.
      tolerance: Largest allowed difference between the highest and lowest reading in the window, in
        the unit of the readings.
      min_span: Smallest time in seconds the window must cover, so a burst of frames cannot fake stability.
      max_age: Oldest acceptable age in seconds of the newest reading when stability is evaluated.
    """

    window: int = 10
    tolerance: decimal.Decimal = decimal.Decimal("0.1")
    min_span: float = 0.5
    max_age: float = 2.0

    def __post_init__(self) -> None:
        if self.window < MIN_STABILITY_WINDOW:
            msg = f"The stability window must hold at least 2 readings, got {self.window}."
            raise ValueError(msg)
        if self.tolerance < 0:
            msg = f"The stability tolerance must not be negative, got {self.tolerance}."
            raise ValueError(msg)
        if self.min_span < 0 or self.max_age <= 0:
            msg = f"min_span must not be negative and max_age must be positive, got {self.min_span}, {self.max_age}."
            raise ValueError(msg)


class StabilityDetector:
    """
    Detect stable readings in a stream.

    Args:
      config: The criteria to apply, defaults to `StabilityConfig()`.
    """

    def __init__(self, config: StabilityConfig | None = None) -> None:
        self.config = config or StabilityConfig()
        self._window: collections.deque[Reading] = collections.deque(maxlen=self.config.window)

    @property
    def window(self) -> tuple[Reading, ...]:
        """The readings currently under consideration, oldest first."""

        return tuple(self._window)

    def reset(self) -> None:
        """Forget all readings, for example after a unit change or a reconnect."""

        self._window.clear()

    def push(self, reading: Reading, *, now: float | None = None) -> Reading | None:
        """
        Add a reading and report whether the stream is stable.

        A reading in another unit than the previous one starts a new window.

        Args:
          reading: The newest reading.
          now: The current monotonic time in seconds, defaults to `time.monotonic()`.

        Returns:
          The newest reading if the stream is stable now, otherwise None.
        """

        if self._window and self._window[-1].unit is not reading.unit:
            self._window.clear()

        self._window.append(reading)
        self._drop_stale(reading.monotonic)

        if len(self._window) < self.config.window:
            return None

        current_time = time.monotonic() if now is None else now
        if current_time - reading.monotonic > self.config.max_age:
            return None

        values = [item.value for item in self._window]
        if max(values) - min(values) > self.config.tolerance:
            return None

        span = self._window[-1].monotonic - self._window[0].monotonic
        if span < self.config.min_span:
            return None

        return reading

    def _drop_stale(self, newest: float) -> None:
        """
        Remove readings that are too old relative to the newest one.

        Args:
          newest: Monotonic time of the newest reading in seconds.
        """

        while self._window and newest - self._window[0].monotonic > self.config.max_age:
            self._window.popleft()
