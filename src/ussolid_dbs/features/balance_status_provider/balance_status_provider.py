"""Read-only view of the state observed on the serial line."""

import typing

from unitelabs.cdk import Replay, sila

from ussolid_dbs.balance import Balance, LoadState
from ussolid_dbs.io import Cadence, OutputMode, Unit, WeighingMode

PER_SECOND = sila.constraints.Unit(label="1/s", components=[sila.constraints.UnitComponent(unit="Second", exponent=-1)])

CADENCE_VALUES = [cadence.value for cadence in Cadence]
WEIGHING_MODE_VALUES = [mode.value for mode in WeighingMode]
LOAD_STATE_VALUES = [state.value for state in LoadState]
OUTPUT_MODE_VALUES = [mode.value for mode in OutputMode]
UNIT_CODES = [unit.code for unit in Unit]


class BalanceStatusProvider(sila.Feature):
    """
    Report the observed state of the balance, read-only.

    The balance sends one reading about ten times per second and accepts no commands, so everything
    here is derived from what arrives on the serial line: whether the connection is open, the rhythm
    of the readings, the weighing mode and the unit selected on the balance panel, overload and
    underload, and the reading rate. The output mode and the model come from the server configuration
    because the balance does not report them.
    """

    def __init__(self, balance: Balance) -> None:
        super().__init__(
            originator="ca.accelerationconsortium", category="weighing", version="1.0", maturity_level="Draft"
        )
        self._balance = balance

    @sila.ObservableProperty()
    async def subscribe_connected(self) -> sila.Stream[bool]:
        """
        Report whether the connection to the balance is open.

        False while the balance is switched off, unplugged or not yet found; the server keeps trying to
        connect in the background and the value becomes True as soon as readings arrive.
        """

        return self._balance.connected.subscribe(replay=Replay.CURRENT)

    @sila.ObservableProperty()
    async def subscribe_cadence(self) -> sila.Stream[typing.Annotated[str, sila.constraints.Set(CADENCE_VALUES)]]:
        """
        Report the rhythm in which readings arrive.

        Streaming means about ten readings per second as in continuous output mode. Sporadic means
        single readings with long gaps, as in key output mode. Silent means no reading for a few
        seconds: in continuous output mode the balance is then switched off, unplugged on its side, in
        a menu, or set to key output; in key output mode this is normal. Unknown means no reading has
        been seen yet since the connection was opened.
        """

        return self._balance.cadence.subscribe(replay=Replay.CURRENT)

    @sila.ObservableProperty()
    async def subscribe_weighing_mode(
        self,
    ) -> sila.Stream[typing.Annotated[str, sila.constraints.Set(WEIGHING_MODE_VALUES)]]:
        """
        Report what the balance is measuring, as selected with the UNIT and COU keys on its panel.

        Weighing means a mass is displayed and the weighing commands work. In Counting and Percent mode
        the balance displays pieces or a percentage and the weighing commands fail with
        NotInWeighingMode until a mass unit is selected again. The value is known after the first reading.
        """

        return self._balance.weighing_mode.subscribe(replay=Replay.CURRENT)

    @sila.ObservableProperty()
    async def subscribe_display_unit(self) -> sila.Stream[typing.Annotated[str, sila.constraints.Set(UNIT_CODES)]]:
        """
        Report the unit shown on the display of the balance, as its code on the serial line.

        Weights reported by the weighing feature are always converted to gram; this is the unit the
        operator sees on the balance. The value is known after the first reading.
        """

        return self._balance.display_unit.subscribe(replay=Replay.CURRENT)

    @sila.ObservableProperty()
    async def subscribe_load_state(self) -> sila.Stream[typing.Annotated[str, sila.constraints.Set(LOAD_STATE_VALUES)]]:
        """
        Report whether the load on the pan is within the range of the balance.

        Overload means the load exceeds the capacity: remove weight from the pan, loads above the
        capacity can damage the load cell. Underload means the pan is missing or something lifts it:
        put the pan in place and press TARE on the balance. Normal means the balance displays a value.
        """

        return self._balance.load_state.subscribe(replay=Replay.CURRENT)

    @sila.ObservableProperty()
    async def subscribe_frames_per_second(self) -> sila.Stream[typing.Annotated[float, PER_SECOND]]:
        """
        Report how many readings per second arrive from the balance, averaged over the last two seconds.

        About ten in continuous output mode, zero while the balance is silent. Sampled once a second.
        """

        return self._balance.frames_per_second.subscribe()

    @sila.UnobservableProperty()
    async def output_mode(self) -> typing.Annotated[str, sila.constraints.Set(OUTPUT_MODE_VALUES)]:
        """
        Report how the balance sends readings, as configured for this server.

        Continuous corresponds to menu C5-0 on the balance, about ten readings per second. Key
        corresponds to menu C5-2, one reading per press of the UNIT key; the weighing commands then
        wait for the operator to press UNIT. The balance does not report its mode, so this value must
        match the panel setting.
        """

        return self._balance.output_mode.value

    @sila.UnobservableProperty()
    async def model(self) -> str:
        """Report the model of the connected balance, as configured for this server; the balance does not report it."""

        return self._balance.model
