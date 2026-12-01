import asyncio
import decimal

import pytest
from sila.framework.data_types import Boolean
from unitelabs.cdk import sila
from unitelabs.cdk.features.weighing.weighing_service import WeighingServiceBase
from unitelabs.cdk.features.weighing.weighing_service.weighing_service_base import Overloaded, Underloaded, Unstable

from ussolid_dbs import NotInWeighingMode
from ussolid_dbs.io import DeviceNotConnected, NoReading, Unit, UnsupportedUnit
from ussolid_dbs.io.simulation import chain, constant, drift, overload, settle, silence, underload

from .conftest import Harness, constraints_of

D = decimal.Decimal


async def first(stream) -> float:
    try:
        return await asyncio.wait_for(anext(stream), timeout=2.0)
    finally:
        await stream.aclose()


async def drain(stream, limit: int) -> None:
    """Read up to `limit` values, each within 2 s, so that an error ending the stream is raised."""

    for _ in range(limit):
        await asyncio.wait_for(anext(stream), timeout=2.0)


async def collect(stream, count: int) -> list[float]:
    try:
        return [await asyncio.wait_for(anext(stream), timeout=2.0) for _ in range(count)]
    finally:
        await stream.aclose()


class TestDefinition:
    def test_implements_the_published_feature(self, harness: Harness):
        assert isinstance(harness.weighing, WeighingServiceBase)
        assert harness.weighing.fully_qualified_identifier == "io.unitelabs/weighing/WeighingService/v1"
        assert set(harness.weighing.commands) == {
            "ClearTareWeight",
            "GetStableWeight",
            "SetTareWeight",
            "Tare",
            "TareStable",
            "Zero",
            "ZeroStable",
        }
        assert set(harness.weighing.properties) == {"TareWeight", "Weight"}

    def test_errors_are_declared(self, harness: Harness):
        expected = {
            "Unstable",
            "Overloaded",
            "Underloaded",
            "NotInWeighingMode",
            "UnsupportedUnit",
            "DeviceNotConnected",
            "NoReading",
        }
        assert set(harness.weighing.commands["GetStableWeight"].errors) == expected
        assert set(harness.weighing.commands["TareStable"].errors) == expected
        assert set(harness.weighing.commands["ZeroStable"].errors) == expected
        assert set(harness.weighing.commands["Tare"].errors) == expected - {"Unstable"}
        assert set(harness.weighing.commands["Zero"].errors) == expected - {"Unstable"}
        assert set(harness.weighing.properties["Weight"].errors) == expected - {"Unstable"}
        assert harness.weighing.commands["SetTareWeight"].errors == {}

    def test_error_descriptions_name_a_remedy(self, harness: Harness):
        for error in harness.weighing.commands["GetStableWeight"].errors.values():
            assert len(error.description) > 40, error.identifier

    async def test_tare_weight_is_constrained_to_non_negative(self, harness: Harness):
        await harness.weighing.on_before_start()

        constraints = constraints_of(harness.weighing.commands["SetTareWeight"].parameters["tare_weight"].data_type)
        minimal = [c for c in constraints if isinstance(c, sila.constraints.MinimalInclusive)]
        assert len(minimal) == 1
        assert minimal[0].value.value == 0.0

    def test_nothing_returns_a_success_flag(self, harness: Harness):
        for command in harness.weighing.commands.values():
            for response in command.responses.values():
                assert response.data_type is not Boolean, command.identifier


class TestGetStableWeight:
    async def test_returns_the_settled_value(self, make_harness):
        harness = await make_harness(settle(D("0"), D("25.4")))

        assert await harness.weighing.get_stable_weight() == pytest.approx(25.4)

    async def test_drift_is_unstable(self, make_harness):
        harness = await make_harness(drift(D("0"), D("0.2")))

        with pytest.raises(Unstable, match="stable"):
            await harness.weighing.get_stable_weight()

    async def test_overload(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=5), overload()))
        await asyncio.sleep(0.3)

        with pytest.raises(Overloaded, match="overload"):
            await harness.weighing.get_stable_weight()

    async def test_underload(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=5), underload()))
        await asyncio.sleep(0.3)

        with pytest.raises(Underloaded, match="underload"):
            await harness.weighing.get_stable_weight()

    async def test_counting_mode(self, make_harness):
        harness = await make_harness(constant(D("12"), unit=Unit.PIECES))

        with pytest.raises(NotInWeighingMode, match="UNIT key"):
            await harness.weighing.get_stable_weight()

    async def test_percent_mode(self, make_harness):
        harness = await make_harness(constant(D("50.0"), unit=Unit.PERCENT))

        with pytest.raises(NotInWeighingMode, match="percent"):
            await harness.weighing.get_stable_weight()

    async def test_unit_without_gram_factor(self, make_harness):
        harness = await make_harness(constant(D("3.0"), unit=Unit.TAR))

        with pytest.raises(UnsupportedUnit, match="TAR"):
            await harness.weighing.get_stable_weight()

    async def test_closed_balance(self, harness: Harness):
        await harness.balance.stop()

        with pytest.raises(DeviceNotConnected):
            await harness.weighing.get_stable_weight()

    async def test_silent_balance(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=10), silence(10_000)))
        await asyncio.sleep(0.8)

        with pytest.raises(NoReading, match="stopped sending"):
            await harness.weighing.get_stable_weight()


