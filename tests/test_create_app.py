import asyncio

import pytest
from unitelabs.cdk import Connector
from unitelabs.cdk.features.core.sila_service import SiLAService

from ussolid_dbs import (
    BalanceConfig,
    BalanceStatusProvider,
    SerialConfig,
    SimulationController,
    WeighingService,
    create_app,
)


async def first(subscription):
    try:
        return await asyncio.wait_for(anext(subscription), timeout=2.0)
    finally:
        subscription.terminate()


async def test_simulated_app_registers_the_features():
    generator = create_app(BalanceConfig(simulation=True, discovery=None))
    app = await anext(generator)
    try:
        assert isinstance(app, Connector)
        assert isinstance(app.get_feature(WeighingService), WeighingService)
        assert isinstance(app.get_feature(BalanceStatusProvider), BalanceStatusProvider)
        assert isinstance(app.get_feature(SimulationController), SimulationController)
        assert isinstance(app.get_feature(SiLAService), SiLAService)
        assert await app.get_feature(SimulationController).simulation_mode() is True
        status = app.get_feature(BalanceStatusProvider)
        assert await first(await BalanceStatusProvider.subscribe_connected(status)) is True
        assert await app.get_feature(WeighingService).get_stable_weight() == pytest.approx(25.4)
    finally:
        await generator.aclose()


async def test_app_starts_without_a_balance():
    config = BalanceConfig(
        simulation=False,
        discovery=None,
        serial=SerialConfig(port="/dev/does-not-exist-for-this-test", reconnect_delay=0.2),
    )
    generator = create_app(config)
    app = await anext(generator)
    try:
        status = app.get_feature(BalanceStatusProvider)
        assert await first(await BalanceStatusProvider.subscribe_connected(status)) is False
        assert await app.get_feature(SimulationController).simulation_mode() is False
    finally:
        await generator.aclose()


async def test_shutdown_leaves_no_tasks_behind():
    generator = create_app(BalanceConfig(simulation=True, discovery=None))
    await anext(generator)

    await generator.aclose()
    await asyncio.sleep(0.1)

    assert asyncio.all_tasks() == {asyncio.current_task()}
