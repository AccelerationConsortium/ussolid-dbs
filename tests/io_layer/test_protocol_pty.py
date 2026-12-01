"""
Full-stack tests: the real `SerialTransport` reading from a pseudo terminal fed by the balance simulator.

Pseudo terminals are not available on Windows, so these tests are skipped there.
"""

import asyncio
import decimal
import itertools
import os
import threading
import time

import pytest
from unitelabs.bus.testing.serial_device_mock import SerialDeviceMock

from ussolid_dbs.io import (
    Cadence,
    CadenceConfig,
    DeviceNotConnected,
    OutputMode,
    SerialSettings,
    StabilityConfig,
    StreamSettings,
    UssDbsBalanceProtocol,
)
from ussolid_dbs.io.simulation import PtyBalanceEmitter, constant, settle, silence

from .helpers import ZERO_FRAME

D = decimal.Decimal
RATE_HZ = 50.0
FAST_STABILITY = StabilityConfig(window=5, min_span=0.05, max_age=2.0)
FAST_CADENCE = CadenceConfig(window=5, streaming_max_gap=0.1, sporadic_min_gap=0.2, silence_timeout=0.4)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="pseudo terminals are not available on Windows")


def serial_protocol(serial_device: SerialDeviceMock) -> UssDbsBalanceProtocol:
    return UssDbsBalanceProtocol(
        serial=SerialSettings(port=serial_device.port),
        stream=StreamSettings(stability=FAST_STABILITY, cadence=FAST_CADENCE, tick_interval=0.05),
    )


class TestSerialTransportWithSimulator:
    async def test_reads_frames_through_the_serial_transport(self, serial_device: SerialDeviceMock):
        protocol = serial_protocol(serial_device)

        with PtyBalanceEmitter(serial_device.master, constant(D("12.3")), rate_hz=RATE_HZ) as emitter:
            async with protocol:
                reading = await protocol.wait_for_reading(timeout=2.0)
                await asyncio.sleep(0.5)

                assert reading.value == D("12.3")
                assert protocol.stats.frames >= 20
                assert protocol.stats.errors == 0
                assert protocol.current_cadence is Cadence.STREAMING
                assert emitter.frames_sent >= protocol.stats.frames

    async def test_resynchronises_when_the_stream_starts_mid_frame(self, serial_device: SerialDeviceMock):
        """The partial frame is sent after a short silence so it lands after pyserial flushed the input on open."""

        protocol = serial_protocol(serial_device)
        scenario = itertools.chain(silence(10), iter([ZERO_FRAME[5:]]), constant(D("0")))

        with PtyBalanceEmitter(serial_device.master, scenario, rate_hz=RATE_HZ):
            async with protocol:
                await protocol.wait_for_reading(timeout=2.0)
                await asyncio.sleep(0.2)

                assert protocol.stats.resyncs == 1
                assert protocol.stats.errors == 0

    async def test_stable_reading_through_the_serial_transport(self, serial_device: SerialDeviceMock):
        protocol = serial_protocol(serial_device)

        with PtyBalanceEmitter(serial_device.master, settle(D("0"), D("99.9"), steps=10), rate_hz=RATE_HZ):
            async with protocol:
                reading = await protocol.wait_for_stable_reading(timeout=3.0)

                assert reading.value == D("99.9")

    async def test_shutdown_leaves_nothing_behind(self, serial_device: SerialDeviceMock):
        protocol = serial_protocol(serial_device)
        threads_before = {thread.name for thread in threading.enumerate()}
        emitter = PtyBalanceEmitter(serial_device.master, constant(D("1")), rate_hz=RATE_HZ)
        emitter.start()
        await protocol.open()
        await protocol.wait_for_reading(timeout=2.0)

        protocol.close()
        emitter.stop()
        await asyncio.sleep(0.1)

        assert not protocol.is_connected
        assert {thread.name for thread in threading.enumerate()} <= threads_before | {"balance-emitter"}
        assert not emitter.running
        pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()]
        assert not [task for task in pending if "tick" in repr(task.get_coro())]


class TestExclusiveAccess:
    async def test_a_second_program_cannot_open_the_port(self, serial_device: SerialDeviceMock):
        # Key output mode validates without frames, so the test needs no emitter.
        stream = StreamSettings(output_mode=OutputMode.KEY)
        first = UssDbsBalanceProtocol(serial=SerialSettings(port=serial_device.port), stream=stream, reconnect=None)
        second = UssDbsBalanceProtocol(serial=SerialSettings(port=serial_device.port), stream=stream, reconnect=None)

        await first.open()
        try:
            started = time.monotonic()
            with pytest.raises(DeviceNotConnected, match="is in use by another program"):
                await second.open()
            assert time.monotonic() - started < 1.0  # at once, not after the validation timeout
            assert not second.is_connected
        finally:
            first.close()
            await asyncio.sleep(0.1)

        await second.open()
        assert second.is_connected
        second.close()
