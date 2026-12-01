"""
Units reported by USS-DBS balances in the unit field (bytes 10 to 12) of every frame.

The unit codes are taken from the UNIT key description in the operating manual. Only ``g`` has been
observed on the wire so far; the spelling of the other codes is the one printed in the manual and is
matched case-insensitively as a fallback until it has been verified against the balance.
"""

import dataclasses
import decimal
import enum


class UnitKind(enum.StrEnum):
    """What a unit measures."""

    MASS = "Mass"
    COUNT = "Count"
    PERCENT = "Percent"


@dataclasses.dataclass(frozen=True)
class UnitSpec:
    """
    Static description of a unit.

    Attributes:
      code: The unit code as it appears on the wire, without padding.
      kind: What the unit measures.
      grams: How many grams one unit is, or None if the unit is not a mass unit or the factor is unknown.
      description: A human readable name.
    """

    code: str
    kind: UnitKind
    grams: decimal.Decimal | None
    description: str


class Unit(enum.Enum):
    """A unit the balance can display and transmit."""

    GRAM = UnitSpec("g", UnitKind.MASS, decimal.Decimal(1), "gram")
    KILOGRAM = UnitSpec("kg", UnitKind.MASS, decimal.Decimal(1000), "kilogram")
    CARAT = UnitSpec("ct", UnitKind.MASS, decimal.Decimal("0.2"), "carat")
    TOLA = UnitSpec("T", UnitKind.MASS, decimal.Decimal("11.6638038"), "tola")
    TAR = UnitSpec("TAR", UnitKind.MASS, None, "TAR (factor unknown)")
    DRAM = UnitSpec("dr", UnitKind.MASS, decimal.Decimal("1.7718451953125"), "dram")
    PKT = UnitSpec("PKT", UnitKind.MASS, None, "PKT (factor unknown)")
    GRAIN = UnitSpec("GN", UnitKind.MASS, decimal.Decimal("0.06479891"), "grain")
    TMR = UnitSpec("TMR", UnitKind.MASS, None, "TMR (factor unknown)")
    GSM = UnitSpec("gsm", UnitKind.MASS, None, "grams per square metre")
    TAEL_JAPAN = UnitSpec("tlJ", UnitKind.MASS, decimal.Decimal("37.5"), "tael (Japan)")
    MOMME = UnitSpec("mo", UnitKind.MASS, decimal.Decimal("3.75"), "momme")
    PENNYWEIGHT = UnitSpec("dwt", UnitKind.MASS, decimal.Decimal("1.55517384"), "pennyweight")
    OUNCE = UnitSpec("oz", UnitKind.MASS, decimal.Decimal("28.349523125"), "ounce")
    POUND = UnitSpec("lb", UnitKind.MASS, decimal.Decimal("453.59237"), "pound")
    TAEL_TAIWAN = UnitSpec("tlT", UnitKind.MASS, decimal.Decimal("37.5"), "tael (Taiwan)")
    TROY_OUNCE = UnitSpec("ozt", UnitKind.MASS, decimal.Decimal("31.1034768"), "troy ounce")
    TAEL_HONG_KONG = UnitSpec("tlH", UnitKind.MASS, decimal.Decimal("37.799364167"), "tael (Hong Kong)")
    PERCENT = UnitSpec("%", UnitKind.PERCENT, None, "percent of the reference weight")
    PIECES = UnitSpec("PCS", UnitKind.COUNT, None, "pieces")

    @property
    def code(self) -> str:
        """The unit code as it appears on the wire, without padding."""

        return self.value.code

    @property
    def kind(self) -> UnitKind:
        """What this unit measures."""

        return self.value.kind

    @property
    def grams(self) -> decimal.Decimal | None:
        """How many grams one unit is, or None if unknown or not a mass unit."""

        return self.value.grams

    @property
    def description(self) -> str:
        """A human readable name of the unit."""

        return self.value.description

    @property
    def is_mass(self) -> bool:
        """Whether this unit measures mass."""

        return self.kind is UnitKind.MASS

    @classmethod
    def from_code(cls, code: str) -> "Unit | None":
        """
        Look up a unit by its wire code.

        Args:
          code: The unit code, with or without padding spaces.

        Returns:
          The matching unit, or None if the code is unknown.
        """

        stripped = code.strip()
        if unit := _BY_CODE.get(stripped):
            return unit

        return _BY_LOWER_CODE.get(stripped.lower())


_BY_CODE: dict[str, Unit] = {unit.code: unit for unit in Unit}
_BY_LOWER_CODE: dict[str, Unit] = {unit.code.lower(): unit for unit in Unit}


def to_gram(value: decimal.Decimal, unit: Unit) -> decimal.Decimal | None:
    """
    Convert a value in the given unit to grams.

    Args:
      value: The value as displayed by the balance.
      unit: The unit the value is in.

    Returns:
      The value in grams, or None if the unit is not a mass unit or its factor is unknown.
    """

    if unit.grams is None:
        return None

    return value * unit.grams
