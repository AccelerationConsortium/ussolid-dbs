"""
Simulation of a USS-DBS balance at the transport level.

A scenario is an iterator of frames (or None for "send nothing this tick"). The same scenarios drive
`SimulatedTransport`, an in-process transport that can replace the serial connection, and
`PtyBalanceEmitter`, a thread writing to a pseudo terminal so the real serial transport can be tested
without hardware.
"""

import collections
import collections.abc
import decimal
import itertools
import os
import random
import threading
import time
import typing
from typing import TYPE_CHECKING

from unitelabs.bus.factories.transport_factory import P
from unitelabs.bus.transports import Transport

from .capture import Chunk
from .frame import BODY_LENGTH, OVERLOAD_FIELD, TERMINATOR, UNDERLOAD_FIELD, UNIT_SLICE, VALUE_SLICE
from .units import Unit

if TYPE_CHECKING:
    import asyncio

Scenario = collections.abc.Iterator[bytes | None]
"""Frames to send, one per tick; None means the balance stays quiet for that tick."""

VALUE_WIDTH = VALUE_SLICE.stop - VALUE_SLICE.start
UNIT_WIDTH = UNIT_SLICE.stop - UNIT_SLICE.start
DEFAULT_RATE_HZ = 10.0
"""Frames per second a real balance sends in continuous mode."""

REPLAY_RATE_HZ = 100.0
"""Tick rate used to replay recordings, giving 10 ms timing resolution."""

RESOLUTION = decimal.Decimal("0.1")
"""Display resolution of the USS-DBS51 in grams."""


def _format_field(value: decimal.Decimal) -> str:
    """
    Render a value for the seven character value field.

    Args:
      value: The absolute value to render.

    Returns:
      The right aligned, space padded value.

    Raises:
      ValueError: If the value does not fit into the field.
    """

    text = f"{value:f}"
    if len(text) > VALUE_WIDTH:
        msg = f"Value {value} does not fit into the {VALUE_WIDTH} character value field of the balance."
        raise ValueError(msg)

    return text.rjust(VALUE_WIDTH)


def _format_unit(unit: Unit) -> str:
    """
    Render a unit for the three character unit field.

    Args:
      unit: The unit to render.

    Returns:
      The left aligned, space padded unit code.
    """

    return unit.code.ljust(UNIT_WIDTH)


def format_frame(value: decimal.Decimal, unit: Unit = Unit.GRAM) -> bytes:
    """
    Build the frame the balance sends for a value, the inverse of `parse_frame`.

    Args:
      value: The value to send; negative values get a minus sign.
      unit: The unit to send.

    Returns:
      The 14 byte frame.

    Raises:
      ValueError: If the value does not fit into the value field.
    """

    sign = "-" if value < 0 else "+"
    body = f"{sign} {_format_field(abs(value))}{_format_unit(unit)}"
    if len(body) != BODY_LENGTH:
        msg = f"Internal error: frame body {body!r} has {len(body)} characters instead of {BODY_LENGTH}."
        raise ValueError(msg)

    return body.encode("ascii") + TERMINATOR


def overload_frame(unit: Unit = Unit.GRAM) -> bytes:
    """
    Build the frame assumed to be sent in the overload range.

    Args:
      unit: The unit to send.

    Returns:
      The 14 byte frame.
    """

    return f"+ {OVERLOAD_FIELD.rjust(VALUE_WIDTH)}{_format_unit(unit)}".encode("ascii") + TERMINATOR


def underload_frame(unit: Unit = Unit.GRAM) -> bytes:
    """
    Build the frame assumed to be sent in the underload range.

    Args:
      unit: The unit to send.

    Returns:
      The 14 byte frame.
    """

    return f"- {UNDERLOAD_FIELD.rjust(VALUE_WIDTH)}{_format_unit(unit)}".encode("ascii") + TERMINATOR


def quantize(value: decimal.Decimal, resolution: decimal.Decimal = RESOLUTION) -> decimal.Decimal:
    """
    Round a value to the display resolution of the balance.

    Args:
      value: The value to round.
      resolution: The resolution to round to.

    Returns:
      The rounded value.
    """

    return value.quantize(resolution, rounding=decimal.ROUND_HALF_UP)


