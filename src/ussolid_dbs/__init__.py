import collections.abc

from unitelabs.cdk import Connector

from .balance import Balance, LoadState, NotInWeighingMode
from .config import BalanceConfig, SerialConfig, WeighingConfig, __version__
from .features import BalanceStatusProvider, SimulationController, WeighingService

__all__ = [
    "Balance",
    "BalanceConfig",
    "BalanceStatusProvider",
    "LoadState",
    "NotInWeighingMode",
    "SerialConfig",
    "SimulationController",
    "WeighingConfig",
    "WeighingService",
    "__version__",
    "create_app",
]


async def create_app(config: BalanceConfig) -> collections.abc.AsyncGenerator[Connector]:
    """
    Create the connector application.

    The balance facade owns the connection: it opens the serial port, or the simulation when the
    configuration says so, and keeps trying in the background when the balance is not available, so
    the server always starts. The features are registered before the connection is opened.

    Args:
      config: The connector configuration.

    Yields:
      The connector.
    """

    balance = Balance(config)
    app = Connector(config)
    app.register(WeighingService(balance))
    app.register(BalanceStatusProvider(balance))
    app.register(SimulationController(balance))

    await balance.start()
    try:
        yield app
    finally:
        await balance.stop()
