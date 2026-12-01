"""The SiLA core simulation controller, switching the balance facade between serial port and simulation."""

import typing

from unitelabs.cdk.features.core.simulation_controller import (
    SimulationControllerBase,
    StartRealModeFailed,
    StartSimulationModeFailed,
)

from ussolid_dbs.balance import Balance
from ussolid_dbs.io import BalanceError


class SimulationController(SimulationControllerBase):
    """
    Switch the server between the real balance and a simulated one.

    In real mode readings come from the balance on the serial port. In simulation mode they come from
    a built-in simulation of the serial stream: a load settling on the pan and resting there, so every
    feature of the server behaves as with a real balance. Switching clears the zero offset and the
    tare weight stored by the server, because they belonged to the previous source of readings.
    """

    def __init__(self, balance: Balance) -> None:
        super().__init__()
        self._balance = balance

    @typing.override
    async def start_simulation_mode(self) -> None:
        """
        Set the SiLA Server to run in Simulation Mode, i.e. all following commands are executed in simulation mode.

        The serial connection is closed and readings come from the built-in simulation from now on.
        Subscriptions to weights and status values continue with simulated values.

        The simulation mode can be stopped by issuing the 'Start Real Mode' command.

        Raises:
          StartSimulationModeFailed: The simulation could not be started; the message says why.
        """

        try:
            await self._balance.switch_to_simulation()
        except BalanceError as error:
            raise StartSimulationModeFailed(str(error)) from error

    @typing.override
    async def start_real_mode(self) -> None:
        """
        Set the SiLA Server to run in real mode.

        The serial port is opened and readings come from the balance from now on. Subscriptions to
        weights and status values continue with real values. Nothing changes if the balance is already
        in use.

        The Real Mode can be stopped by issuing the 'Start Simulation Mode' command.

        Raises:
          StartRealModeFailed: The balance could not be opened: no matching serial port was found, the
            port could not be opened, or no reading arrived. Check that the balance is switched on,
            plugged in and set to the configured output mode, then try again. The server stays in its
            current mode.
        """

        try:
            await self._balance.switch_to_real()
        except BalanceError as error:
            raise StartRealModeFailed(str(error)) from error

    @typing.override
    async def simulation_mode(self) -> bool:
        """Report whether or not the SiLA Server is in Simulation Mode."""

        return self._balance.simulation_mode
