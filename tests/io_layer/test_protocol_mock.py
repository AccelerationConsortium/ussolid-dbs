"""
Protocol tests that inject bytes directly, without any transport timing.

The mock transport never emits on its own, so frames are pushed through `data_received` exactly like
the serial transport would do it.
"""

import asyncio
import decimal
import errno
import logging
import re
import unittest.mock

import pytest
import serial
from unitelabs.bus.testing.mock_factory import create_mock_connection

from ussolid_dbs.io import (
    Cadence,
    CadenceConfig,
    DeviceNotConnected,
    NoReading,
    OutputMode,
    Overloaded,
    ReconnectPolicy,
    SerialSettings,
    StabilityConfig,
    StreamSettings,
    Unit,
    Unstable,
    UssDbsBalanceProtocol,
    WeighingMode,
    uss_dbs_balance_protocol,
)
from ussolid_dbs.io.simulation import format_frame, overload_frame

from .helpers import ZERO_FRAME

D = decimal.Decimal
FAST_STABILITY = StabilityConfig(window=5, min_span=0.05, max_age=2.0)
FAST_CADENCE = CadenceConfig(window=5, streaming_max_gap=0.1, sporadic_min_gap=0.2, silence_timeout=0.4)


FAST_RECONNECT = ReconnectPolicy(initial_delay=0.05, max_delay=0.05)


def make_protocol(
    *, output_mode: OutputMode = OutputMode.CONTINUOUS, reconnect: ReconnectPolicy | None = FAST_RECONNECT
) -> UssDbsBalanceProtocol:
    stream = StreamSettings(output_mode=output_mode, stability=FAST_STABILITY, cadence=FAST_CADENCE, tick_interval=0.05)
    return UssDbsBalanceProtocol(
        create_mock_connection, serial=SerialSettings(port="mock"), stream=stream, reconnect=reconnect
    )


async def inject(protocol: UssDbsBalanceProtocol, frames: list[bytes], *, spacing: float = 0.0) -> None:
    """Push frames once the transport is open, like the serial reader would."""

    await protocol.is_open.wait()
    for frame in frames:
        protocol.data_received(frame)
        if spacing:
            await asyncio.sleep(spacing)


async def open_with_frames(protocol: UssDbsBalanceProtocol, frames: list[bytes] | None = None) -> None:
    injector = asyncio.ensure_future(inject(protocol, frames or [ZERO_FRAME]))
    try:
        await protocol.open(validation_timeout=1.0)
    finally:
        await injector


@pytest.fixture
async def protocol():
    instance = make_protocol()
    await open_with_frames(instance)
    yield instance
    instance.close()


class TestOpen:
    async def test_open_succeeds_after_the_first_frame(self):
        instance = make_protocol()

        await open_with_frames(instance)

        assert instance.is_connected
        assert instance.port == "mock"
        assert instance.last_reading is not None
        assert instance.connected.current is True
        instance.close()

    async def test_open_fails_without_frames_in_continuous_mode(self):
        instance = make_protocol()

        with pytest.raises(NoReading, match=re.escape("no frame within 0.2 s")):
            await instance.open(validation_timeout=0.2)

        assert not instance.is_connected
        assert instance.connected.current is False
        instance.close()

    async def test_open_succeeds_without_frames_in_key_mode(self):
        instance = make_protocol(output_mode=OutputMode.KEY)

        await instance.open(validation_timeout=0.2)

        assert instance.is_connected
        assert instance.last_reading is None
        instance.close()

    async def test_open_rejects_garbage(self):
        instance = make_protocol()

        injector = asyncio.ensure_future(inject(instance, [b"garbage\r\n"]))
        try:
            with pytest.raises(NoReading):
                await instance.open(validation_timeout=0.2)
        finally:
            await injector

        instance.close()

    async def test_context_manager(self):
        instance = make_protocol()
        injector = asyncio.ensure_future(inject(instance, [ZERO_FRAME]))

        async with instance:
            assert instance.is_connected
        await injector

        assert not instance.is_connected

    async def test_no_device_without_port_and_without_match(self):
        instance = UssDbsBalanceProtocol(
            create_mock_connection, serial=SerialSettings(vendor_id=0xFFFF, product_id=0xFFFF)
        )

        with pytest.raises(DeviceNotConnected, match="No serial device matching"):
            await instance.open()