class TestSubscribeWeight:
    async def test_yields_net_weights(self, make_harness):
        harness = await make_harness(constant(D("7.5")))

        assert await first(await harness.weighing.subscribe_weight()) == pytest.approx(7.5)

    async def test_tare_then_subscribe_yields_zero(self, make_harness):
        harness = await make_harness(settle(D("0"), D("25.4")))

        assert await harness.weighing.tare_stable() == pytest.approx(25.4)

        assert await first(await harness.weighing.subscribe_weight()) == pytest.approx(0.0, abs=0.2)

    async def test_values_are_sent_on_change_only(self, make_harness):
        harness = await make_harness(
            chain(constant(D("1.0"), count=20), constant(D("2.0"), count=20), constant(D("3.0")))
        )

        values = await collect(await harness.weighing.subscribe_weight(), 3)

        assert values == [pytest.approx(1.0), pytest.approx(2.0), pytest.approx(3.0)]

    async def test_ends_with_overloaded(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=10), overload()))
        stream = await harness.weighing.subscribe_weight()

        with pytest.raises(Overloaded):
            await drain(stream, 50)
        await stream.aclose()

    async def test_ends_with_not_in_weighing_mode(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=10), constant(D("4"), unit=Unit.PIECES)))
        stream = await harness.weighing.subscribe_weight()

        with pytest.raises(NotInWeighingMode):
            await drain(stream, 50)
        await stream.aclose()

    async def test_raises_immediately_when_disconnected(self, harness: Harness):
        await harness.balance.stop()

        with pytest.raises(DeviceNotConnected):
            await harness.weighing.subscribe_weight()


class TestTare:
    async def test_tare_returns_the_stored_value(self, make_harness):
        harness = await make_harness(constant(D("10.0")))
        await asyncio.sleep(0.1)

        assert await harness.weighing.tare() == pytest.approx(10.0)
        assert await first(await harness.weighing.subscribe_tare_weight()) == pytest.approx(10.0)
        assert await harness.weighing.get_stable_weight() == pytest.approx(0.0)

    async def test_set_tare_weight(self, make_harness):
        harness = await make_harness(constant(D("10.0")))

        harness.weighing.set_tare_weight(5.0)

        assert await first(await harness.weighing.subscribe_tare_weight()) == pytest.approx(5.0)
        assert await harness.weighing.get_stable_weight() == pytest.approx(5.0)

    async def test_clear_tare_weight(self, make_harness):
        harness = await make_harness(constant(D("10.0")))
        harness.weighing.set_tare_weight(5.0)

        harness.weighing.clear_tare_weight()

        assert await first(await harness.weighing.subscribe_tare_weight()) == pytest.approx(0.0)
        assert await harness.weighing.get_stable_weight() == pytest.approx(10.0)

    async def test_tare_stable_is_unstable_on_drift(self, make_harness):
        harness = await make_harness(drift(D("0"), D("0.2")))

        with pytest.raises(Unstable):
            await harness.weighing.tare_stable()

    async def test_tare_in_counting_mode(self, make_harness):
        harness = await make_harness(constant(D("4"), unit=Unit.PIECES))

        with pytest.raises(NotInWeighingMode):
            await harness.weighing.tare()


class TestZero:
    async def test_zero_clears_the_tare(self, make_harness):
        harness = await make_harness(constant(D("10.0")))
        harness.weighing.set_tare_weight(5.0)

        await harness.weighing.zero()

        assert await first(await harness.weighing.subscribe_tare_weight()) == pytest.approx(0.0)
        assert await harness.weighing.get_stable_weight() == pytest.approx(0.0)

    async def test_zero_stable(self, make_harness):
        harness = await make_harness(settle(D("3"), D("10.0")))

        await harness.weighing.zero_stable()

        assert await harness.weighing.get_stable_weight() == pytest.approx(0.0)

    async def test_zero_stable_is_unstable_on_drift(self, make_harness):
        harness = await make_harness(drift(D("0"), D("0.2")))

        with pytest.raises(Unstable):
            await harness.weighing.zero_stable()

    async def test_zero_on_overload(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=5), overload()))
        await asyncio.sleep(0.3)

        with pytest.raises(Overloaded):
            await harness.weighing.zero()


class TestPublishedErrors:
    """Every endpoint raises the error classes of the base feature, not the I/O layer's."""

    async def test_subscribe_weight_ends_with_underloaded(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=10), underload()))
        stream = await harness.weighing.subscribe_weight()

        with pytest.raises(Underloaded):
            await drain(stream, 50)
        await stream.aclose()

    @pytest.mark.parametrize(("fault", "error"), [(overload, Overloaded), (underload, Underloaded)])
    async def test_commands_raise_the_published_fault(self, make_harness, fault, error):
        harness = await make_harness(chain(constant(D("1"), count=5), fault()))
        await asyncio.sleep(0.3)
        commands = [
            harness.weighing.get_stable_weight,
            harness.weighing.tare,
            harness.weighing.tare_stable,
            harness.weighing.zero,
            harness.weighing.zero_stable,
        ]

        for command in commands:
            with pytest.raises(error, match="Raw frame"):
                await command()

    async def test_errors_carry_the_situation(self, make_harness):
        harness = await make_harness(drift(D("0"), D("0.2")))

        with pytest.raises(Unstable, match=r"within 1\.0 s"):
            await harness.weighing.get_stable_weight()
