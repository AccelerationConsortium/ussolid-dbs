"""
Tests built on the recording taken from the real balance on 2026-10-14.

The recording is pushed through every layer offline: decoder, cadence classifier, stability detector,
the simulated transport and the full protocol, so the behaviour seen on the hardware is reproducible
without the hardware.
"""

import asyncio
import datetime as dt
import decimal
import itertools
import os
import pathlib
import statistics
import time

import pytest
from unitelabs.bus.testing.serial_device_mock import SerialDeviceMock

from ussolid_dbs.io import (
    Cadence,
    CadenceClassifier,
    FrameDecoder,
    SerialSettings,
    StabilityDetector,
    Unit,
    UssDbsBalanceProtocol,
    WeighingMode,
    join_chunks,
    load_capture,
    parse_frame,
    record,
    summarize,
    write_capture,
)
from ussolid_dbs.io.capture import Chunk
from ussolid_dbs.io.simulation import (
    REPLAY_RATE_HZ,
    PtyBalanceEmitter,
    constant,
    create_simulated_connection,
    replay,
)

from .helpers import ZERO_FRAME

D = decimal.Decimal


def readings_with_chunk_times(chunks: list[Chunk]):
    """Decode a recording, stamping every reading with the time of the chunk it arrived in."""

    decoder = FrameDecoder()
    readings = []
    for elapsed, data in chunks:
        received_at = dt.datetime.fromtimestamp(elapsed, tz=dt.UTC)
        readings.extend(parse_frame(frame, monotonic=elapsed, received_at=received_at) for frame in decoder.feed(data))
    return readings


@pytest.fixture
def raw_chunks(raw_capture_jsonl: pathlib.Path) -> list[Chunk]:
    return load_capture(raw_capture_jsonl)


class TestRecordingFiles:
    def test_timing_file_matches_byte_file(self, raw_chunks: list[Chunk], raw_capture: bytes):
        assert join_chunks(raw_chunks) == raw_capture

    def test_recording_shape(self, raw_chunks: list[Chunk]):
        """The recorder of that day read with a 0.2 s timeout, so most chunks hold exactly two frames."""

        lengths = [len(data) for _, data in raw_chunks]
        gaps = [later - earlier for (earlier, _), (later, _) in itertools.pairwise(raw_chunks)]

        assert len(raw_chunks) == 15
        assert lengths.count(28) >= 12
        assert sum(lengths) == 429
        assert min(gaps) > 0.19
        assert max(gaps) < 0.22
        assert 3.0 < raw_chunks[-1][0] < 3.1

    def test_summary_of_the_recording(self, raw_chunks: list[Chunk]):
        summary = summarize(raw_chunks)

        assert summary.chunks == 15
        assert summary.byte_count == 429
        assert summary.frames == 30
        assert summary.errors == 0
        assert summary.resyncs == 0
        assert 8.0 < summary.frames_per_second < 12.0

    def test_summary_of_an_empty_recording(self):
        summary = summarize([])

        assert summary.frames == 0
        assert summary.duration == 0.0
        assert summary.frames_per_second == 0.0

    def test_summary_counts_unparseable_frames(self):
        summary = summarize([(0.0, ZERO_FRAME), (0.1, b"junk\r\n"), (0.2, ZERO_FRAME)])

        assert summary.frames == 2
        assert summary.errors == 1

    def test_write_and_load_round_trip(self, raw_chunks: list[Chunk], tmp_path: pathlib.Path):
        binary_path, chunks_path = write_capture(raw_chunks, tmp_path / "out", "balance", stamp="test")

        assert binary_path == tmp_path / "out" / "balance_test.bin"
        assert chunks_path == tmp_path / "out" / "balance_test.jsonl"
        assert binary_path.read_bytes() == join_chunks(raw_chunks)
        assert load_capture(chunks_path) == raw_chunks

    def test_write_uses_a_timestamp_by_default(self, tmp_path: pathlib.Path):
        binary_path, chunks_path = write_capture([(0.0, ZERO_FRAME)], tmp_path, "x")

        assert binary_path.name.startswith("x_20")
        assert binary_path.suffix == ".bin"
        assert chunks_path.suffix == ".jsonl"

    @pytest.mark.parametrize(
        ("line", "message"),
        [
            ('{"t": 0.1}', "not a capture chunk"),
            ('{"t": 0.1, "hex": "zz"}', "not a capture chunk"),
            ('{"t": "soon", "hex": "2b"}', "not a capture chunk"),
            ("[1, 2]", "not a capture chunk"),
            ('{"t": -1, "hex": "2b"}', "ascending"),
        ],
    )
    def test_load_rejects_malformed_lines(self, tmp_path: pathlib.Path, line: str, message: str):
        path = tmp_path / "bad.jsonl"
        path.write_text(line + "\n")

        with pytest.raises(ValueError, match=message):
            load_capture(path)

    def test_load_rejects_descending_times(self, tmp_path: pathlib.Path):
        path = tmp_path / "bad.jsonl"
        path.write_text('{"t": 1.0, "hex": "2b"}\n{"t": 0.5, "hex": "2b"}\n')

        with pytest.raises(ValueError, match="ascending"):
            load_capture(path)

    def test_load_skips_blank_lines(self, tmp_path: pathlib.Path):
        path = tmp_path / "sparse.jsonl"
        path.write_text('\n{"t": 0.0, "hex": "2b20"}\n\n')

        assert load_capture(path) == [(0.0, b"+ ")]