def _repeat(frame: bytes, count: int | None) -> Scenario:
    """
    Repeat a frame a number of times or forever.

    Args:
      frame: The frame to repeat.
      count: How often, or None for forever.

    Returns:
      The scenario.
    """

    return itertools.repeat(frame) if count is None else itertools.repeat(frame, count)


def constant(value: decimal.Decimal, *, unit: Unit = Unit.GRAM, count: int | None = None) -> Scenario:
    """
    Send the same value, like a balance with a resting load.

    Args:
      value: The value to send.
      unit: The unit to send.
      count: How many frames, or None for an endless stream.

    Returns:
      The scenario.
    """

    return _repeat(format_frame(quantize(value), unit), count)


# PLR0913: independent scenario settings, all keyword-only with defaults.
def settle(  # noqa: PLR0913
    start: decimal.Decimal,
    target: decimal.Decimal,
    *,
    steps: int = 10,
    noise: decimal.Decimal = decimal.Decimal("0.3"),
    unit: Unit = Unit.GRAM,
    hold: int | None = None,
    seed: int = 0,
) -> Scenario:
    """
    Ramp from one value to another with decaying noise, then hold the target, like a load settling.

    Args:
      start: The first value.
      target: The value reached after `steps` frames.
      steps: How many frames the ramp takes.
      noise: Largest random deviation at the start of the ramp; it decays to zero.
      unit: The unit to send.
      hold: How many frames to hold the target afterwards, or None for forever.
      seed: Seed for the noise so scenarios are reproducible.

    Returns:
      The scenario.
    """

    generator = random.Random(seed)
    ramp: list[bytes] = []
    for step in range(steps):
        progress = decimal.Decimal(step) / decimal.Decimal(max(steps - 1, 1))
        wobble = decimal.Decimal(generator.uniform(-1.0, 1.0)) * noise * (1 - progress)
        value = quantize(start + (target - start) * progress + wobble)
        ramp.append(format_frame(value, unit))

    return itertools.chain(ramp, _repeat(format_frame(quantize(target), unit), hold))


def drift(
    start: decimal.Decimal,
    step: decimal.Decimal,
    *,
    unit: Unit = Unit.GRAM,
    count: int | None = None,
) -> Scenario:
    """
    Change the value by a fixed step every frame, like a draught or an evaporating sample.

    Args:
      start: The first value.
      step: The change per frame.
      unit: The unit to send.
      count: How many frames, or None for an endless stream.

    Returns:
      The scenario.
    """

    frames = (format_frame(quantize(start + step * index), unit) for index in itertools.count())
    return frames if count is None else itertools.islice(frames, count)


def step_load(
    weights: collections.abc.Sequence[decimal.Decimal],
    *,
    hold: int = 10,
    unit: Unit = Unit.GRAM,
) -> Scenario:
    """
    Hold each weight for a number of frames in turn, like loads being swapped.

    Args:
      weights: The values to send one after another.
      hold: How many frames each value is held.
      unit: The unit to send.

    Returns:
      The scenario.
    """

    return itertools.chain.from_iterable(constant(weight, unit=unit, count=hold) for weight in weights)


class LoadSequence:
    """
    Loads that rest on the pan one after another, each one until `advance` is called.

    `step_load` swaps the load after a number of frames. Here the swap happens on request, so a client that
    weighs, adds something and weighs again finds the next load at every weighing, however long the steps in
    between take. The last load stays on the pan.

    Args:
      weights: The loads in order, at least one.
      unit: The unit to send.

    Raises:
      ValueError: If no load is given, or a load does not fit the display.
    """

    def __init__(self, weights: collections.abc.Sequence[decimal.Decimal], *, unit: Unit = Unit.GRAM) -> None:
        if not weights:
            msg = "A load sequence needs at least one load."
            raise ValueError(msg)

        self._frames = [format_frame(quantize(weight), unit) for weight in weights]
        self._index = 0

    def scenario(self) -> Scenario:
        """
        Send the current load, frame after frame, without end.

        Returns:
          The scenario. It follows `advance` from the next frame on.
        """

        while True:
            yield self._frames[self._index]

    def advance(self) -> None:
        """Put the next load on the pan; the last load stays."""

        self._index = min(self._index + 1, len(self._frames) - 1)


def overload(*, unit: Unit = Unit.GRAM, count: int | None = None) -> Scenario:
    """
    Send overload frames.

    Args:
      unit: The unit to send.
      count: How many frames, or None for an endless stream.

    Returns:
      The scenario.
    """

    return _repeat(overload_frame(unit), count)


