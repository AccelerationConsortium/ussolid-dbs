"""
Record the raw serial output of the balance and load such recordings back.

A recording is a list of chunks, each the bytes received in one read together with the time since the
start of the recording. It is stored as two files: ``<name>.bin`` with the plain bytes and
``<name>.jsonl`` with one JSON object per chunk (``t`` in seconds, ``hex`` encoded bytes). Recordings
are the golden data of the test suite and can be replayed through the simulator with
`ussolid_dbs.io.simulation.replay`.
"""

import collections.abc
import dataclasses
import datetime as dt
import json
import pathlib
import time

from .errors import FrameError
from .frame import FrameDecoder, parse_frame

Chunk = tuple[float, bytes]
"""Bytes received in one read and the seconds since the start of the recording."""

DEFAULT_READ_TIMEOUT = 0.05
"""Seconds `record` waits for the first byte of a burst before checking the clock again."""


@dataclasses.dataclass(frozen=True)
class CaptureSummary:
    """
    What a recording contains.

    Attributes:
      chunks: Number of reads.
      byte_count: Total bytes received.
      frames: Readings that parse.
      errors: Frames that do not parse.
      resyncs: Times the decoder discarded bytes to find a frame boundary.
      duration: Seconds from the start of the recording to the last chunk.
      frames_per_second: Parsed frames divided by the duration, or 0.0 for an empty recording.
    """

    chunks: int
    byte_count: int
    frames: int
    errors: int
    resyncs: int
    duration: float
    frames_per_second: float


def join_chunks(chunks: collections.abc.Iterable[Chunk]) -> bytes:
    """
    Concatenate the bytes of a recording.

    Args:
      chunks: The recording.

    Returns:
      The plain byte stream, identical to the ``.bin`` file.
    """

    return b"".join(data for _, data in chunks)


def summarize(chunks: collections.abc.Sequence[Chunk]) -> CaptureSummary:
    """
    Decode a recording and count what it contains.

    Args:
      chunks: The recording.

    Returns:
      The summary.
    """

    decoder = FrameDecoder()
    frames = 0
    errors = 0
    for _, data in chunks:
        for frame in decoder.feed(data):
            try:
                parse_frame(frame)
            except FrameError:
                errors += 1
            else:
                frames += 1

    duration = chunks[-1][0] if chunks else 0.0
    return CaptureSummary(
        chunks=len(chunks),
        byte_count=sum(len(data) for _, data in chunks),
        frames=frames,
        errors=errors,
        resyncs=decoder.resyncs,
        duration=duration,
        frames_per_second=frames / duration if duration > 0 else 0.0,
    )


def write_capture(
    chunks: collections.abc.Sequence[Chunk],
    directory: pathlib.Path,
    name: str,
    *,
    stamp: str | None = None,
) -> tuple[pathlib.Path, pathlib.Path]:
    """
    Store a recording as ``<name>_<stamp>.bin`` and ``<name>_<stamp>.jsonl``.

    Args:
      chunks: The recording.
      directory: Where to write; created if missing.
      name: Prefix of the file names.
      stamp: Suffix of the file names, defaults to the current UTC time.

    Returns:
      The paths of the ``.bin`` and the ``.jsonl`` file.
    """

    directory.mkdir(parents=True, exist_ok=True)
    stamp = stamp or dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    binary_path = directory / f"{name}_{stamp}.bin"
    chunks_path = directory / f"{name}_{stamp}.jsonl"

    binary_path.write_bytes(join_chunks(chunks))
    lines = [json.dumps({"t": elapsed, "hex": data.hex()}) for elapsed, data in chunks]
    chunks_path.write_text("".join(f"{line}\n" for line in lines), encoding="ascii")

    return binary_path, chunks_path


def load_capture(path: pathlib.Path) -> list[Chunk]:
    """
    Load a recording from its ``.jsonl`` file.

    Args:
      path: The ``.jsonl`` file written by `write_capture`.

    Returns:
      The chunks in recording order.

    Raises:
      ValueError: If a line is not a JSON object with a non-negative ``t`` and a hex ``hex`` field, or
        if the times are not in ascending order.
    """

    chunks: list[Chunk] = []
    previous = -1.0
    for number, line in enumerate(path.read_text(encoding="ascii").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            elapsed = float(row["t"])
            data = bytes.fromhex(row["hex"])
        except (ValueError, KeyError, TypeError) as error:
            msg = f"{path}:{number}: not a capture chunk ({error})."
            raise ValueError(msg) from None
        if elapsed < 0 or elapsed < previous:
            msg = f"{path}:{number}: chunk times must be non-negative and ascending, got {elapsed} after {previous}."
            raise ValueError(msg)
        previous = elapsed
        chunks.append((elapsed, data))

    return chunks


def record(
    port: str,
    *,
    baudrate: int = 9600,
    seconds: float = 10.0,
    read_timeout: float = DEFAULT_READ_TIMEOUT,
    on_chunk: collections.abc.Callable[[Chunk], None] | None = None,
) -> list[Chunk]:
    """
    Record the serial output of the balance for a while. Nothing is written to the balance.

    This blocks the calling thread for `seconds`; it is meant for scripts and synchronous tests. Each
    chunk is one burst of bytes: the first byte is awaited for at most `read_timeout`, then everything
    already received is taken along, so chunk times are close to frame times.

    Args:
      port: The serial port.
      baudrate: The baud rate configured on the balance.
      seconds: How long to record.
      read_timeout: Seconds to wait for the first byte of a burst.
      on_chunk: Called with every chunk as it is received, for progress output.

    Returns:
      The recording.

    Raises:
      serial.SerialException: If the port cannot be opened, for example because a running connector holds it;
        the port is opened exclusively.
    """

    import serial  # pyserial is only needed when actually recording

    chunks: list[Chunk] = []
    with serial.serial_for_url(
        port, baudrate=baudrate, bytesize=8, parity="N", stopbits=1, timeout=read_timeout, exclusive=True
    ) as connection:
        started = time.monotonic()
        while time.monotonic() - started < seconds:
            data = connection.read(1)
            if not data:
                continue
            waiting = connection.in_waiting
            if waiting:
                data += connection.read(waiting)
            chunk = (time.monotonic() - started, bytes(data))
            chunks.append(chunk)
            if on_chunk is not None:
                on_chunk(chunk)

    return chunks
