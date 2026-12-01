"""
Recorder test against the real balance: the capture tooling itself must work on the hardware.

Preconditions: continuous output, unit grams.
"""

import pathlib

import pytest

from ussolid_dbs.io import join_chunks, load_capture, record, summarize, write_capture

pytestmark = pytest.mark.hardware


def test_record_two_seconds_and_store_them(balance_port: str, tmp_path: pathlib.Path):
    chunks = record(balance_port, seconds=2.0)

    summary = summarize(chunks)
    binary_path, chunks_path = write_capture(chunks, tmp_path, "hardware", stamp="test")

    assert summary.frames >= 15, "about ten frames per second are expected"
    assert summary.errors == 0
    assert 5.0 < summary.frames_per_second < 15.0
    assert binary_path.read_bytes() == join_chunks(chunks)
    assert load_capture(chunks_path) == chunks
