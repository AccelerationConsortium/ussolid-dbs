import datetime as dt
import decimal
import random

import pytest

from ussolid_dbs.io import (
    FRAME_LENGTH,
    FrameDecoder,
    FrameError,
    Overloaded,
    Underloaded,
    Unit,
    UnsupportedUnit,
    parse_frame,
)

from .helpers import ZERO_FRAME, decode_chunked, values


class TestParseFrame:
    def test_parses_the_frame_verified_on_hardware(self):
        reading = parse_frame(ZERO_FRAME)

        assert reading.value == decimal.Decimal("0.0")
        assert reading.unit is Unit.GRAM
        assert reading.raw == ZERO_FRAME
        assert reading.is_mass
        assert reading.value_in_gram == decimal.Decimal("0.0")

    @pytest.mark.parametrize(
        ("frame", "value", "unit"),
        [
            (b"-    12.3g  \r\n", "-12.3", Unit.GRAM),
            (b"+ 10000.0g  \r\n", "10000.0", Unit.GRAM),
            (b"+   1.234kg \r\n", "1.234", Unit.KILOGRAM),
            (b"+    42.0PCS\r\n", "42.0", Unit.PIECES),
            (b"+   100.0%  \r\n", "100.0", Unit.PERCENT),
            (b"+     5.0ozt\r\n", "5.0", Unit.TROY_OUNCE),
            (b"+     3.2tlH\r\n", "3.2", Unit.TAEL_HONG_KONG),
            (b"+       7g  \r\n", "7", Unit.GRAM),
        ],
    )
    def test_parses_synthetic_frames(self, frame: bytes, value: str, unit: Unit):
        reading = parse_frame(frame)

        assert reading.value == decimal.Decimal(value)
        assert reading.unit is unit
        assert len(reading.raw) == FRAME_LENGTH

    def test_value_is_exact_decimal(self):
        reading = parse_frame(b"+     0.1g  \r\n")

        assert reading.value == decimal.Decimal("0.1")
        assert str(reading.value) == "0.1"

    def test_uses_given_timestamps(self):
        received_at = dt.datetime(2026, 10, 14, 9, 0, tzinfo=dt.UTC)

        reading = parse_frame(ZERO_FRAME, monotonic=12.5, received_at=received_at)

        assert reading.monotonic == 12.5
        assert reading.received_at == received_at

    def test_defaults_to_now(self):
        reading = parse_frame(ZERO_FRAME)

        assert reading.monotonic > 0
        assert reading.received_at.tzinfo is not None

    @pytest.mark.parametrize(
        ("frame", "message"),
        [
            (b"+   0.0g  \r\n", "bytes"),
            (ZERO_FRAME[:-2] + b"\n\n", "CR LF"),
            (b"*     0.0g  \r\n", "sign"),
            (b"+X    0.0g  \r\n", "space"),
            (b"+     a.bg  \r\n", "not a number"),
            (b"+    1.2.g  \r\n", "not a number"),
            (b"+      . g  \r\n", "not a number"),
            (b"+     0.0g  \xff\n", "CR LF"),
        ],
    )
    def test_rejects_malformed_frames(self, frame: bytes, message: str):
        with pytest.raises(FrameError, match=message) as info:
            parse_frame(frame)

        assert info.value.raw == frame
        assert repr(frame) in str(info.value)

    def test_rejects_non_ascii_bytes(self):
        frame = b"+     0.0\xe4  \r\n"

        with pytest.raises(FrameError, match="ASCII"):
            parse_frame(frame)

    def test_unknown_unit(self):
        frame = b"+     1.0xyz\r\n"

        with pytest.raises(UnsupportedUnit) as info:
            parse_frame(frame)

        assert info.value.code == "xyz"
        assert info.value.raw == frame

    @pytest.mark.parametrize("frame", [b"+ -------g  \r\n", b"+      OLg  \r\n", b"+     ERRg  \r\n"])
    def test_overload_tokens(self, frame: bytes):
        with pytest.raises(Overloaded) as info:
            parse_frame(frame)

        assert info.value.raw == frame

    @pytest.mark.parametrize("frame", [b"-      ULg  \r\n", b"+      LOg  \r\n"])
    def test_underload_tokens(self, frame: bytes):
        with pytest.raises(Underloaded) as info:
            parse_frame(frame)

        assert info.value.raw == frame