class TestWaitForReading:
    async def test_returns_the_next_reading(self, protocol: UssDbsBalanceProtocol):
        frame = format_frame(D("12.3"))
        injector = asyncio.ensure_future(inject(protocol, [frame]))

        reading = await protocol.wait_for_reading(timeout=1.0)
        await injector

        assert reading.value == D("12.3")
        assert reading.raw == frame

    async def test_times_out(self, protocol: UssDbsBalanceProtocol):
        with pytest.raises(NoReading, match=re.escape("within 0.1 s")):
            await protocol.wait_for_reading(timeout=0.1)

    async def test_raises_after_close(self, protocol: UssDbsBalanceProtocol):
        protocol.close()

        with pytest.raises(DeviceNotConnected):
            await protocol.wait_for_reading(timeout=0.1)

    async def test_two_subscribers_see_every_reading(self, protocol: UssDbsBalanceProtocol):
        frames = [format_frame(D(value)) for value in ("1.0", "2.0", "3.0")]
        first = protocol.subscribe_readings()
        second = protocol.subscribe_readings()

        await inject(protocol, frames)
        got_first = [await anext(first) for _ in frames]
        protocol.readings.unsubscribe(first)
        got_second = [await anext(second) for _ in frames]
        protocol.readings.unsubscribe(second)

        assert [reading.value for reading in got_first] == [D("1.0"), D("2.0"), D("3.0")]
        assert [reading.value for reading in got_second] == [D("1.0"), D("2.0"), D("3.0")]

    async def test_garbage_is_counted_and_the_stream_continues(self, protocol: UssDbsBalanceProtocol):
        await inject(protocol, [b"junk\r\n", b"\x00\xff" + ZERO_FRAME])

        assert protocol.stats.errors == 1
        assert protocol.stats.resyncs == 1
        assert protocol.stats.dropped_bytes == 2
        assert protocol.stats.frames == 2


class TestWaitForStableReading:
    async def test_settled_stream_is_stable(self, protocol: UssDbsBalanceProtocol):
        frames = [format_frame(D("5.0"))] * 6
        injector = asyncio.ensure_future(inject(protocol, frames, spacing=0.02))

        reading = await protocol.wait_for_stable_reading(timeout=1.0)
        await injector

        assert reading.value == D("5.0")

    async def test_ramp_is_unstable(self, protocol: UssDbsBalanceProtocol):
        frames = [format_frame(D(index) / 2) for index in range(20)]
        injector = asyncio.ensure_future(inject(protocol, frames, spacing=0.02))

        with pytest.raises(Unstable):
            await protocol.wait_for_stable_reading(timeout=0.3)
        await injector

    async def test_key_mode_returns_the_next_reading_as_stable(self):
        instance = make_protocol(output_mode=OutputMode.KEY)
        await instance.open(validation_timeout=0.2)
        injector = asyncio.ensure_future(inject(instance, [format_frame(D("7.7"))]))

        reading = await instance.wait_for_stable_reading(timeout=1.0)
        await injector

        assert reading.value == D("7.7")
        instance.close()


