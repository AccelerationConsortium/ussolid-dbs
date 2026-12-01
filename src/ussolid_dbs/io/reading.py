"""A single reading as transmitted by the balance."""

import dataclasses
import datetime as dt
import decimal

from .modes import WeighingMode
from .units import Unit, UnitKind, to_gram


@dataclasses.dataclass(frozen=True)
class Reading:
    """
    One value frame from the balance, exactly as shown on its display.

    The value is net of whatever tare the operator set on the panel; the connector cannot tell whether a
    tare is active.

    Attributes:
      value: The displayed value in `unit`, exact to the resolution of the balance.
      unit: The unit the value is in.
      raw: The 14 raw bytes of the frame.
      monotonic: Monotonic time in seconds at which the frame was received.
      received_at: Wall clock time at which the frame was received, timezone aware.
    """

    value: decimal.Decimal
    unit: Unit
    raw: bytes
    monotonic: float
    received_at: dt.datetime

    @property
    def value_in_gram(self) -> decimal.Decimal | None:
        """The value converted to grams, or None if the unit is not a mass unit or its factor is unknown."""

        return to_gram(self.value, self.unit)

    @property
    def kind(self) -> UnitKind:
        """What the value measures."""

        return self.unit.kind

    @property
    def mode(self) -> WeighingMode:
        """The weighing mode the balance was in when the frame was sent."""

        return WeighingMode.from_unit(self.unit)

    @property
    def is_mass(self) -> bool:
        """Whether the value is a mass."""

        return self.unit.is_mass
