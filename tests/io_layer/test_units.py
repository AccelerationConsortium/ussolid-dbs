import decimal

import pytest

from ussolid_dbs.io import Unit, UnitKind, to_gram


class TestUnit:
    def test_codes_are_unique(self):
        codes = [unit.code for unit in Unit]

        assert len(codes) == len(set(codes))

    def test_codes_fit_the_unit_field(self):
        assert all(1 <= len(unit.code) <= 3 for unit in Unit)

    @pytest.mark.parametrize("unit", list(Unit))
    def test_from_code_round_trips(self, unit: Unit):
        assert Unit.from_code(unit.code) is unit

    def test_from_code_ignores_padding(self):
        assert Unit.from_code("g  ") is Unit.GRAM
        assert Unit.from_code(" kg") is Unit.KILOGRAM

    def test_from_code_falls_back_to_case_insensitive_match(self):
        assert Unit.from_code("pcs") is Unit.PIECES
        assert Unit.from_code("gn ") is Unit.GRAIN

    def test_from_code_unknown(self):
        assert Unit.from_code("xyz") is None
        assert Unit.from_code("") is None

    def test_kinds(self):
        assert Unit.GRAM.kind is UnitKind.MASS
        assert Unit.PIECES.kind is UnitKind.COUNT
        assert Unit.PERCENT.kind is UnitKind.PERCENT
        assert Unit.GRAM.is_mass
        assert not Unit.PIECES.is_mass

    def test_enum_values_are_stable_strings(self):
        assert UnitKind.MASS.value == "Mass"
        assert UnitKind.COUNT.value == "Count"
        assert UnitKind.PERCENT.value == "Percent"


class TestToGram:
    @pytest.mark.parametrize(
        ("unit", "grams"),
        [
            (Unit.GRAM, "1"),
            (Unit.KILOGRAM, "1000"),
            (Unit.CARAT, "0.2"),
            (Unit.OUNCE, "28.349523125"),
            (Unit.POUND, "453.59237"),
            (Unit.TROY_OUNCE, "31.1034768"),
            (Unit.PENNYWEIGHT, "1.55517384"),
            (Unit.GRAIN, "0.06479891"),
            (Unit.DRAM, "1.7718451953125"),
            (Unit.MOMME, "3.75"),
            (Unit.TAEL_HONG_KONG, "37.799364167"),
            (Unit.TAEL_TAIWAN, "37.5"),
            (Unit.TAEL_JAPAN, "37.5"),
            (Unit.TOLA, "11.6638038"),
        ],
    )
    def test_known_factors_are_exact(self, unit: Unit, grams: str):
        assert to_gram(decimal.Decimal(1), unit) == decimal.Decimal(grams)
        assert to_gram(decimal.Decimal("2.5"), unit) == decimal.Decimal("2.5") * decimal.Decimal(grams)

    @pytest.mark.parametrize("unit", [Unit.TAR, Unit.PKT, Unit.TMR, Unit.GSM, Unit.PERCENT, Unit.PIECES])
    def test_unknown_or_non_mass_units_convert_to_none(self, unit: Unit):
        assert to_gram(decimal.Decimal(1), unit) is None

    def test_negative_values_keep_their_sign(self):
        assert to_gram(decimal.Decimal("-1.5"), Unit.KILOGRAM) == decimal.Decimal(-1500)
