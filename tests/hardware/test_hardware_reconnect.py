"""
Manual reconnect test against the real balance; needs an operator to unplug and replug the USB cable.

Run with ``USS_DBS_MANUAL=1 uv run pytest -m hardware tests/hardware/test_hardware_reconnect.py -s``.
"""

import asyncio
import os
import time

import click
import pytest

from ussolid_dbs.io import ReconnectPolicy, SerialSettings, UssDbsBalanceProtocol

pytestmark = [
    pytest.mark.hardware,
    pytest.mark.skipif(
        not os.environ.get("USS_DBS_MANUAL"), reason="set USS_DBS_MANUAL=1 to run operator-assisted tests"
    ),
]


async def test_reconnects_after_replugging_the_cable(balance_port: str, capsys: pytest.CaptureFixture[str]):
    protocol = UssDbsBalanceProtocol(
        serial=SerialSettings(port=balance_port), reconnect=ReconnectPolicy(initial_delay=1.0, max_delay=1.0)
    )
    await protocol.open()
    connection = protocol.connected.subscribe()

    with capsys.disabled():
        click.echo("\nUnplug the USB cable of the balance now, then plug it back in within 30 s.")

    assert await connection.get(lambda state: state is False, timeout=30.0) is False
    assert await connection.get(lambda state: state is True, timeout=30.0) is True
    reading = await protocol.wait_for_reading(timeout=5.0)
    protocol.close()

    assert time.monotonic() - reading.monotonic < 1.0
    await asyncio.sleep(0)
