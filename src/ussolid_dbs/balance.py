"""
The balance as the SiLA features see it.

`Balance` owns the connection to the balance, keeps it open in the background, emulates zero and tare in
software (the balance accepts no commands) and republishes the state of whichever protocol is active,
real or simulated, on subjects that keep their subscribers across a switch.
"""

import asyncio
import collections.abc
import decimal
import enum
import typing

from unitelabs.bus import TransportFactory
from unitelabs.cdk import Publisher, Replay, Subject, Subscription, get_logger

from .config import BalanceConfig
from .io import (
    DEFAULT_VALIDATION_TIMEOUT,
    BalanceError,
    Cadence,
    CadenceConfig,
    DeviceNotConnected,
    FrameError,
    NoReading,
    OutputMode,
    Overloaded,
    Reading,
    SerialSettings,
    StreamSettings,
    UnsupportedUnit,
    UssDbsBalanceProtocol,
    WeighingMode,
    create_balance_serial_connection,
    retry_until_open,
)
from .io.simulation import DEFAULT_RATE_HZ, LoadSequence, Scenario, create_simulated_connection, settle

T = typing.TypeVar("T")

ZERO = decimal.Decimal(0)

SIMULATED_WEIGHT = decimal.Decimal("25.4")
"""Grams the default simulation settles at."""

NET_WEIGHT_BACKLOG = 256
"""Net weights kept for subscribers that fall behind; the oldest are dropped beyond this."""

FRAMES_PER_SECOND_INTERVAL = 1.0
"""Seconds between samples of the frame rate while someone subscribes to it."""


class LoadState(enum.StrEnum):
    """Whether the load on the pan is within the range of the balance."""

    NORMAL = "Normal"
    OVERLOAD = "Overload"
    UNDERLOAD = "Underload"


class NotInWeighingMode(BalanceError):
    """
    The balance is in counting or percent mode and does not display a mass.

    Press the UNIT key on the balance until a mass unit such as g or kg is displayed.
    """


def default_scenario() -> Scenario:
    """
    Build the scenario the simulation plays when none is given.

    Returns:
      A load of 25.4 g settling on the pan within about a second and resting there.
    """

    return settle(ZERO, SIMULATED_WEIGHT)


