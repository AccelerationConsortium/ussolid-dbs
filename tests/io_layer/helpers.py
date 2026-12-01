"""Helpers shared by the I/O tests."""

import datetime as dt
import decimal

from ussolid_dbs.io import FrameDecoder, Reading, Unit, parse_frame

ZERO_FRAME = b"+     0.0g  \r\n"
"""The frame verified on the real balance."""


def make_reading(value: str, monotonic: float, unit: Unit = Unit.GRAM) -> Reading:
    """Build a reading without going through the wire format."""

    return Reading(
        value=decimal.Decimal(value),
        unit=unit,
        raw=b"",
        monotonic=monotonic,
        received_at=dt.datetime.fromtimestamp(monotonic, tz=dt.UTC),
    )


def decode_chunked(data: bytes, chunk_sizes: list[int]) -> tuple[FrameDecoder, list[Reading]]:
    """Feed `data` to a fresh decoder in chunks of the given sizes, cycling through them."""

    decoder = FrameDecoder()
    readings: list[Reading] = []
    offset = 0
    index = 0
    while offset < len(data):
        size = chunk_sizes[index % len(chunk_sizes)]
        index += 1
        readings.extend(parse_frame(frame) for frame in decoder.feed(data[offset : offset + size]))
        offset += size

    return decoder, readings


def values(readings: list[Reading]) -> list[tuple[decimal.Decimal, Unit]]:
    """Reduce readings to what the wire carries, ignoring timestamps."""

    return [(reading.value, reading.unit) for reading in readings]