def underload(*, unit: Unit = Unit.GRAM, count: int | None = None) -> Scenario:
    """
    Send underload frames.

    Args:
      unit: The unit to send.
      count: How many frames, or None for an endless stream.

    Returns:
      The scenario.
    """

    return _repeat(underload_frame(unit), count)


def silence(ticks: int) -> Scenario:
    """
    Send nothing for a number of ticks, like a balance in a menu.

    Args:
      ticks: How many ticks to stay quiet.

    Returns:
      The scenario.
    """

    return itertools.repeat(None, ticks)


def key_presses(
    values: collections.abc.Iterable[decimal.Decimal],
    *,
    gap: int,
    unit: Unit = Unit.GRAM,
) -> Scenario:
    """
    Send one frame per value with quiet ticks in between, like an operator pressing UNIT in key output mode.

    Args:
      values: The values sent on each press.
      gap: How many quiet ticks follow each press.
      unit: The unit to send.

    Returns:
      The scenario.
    """

    return itertools.chain.from_iterable(
        itertools.chain([format_frame(quantize(value), unit)], silence(gap)) for value in values
    )


def chain(*scenarios: Scenario) -> Scenario:
    """
    Play scenarios one after another.

    Args:
      *scenarios: The scenarios in order.

    Returns:
      The combined scenario.
    """

    return itertools.chain(*scenarios)


def replay(
    chunks: collections.abc.Sequence[Chunk],
    *,
    rate_hz: float = REPLAY_RATE_HZ,
    speed: float = 1.0,
) -> Scenario:
    """
    Play a recording back at its recorded timing, quantised to the tick rate.

    Use with a transport running at the same `rate_hz`, for example
    ``create_simulated_connection(..., scenario=replay(chunks), rate_hz=REPLAY_RATE_HZ)``.

    Args:
      chunks: The recording, as loaded by `ussolid_dbs.io.capture.load_capture`.
      rate_hz: Ticks per second of the transport that plays the scenario.
      speed: Playback speed; 2.0 plays twice as fast as recorded.

    Returns:
      The scenario, one item per tick, ending with the last chunk.

    Raises:
      ValueError: If `rate_hz` or `speed` is not positive.
    """

    if rate_hz <= 0 or speed <= 0:
        msg = f"rate_hz and speed must be positive, got {rate_hz} and {speed}."
        raise ValueError(msg)

    ticks: dict[int, bytearray] = {}
    for elapsed, data in chunks:
        index = round(elapsed / speed * rate_hz)
        ticks.setdefault(index, bytearray()).extend(data)

    last = max(ticks) if ticks else -1
    return (bytes(ticks[index]) if index in ticks else None for index in range(last + 1))


