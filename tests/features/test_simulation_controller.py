import asyncio
import decimal

import pytest
from unitelabs.cdk.features.core.simulation_controller import (
    SimulationControllerBase,
    StartRealModeFailed,
    StartSimulationModeFailed,
)

from ussolid_dbs.io.simulation import constant, create_simulated_connection, silence

from .conftest import RATE_HZ, Harness, make_config

D = decimal.Decimal


async def failing_connection(protocol_factory, /, **kwargs):
    del protocol_factory, kwargs
    msg = "no such port"
    raise OSError(msg)


class TestDefinition:
    def test_implements_the_core_feature(self, harness: Harness):
        assert isinstance(harness.simulation, SimulationControllerBase)
        assert harness.simulation.fully_qualified_identifier == "org.silastandard/core/SimulationController/v1"
        assert set(harness.simulation.commands) == {"StartSimulationMode", "StartRealMode"}
        assert set(harness.simulation.properties) == {"SimulationMode"}
        assert "StartRealModeFailed" in harness.simulation.commands["StartRealMode"].errors


class TestSwitching:
    async def test_starts_in_simulation_mode(self, harness: Harness):
        assert await harness.simulation.simulation_mode() is True

    async def test_switch_to_real_and_back(self, make_harness):
        harness = await make_harness(
            constant(D("1.0")),
            transport_factory=create_simulated_connection,
            transport_kwargs={"scenario": constant(D("3.0")), "rate_hz": RATE_HZ},
        )
        assert await harness.weighing.get_stable_weight() == pytest.approx(1.0)

        await harness.simulation.start_real_mode()

        assert await harness.simulation.simulation_mode() is False
        assert await harness.weighing.get_stable_weight() == pytest.approx(3.0)

        await harness.simulation.start_simulation_mode()

        assert await harness.simulation.simulation_mode() is True
        assert await harness.weighing.get_stable_weight() == pytest.approx(1.0)

    async def test_real_mode_failure_keeps_the_simulation(self, make_harness):
        harness = await make_harness(constant(D("1.0")), transport_factory=failing_connection, validation_timeout=0.1)

        with pytest.raises(StartRealModeFailed, match="no such port"):
            await harness.simulation.start_real_mode()

        assert await harness.simulation.simulation_mode() is True
        assert await harness.weighing.get_stable_weight() == pytest.approx(1.0)

    async def test_simulation_failure_is_reported(self, make_harness):
        harness = await make_harness(silence(10_000), validation_timeout=0.1)
        assert not harness.balance.is_connected

        with pytest.raises(StartSimulationModeFailed, match="no frame"):
            await harness.simulation.start_simulation_mode()

        assert await harness.simulation.simulation_mode() is True
        assert harness.balance.retrying

    async def test_starts_in_real_mode_when_configured(self, make_harness):
        config = make_config(simulation=False)
        harness = await make_harness(
            config=config,
            transport_factory=create_simulated_connection,
            transport_kwargs={"scenario": constant(D("3.0")), "rate_hz": RATE_HZ},
        )

        assert await harness.simulation.simulation_mode() is False
        assert await harness.weighing.get_stable_weight() == pytest.approx(3.0)

    async def test_weight_subscription_survives_a_switch(self, make_harness):
        harness = await make_harness(
            constant(D("1.0")),
            transport_factory=create_simulated_connection,
            transport_kwargs={"scenario": constant(D("3.0")), "rate_hz": RATE_HZ},
        )
        stream = await harness.weighing.subscribe_weight()
        assert await asyncio.wait_for(anext(stream), timeout=2.0) == pytest.approx(1.0)

        await harness.simulation.start_real_mode()

        value = await asyncio.wait_for(anext(stream), timeout=2.0)
        await stream.aclose()
        assert value == pytest.approx(3.0)