class Balance:
    """
    Facade over the balance protocol with software zero and tare.

    Args:
      config: The connector configuration.
      transport_factory: How to connect in real mode, defaults to the serial connection. Tests inject
        `create_simulated_connection` here to simulate the real mode as well.
      transport_kwargs: Extra keyword arguments for `transport_factory`.
      validation_timeout: Seconds to wait for the first frame when opening the connection.
      scenario_factory: Builds the scenario for simulation mode when `switch_to_simulation` gets none and the
        configuration has no `load_sequence_g`.
      rate_hz: Frames per second of the simulation.
      cadence: Cadence thresholds for the protocol, defaults to `CadenceConfig()`.
    """

    # PLR0913: the configuration plus keyword-only seams that tests use to swap the transport and the timing.
    def __init__(  # noqa: PLR0913
        self,
        config: BalanceConfig,
        *,
        transport_factory: TransportFactory = create_balance_serial_connection,
        transport_kwargs: dict[str, typing.Any] | None = None,
        validation_timeout: float = DEFAULT_VALIDATION_TIMEOUT,
        scenario_factory: collections.abc.Callable[[], Scenario] = default_scenario,
        rate_hz: float = DEFAULT_RATE_HZ,
        cadence: CadenceConfig | None = None,
    ) -> None:
        self._config = config
        self._transport_factory = transport_factory
        self._transport_kwargs = dict(transport_kwargs or {})
        self._validation_timeout = validation_timeout
        self._scenario_factory = scenario_factory
        self._rate_hz = rate_hz
        self._stream = StreamSettings(
            output_mode=config.output_mode(),
            stability=config.stability(),
            cadence=cadence or CadenceConfig(),
        )
        self._reconnect = config.reconnect_policy()
        self._logger = get_logger(__name__)

        self._simulation_mode = config.simulation
        self._load_sequence: LoadSequence | None = None
        if config.simulation:
            self._protocol, self._load_sequence = self._build_simulated(None, None)
        else:
            self._protocol = self._build_real()
        self._zero_offset = ZERO
        self._tare_weight = ZERO
        self._load_state = LoadState.NORMAL
        self._display_unit: str | None = None
        self._lock = asyncio.Lock()
        self._retry_task: asyncio.Task[None] | None = None
        self._forwarders: list[asyncio.Task[None]] = []

        self.net_weight = Subject[decimal.Decimal](maxsize=NET_WEIGHT_BACKLOG)
        """The net weight in gram of every reading: display value minus zero offset minus tare weight."""

        self.tare_weight = Subject[decimal.Decimal](initial_value=ZERO)
        """The stored tare weight in gram, updated when it changes."""

        self.load_state = Subject[LoadState](initial_value=LoadState.NORMAL)
        """Whether the balance reports overload or underload, updated on change."""

        self.connected = Subject[bool](initial_value=False)
        """Whether the connection to the balance is open, updated on change."""

        self.cadence = Subject[Cadence](initial_value=Cadence.UNKNOWN)
        """The observed rhythm of readings, updated on change."""

        self.weighing_mode = Subject[WeighingMode]()
        """The weighing mode selected on the balance panel, updated on change."""

        self.display_unit = Subject[str]()
        """The unit code shown on the display, updated on change."""

        self.frames_per_second = Publisher[float](self._sample_frames_per_second, interval=FRAMES_PER_SECOND_INTERVAL)
        """The reading rate, sampled once a second while subscribed."""

    #  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -
    # State

    @property
    def protocol(self) -> UssDbsBalanceProtocol:
        """The protocol currently in use, real or simulated."""

        return self._protocol

    @property
    def simulation_mode(self) -> bool:
        """Whether readings come from the simulation instead of the serial port."""

        return self._simulation_mode

    @property
    def model(self) -> str:
        """The configured balance model."""

        return self._config.weighing.model

    @property
    def output_mode(self) -> OutputMode:
        """The output mode configured for the balance panel."""

        return self._config.output_mode()

    @property
    def is_connected(self) -> bool:
        """Whether the connection to the balance is open."""

        return self._protocol.is_connected

    @property
    def retrying(self) -> bool:
        """Whether the facade is trying to open the connection in the background."""

        return self._retry_task is not None and not self._retry_task.done()

    #  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -
    # Lifecycle

    async def start(self) -> None:
        """
        Open the connection, or keep trying in the background if the balance is not available.

        This never raises: the server must start without a balance and recover once it is plugged in.
        """

        self._attach(self._protocol)
        try:
            await self._open(self._protocol)
        except BalanceError as error:
            self._logger.warning("The balance is not available, retrying in the background: %s", error)
            self._start_retry()
        else:
            self._logger.info("Connected to the balance on %s.", self._protocol.port)

    async def stop(self) -> None:
        """Stop retrying, close the connection and end the net weight subscriptions."""

        self._cancel_retry()
        await self._detach()
        self._protocol.close()
        msg = "The connector is shutting down."
        self.net_weight.cancel(DeviceNotConnected(msg))

    async def __aenter__(self) -> typing.Self:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop()

    async def switch_to_simulation(self, scenario: Scenario | None = None, *, rate_hz: float | None = None) -> None:
        """
        Replace the current connection with a simulated balance.

        Subscribers of the facade's subjects keep their subscriptions. The zero offset and the tare
        weight are cleared because they belonged to the previous source of readings.

        Args:
          scenario: The frames to play, defaults to the configured `load_sequence_g` from its first load, or
            else to the scenario factory of the constructor.
          rate_hz: Frames per second, defaults to the rate of the constructor.

        Raises:
          NoReading: If the scenario sends no frame within the validation timeout.
        """

        async with self._lock:
            protocol, load_sequence = self._build_simulated(scenario, rate_hz)
            await self._switch(protocol, simulation=True, load_sequence=load_sequence)

    async def switch_to_real(self) -> None:
        """
        Open the serial connection to the balance and use it from now on.

        Nothing changes if the real connection is already open. If it cannot be opened the current
        source, simulated or not, stays in use and the background retries continue as before.

        Raises:
          DeviceNotConnected: If no port is found or the port cannot be opened.
          NoReading: If the port opens but the balance sends no frame.
        """

        async with self._lock:
            if not self._simulation_mode:
                if self._protocol.is_connected:
                    return
                self._cancel_retry()
                try:
                    await self._open(self._protocol)
                except BalanceError:
                    self._start_retry()
                    raise
                self._logger.info("Connected to the balance on %s.", self._protocol.port)
                return

            await self._switch(self._build_real(), simulation=False)

    #  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -
    # Reading

    def to_net(self, reading: Reading) -> decimal.Decimal:
        """
        Convert a reading to the net weight in gram.

        Args:
          reading: A reading from the balance.

        Returns:
          The displayed value in gram minus the zero offset and the tare weight.

        Raises:
          NotInWeighingMode: If the balance is in counting or percent mode.
          UnsupportedUnit: If the displayed mass unit cannot be converted to gram.
        """

        return self._gross(reading) - self._zero_offset - self._tare_weight

    async def read_net(self, timeout: float | None = None) -> decimal.Decimal:
        """
        Wait for the next reading and return its net weight.

        Args:
          timeout: Seconds to wait, defaults to the configured reading timeout.

        Returns:
          The net weight in gram.

        Raises:
          DeviceNotConnected: If the connection is not open.
          NoReading: If no reading arrives in time or the balance fell silent.
          Overloaded: If the balance reports an overload.
          Underloaded: If the balance reports an underload.
          NotInWeighingMode: If the balance is in counting or percent mode.
          UnsupportedUnit: If the displayed mass unit cannot be converted to gram.
        """

        return self.to_net(await self._read(stable=False, timeout=timeout))

    async def read_net_stable(self, timeout: float | None = None) -> decimal.Decimal:
        """
        Wait for the next stable reading and return its net weight.

        Args:
          timeout: Seconds to wait, defaults to the configured stable timeout.

        While the simulation plays the configured `load_sequence_g`, every weight returned here puts the next
        load of the sequence on the pan.

        Returns:
          The stable net weight in gram.

        Raises:
          DeviceNotConnected: If the connection is not open.
          NoReading: If the balance fell silent.
          Unstable: If no stable reading arrives in time.
          Overloaded: If the balance reports an overload.
          Underloaded: If the balance reports an underload.
          NotInWeighingMode: If the balance is in counting or percent mode.
          UnsupportedUnit: If the displayed mass unit cannot be converted to gram.
        """

        net = self.to_net(await self._read(stable=True, timeout=timeout))
        if self._load_sequence is not None:
            self._load_sequence.advance()

        return net

    def subscribe_net_weight(self) -> Subscription[decimal.Decimal]:
        """
        Subscribe to the net weight of every reading, starting with the next one.

        The subscription ends with an error when the balance reports overload or underload, leaves the
        weighing mode, falls silent in continuous output mode, or gets disconnected.

        Returns:
          The subscription. Terminate it when done.

        Raises:
          DeviceNotConnected: If the connection is not open.
          NoReading: If the balance has fallen silent in continuous output mode.
          Overloaded: If the balance reports an overload.
          Underloaded: If the balance reports an underload.
        """

        self._raise_if_unavailable()
        return self.net_weight.subscribe()

    #  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -
    # Zero and tare

    async def tare(self, *, stable: bool) -> decimal.Decimal:
        """
        Store the current gross weight above the zero offset as the tare weight.

        Args:
          stable: Whether to wait for a stable reading or take the next one.

        Returns:
          The stored tare weight in gram.

        Raises:
          DeviceNotConnected: If the connection is not open.
          NoReading: If no reading arrives in time or the balance fell silent.
          Unstable: If `stable` is set and no stable reading arrives in time.
          Overloaded: If the balance reports an overload.
          Underloaded: If the balance reports an underload.
          NotInWeighingMode: If the balance is in counting or percent mode.
          UnsupportedUnit: If the displayed mass unit cannot be converted to gram.
        """

        async with self._lock:
            gross = self._gross(await self._read(stable=stable, timeout=None))
            self._set_tare_weight(gross - self._zero_offset)
            return self._tare_weight

    def set_tare(self, weight: decimal.Decimal) -> None:
        """
        Store a tare weight.

        Args:
          weight: The tare weight in gram.

        Raises:
          ValueError: If the weight is negative.
        """

        if weight < 0:
            msg = f"The tare weight must not be negative, got {weight} g."
            raise ValueError(msg)

        self._set_tare_weight(weight)

    def clear_tare(self) -> None:
        """Store a tare weight of zero."""

        self._set_tare_weight(ZERO)

    async def zero(self, *, stable: bool) -> None:
        """
        Take the current gross weight as the zero offset and clear the tare weight.

        Args:
          stable: Whether to wait for a stable reading or take the next one.

        Raises:
          DeviceNotConnected: If the connection is not open.
          NoReading: If no reading arrives in time or the balance fell silent.
          Unstable: If `stable` is set and no stable reading arrives in time.
          Overloaded: If the balance reports an overload.
          Underloaded: If the balance reports an underload.
          NotInWeighingMode: If the balance is in counting or percent mode.
          UnsupportedUnit: If the displayed mass unit cannot be converted to gram.
        """

        async with self._lock:
            self._zero_offset = self._gross(await self._read(stable=stable, timeout=None))
            self._set_tare_weight(ZERO)

    #  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -
    # Internals

    def _build_real(self) -> UssDbsBalanceProtocol:
        """
        Build the protocol for the serial connection.

        Returns:
          The unopened protocol.
        """

        return UssDbsBalanceProtocol(
            self._transport_factory,
            serial=self._config.serial_settings(),
            stream=self._stream,
            reconnect=self._reconnect,
            **self._transport_kwargs,
        )

    def _build_simulated(
        self, scenario: Scenario | None, rate_hz: float | None
    ) -> tuple[UssDbsBalanceProtocol, LoadSequence | None]:
        """
        Build the protocol for a simulated connection.

        Args:
          scenario: The frames to play, or None for the configured load sequence or else the scenario
            factory's default.
          rate_hz: Frames per second, or None for the constructor's rate.

        Returns:
          The unopened protocol, and the load sequence its scenario plays, if any.
        """

        load_sequence = None
        if scenario is None:
            scenario, load_sequence = self._default_scenario()

        protocol = UssDbsBalanceProtocol(
            create_simulated_connection,
            serial=SerialSettings(port="simulated"),
            stream=self._stream,
            reconnect=self._reconnect,
            scenario=scenario,
            rate_hz=rate_hz if rate_hz is not None else self._rate_hz,
        )

        return protocol, load_sequence

    def _default_scenario(self) -> tuple[Scenario, LoadSequence | None]:
        """
        Build the scenario the simulation plays when none is given.

        Returns:
          The scenario of the configured load sequence, from its first load, together with that sequence; or
          else the scenario factory's scenario and None.
        """

        loads = self._config.load_sequence()
        if loads is None:
            return self._scenario_factory(), None

        load_sequence = LoadSequence(loads)
        return load_sequence.scenario(), load_sequence

    async def _open(self, protocol: UssDbsBalanceProtocol) -> None:
        """
        Open a protocol with the configured validation timeout.

        Args:
          protocol: The protocol to open.

        Raises:
          DeviceNotConnected: If no port is found or opening it fails, for example because another program
            uses it. The protocol turns operating system errors from the transport into this error.
          NoReading: If the port opens but no frame arrives in time.
        """

        await protocol.open(validation_timeout=self._validation_timeout)

    async def _switch(
        self,
        protocol: UssDbsBalanceProtocol,
        *,
        simulation: bool,
        load_sequence: LoadSequence | None = None,
    ) -> None:
        """
        Open a new protocol and make it the current one, or leave everything as it was.

        Args:
          protocol: The unopened protocol to switch to.
          simulation: Whether the new protocol is a simulation.
          load_sequence: The load sequence the new protocol's scenario plays, if any.

        Raises:
          BalanceError: If the new protocol cannot be opened.
        """

        self._cancel_retry()
        try:
            await self._open(protocol)
        except BalanceError:
            protocol.close()
            if not self._protocol.is_connected:
                self._start_retry()
            raise

        previous = self._protocol
        await self._detach()
        self._simulation_mode = simulation
        self._load_sequence = load_sequence
        self._zero_offset = ZERO
        self._set_tare_weight(ZERO)
        self._attach(protocol)
        previous.close()
        self._logger.info("Switched to the %s balance.", "simulated" if simulation else "real")

    def _attach(self, protocol: UssDbsBalanceProtocol) -> None:
        """
        Make a protocol the current one and forward its state to the facade's subjects.

        Args:
          protocol: The protocol to forward from.
        """

        self._protocol = protocol
        self._forwarders = [
            asyncio.create_task(self._forward(protocol.subscribe_readings(), self._on_reading)),
            asyncio.create_task(self._forward(protocol.subscribe_faults(), self._on_fault)),
            asyncio.create_task(
                self._forward(
                    protocol.connected.subscribe(replay=Replay.CURRENT),
                    lambda connected: self._on_connected(connected=connected),
                )
            ),
            asyncio.create_task(self._forward(protocol.cadence.subscribe(replay=Replay.CURRENT), self._on_cadence)),
            asyncio.create_task(
                self._forward(protocol.weighing_mode.subscribe(replay=Replay.CURRENT), self.weighing_mode.update)
            ),
        ]

    async def _detach(self) -> None:
        """Stop forwarding from the current protocol."""

        tasks, self._forwarders = self._forwarders, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    async def _forward(subscription: Subscription[T], handler: collections.abc.Callable[[T], None]) -> None:
        """
        Call a handler for every value of a subscription until cancelled.

        Args:
          subscription: The subscription to drain.
          handler: Called with every value.
        """

        try:
            async for value in subscription:
                handler(value)
        finally:
            subscription.terminate()

    def _on_reading(self, reading: Reading) -> None:
        """
        Publish the net weight and the display unit of a reading and clear any fault.

        Args:
          reading: The reading from the protocol.
        """

        self._set_load_state(LoadState.NORMAL)
        if reading.unit.code != self._display_unit:
            self._display_unit = reading.unit.code
            self.display_unit.update(reading.unit.code)

        try:
            net = self.to_net(reading)
        except BalanceError as error:
            self.net_weight.cancel(error)
            return

        self.net_weight.update(net)

    def _on_fault(self, fault: FrameError) -> None:
        """
        Publish an overload or underload and end the net weight subscriptions with it.

        Args:
          fault: The fault from the protocol.
        """

        self._set_load_state(LoadState.OVERLOAD if isinstance(fault, Overloaded) else LoadState.UNDERLOAD)
        self.net_weight.cancel(fault)

    def _on_connected(self, *, connected: bool) -> None:
        """
        Publish a connection change and end the net weight subscriptions on a disconnect.

        Args:
          connected: Whether the protocol's transport is open now.
        """

        self.connected.update(connected)
        if not connected:
            self._set_load_state(LoadState.NORMAL)
            msg = (
                "The connection to the balance was lost. "
                "The server reconnects as soon as the balance is available again."
            )
            self.net_weight.cancel(DeviceNotConnected(msg))

    def _on_cadence(self, cadence: Cadence) -> None:
        """
        Publish a cadence change and end the net weight subscriptions when the balance falls silent.

        Args:
          cadence: The cadence from the protocol.
        """

        self.cadence.update(cadence)
        if cadence is Cadence.SILENT and self.output_mode is OutputMode.CONTINUOUS:
            self.net_weight.cancel(self._silent_error())

    def _set_load_state(self, state: LoadState) -> None:
        """
        Publish the load state if it changed.

        Args:
          state: The new load state.
        """

        if state is not self._load_state:
            self._load_state = state
            self.load_state.update(state)

    def _set_tare_weight(self, weight: decimal.Decimal) -> None:
        """
        Store and publish a tare weight.

        Args:
          weight: The tare weight in gram.
        """

        self._tare_weight = weight
        self.tare_weight.update(weight)

    def _sample_frames_per_second(self) -> float:
        """
        Read the frame rate of the current protocol.

        Returns:
          Frames per second averaged over the last seconds.
        """

        return self._protocol.stats.frames_per_second

    async def _read(self, *, stable: bool, timeout: float | None) -> Reading:
        """
        Wait for the next reading or the next stable reading.

        Args:
          stable: Whether to apply the stability criteria.
          timeout: Seconds to wait, or None for the configured default.

        Returns:
          The reading.
        """

        weighing = self._config.weighing
        if stable:
            seconds = timeout if timeout is not None else weighing.stable_timeout
            return await self._protocol.wait_for_stable_reading(seconds)

        seconds = timeout if timeout is not None else weighing.reading_timeout
        return await self._protocol.wait_for_reading(seconds)

    def _gross(self, reading: Reading) -> decimal.Decimal:
        """
        Convert a reading to the displayed mass in gram.

        Args:
          reading: A reading from the balance.

        Returns:
          The displayed value in gram.

        Raises:
          NotInWeighingMode: If the balance is in counting or percent mode.
          UnsupportedUnit: If the displayed mass unit cannot be converted to gram.
        """

        if reading.mode is not WeighingMode.WEIGHING:
            msg = (
                f"The balance is in {reading.mode.value.lower()} mode and displays "
                f"{reading.value} {reading.unit.code}, not a mass. "
                "Press the UNIT key on the balance until a mass unit such as g or kg is displayed."
            )
            raise NotInWeighingMode(msg)

        gram = reading.value_in_gram
        if gram is None:
            raise UnsupportedUnit(reading.unit.code, reading.raw)

        return gram

    def _raise_if_unavailable(self) -> None:
        """
        Raise the error that would end a new net weight subscription right away, if any.

        Raises:
          DeviceNotConnected: If the connection is not open.
          NoReading: If the balance has fallen silent in continuous output mode.
          Overloaded: If the balance reports an overload.
          Underloaded: If the balance reports an underload.
        """

        protocol = self._protocol
        if not protocol.is_connected:
            msg = (
                "The connection to the balance is not open. Check that the balance is switched on and plugged in; "
                "the server connects as soon as it is available."
            )
            raise DeviceNotConnected(msg)

        fault = protocol.fault
        if fault is not None:
            raise fault

        if protocol.current_cadence is Cadence.SILENT and self.output_mode is OutputMode.CONTINUOUS:
            raise self._silent_error()

    @staticmethod
    def _silent_error() -> NoReading:
        """
        Build the error for a balance that has fallen silent in continuous output mode.

        Returns:
          The error.
        """

        msg = (
            "The balance has stopped sending readings. It is switched off, unplugged on the balance side or in a "
            "menu, or it is set to key output (menu C5-2) while the connector is configured for continuous output."
        )
        return NoReading(msg)

    def _start_retry(self) -> None:
        """Keep trying to open the current protocol in the background."""

        if not self.retrying:
            self._retry_task = asyncio.create_task(self._retry_open())

    def _cancel_retry(self) -> None:
        """Stop the background attempts to open the connection."""

        if self._retry_task is not None:
            self._retry_task.cancel()
            self._retry_task = None

    async def _retry_open(self) -> None:
        """Try to open the current protocol, waiting longer after every failure, until it works."""

        if await retry_until_open(lambda: self._open(self._protocol), self._reconnect, self._logger):
            self._logger.info("Connected to the balance on %s.", self._protocol.port)