class SimulatedTransport(Transport):
    """
    In-process transport that plays a scenario at the frame rate of the balance.

    Bytes written to it are ignored, exactly like the real balance ignores its RS232 input.

    Args:
      scenario: The frames to send, defaults to an endless stream of ``0.0 g``.
      rate_hz: How many ticks per second.
      chunk_size: If set, every frame is delivered in chunks of this many bytes to exercise the decoder.
    """

    def __init__(
        self,
        scenario: Scenario | None = None,
        rate_hz: float = DEFAULT_RATE_HZ,
        chunk_size: int | None = None,
    ) -> None:
        super().__init__()
        if rate_hz <= 0:
            msg = f"The frame rate must be positive, got {rate_hz}."
            raise ValueError(msg)
        if chunk_size is not None and chunk_size < 1:
            msg = f"The chunk size must be at least 1, got {chunk_size}."
            raise ValueError(msg)

        self._scenario = scenario if scenario is not None else constant(decimal.Decimal("0.0"))
        self._interval = 1.0 / rate_hz
        self._chunk_size = chunk_size
        self._queue: collections.deque[bytes] = collections.deque()
        self._handle: asyncio.TimerHandle | None = None
        self._next_at: float | None = None
        self.exhausted = False
        """Whether the scenario has run out of frames."""

    def _open(self) -> None:
        self.exhausted = False

    def _close(self) -> None:
        self._cancel_timer()

    def _ensure_reader(self) -> None:
        if not self._has_reader and not self._is_closing:
            self._has_reader = True
            self._schedule()

    def _remove_reader(self) -> None:
        self._has_reader = False
        self._cancel_timer()

    @typing.override
    def _read(self, blocking: bool = True) -> bytes | None:
        del blocking
        return self._queue.popleft() if self._queue else None

    def _ensure_writer(self) -> None:
        self._has_writer = True

    def _remove_writer(self) -> None:
        self._has_writer = False

    def _write(self, data: bytes) -> int:
        return len(data)

    def _schedule(self) -> None:
        """Arrange for the next tick on a fixed grid so the rate does not drift over long scenarios."""

        if self._handle is not None or not self._has_reader or self._is_closing:
            return

        now = self._loop.time()
        if self._next_at is None or self._next_at < now - self._interval:
            self._next_at = now
        self._next_at += self._interval
        self._handle = self._loop.call_at(self._next_at, self._tick)

    def _cancel_timer(self) -> None:
        """Stop the ticks."""

        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        self._next_at = None

    def _tick(self) -> None:
        """Deliver the next frame of the scenario, if any, and schedule the following tick."""

        self._handle = None
        if self._is_closing or not self._has_reader:
            return

        frame = next(self._scenario, None) if not self.exhausted else None
        if frame is None and not self.exhausted:
            try:
                self._scenario = itertools.chain([next(self._scenario)], self._scenario)
            except StopIteration:
                self.exhausted = True

        if frame is not None:
            for chunk in self._chunks(frame):
                self._queue.append(chunk)
                self._safe_read()

        if not self.exhausted:
            self._schedule()

    def _chunks(self, frame: bytes) -> collections.abc.Iterator[bytes]:
        """
        Split a frame into delivery chunks.

        Args:
          frame: The frame to split.

        Returns:
          The chunks, or the whole frame if no chunk size is set.
        """

        if self._chunk_size is None:
            return iter([frame])

        size = self._chunk_size
        return (frame[index : index + size] for index in range(0, len(frame), size))


async def create_simulated_connection(
    protocol_factory: collections.abc.Callable[..., P],
    /,
    *,
    scenario: Scenario | None = None,
    rate_hz: float = DEFAULT_RATE_HZ,
    chunk_size: int | None = None,
    **kwargs: typing.Any,
) -> tuple[SimulatedTransport, P]:
    """
    Create a simulated balance connection, a drop-in replacement for `create_serial_connection`.

    Args:
      protocol_factory: A callable that returns the protocol instance.
      scenario: The frames to send, defaults to an endless stream of ``0.0 g``.
      rate_hz: How many ticks per second.
      chunk_size: If set, frames are delivered in chunks of this many bytes.
      **kwargs: Serial connection arguments such as `port` or `baudrate`, accepted and ignored.

    Returns:
      The transport and the protocol attached to it.
    """

    del kwargs
    protocol = protocol_factory()
    transport = SimulatedTransport(scenario=scenario, rate_hz=rate_hz, chunk_size=chunk_size)
    transport.set_protocol(protocol)
    transport.open()

    return transport, protocol


class PtyBalanceEmitter:
    """
    Thread that writes a scenario to a file descriptor, for example the master side of a pseudo terminal.

    Together with `unitelabs.bus.testing.SerialDeviceMock` this lets the real `SerialTransport` be tested
    without a balance.

    Args:
      fd: The file descriptor to write to.
      scenario: The frames to send.
      rate_hz: How many ticks per second.
    """

    def __init__(self, fd: int, scenario: Scenario, rate_hz: float = DEFAULT_RATE_HZ) -> None:
        self._fd = fd
        self._scenario = scenario
        self._interval = 1.0 / rate_hz
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="balance-emitter", daemon=True)
        self.frames_sent = 0
        """How many frames have been written so far."""

    def start(self) -> None:
        """Start emitting."""

        self._thread.start()

    @property
    def running(self) -> bool:
        """Whether the emitter thread is still writing frames."""

        return self._thread.is_alive()

    def stop(self) -> None:
        """Stop emitting and wait for the thread to finish."""

        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def __enter__(self) -> typing.Self:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def _run(self) -> None:
        """Write one frame per tick until stopped or the scenario ends."""

        for frame in self._scenario:
            if self._stop.is_set():
                return
            if frame is not None:
                os.write(self._fd, frame)
                self.frames_sent += 1
            time.sleep(self._interval)