class TestRecordingThroughTheLayers:
    def test_every_frame_is_zero_gram(self, raw_chunks: list[Chunk]):
        readings = readings_with_chunk_times(raw_chunks)

        assert len(readings) == 30
        assert {reading.value for reading in readings} == {D("0.0")}
        assert {reading.unit for reading in readings} == {Unit.GRAM}
        assert {reading.mode for reading in readings} == {WeighingMode.WEIGHING}

    def test_cadence_classifies_the_recording_as_streaming(self, raw_chunks: list[Chunk]):
        classifier = CadenceClassifier()
        readings = readings_with_chunk_times(raw_chunks)

        history = [classifier.observe(reading.monotonic) for reading in readings]

        assert history[-1] is Cadence.STREAMING
        assert Cadence.SPORADIC not in history
        assert classifier.tick(readings[-1].monotonic + 0.5) is Cadence.STREAMING
        assert classifier.tick(readings[-1].monotonic + 2.5) is Cadence.SILENT

    def test_frame_rate_of_the_recording_is_about_ten_hertz(self, raw_chunks: list[Chunk]):
        readings = readings_with_chunk_times(raw_chunks)
        chunk_gap = statistics.median(later - earlier for (earlier, _), (later, _) in itertools.pairwise(raw_chunks))

        assert 0.19 < chunk_gap < 0.22
        assert 9.0 < len(readings) / readings[-1].monotonic < 11.0

    def test_default_stability_criteria_are_met_by_the_recording(self, raw_chunks: list[Chunk]):
        detector = StabilityDetector()
        readings = readings_with_chunk_times(raw_chunks)

        results = [detector.push(reading, now=reading.monotonic) for reading in readings]

        first_stable = next(index for index, result in enumerate(results) if result is not None)
        stable = results[first_stable]
        assert stable is not None
        assert first_stable == detector.config.window - 1, "stable as soon as the window is full"
        assert stable.monotonic - readings[0].monotonic >= detector.config.min_span
        assert all(result is not None for result in results[first_stable:])


