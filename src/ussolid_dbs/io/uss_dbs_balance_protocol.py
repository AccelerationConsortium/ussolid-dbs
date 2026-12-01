"""
Serial protocol of U.S. Solid USS-DBS balances.

The balance only talks: it streams one 14 byte frame per reading and accepts no commands, so this
protocol never writes to the transport. Incoming bytes are decoded into `Reading` objects and published
on subjects that features and tests can subscribe to or await.
"""

import asyncio
import collections
import collections.abc
import dataclasses
import datetime as dt
import errno
import logging
import time
import typing

from unitelabs.bus import Protocol, SerialDeviceManager, TransportFactory, create_serial_connection
from unitelabs.bus.factories.transport_factory import P
from unitelabs.bus.transports.serial_transport import ByteSize, Parity, StopBits
from unitelabs.cdk import Subject, Subscription

from .errors import BalanceError, DeviceNotConnected, FrameError, NoReading, Overloaded, Underloaded, Unstable
from .frame import FrameDecoder, parse_frame
from .modes import Cadence, CadenceClassifier, OutputMode, WeighingMode
from .reading import Reading
from .reconnect import ReconnectPolicy, retry_until_open
from .settings import SerialSettings, StreamSettings
from .stability import StabilityDetector
from .units import Unit

DEFAULT_VALIDATION_TIMEOUT = 2.0
"""Seconds to wait for the first frame when opening in continuous mode, about twenty frames."""

CONNECT_GRACE = 1.0
"""Extra seconds granted to open the serial port before giving up."""

FPS_WINDOW = 2.0
"""Seconds over which the frame rate is averaged."""

MIN_FRAMES_FOR_RATE = 2
"""Frames needed before a frame rate can be computed."""

DEFAULT_RECONNECT_POLICY = ReconnectPolicy()
"""Retry from 5 s, doubling to at most 60 s between attempts, for as long as the server runs."""

READING_BACKLOG = 256
"""
Readings kept per subscription for subscribers that fall behind, and as replay history.

Beyond this the oldest readings are dropped. Without a bound a subject keeps every value it ever
published, which at ten frames per second grows without limit while the server runs.
"""


async def create_balance_serial_connection(
    protocol_factory: collections.abc.Callable[..., P],
    /,
    **kwargs: typing.Any,
) -> tuple[asyncio.Transport, P]:
    """
    Open the serial connection to the balance, exclusively.

    This is `unitelabs.bus.create_serial_connection` with the signature of `TransportFactory`, so it can
    be used as the default transport factory of the protocol. The port is locked (`exclusive=True`), so a
    second program that tries to open it, such as a second connector, a hardware test run or
    `scripts/capture_raw.py`, fails at once instead of sharing the frames.

    Args:
      protocol_factory: A callable that returns the protocol instance.
      **kwargs: Serial connection arguments, at least `port`. Pass `exclusive=False` to allow sharing.

    Returns:
      The transport and the protocol attached to it.
    """

    kwargs.setdefault("exclusive", True)
    return await create_serial_connection(protocol_factory, **kwargs)


@dataclasses.dataclass
class StreamStats:
    """
    Counters describing the health of the frame stream since the connection was made.

    Attributes:
      frames: Readings successfully parsed.
      faults: Frames signalling overload or underload.
      errors: Frames that could not be parsed.
      resyncs: Times the decoder had to discard bytes to find a frame boundary.
      dropped_bytes: Total bytes discarded by the decoder.
      last_frame_monotonic: Monotonic time of the last frame, parsed or not, or None.
      frames_per_second: Frame rate averaged over the last `FPS_WINDOW` seconds.
    """

    frames: int = 0
    faults: int = 0
    errors: int = 0
    resyncs: int = 0
    dropped_bytes: int = 0
    last_frame_monotonic: float | None = None
    frames_per_second: float = 0.0