class TestModes:
    async def test_weighing_mode_transition_is_published_once(self, protocol: UssDbsBalanceProtocol):
        subscription = protocol.weighing_mode.subscribe()
        frames = [format_frame(D("1.0"))] * 3 + [format_frame(D("4"), Unit.PIECES)] * 3

        await inject(protocol, frames)
        modes = []
        while subscription.size:
            modes.append(await subscription.get(timeout=0.1))
        subscription.terminate()

        assert modes == [WeighingMode.COUNTING]
        assert protocol.current_weighing_mode is WeighingMode.COUNTING
        assert protocol.last_reading is not None
        assert protocol.last_reading.value_in_gram is None

    async def test_unit_change_resets_stability(self, protocol: UssDbsBalanceProtocol):
        grams = [format_frame(D("5.0"))] * 4
        await inject(protocol, grams, spacing=0.02)
        pieces = [format_frame(D("5"), Unit.PIECES)]
        injector = asyncio.ensure_future(inject(protocol, pieces, spacing=0.02))

        with pytest.raises(Unstable):
            await protocol.wait_for_stable_reading(timeout=0.15)
        await injector

    async def test_silence_in_continuous_mode(self, protocol: UssDbsBalanceProtocol):
        await inject(protocol, [ZERO_FRAME] * 5, spacing=0.02)
        assert protocol.current_cadence is Cadence.STREAMING

        await asyncio.sleep(0.6)

        assert protocol.current_cadence is Cadence.SILENT
        with pytest.raises(NoReading, match="stopped sending"):
            await protocol.wait_for_reading(timeout=1.0)

    async def test_silence_interrupts_a_pending_wait(self, protocol: UssDbsBalanceProtocol):
        await inject(protocol, [ZERO_FRAME] * 5, spacing=0.02)

        with pytest.raises(NoReading, match="stopped sending"):
            await protocol.wait_for_reading(timeout=5.0)

    async def test_silence_in_key_mode_is_normal(self):
        instance = make_protocol(output_mode=OutputMode.KEY)
        await instance.open(validation_timeout=0.2)
        await inject(instance, [ZERO_FRAME])

        await asyncio.sleep(0.6)

        assert instance.current_cadence is Cadence.SILENT
        with pytest.raises(NoReading, match=re.escape("within 0.1 s")):
            await instance.wait_for_reading(timeout=0.1)
        instance.close()

    async def test_streaming_in_key_mode_warns_once(self, caplog: pytest.LogCaptureFixture):
        instance = make_protocol(output_mode=OutputMode.KEY)
        await instance.open(validation_timeout=0.2)

        with caplog.at_level(logging.WARNING, logger="ussolid_dbs.io.uss_dbs_balance_protocol"):
            await inject(instance, [ZERO_FRAME] * 12, spacing=0.01)

        warnings = [record for record in caplog.records if "streams continuously" in record.getMessage()]
        assert len(warnings) == 1
        assert instance.output_mode is OutputMode.KEY
        assert instance.stats.frames == 12
        instance.close()

    async def test_cadence_is_published(self, protocol: UssDbsBalanceProtocol):
        subscription = protocol.cadence.subscribe()

        await inject(protocol, [ZERO_FRAME] * 5, spacing=0.02)

        assert await subscription.get(timeout=0.5) is Cadence.STREAMING
        subscription.terminate()


class TestFaults:
    async def test_overload_raises_on_wait(self, protocol: UssDbsBalanceProtocol):
        await inject(protocol, [overload_frame()])

        with pytest.raises(Overloaded):
            await protocol.wait_for_reading(timeout=0.1)
        assert protocol.stats.faults == 1

    async def test_overload_interrupts_a_pending_wait(self, protocol: UssDbsBalanceProtocol):
        injector = asyncio.ensure_future(inject(protocol, [overload_frame()]))

        with pytest.raises(Overloaded):
            await protocol.wait_for_reading(timeout=5.0)
        await injector

    async def test_good_frame_clears_the_fault(self, protocol: UssDbsBalanceProtocol):
        await inject(protocol, [overload_frame(), ZERO_FRAME])

        assert protocol.fault is None
        injector = asyncio.ensure_future(inject(protocol, [ZERO_FRAME]))
        assert (await protocol.wait_for_reading(timeout=1.0)).value == D("0.0")
        await injector

    async def test_faults_are_published(self, protocol: UssDbsBalanceProtocol):
        subscription = protocol.subscribe_faults()

        await inject(protocol, [overload_frame(), overload_frame()])
        first = await subscription.get(timeout=0.5)
        second = await subscription.get(timeout=0.5)
        subscription.terminate()

        assert isinstance(first, Overloaded)
        assert isinstance(second, Overloaded)
        assert first.raw == overload_frame()

    async def test_subjects_keep_a_bounded_history(self, protocol: UssDbsBalanceProtocol):
        await inject(protocol, [ZERO_FRAME] * 300)

        assert protocol.stats.frames >= 300
        # The CDK offers no public view of a subject's stored history; it is what must stay bounded.
        assert len(protocol.readings._values) <= 256  # noqa: SLF001


