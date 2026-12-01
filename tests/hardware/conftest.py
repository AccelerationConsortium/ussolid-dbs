"""
Fixtures for tests against the real balance.

The balance is found through `USS_DBS_PORT`, or by the USB ids of its FTDI adapter (optionally narrowed
with `USS_DBS_SERIAL`). Without a balance every test in this directory is skipped. Pass
`--record-captures` to save the raw bytes of every test as a golden capture.
"""

import datetime as dt
import os
import pathlib

import pytest
from unitelabs.bus import SerialDeviceManager

from ussolid_dbs.io import FTDI_PRODUCT_ID, FTDI_VENDOR_ID, SerialSettings, UssDbsBalanceProtocol

CAPTURES = pathlib.Path(__file__).parent.parent / "io_layer" / "fixtures" / "frames"


def find_balance_port() -> str | None:
    if port := os.environ.get("USS_DBS_PORT"):
        return port

    filters: dict[str, int | str] = {"vid": FTDI_VENDOR_ID, "pid": FTDI_PRODUCT_ID}
    if serial_number := os.environ.get("USS_DBS_SERIAL"):
        filters["serial_number"] = serial_number

    devices = SerialDeviceManager.filter(**filters)
    return devices[0].device if devices else None


class RecordingProtocol(UssDbsBalanceProtocol):
    """Protocol that keeps every received byte so it can be saved as a golden capture."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.recorded = bytearray()

    def data_received(self, data: bytes) -> None:
        self.recorded.extend(data)
        super().data_received(data)


@pytest.fixture(scope="session")
def balance_port() -> str:
    port = find_balance_port()
    if port is None:
        pytest.skip("No balance connected: set USS_DBS_PORT or plug in the FTDI adapter of the balance.")

    return port


@pytest.fixture
async def balance(request: pytest.FixtureRequest, balance_port: str):
    protocol = RecordingProtocol(serial=SerialSettings(port=balance_port))
    await protocol.open()

    yield protocol

    protocol.close()
    if request.config.getoption("--record-captures") and protocol.recorded:
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
        path = CAPTURES / f"{request.node.name}_{stamp}.bin"
        path.write_bytes(bytes(protocol.recorded))
