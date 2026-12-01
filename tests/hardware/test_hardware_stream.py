"""
Stream tests against the real balance.

Preconditions: balance switched on and warmed up, continuous output (menu C5-0), unit set to grams.
"""

import asyncio
import time

import pytest

from ussolid_dbs.io import (
    FRAME_LENGTH,
    Cadence,
    DeviceNotConnected,
    SerialSettings,
    Unit,
    UssDbsBalanceProtocol,
    WeighingMode,
)

pytestmark = pytest.mark.hardware


async def test_open_validates_the_first_frame_quickly(balance_port: str):
    protocol = UssDbsBalanceProtocol(serial=SerialSettings(port=balance_port))
    started = time.monotonic()

    await protocol.open()
    elapsed = time.monotonic() - started
    protocol.close()

    assert elapsed < 2.0
    assert protocol.last_reading is not None


async def test_streams_about_ten_frames_per_second(balance: UssDbsBalanceProtocol):
    subscription = balance.subscribe_readings()
    readings = []
    deadline = time.monotonic() + 5.0

    while time.monotonic() < deadline:
        readings.append(await asyncio.wait_for(anext(subscription), timeout=1.0))
    balance.readings.unsubscribe(subscription)

    assert len(readings) >= 40, f"only {len(readings)} frames in 5 s"
    assert balance.stats.errors == 0, "every frame must parse"
    assert 5.0 < balance.stats.frames_per_second < 15.0
    assert all(len(reading.raw) == FRAME_LENGTH for reading in readings)


async def test_cadence_and_mode_are_observed(balance: UssDbsBalanceProtocol):
    await asyncio.sleep(1.0)

    assert balance.current_cadence is Cadence.STREAMING
    assert balance.is_streaming
    assert balance.current_weighing_mode is WeighingMode.WEIGHING


async def test_unit_is_gram(balance: UssDbsBalanceProtocol):
    reading = await balance.wait_for_reading(timeout=1.0)

    if reading.unit is not Unit.GRAM:
        pytest.skip(f"Balance displays {reading.unit.code}, press UNIT until it shows g.")

    assert reading.value_in_gram == reading.value


async def test_reading_is_fresh(balance: UssDbsBalanceProtocol):
    reading = await balance.wait_for_reading(timeout=1.0)

    assert time.monotonic() - reading.monotonic < 0.2


async def test_port_was_resolved_from_usb_ids(balance_port: str):
    protocol = UssDbsBalanceProtocol()

    try:
        resolved = protocol.resolve_port()
    except DeviceNotConnected as error:
        pytest.skip(f"USB id lookup not applicable: {error}")

    assert resolved == balance_port