class TestFrameDecoder:
    def test_golden_capture_in_one_chunk(self, golden_capture: bytes):
        decoder = FrameDecoder()

        frames = decoder.feed(golden_capture)

        assert len(frames) == 81
        assert all(len(frame) == FRAME_LENGTH for frame in frames)
        assert all(parse_frame(frame).value == decimal.Decimal("0.0") for frame in frames)
        assert decoder.frames == 81
        assert decoder.resyncs == 1, "the capture starts mid-frame"
        assert decoder.dropped_bytes == 9
        assert decoder.pending == b"+     0", "the capture ends mid-frame"

    @pytest.mark.parametrize("chunk_sizes", [[1], [7], [13], [14], [15], [100], [3, 11, 2, 29]])
    def test_chunking_does_not_change_readings(self, golden_capture: bytes, chunk_sizes: list[int]):
        reference_decoder, reference = decode_chunked(golden_capture, [len(golden_capture)])

        decoder, readings = decode_chunked(golden_capture, chunk_sizes)

        assert values(readings) == values(reference)
        assert decoder.frames == reference_decoder.frames
        assert decoder.pending == reference_decoder.pending

    def test_random_chunking(self, golden_capture: bytes):
        generator = random.Random(42)
        chunk_sizes = [generator.randint(1, 40) for _ in range(200)]
        _, reference = decode_chunked(golden_capture, [len(golden_capture)])

        _, readings = decode_chunked(golden_capture, chunk_sizes)

        assert values(readings) == values(reference)

    def test_leading_partial_frame_is_dropped(self):
        decoder = FrameDecoder()

        frames = decoder.feed(ZERO_FRAME[5:] + ZERO_FRAME)

        assert frames == [ZERO_FRAME]
        assert decoder.resyncs == 1
        assert decoder.dropped_bytes == len(ZERO_FRAME) - 5

    def test_first_complete_frame_is_kept(self):
        decoder = FrameDecoder()

        assert decoder.feed(ZERO_FRAME) == [ZERO_FRAME]
        assert decoder.resyncs == 0

    def test_garbage_between_frames_is_trimmed(self):
        decoder = FrameDecoder()

        frames = decoder.feed(ZERO_FRAME + b"\x00\xff" + ZERO_FRAME)

        assert frames == [ZERO_FRAME, ZERO_FRAME]
        assert decoder.resyncs == 1
        assert decoder.dropped_bytes == 2

    def test_short_garbage_segment_is_returned_for_the_parser_to_reject(self):
        decoder = FrameDecoder()

        frames = decoder.feed(ZERO_FRAME + b"junk\r\n" + ZERO_FRAME)

        assert len(frames) == 3
        assert frames[0] == ZERO_FRAME
        assert frames[2] == ZERO_FRAME
        with pytest.raises(FrameError):
            parse_frame(frames[1])

    def test_buffer_overflow_without_terminator(self):
        decoder = FrameDecoder(max_buffer=4 * FRAME_LENGTH)

        frames = decoder.feed(b"x" * 100)

        assert frames == []
        assert len(decoder.pending) == FRAME_LENGTH - 1
        assert decoder.resyncs == 1
        assert decoder.dropped_bytes == 100 - (FRAME_LENGTH - 1)

    def test_recovers_after_overflow(self):
        decoder = FrameDecoder()
        decoder.feed(b"x" * 100)

        frames = decoder.feed(b"\r\n" + ZERO_FRAME)

        assert frames == [ZERO_FRAME]

    def test_reset_clears_buffer_and_counters(self):
        decoder = FrameDecoder()
        decoder.feed(b"\x00" + ZERO_FRAME + b"+   ")

        decoder.reset()

        assert decoder.pending == b""
        assert decoder.frames == 0
        assert decoder.resyncs == 0
        assert decoder.dropped_bytes == 0
        assert decoder.feed(ZERO_FRAME[5:] + ZERO_FRAME) == [ZERO_FRAME], "synchronisation starts over"

    def test_rejects_buffer_smaller_than_a_frame(self):
        with pytest.raises(ValueError, match="at least one frame"):
            FrameDecoder(max_buffer=FRAME_LENGTH - 1)

    def test_unmodified_hardware_capture_parses_completely(self, raw_capture: bytes):
        decoder = FrameDecoder()

        frames = decoder.feed(raw_capture)

        assert len(frames) >= len(raw_capture) // FRAME_LENGTH - 1
        assert all(parse_frame(frame).value == decimal.Decimal("0.0") for frame in frames)
        assert all(parse_frame(frame).unit is Unit.GRAM for frame in frames)
        assert len(decoder.pending) < FRAME_LENGTH
