"""
Stability tests against the real balance.

Preconditions: continuous output, unit grams, nothing on the pan, balance tared on its panel.
"""

import decimal
import time

import pytest

from ussolid_dbs.io import UssDbsBalanceProtocol

pytestmark = pytest.mark.hardware


async def test_empty_pan_reads_stable_near_zero(balance: UssDbsBalanceProtocol):
    reading = await balance.wait_for_stable_reading(timeout=5.0)

    assert abs(reading.value) <= decimal.Decimal("0.2"), (
        f"stable reading is {reading.value} {reading.unit.code}; the pan must be empty and tared"
    )


async def test_stable_reading_arrives_within_three_seconds(balance: UssDbsBalanceProtocol):
    started = time.monotonic()

    await balance.wait_for_stable_reading(timeout=3.0)

    assert time.monotonic() - started < 3.0