class TestReplayScenario:
    def test_places_chunks_on_the_tick_grid(self, raw_chunks: list[Chunk]):
        ticks = list(replay(raw_chunks, rate_hz=100.0))

        emitted = [index for index, item in enumerate(ticks) if item is not None]
        assert len(ticks) == round(raw_chunks[-1][0] * 100.0) + 1
        assert emitted == [round(elapsed * 100.0) for elapsed, _ in raw_chunks]
        assert b"".join(item for item in ticks if item is not None) == join_chunks(raw_chunks)

    def test_speed_compresses_the_timeline(self, raw_chunks: list[Chunk]):
        normal = list(replay(raw_chunks, rate_hz=100.0))
        fast = list(replay(raw_chunks, rate_hz=100.0, speed=3.0))

        assert len(fast) < len(normal) / 2.5
        assert b"".join(item for item in fast if item is not None) == join_chunks(raw_chunks)

    def test_chunks_sharing_a_tick_are_merged(self):
        ticks = list(replay([(0.0, b"ab"), (0.001, b"cd"), (0.05, b"ef")], rate_hz=100.0))

        assert ticks == [b"abcd", None, None, None, None, b"ef"]

    def test_empty_recording(self):
        assert list(replay([])) == []

    def test_rejects_invalid_arguments(self, raw_chunks: list[Chunk]):
        with pytest.raises(ValueError, match="positive"):
            replay(raw_chunks, rate_hz=0)
        with pytest.raises(ValueError, match="positive"):
            replay(raw_chunks, speed=-1.0)


class TestReplayThroughTheProtocol:
    async def test_recording_reproduces_the_hardware_behaviour_offline(self, raw_chunks: list[Chunk]):
        """Same assertions as the hardware tests, fed from the recording with default settings."""

        protocol = UssDbsBalanceProtocol(
            create_simulated_connection,
            serial=SerialSettings(port="replay"),
            scenario=replay(raw_chunks),
            rate_hz=REPLAY_RATE_HZ,
        )

        started = time.monotonic()
        async with protocol:
            stable = await protocol.wait_for_stable_reading(timeout=5.0)
            await asyncio.sleep(max(0.0, raw_chunks[-1][0] + 0.3 - (time.monotonic() - started)))

            assert stable.value == D("0.0")
            assert protocol.stats.frames == 30
            assert protocol.stats.errors == 0
            assert protocol.stats.resyncs == 0
            assert protocol.is_streaming
            assert protocol.current_weighing_mode is WeighingMode.WEIGHING
            assert 7.0 < protocol.stats.frames_per_second < 13.0
            assert protocol.last_reading is not None
            assert protocol.last_reading.raw == ZERO_FRAME

    async def test_fast_replay_still_streams(self, raw_chunks: list[Chunk]):
        protocol = UssDbsBalanceProtocol(
            create_simulated_connection,
            serial=SerialSettings(port="replay"),
            scenario=replay(raw_chunks, speed=4.0),
            rate_hz=REPLAY_RATE_HZ,
        )

        async with protocol:
            await asyncio.sleep(raw_chunks[-1][0] / 4.0 + 0.2)

            assert protocol.stats.frames == 30
            assert protocol.is_streaming


@pytest.mark.skipif(os.name == "nt", reason="pseudo terminals are not available on Windows")
class TestRecorder:
    def test_record_from_a_simulated_balance(self, serial_device: SerialDeviceMock):
        seen: list[Chunk] = []

        with PtyBalanceEmitter(serial_device.master, constant(D("4.2")), rate_hz=20.0):
            chunks = record(serial_device.port, seconds=0.6, on_chunk=seen.append)

        summary = summarize(chunks)
        assert chunks == seen
        assert summary.frames >= 6
        assert summary.errors == 0
        assert all(0.0 <= elapsed <= 0.7 for elapsed, _ in chunks)
        assert all(later >= earlier for (earlier, _), (later, _) in itertools.pairwise(chunks))
        assert parse_frame(FrameDecoder().feed(join_chunks(chunks))[0]).value == D("4.2")

    def test_record_without_frames_returns_nothing(self, serial_device: SerialDeviceMock):
        chunks = record(serial_device.port, seconds=0.2)

        assert chunks == []
        assert summarize(chunks).frames == 0
