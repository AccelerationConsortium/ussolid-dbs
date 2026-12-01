import dataclasses
import decimal

from ussolid_dbs.io import Unit, UnitKind, WeighingMode

from .helpers import make_reading


class TestReading:
    def test_mass_reading(self):
        reading = make_reading("12.3", 1.0)

        assert reading.value_in_gram == decimal.Decimal("12.3")
        assert reading.kind is UnitKind.MASS
        assert reading.mode is WeighingMode.WEIGHING
        assert reading.is_mass

    def test_kilogram_reading_converts(self):
        reading = make_reading("1.234", 1.0, Unit.KILOGRAM)

        assert reading.value_in_gram == decimal.Decimal("1234.000")

    def test_count_reading(self):
        reading = make_reading("42", 1.0, Unit.PIECES)

        assert reading.value_in_gram is None
        assert reading.kind is UnitKind.COUNT
        assert reading.mode is WeighingMode.COUNTING
        assert not reading.is_mass

    def test_percent_reading(self):
        reading = make_reading("100.0", 1.0, Unit.PERCENT)

        assert reading.value_in_gram is None
        assert reading.mode is WeighingMode.PERCENT

    def test_is_frozen_and_hashable(self):
        reading = make_reading("1.0", 1.0)

        assert hash(reading) == hash(make_reading("1.0", 1.0))
        assert dataclasses.replace(reading, value=decimal.Decimal("2.0")).value == decimal.Decimal("2.0")
        assert reading.value == decimal.Decimal("1.0")

    def test_equality_includes_timestamps(self):
        """Two frames with the same value are distinct events, so subjects must not deduplicate them."""

        first = make_reading("1.0", 1.0)
        second = make_reading("1.0", 1.1)

        assert first != second
        assert first == make_reading("1.0", 1.0)