class UssDbsBalanceProtocol(Protocol):
    """
    Protocol for the push-only serial output of USS-DBS balances.

    Args:
      transport_factory: How to connect, defaults to a serial connection. Pass
        `create_simulated_connection` to run without hardware.
      serial: Where to find the balance and how its serial line is set up, defaults to `SerialSettings()`:
        the first FTDI adapter found, at 9600 baud.
      stream: How the frame stream is interpreted, defaults to `StreamSettings()`.
      reconnect: How to reopen an established connection after it is lost, or None to not reopen it.
        Retrying never gives up while the protocol is open.
      **transport_kwargs: Further keyword arguments for the transport factory, for example
        `exclusive=True` for the serial port.
    """

    def __init__(
        self,
        transport_factory: TransportFactory = create_balance_serial_connection,
        *,
        serial: SerialSettings | None = None,
        stream: StreamSettings | None = None,
        reconnect: ReconnectPolicy | None = DEFAULT_RECONNECT_POLICY,
        **transport_kwargs: typing.Any,
    ) -> None:
        serial = serial or SerialSettings()
        stream = stream or StreamSettings()
        # Reconnecting is handled here (see `connection_lost`), not by the base class, which gives up.
        super().__init__(
            transport_factory,
            reconnect=False,
            autodetect=False,
            baudrate=serial.baudrate,
            bytesize=ByteSize.EIGHTBITS,
            parity=Parity.NONE,
            stopbits=StopBits.ONE,
            **transport_kwargs,
        )
        if serial.port:
            self._transport_kwargs["port"] = serial.port

        self._configured_port = serial.port
        self._device_filter = serial.device_filter()

        self.output_mode = stream.output_mode
        """The output mode configured on the balance panel."""

        self.reconnect_policy = reconnect
        """How a lost connection is reopened, or None if it is not."""

        self.readings = Subject[Reading](maxsize=READING_BACKLOG)
        """Every reading, as it arrives."""

        self.stable_readings = Subject[Reading](maxsize=READING_BACKLOG)
        """Readings that satisfy the stability criteria."""

        self.faults = Subject[FrameError](maxsize=READING_BACKLOG)
        """Every overload or underload frame, as it arrives; the next reading clears the fault."""

        self.cadence = Subject[Cadence](initial_value=Cadence.UNKNOWN)
        """The observed frame rhythm, updated on change."""

        self.weighing_mode = Subject[WeighingMode]()
        """The observed weighing mode, updated on change."""

        self.connected = Subject[bool](initial_value=False)
        """Whether the transport is open, updated on change."""

        self.stats = StreamStats()
        """Counters describing the stream since the connection was made."""

        self.last_reading: Reading | None = None
        """The most recent reading, or None before the first one."""

        self._decoder = FrameDecoder()
        self._detector = StabilityDetector(stream.stability)
        self._classifier = CadenceClassifier(stream.cadence)
        self._tick_interval = stream.tick_interval
        self._tick_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        self._frame_times: collections.deque[float] = collections.deque()
        self._current_cadence = Cadence.UNKNOWN
        self._current_mode: WeighingMode | None = None
        self._silent = asyncio.Event()
        self._open_failure: Exception | None = None
        self._fault: FrameError | None = None
        self._fault_event = asyncio.Event()
        self._established = False
        self._closed = False
        self._warned_streaming_in_key_mode = False

    @property
    def logger(self) -> logging.Logger:
        """A standard python logger for this protocol."""

        return logging.getLogger(__name__)

    #  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -
    # Connection lifecycle

    @property
    def port(self) -> str | None:
        """The serial port in use, or None if it has not been resolved yet."""

        port = self._transport_kwargs.get("port")
        return port if isinstance(port, str) else None

    def resolve_port(self) -> str:
        """
        Determine the serial port to use.

        Returns:
          The configured port, or the first connected serial device matching the USB filter.

        Raises:
          DeviceNotConnected: If no port is configured and no matching device is connected.
        """

        if self._configured_port:
            return self._configured_port

        devices = SerialDeviceManager.filter(**self._device_filter)
        if not devices:
            msg = f"No serial device matching {self._device_filter} is connected."
            raise DeviceNotConnected(msg)
        if len(devices) > 1:
            self.logger.warning(
                "%d serial devices match %s, using %s.", len(devices), self._device_filter, devices[0].device
            )

        return devices[0].device

    async def open(
        self, validation_timeout: float = DEFAULT_VALIDATION_TIMEOUT, **validation_kwargs: typing.Any
    ) -> None:
        """
        Open the serial port and, in continuous mode, wait for the first frame.

        Args:
          validation_timeout: Seconds to wait for the first frame in continuous mode.
          **validation_kwargs: Passed on to `identity`, unused.

        Raises:
          DeviceNotConnected: If the port cannot be found or opened, for example because another program
            uses it.
          NoReading: If the port opened but no frame arrived within `validation_timeout`.
        """

        self._closed = False
        self._open_failure = None
        self._transport_kwargs["port"] = self.resolve_port()

        try:
            await asyncio.wait_for(
                super().open(validation_timeout, **validation_kwargs),
                timeout=validation_timeout + CONNECT_GRACE,
            )
        except TimeoutError:
            error = self._describe_open_failure(validation_timeout)
            self._established = False
            if self.transport is not None:
                self.transport.close()
            self._stop_tick()
            self._reset_stream_state()
            self._publish_connected(connected=False)
            raise error from None
        except OSError as error:
            # Serial errors (pyserial's SerialException is an OSError) become the defined error, so the
            # connector reports them and keeps retrying instead of failing.
            self._established = False
            self._publish_connected(connected=False)
            raise self._describe_port_error(error) from error

        self._established = True

    @typing.override
    async def _connect_transport(self, **kwargs: typing.Any) -> None:
        """
        Create the transport, and fail at once if it could not open the port.

        The serial transport does not raise when the port cannot be opened, for example because another
        program holds it: it marks itself as closing and reports the error through `connection_lost` on the
        next turn of the event loop. Without this check `open` would wait for the full validation timeout
        and lose the cause.

        Args:
          **kwargs: Transport arguments, passed on.

        Raises:
          DeviceNotConnected: If the transport could not open the port.
        """

        await super()._connect_transport(**kwargs)
        if self.transport is not None and self.transport.is_closing():
            await asyncio.sleep(0)  # let `connection_lost` record why
            failure = self._open_failure or OSError("The serial transport closed while opening.")
            raise self._describe_port_error(failure) from failure

    def _describe_port_error(self, error: Exception) -> DeviceNotConnected:
        """
        Build the error explaining why the serial port could not be opened.

        Args:
          error: What opening the port raised or reported.

        Returns:
          The error to raise, naming the port and, if another program holds it, saying so.
        """

        text = str(error)
        in_use = (
            getattr(error, "errno", None) in {errno.EAGAIN, errno.EWOULDBLOCK, errno.EBUSY}
            or "exclusively lock" in text
            or "Access is denied" in text  # Windows reports a port in use like this
        )
        if in_use:
            msg = (
                f"Serial port {self.port!r} is in use by another program, for example a running connector, a "
                "hardware test run or scripts/capture_raw.py. Stop that program; the connector keeps trying."
            )
        else:
            msg = f"Could not open serial port {self.port!r}: {text}"

        return DeviceNotConnected(msg)

    def _describe_open_failure(self, validation_timeout: float) -> BalanceError:
        """
        Build the error explaining why `open` did not succeed.

        Args:
          validation_timeout: Seconds that were waited for the first frame.

        Returns:
          The error to raise.
        """

        if not self.is_open.is_set():
            msg = f"Could not open serial port {self.port!r}."
            return DeviceNotConnected(msg)

        msg = (
            f"Serial port {self.port!r} opened but the balance sent no frame within {validation_timeout:.1f} s. "
            "The balance is switched off, not connected to this port, in a menu, or set to key output (menu C5-2)."
        )
        return NoReading(msg)

    async def identity(self, **config_kwargs: typing.Any) -> bool:
        """
        Validate that a balance is talking on the port.

        In continuous mode this waits for the first parseable frame. In key output mode no frame can
        be expected, so the port is accepted as is.

        Args:
          **config_kwargs: Unused.

        Returns:
          True once a frame arrived, or immediately in key output mode. False on timeout.
        """

        if self.output_mode is OutputMode.KEY:
            return True

        subscription = self.readings.subscribe(distinct=False)
        try:
            await subscription.get()
        except TimeoutError:
            return False
        finally:
            subscription.terminate()

        return True

    def close(self) -> None:
        """Close the serial port and stop reconnecting."""

        self._closed = True
        self._established = False
        if self._reconnect_task is not None:
            self._reconnect_task.cancel()
            self._reconnect_task = None
        self._stop_tick()
        super().close()
        self._publish_connected(connected=False)

    async def __aenter__(self) -> typing.Self:
        await self.open()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self.close()

    def connection_made(self, transport: asyncio.Transport) -> None:
        """
        Prepare for a fresh frame stream once the transport is open.

        Args:
          transport: The opened transport.
        """

        super().connection_made(transport)
        self._reset_stream_state()
        self._start_tick()
        self._publish_connected(connected=True)

    def connection_lost(self, exc: Exception | None = None) -> None:
        """
        Handle a closed or failed transport and schedule reconnection if the link was established.

        Args:
          exc: The error that closed the transport, or None for a regular close.
        """

        was_established = self._established
        if exc is not None and was_established:
            self.logger.error("Connection to the balance lost: %s", exc)
        elif exc is not None:
            # The port could not be opened; `open` turns this into the error it raises.
            self.logger.debug("Opening the serial port failed: %s", exc)
            self._open_failure = exc

        self._established = False
        self._stop_tick()
        self._reset_stream_state()
        self._publish_connected(connected=False)

        if self._closed or self.reconnect_policy is None or not was_established:
            return

        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._reconnect_loop())

    async def _reconnect_loop(self) -> None:
        """Reopen the connection until it works or `close` is called; never give up on its own."""

        policy = self.reconnect_policy
        if policy is None:
            return

        self.logger.warning("Lost the connection to the balance on %s, reconnecting in the background.", self.port)
        reopened = await retry_until_open(
            self.open,
            policy,
            self.logger,
            keep_going=lambda: not self._closed,
        )
        if reopened:
            self.logger.info("Reconnected to the balance on %s.", self.port)

    #  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -
    # Incoming data

    def data_received(self, data: bytes) -> None:
        """
        Decode received bytes into readings and publish them.

        Args:
          data: Bytes from the transport, in any chunking.
        """

        now = time.monotonic()
        received_at = dt.datetime.now(dt.UTC)
        self.logger.debug("< %r", data)

        for frame in self._decoder.feed(data):
            self._handle_frame(frame, now, received_at)

        self.stats.resyncs = self._decoder.resyncs
        self.stats.dropped_bytes = self._decoder.dropped_bytes

    def _handle_frame(self, frame: bytes, now: float, received_at: dt.datetime) -> None:
        """
        Parse one frame and update readings, faults and statistics.

        Args:
          frame: The complete frame including its terminator.
          now: Monotonic receive time in seconds.
          received_at: Wall clock receive time.
        """

        try:
            reading = parse_frame(frame, monotonic=now, received_at=received_at)
        except (Overloaded, Underloaded) as fault:
            self.stats.faults += 1
            if self._fault is None:
                self.logger.warning("%s", fault)
            self._fault = fault
            self._fault_event.set()
            self._detector.reset()
            self._observe_frame(now)
            self.faults.update(fault)
        except FrameError as error:
            self.stats.errors += 1
            self.logger.warning("Unparseable frame from the balance: %s", error)
        else:
            self._register_reading(reading)

    def _register_reading(self, reading: Reading) -> None:
        """
        Publish a parsed reading and derive mode, cadence and stability from it.

        Args:
          reading: The parsed reading.
        """

        self._fault = None
        self._fault_event.clear()
        self.stats.frames += 1
        self._observe_frame(reading.monotonic)

        if reading.mode is not self._current_mode:
            self.logger.info("Balance is now in %s mode (unit %s).", reading.mode.value, reading.unit.code)
            self._current_mode = reading.mode
            self._detector.reset()
            self.weighing_mode.update(reading.mode)

        self.last_reading = reading
        self.readings.update(reading)

        stable = self._detector.push(reading, now=reading.monotonic)
        if stable is not None:
            self.stable_readings.update(stable)

    def _observe_frame(self, timestamp: float) -> None:
        """
        Update timing statistics and cadence for a frame, parsed or not.

        Args:
          timestamp: Monotonic receive time in seconds.
        """

        self._frame_times.append(timestamp)
        while self._frame_times and timestamp - self._frame_times[0] > FPS_WINDOW:
            self._frame_times.popleft()

        self.stats.last_frame_monotonic = timestamp
        if len(self._frame_times) >= MIN_FRAMES_FOR_RATE:
            span = self._frame_times[-1] - self._frame_times[0]
            self.stats.frames_per_second = (len(self._frame_times) - 1) / span if span > 0 else 0.0

        self._apply_cadence(self._classifier.observe(timestamp))

    def _apply_cadence(self, cadence: Cadence) -> None:
        """
        Publish a cadence change and enforce the output mode rules.

        Args:
          cadence: The newly classified cadence.
        """

        if cadence is Cadence.SILENT and self.output_mode is OutputMode.CONTINUOUS:
            self._silent.set()
        elif cadence is not Cadence.SILENT:
            self._silent.clear()

        streaming_in_key_mode = cadence is Cadence.STREAMING and self.output_mode is OutputMode.KEY
        if streaming_in_key_mode and not self._warned_streaming_in_key_mode:
            self._warned_streaming_in_key_mode = True
            self.logger.warning(
                "The balance streams continuously although the connector is configured for key output mode."
            )

        if cadence is self._current_cadence:
            return

        self.logger.info("Balance frame cadence is now %s.", cadence.value)
        self._current_cadence = cadence
        self.cadence.update(cadence)

    async def _tick_loop(self) -> None:
        """Re-evaluate the cadence periodically so silence is noticed without a frame."""

        while True:
            await asyncio.sleep(self._tick_interval)
            self._apply_cadence(self._classifier.tick(time.monotonic()))

    def _start_tick(self) -> None:
        """Start the periodic cadence check."""

        if self._tick_task is None or self._tick_task.done():
            self._tick_task = asyncio.create_task(self._tick_loop())

    def _stop_tick(self) -> None:
        """Stop the periodic cadence check."""

        if self._tick_task is not None:
            self._tick_task.cancel()
            self._tick_task = None

    def _reset_stream_state(self) -> None:
        """Forget everything derived from the previous frame stream."""

        self._decoder.reset()
        self._detector.reset()
        self._classifier.reset()
        self._frame_times.clear()
        self.stats = StreamStats()
        self._fault = None
        self._fault_event.clear()
        self._silent.clear()
        self._current_mode = None
        self._warned_streaming_in_key_mode = False
        self._apply_cadence(Cadence.UNKNOWN)

    def _publish_connected(self, *, connected: bool) -> None:
        """
        Publish a change of the transport state.

        Args:
          connected: Whether the transport is open now.
        """

        if self.connected.current is not connected:
            self.connected.update(connected)

    #  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -  -
    # Reading the balance

    @property
    def is_connected(self) -> bool:
        """Whether the transport is open."""

        return self.transport is not None and not self.transport.is_closing()

    @property
    def current_cadence(self) -> Cadence:
        """The observed frame rhythm."""

        return self._current_cadence

    @property
    def is_streaming(self) -> bool:
        """Whether frames currently arrive at a steady rate."""

        return self._current_cadence is Cadence.STREAMING

    @property
    def current_weighing_mode(self) -> WeighingMode | None:
        """The weighing mode of the last reading, or None before the first reading."""

        return self._current_mode

    @property
    def current_unit(self) -> Unit | None:
        """The unit of the last reading, or None before the first reading."""

        return self.last_reading.unit if self.last_reading is not None else None

    @property
    def fault(self) -> FrameError | None:
        """The overload or underload the balance currently reports, or None."""

        return self._fault

    def subscribe_readings(self) -> Subscription[Reading]:
        """
        Subscribe to every reading.

        Returns:
          A subscription that yields each reading as it arrives. Terminate it when done.
        """

        return self.readings.subscribe(distinct=False)

    def subscribe_stable_readings(self) -> Subscription[Reading]:
        """
        Subscribe to stable readings.

        Returns:
          A subscription that yields a reading whenever the stability criteria are met. Terminate it when done.
        """

        return self.stable_readings.subscribe(distinct=False)

    def subscribe_faults(self) -> Subscription[FrameError]:
        """
        Subscribe to overload and underload frames.

        Returns:
          A subscription that yields the fault for every frame the balance sends while it is in the
          overload or underload range. Terminate it when done.
        """

        return self.faults.subscribe(distinct=False)

    async def wait_for_reading(self, timeout: float | None = None) -> Reading:
        """
        Wait for the next reading.

        Args:
          timeout: Seconds to wait, or None to wait until a reading arrives or the line falls silent.

        Returns:
          The next reading.

        Raises:
          DeviceNotConnected: If the transport is not open.
          NoReading: If no reading arrives in time or the balance falls silent in continuous mode.
          Overloaded: If the balance reports an overload instead of a value.
          Underloaded: If the balance reports an underload instead of a value.
        """

        return await self._await_next(self.readings, timeout, self._no_reading_timeout)

    async def wait_for_stable_reading(self, timeout: float | None = None) -> Reading:
        """
        Wait for the next stable reading.

        In key output mode the operator decides when to send a reading, so the next reading is returned
        without applying the stability criteria.

        Args:
          timeout: Seconds to wait, or None to wait until a stable reading arrives or the line falls silent.

        Returns:
          The stable reading.

        Raises:
          DeviceNotConnected: If the transport is not open.
          NoReading: If the balance falls silent in continuous mode.
          Unstable: If no stable reading arrives in time.
          Overloaded: If the balance reports an overload instead of a value.
          Underloaded: If the balance reports an underload instead of a value.
        """

        if self.output_mode is OutputMode.KEY:
            return await self.wait_for_reading(timeout)

        return await self._await_next(self.stable_readings, timeout, self._unstable_timeout)

    def _no_reading_timeout(self, timeout: float | None) -> BalanceError:
        """
        Build the error for a reading that did not arrive in time.

        Args:
          timeout: The timeout that expired.

        Returns:
          The error to raise.
        """

        msg = f"No reading arrived from the balance within {timeout} s."
        return NoReading(msg)

    def _unstable_timeout(self, timeout: float | None) -> BalanceError:
        """
        Build the error for a stable reading that did not arrive in time.

        Args:
          timeout: The timeout that expired.

        Returns:
          The error to raise.
        """

        msg = f"The balance did not deliver a stable reading within {timeout} s."
        return Unstable(msg)

    def _no_reading_silent(self) -> NoReading:
        """
        Build the error for a balance that has fallen silent in continuous mode.

        Returns:
          The error to raise.
        """

        msg = (
            "The balance has stopped sending frames. It is switched off, unplugged on the balance side or in a menu, "
            "or it is set to key output (menu C5-2) while the connector expects continuous output."
        )
        return NoReading(msg)

    def _raise_if_faulted(self) -> None:
        """
        Raise the fault the balance currently reports, if any.

        Raises:
          Overloaded: If the balance reports an overload.
          Underloaded: If the balance reports an underload.
        """

        if self._fault is not None:
            raise self._fault

    async def _await_next(
        self,
        subject: Subject[Reading],
        timeout: float | None,
        make_timeout_error: collections.abc.Callable[[float | None], BalanceError],
    ) -> Reading:
        """
        Wait for the next value of a subject, racing it against silence and faults.

        Args:
          subject: The subject to wait on.
          timeout: Seconds to wait, or None for no limit.
          make_timeout_error: Builds the error raised when the timeout expires.

        Returns:
          The next value.

        Raises:
          DeviceNotConnected: If the transport is not open.
          NoReading: If the balance falls silent in continuous mode.
          BalanceError: The error built by `make_timeout_error` when the timeout expires, or the current fault.
        """

        if not self.is_connected:
            msg = "The serial connection to the balance is not open."
            raise DeviceNotConnected(msg)
        self._raise_if_faulted()
        if self._silent.is_set():
            raise self._no_reading_silent()

        subscription = subject.subscribe(distinct=False)
        getter = asyncio.ensure_future(subscription.get(timeout=timeout))
        silence = asyncio.ensure_future(self._silent.wait())
        fault = asyncio.ensure_future(self._fault_event.wait())
        tasks = {getter, silence, fault}

        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                try:
                    return getter.result()
                except TimeoutError:
                    raise make_timeout_error(timeout) from None
            if fault in done:
                self._raise_if_faulted()
            raise self._no_reading_silent()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            subscription.terminate()
