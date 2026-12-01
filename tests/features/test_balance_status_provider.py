"""
Tests of the status feature.

The decorated properties are called unbound (`BalanceStatusProvider.subscribe_connected(status)`): the
CDK types a decorated method as a protocol whose `__call__` takes `self` explicitly, and at runtime the
attribute is the plain function, so this is both the typed and the working way to call them directly.
"""

import asyncio
import decimal

from unitelabs.cdk import sila

from ussolid_dbs import BalanceStatusProvider, LoadState
from ussolid_dbs.io import Cadence, OutputMode, Unit, WeighingMode
from ussolid_dbs.io.simulation import chain, constant, overload, silence

from .conftest import Harness, constraints_of, make_config

D = decimal.Decimal
Status = BalanceStatusProvider


async def first(subscription):
    try:
        return await asyncio.wait_for(anext(subscription), timeout=2.0)
    finally:
        subscription.terminate()


async def take(subscription, count: int) -> list:
    try:
        return [await asyncio.wait_for(anext(subscription), timeout=2.0) for _ in range(count)]
    finally:
        subscription.terminate()


async def take_until(subscription, last) -> list:
    """Collect values until `last` arrives, for at most a few seconds."""

    seen = []

    async def drain() -> None:
        async for value in subscription:
            seen.append(value)
            if value == last:
                return

    try:
        await asyncio.wait_for(drain(), timeout=3.0)
    finally:
        subscription.terminate()
    return seen


def set_values(feature: BalanceStatusProvider, identifier: str) -> list[str]:
    constraints = constraints_of(feature.properties[identifier].data_type)
    (constraint,) = [c for c in constraints if isinstance(c, sila.constraints.Set)]
    return [value.value for value in constraint.values]


class TestDefinition:
    def test_identifier(self, harness: Harness):
        assert (
            harness.status.fully_qualified_identifier == "ca.accelerationconsortium/weighing/BalanceStatusProvider/v1"
        )

    def test_identifiers_follow_the_naming_rules(self, harness: Harness):
        assert set(harness.status.properties) == {
            "Connected",
            "Cadence",
            "WeighingMode",
            "DisplayUnit",
            "LoadState",
            "FramesPerSecond",
            "OutputMode",
            "Model",
        }
        assert harness.status.commands == {}
        for identifier in harness.status.properties:
            assert not identifier.startswith(("Get", "Subscribe"))
            assert "Gram" not in identifier
            assert "Hz" not in identifier

    def test_set_constraints_match_the_enums(self, harness: Harness):
        assert set_values(harness.status, "Cadence") == [c.value for c in Cadence]
        assert set_values(harness.status, "WeighingMode") == [m.value for m in WeighingMode]
        assert set_values(harness.status, "LoadState") == [s.value for s in LoadState]
        assert set_values(harness.status, "OutputMode") == [m.value for m in OutputMode]
        assert set_values(harness.status, "DisplayUnit") == [u.code for u in Unit]

    def test_frames_per_second_has_a_unit(self, harness: Harness):
        constraints = constraints_of(harness.status.properties["FramesPerSecond"].data_type)
        (unit,) = [c for c in constraints if isinstance(c, sila.constraints.Unit)]
        assert unit.label == "1/s"
        assert unit.components[0].unit == "Second"
        assert unit.components[0].exponent == -1

    def test_descriptions_speak_to_the_operator(self, harness: Harness):
        assert "switched off" in harness.status.properties["Cadence"].description
        assert "remove weight" in harness.status.properties["LoadState"].description
        assert "C5-0" in harness.status.properties["OutputMode"].description


class TestValues:
    async def test_connected(self, harness: Harness):
        assert await first(await Status.subscribe_connected(harness.status)) is True

    async def test_connected_without_balance(self, make_harness):
        config = make_config(simulation=False)
        config.serial.port = "/dev/does-not-exist-for-this-test"
        harness = await make_harness(config=config, validation_timeout=0.1)

        assert await first(await Status.subscribe_connected(harness.status)) is False

    async def test_cadence(self, harness: Harness):
        await asyncio.sleep(0.3)

        assert await first(await Status.subscribe_cadence(harness.status)) == Cadence.STREAMING

    async def test_cadence_becomes_silent(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=10), silence(10_000)))

        seen = await take_until(await Status.subscribe_cadence(harness.status), Cadence.SILENT)

        assert seen[-2:] == [Cadence.STREAMING, Cadence.SILENT]

    async def test_weighing_mode_and_display_unit(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=10), constant(D("3"), unit=Unit.PIECES)))
        modes = await Status.subscribe_weighing_mode(harness.status)
        units = await Status.subscribe_display_unit(harness.status)

        seen_modes = await take(modes, 2)
        seen_units = await take(units, 2)

        assert seen_modes == [WeighingMode.WEIGHING, WeighingMode.COUNTING]
        assert seen_units == ["g", "PCS"]

    async def test_load_state_goes_through_an_overload(self, make_harness):
        harness = await make_harness(chain(constant(D("1"), count=10), overload(count=10), constant(D("2"))))

        seen = await take(await Status.subscribe_load_state(harness.status), 3)

        assert seen == [LoadState.NORMAL, LoadState.OVERLOAD, LoadState.NORMAL]

    async def test_frames_per_second(self, make_harness):
        harness = await make_harness(constant(D("1")), rate_hz=10.0)
        await asyncio.sleep(1.2)

        rate = await first(await Status.subscribe_frames_per_second(harness.status))

        assert 5 <= rate <= 15

    async def test_output_mode_and_model(self, harness: Harness):
        assert await Status.output_mode(harness.status) == "Continuous"
        assert await Status.model(harness.status) == "USS-DBS51"

    async def test_output_mode_and_model_follow_the_configuration(self, make_harness):
        config = make_config()
        config.weighing.output_mode = "Key"
        config.weighing.model = "USS-DBS30"
        harness = await make_harness(config=config)

        assert await Status.output_mode(harness.status) == "Key"
        assert await Status.model(harness.status) == "USS-DBS30"
