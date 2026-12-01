"""
Fixtures for the feature tests.

Every test gets a connector with the three features registered on a `Balance` facade that plays a
simulated scenario at 50 Hz, so stable readings arrive within a fraction of a second. Endpoints are
called directly on the feature instances; no SiLA server is started.
"""

import collections.abc
import dataclasses
import typing

import pytest
from unitelabs.cdk import Connector

from ussolid_dbs import (
    Balance,
    BalanceConfig,
    BalanceStatusProvider,
    SerialConfig,
    SimulationController,
    WeighingConfig,
    WeighingService,
)
from ussolid_dbs.balance import default_scenario
from ussolid_dbs.io import CadenceConfig
from ussolid_dbs.io.simulation import Scenario

RATE_HZ = 50.0
FAST_CADENCE = CadenceConfig(window=5, streaming_max_gap=0.1, sporadic_min_gap=0.2, silence_timeout=0.4)


@dataclasses.dataclass
class Harness:
    """A connector with registered features and the facade they share."""

    app: Connector
    balance: Balance
    weighing: WeighingService
    status: BalanceStatusProvider
    simulation: SimulationController


def make_config(*, simulation: bool = True) -> BalanceConfig:
    """Build a configuration with short timeouts that starts in simulation mode unless told otherwise."""

    return BalanceConfig(
        discovery=None,
        simulation=simulation,
        serial=SerialConfig(port="simulated", reconnect_delay=0.05),
        weighing=WeighingConfig(stable_timeout=1.0, reading_timeout=0.5, stability_window=5, stability_min_span=0.05),
    )


def constraints_of(data_type: typing.Any) -> list[typing.Any]:
    """Read the constraints of a SiLA data type; the sila framework does not type the attribute."""

    return list(data_type.constraints)


@pytest.fixture
async def make_harness() -> collections.abc.AsyncIterator[
    collections.abc.Callable[..., collections.abc.Awaitable[Harness]]
]:
    created: list[Balance] = []

    async def _make(scenario: Scenario | None = None, **balance_kwargs) -> Harness:
        config = balance_kwargs.pop("config", None) or make_config()
        balance_kwargs.setdefault("scenario_factory", lambda: scenario if scenario is not None else default_scenario())
        balance_kwargs.setdefault("rate_hz", RATE_HZ)
        balance_kwargs.setdefault("validation_timeout", 0.5)
        balance_kwargs.setdefault("cadence", FAST_CADENCE)
        balance = Balance(config, **balance_kwargs)
        created.append(balance)

        app = Connector(config)
        weighing = WeighingService(balance)
        status = BalanceStatusProvider(balance)
        simulation = SimulationController(balance)
        app.register(weighing)
        app.register(status)
        app.register(simulation)

        await balance.start()
        return Harness(app=app, balance=balance, weighing=weighing, status=status, simulation=simulation)

    yield _make

    for balance in created:
        await balance.stop()


@pytest.fixture
async def harness(make_harness) -> Harness:
    return await make_harness()