class TestConnectionLoss:
    async def test_lost_connection_is_published_and_reconnect_is_scheduled(
        self, protocol: UssDbsBalanceProtocol, monkeypatch: pytest.MonkeyPatch
    ):
        reopen = unittest.mock.AsyncMock()
        monkeypatch.setattr(protocol, "open", reopen)
        assert protocol.transport is not None

        protocol.transport.close()
        await asyncio.sleep(0.2)

        assert protocol.connected.current is False
        reopen.assert_awaited_once()

    async def test_no_reconnect_after_close(self, protocol: UssDbsBalanceProtocol, monkeypatch: pytest.MonkeyPatch):
        reopen = unittest.mock.AsyncMock()
        monkeypatch.setattr(protocol, "open", reopen)

        protocol.close()
        await asyncio.sleep(0.2)

        reopen.assert_not_awaited()

    async def test_no_reconnect_when_never_established(self, monkeypatch: pytest.MonkeyPatch):
        instance = make_protocol()
        with pytest.raises(NoReading):
            await instance.open(validation_timeout=0.1)
        reopen = unittest.mock.AsyncMock()
        monkeypatch.setattr(instance, "open", reopen)

        await asyncio.sleep(0.2)

        reopen.assert_not_awaited()

    async def test_reconnect_disabled(self, monkeypatch: pytest.MonkeyPatch):
        instance = make_protocol(reconnect=None)
        await open_with_frames(instance)
        reopen = unittest.mock.AsyncMock()
        monkeypatch.setattr(instance, "open", reopen)
        assert instance.transport is not None

        instance.transport.close()
        await asyncio.sleep(0.2)

        reopen.assert_not_awaited()

    async def test_stream_state_is_reset_on_reconnect(self, protocol: UssDbsBalanceProtocol):
        before = protocol.stats.frames
        await inject(protocol, [ZERO_FRAME] * 5, spacing=0.02)
        assert protocol.stats.frames == before + 5
        assert protocol.transport is not None

        protocol.transport.close()
        await asyncio.sleep(0)
        protocol.close()

        assert protocol.stats.frames == 0
        assert protocol.current_cadence is Cadence.UNKNOWN
        assert protocol.current_weighing_mode is None


class TestPortErrors:
    async def test_port_in_use_is_reported_as_such(self):
        async def locked(protocol_factory, /, **kwargs):
            raise serial.SerialException(errno.EAGAIN, "Could not exclusively lock port /dev/x: Resource busy")

        instance = UssDbsBalanceProtocol(locked, serial=SerialSettings(port="/dev/x"), reconnect=None)

        with pytest.raises(DeviceNotConnected, match="'/dev/x' is in use by another program"):
            await instance.open()
        assert instance.connected.current is False
        assert not instance.is_connected

    async def test_other_port_errors_name_the_port_and_the_cause(self):
        async def missing(protocol_factory, /, **kwargs):
            raise serial.SerialException(errno.ENOENT, "could not open port /dev/x: No such file or directory")

        instance = UssDbsBalanceProtocol(missing, serial=SerialSettings(port="/dev/x"), reconnect=None)

        with pytest.raises(DeviceNotConnected, match=r"Could not open serial port '/dev/x': .*No such file"):
            await instance.open()

    async def test_the_serial_port_is_opened_exclusively(self, monkeypatch: pytest.MonkeyPatch):
        received: dict[str, object] = {}

        async def fake_serial_connection(protocol_factory, /, **kwargs):
            received.update(kwargs)
            raise serial.SerialException(errno.ENOENT, "stop here")

        monkeypatch.setattr(uss_dbs_balance_protocol, "create_serial_connection", fake_serial_connection)
        instance = UssDbsBalanceProtocol(serial=SerialSettings(port="/dev/x"), reconnect=None)

        with pytest.raises(DeviceNotConnected):
            await instance.open()
        assert received["exclusive"] is True
        assert received["port"] == "/dev/x"
