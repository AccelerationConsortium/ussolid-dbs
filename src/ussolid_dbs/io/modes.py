"""
Operating modes of the balance and how they are observed.

Three different things are encoded separately because they have different sources:

- `OutputMode` is a panel setting (menu ``C5-0`` continuous, ``C5-2`` key output). The frame carries no
  mode flag and silence cannot be told apart from a switched-off balance, so this mode is configured and
  never inferred.
- `Cadence` is observed from the timing of incoming frames.
- `WeighingMode` is observed from the unit field of every frame.

All enums are string valued so they map one to one onto SiLA string properties with a Set constraint.
"""

import collections
import dataclasses
import enum
import itertools
import statistics

from .units import Unit, UnitKind


class OutputMode(enum.StrEnum):
    """How the balance sends frames, as configured on its panel."""

    CONTINUOUS = "Continuous"
    """Menu ``C5-0``: a frame about every 100 ms."""

    KEY = "Key"
    """Menu ``C5-2``: one frame per press of the UNIT key."""


class Cadence(enum.StrEnum):
    """The frame rhythm observed on the serial line."""

    UNKNOWN = "Unknown"
    """Not enough frames seen yet to classify the rhythm."""

    STREAMING = "Streaming"
    """Frames arrive at a steady, short interval."""

    SPORADIC = "Sporadic"
    """Frames arrive, but with long gaps in between."""

    SILENT = "Silent"
    """No frame has arrived for longer than the silence timeout."""


class WeighingMode(enum.StrEnum):
    """What the balance is measuring, as selected with the UNIT and COU keys."""

    WEIGHING = "Weighing"
    COUNTING = "Counting"
    PERCENT = "Percent"

    @classmethod
    def from_unit(cls, unit: Unit) -> "WeighingMode":
        """
        Derive the weighing mode from the unit the balance reports.

        Args:
          unit: The unit from the frame.

        Returns:
          The weighing mode the unit belongs to.
        """

        if unit.kind is UnitKind.COUNT:
            return cls.COUNTING
        if unit.kind is UnitKind.PERCENT:
            return cls.PERCENT

        return cls.WEIGHING


MIN_CADENCE_WINDOW = 2
"""The fewest frames whose gaps can describe a rhythm."""


@dataclasses.dataclass(frozen=True)
class CadenceConfig:
    """
    Thresholds used to classify the frame rhythm.

    Attributes:
      window: How many consecutive frames are needed to call the rhythm streaming.
      streaming_max_gap: Largest median gap in seconds between frames that still counts as streaming.
      sporadic_min_gap: Smallest gap in seconds before a frame that marks it as sporadic.
      silence_timeout: Seconds without a frame after which the line is considered silent.
    """

    window: int = 5
    streaming_max_gap: float = 0.3
    sporadic_min_gap: float = 1.0
    silence_timeout: float = 2.0

    def __post_init__(self) -> None:
        if self.window < MIN_CADENCE_WINDOW:
            msg = f"Cadence window must be at least 2 frames, got {self.window}."
            raise ValueError(msg)
        if not 0 < self.streaming_max_gap < self.sporadic_min_gap <= self.silence_timeout:
            msg = (
                "Cadence thresholds must satisfy 0 < streaming_max_gap < sporadic_min_gap <= silence_timeout, got "
                f"{self.streaming_max_gap}, {self.sporadic_min_gap}, {self.silence_timeout}."
            )
            raise ValueError(msg)


class CadenceClassifier:
    """
    Classify the frame rhythm from frame arrival times.

    Feed every frame arrival with `observe` and call `tick` periodically so that silence is detected
    even when no frame arrives.

    Args:
      config: The thresholds to use, defaults to `CadenceConfig()`.
    """

    def __init__(self, config: CadenceConfig | None = None) -> None:
        self.config = config or CadenceConfig()
        self._timestamps: collections.deque[float] = collections.deque(maxlen=self.config.window)
        self._last: float | None = None
        self._cadence = Cadence.UNKNOWN

    @property
    def cadence(self) -> Cadence:
        """The current classification."""

        return self._cadence

    def reset(self) -> None:
        """Forget all frames, for example after a reconnect."""

        self._timestamps.clear()
        self._last = None
        self._cadence = Cadence.UNKNOWN

    def observe(self, timestamp: float) -> Cadence:
        """
        Register the arrival of a frame.

        Args:
          timestamp: Monotonic time in seconds at which the frame arrived.

        Returns:
          The classification after taking this frame into account.
        """

        if self._last is not None and timestamp - self._last >= self.config.sporadic_min_gap:
            self._timestamps.clear()
            self._cadence = Cadence.SPORADIC

        self._timestamps.append(timestamp)
        self._last = timestamp

        if len(self._timestamps) >= self.config.window:
            gaps = [later - earlier for earlier, later in itertools.pairwise(self._timestamps)]
            if statistics.median(gaps) <= self.config.streaming_max_gap:
                self._cadence = Cadence.STREAMING

        return self._cadence

    def tick(self, now: float) -> Cadence:
        """
        Re-evaluate the classification without a new frame.

        Args:
          now: The current monotonic time in seconds.

        Returns:
          The classification, which becomes silent once the silence timeout has passed.
        """

        if self._last is None:
            self._cadence = Cadence.UNKNOWN
        elif now - self._last >= self.config.silence_timeout:
            self._cadence = Cadence.SILENT

        return self._cadence
