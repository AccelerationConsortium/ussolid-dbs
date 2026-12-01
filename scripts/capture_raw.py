"""
Capture the raw serial output of the balance, read-only, into golden files for the test suite.

Writes ``<name>_<timestamp>.bin`` with the raw bytes and ``<name>_<timestamp>.jsonl`` with one line per
received chunk (seconds since start, chunk as hex). Nothing is ever written to the balance. Recordings
can be replayed offline with `ussolid_dbs.io.simulation.replay`.
"""

import pathlib

import click
import serial
from unitelabs.bus import SerialDeviceManager

from ussolid_dbs.io import DEFAULT_BAUDRATE, FTDI_PRODUCT_ID, FTDI_VENDOR_ID, Chunk
from ussolid_dbs.io.capture import record, summarize, write_capture

SHOWN_CHUNKS = 5
"""How many received chunks are echoed while capturing."""


def find_port() -> str | None:
    """
    Find the serial port of the FTDI adapter the balance is connected through.

    Returns:
      The device path, or None if no FTDI adapter is connected.
    """

    devices = SerialDeviceManager.filter(vid=FTDI_VENDOR_ID, pid=FTDI_PRODUCT_ID)
    return devices[0].device if devices else None


@click.command()
@click.option("--port", default=None, help="Serial port, defaults to the first FTDI adapter found.")
@click.option("--baudrate", default=DEFAULT_BAUDRATE, show_default=True, help="Baud rate of the balance.")
@click.option("--seconds", default=10.0, show_default=True, help="How long to capture.")
@click.option(
    "--out",
    type=click.Path(file_okay=False, path_type=pathlib.Path),
    default=pathlib.Path("tests/io_layer/fixtures/frames"),
    show_default=True,
    help="Directory for the capture files.",
)
@click.option("--name", default="capture", show_default=True, help="Prefix of the capture files.")
def main(port: str | None, baudrate: int, seconds: float, out: pathlib.Path, name: str) -> None:
    """Capture raw frames from the balance into golden files."""

    port = port or find_port()
    if port is None:
        msg = "No serial port given and no FTDI adapter found."
        raise click.ClickException(msg)

    click.echo(f"Capturing {seconds:.1f} s from {port} at {baudrate} baud (read-only).")
    shown = 0

    def show(chunk: Chunk) -> None:
        nonlocal shown
        if shown < SHOWN_CHUNKS:
            shown += 1
            click.echo(f"  {chunk[0]:6.3f} s  {chunk[1]!r}")

    try:
        chunks = record(port, baudrate=baudrate, seconds=seconds, on_chunk=show)
    except serial.SerialException as error:
        msg = f"Could not open {port}: {error}. If the connector is running, stop it first: it holds the port."
        raise click.ClickException(msg) from error
    summary = summarize(chunks)
    binary_path, chunks_path = write_capture(chunks, out, name)

    click.echo(
        f"{summary.byte_count} bytes in {summary.chunks} chunks, {summary.frames} frames, {summary.errors} errors, "
        f"{summary.resyncs} resyncs, {summary.frames_per_second:.1f} frames/s over {summary.duration:.2f} s."
    )
    click.echo(f"Wrote {binary_path} and {chunks_path}.")


if __name__ == "__main__":
    main()
