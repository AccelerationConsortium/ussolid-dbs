"""
Tests built on the recordings taken from a USS-DBS51 on 2026-10-14 and 2026-11-30.

Each recording answers a question from `docs/hardware_acceptance.md`. The bytes are replayed with their
recorded timing through the decoder, the parser, the stability detector and the cadence classifier, so what
the hardware did stays pinned without the hardware.

| Recording | What the operator did |
| --- | --- |
| `unit_cycle` | 40.6 g on the pan, UNIT pressed through every unit back to g |
| `negative_value` | 40.6 g on the pan, TARE on the panel, object lifted off |
| `pan_removed` | empty pan, pan lifted off for about 8 s and put back (recorded as `underload`) |
| `power_on` | empty pan, balance switched off for about 10 s and on again |
| `object_placed` | 2026-10-14: an object of about 200 g placed on the empty pan (recorded as `unit_kg`) |
"""

import dataclasses
import decimal
import functools
import itertools
import pathlib

import pytest

from ussolid_dbs.io import (
    Cadence,
    CadenceClassifier,
    FrameDecoder,
    Reading,
    StabilityDetector,
    Unit,
    join_chunks,
    load_capture,
    parse_frame,
    to_gram,
)
from ussolid_dbs.io.capture import Chunk

from .helpers import ZERO_FRAME

D = decimal.Decimal

RECORDINGS = pathlib.Path(__file__).parent / "fixtures" / "frames"
UNIT_CYCLE = "unit_cycle_20261130T211451Z"
NEGATIVE_VALUE = "negative_value_20261130T213942Z"
PAN_REMOVED = "pan_removed_20261130T215050Z"
POWER_ON = "power_on_20261130T215848Z"
OBJECT_PLACED = "object_placed_20261014T150147Z"
FRAME_COUNTS = {UNIT_CYCLE: 913, NEGATIVE_VALUE: 203, PAN_REMOVED: 203, POWER_ON: 473, OBJECT_PLACED: 103}
ONE_FRAME_PER_CHUNK = [UNIT_CYCLE, NEGATIVE_VALUE, PAN_REMOVED, POWER_ON]
"""Recordings whose chunk times are frame times; the 2026-10-14 recorder read two frames per chunk."""

TICK_INTERVAL = 0.5
"""How often the protocol re-evaluates the cadence while no frame arrives, as in `StreamSettings`."""

OBJECT = D("40.6")
"""The object used for the unit cycle and the negative value, in gram."""


@functools.cache
def chunks_of(name: str) -> list[Chunk]:
    return load_capture(RECORDINGS / f"{name}.jsonl")


@dataclasses.dataclass
class Replay:
    """What the I/O layer made of one recording."""

    decoder: FrameDecoder = dataclasses.field(default_factory=FrameDecoder)
    readings: list[Reading] = dataclasses.field(default_factory=list)
    stable: list[tuple[decimal.Decimal, Unit]] = dataclasses.field(default_factory=list)
    cadences: list[tuple[float, Cadence]] = dataclasses.field(default_factory=list)

    def note_cadence(self, now: float, cadence: Cadence) -> None:
        if not self.cadences or self.cadences[-1][1] is not cadence:
            self.cadences.append((now, cadence))

    def note_stable(self, reading: Reading | None) -> None:
        if reading is not None and (not self.stable or self.stable[-1] != (reading.value, reading.unit)):
            self.stable.append((reading.value, reading.unit))


@functools.cache
def replay_of(name: str) -> Replay:
    """Feed a recording through the I/O layer, using the recorded chunk times as the clock."""

    replay = Replay()
    detector = StabilityDetector()
    classifier = CadenceClassifier()
    next_tick = TICK_INTERVAL
    for elapsed, data in chunks_of(name):
        while next_tick < elapsed:
            replay.note_cadence(next_tick, classifier.tick(next_tick))
            next_tick += TICK_INTERVAL
        for frame in replay.decoder.feed(data):
            reading = parse_frame(frame, monotonic=elapsed)
            replay.readings.append(reading)
            replay.note_cadence(elapsed, classifier.observe(elapsed))
            replay.note_stable(detector.push(reading, now=elapsed))
    return replay


def runs(readings: list[Reading]) -> list[tuple[bytes, int]]:
    """Collapse consecutive identical frames into (frame, count)."""

    return [(raw, len(list(group))) for raw, group in itertools.groupby(reading.raw for reading in readings)]


def chunk_gaps(name: str) -> list[float]:
    return [later - earlier for (earlier, _), (later, _) in itertools.pairwise(chunks_of(name))]


class TestRecordingFiles:
    @pytest.mark.parametrize("name", FRAME_COUNTS)
    def test_timing_file_matches_byte_file(self, name: str):
        assert join_chunks(chunks_of(name)) == (RECORDINGS / f"{name}.bin").read_bytes()

    @pytest.mark.parametrize(("name", "frames"), FRAME_COUNTS.items())
    def test_every_frame_parses(self, name: str, frames: int):
        assert len(replay_of(name).readings) == frames

    @pytest.mark.parametrize("name", FRAME_COUNTS)
    def test_every_frame_has_the_documented_layout(self, name: str):
        """Sign, space, value right-aligned in seven characters, unit, CR LF; for negative values too."""

        for reading in replay_of(name).readings:
            sign = b"-" if reading.value < 0 else b"+"
            assert reading.raw[:2] == sign + b" "
            assert reading.raw[2:9] == f"{abs(reading.value):>7}".encode()
            assert reading.raw[9:12] == f"{reading.unit.code:<3}".encode()
            assert reading.raw[12:] == b"\r\n"

    @pytest.mark.parametrize("name", ONE_FRAME_PER_CHUNK)
    def test_the_balance_sends_about_ten_frames_per_second(self, name: str):
        readings = replay_of(name).readings
        busy = [later.monotonic - earlier.monotonic for earlier, later in itertools.pairwise(readings)]

        assert sorted(busy)[len(busy) // 2] == pytest.approx(0.096, abs=0.005)


class TestNegativeValue:
    """Q2: tare an object on the panel and lift it off."""

    def test_minus_takes_the_place_of_plus(self):
        negative = [reading for reading in replay_of(NEGATIVE_VALUE).readings if reading.value < 0]

        assert len(negative) == 164
        assert negative[-1].raw == b"-    40.6g  \r\n"

    def test_the_stable_weight_is_the_negative_object_weight(self):
        replay = replay_of(NEGATIVE_VALUE)

        assert replay.stable == [(D("0.0"), Unit.GRAM), (-OBJECT, Unit.GRAM)]
        assert replay.readings[-1].value_in_gram == -OBJECT


class TestPanRemoved:
    """Q5: lifting the pan off does not make the balance report an underload."""

    def test_the_pan_weight_arrives_as_a_plain_negative_weight(self):
        replay = replay_of(PAN_REMOVED)

        assert {reading.unit for reading in replay.readings} == {Unit.GRAM}
        assert min(reading.value for reading in replay.readings) == D("-208.7")
        assert replay.stable == [
            (D("0.0"), Unit.GRAM),
            (D("-198.0"), Unit.GRAM),
            (D("-197.9"), Unit.GRAM),
            (D("0.0"), Unit.GRAM),
        ]


class TestObjectPlaced:
    """An object placed on the empty pan, with a short disturbance after it settled."""

    def test_only_the_settled_weight_is_reported_stable(self):
        replay = replay_of(OBJECT_PLACED)

        assert {reading.unit for reading in replay.readings} == {Unit.GRAM}
        assert replay.readings[0].value == D("-0.3")
        assert max(reading.value for reading in replay.readings) == D("205.1")
        assert replay.stable == [(D("199.6"), Unit.GRAM)]


class TestPowerOn:
    """Q9: switching the balance off and on with the adapter still plugged in."""

    def test_only_complete_zero_frames_before_and_after(self):
        replay = replay_of(POWER_ON)

        assert {reading.raw for reading in replay.readings} == {ZERO_FRAME}
        assert replay.decoder.dropped_bytes == 0
        assert replay.decoder.resyncs == 0
        assert replay.decoder.pending == b""

    def test_the_line_is_silent_while_the_balance_is_off_and_starting(self):
        gaps = sorted(chunk_gaps(POWER_ON))

        assert gaps[-1] == pytest.approx(13.47, abs=0.01)
        assert gaps[-2] < 0.2

    def test_cadence_falls_silent_and_recovers_without_a_reconnect(self):
        replay = replay_of(POWER_ON)
        classifier = CadenceClassifier()
        times = [reading.monotonic for reading in replay.readings]
        off, on = max(itertools.pairwise(times), key=lambda pair: pair[1] - pair[0])

        assert [cadence for _, cadence in replay.cadences] == [
            Cadence.UNKNOWN,
            Cadence.STREAMING,
            Cadence.SILENT,
            Cadence.SPORADIC,
            Cadence.STREAMING,
        ]
        silent_at, sporadic_at, streaming_at = (time for time, _ in replay.cadences[2:])
        assert 0 < silent_at - off <= classifier.config.silence_timeout + TICK_INTERVAL
        assert sporadic_at == on
        assert streaming_at - on < 0.5, "five frames after power-on the stream counts as streaming again"


class TestUnitCycle:
    """Q3 and Q12: every unit the UNIT key offers, with 40.6 g on the pan."""

    def test_the_frames_in_order(self):
        assert runs(replay_of(UNIT_CYCLE).readings) == [
            (b"+    40.6g  \r\n", 38),
            (b"+    40.6PKT\r\n", 53),
            (b"+    3.48T  \r\n", 53),
            (b"+   20.30T  \r\n", 1),
            (b"+   203.0ct \r\n", 43),
            (b"+   143.2ct \r\n", 1),
            (b"+   1.432ct \r\n", 58),
            (b"+   0.089ct \r\n", 49),
            (b"+    40.6g  \r\n", 617),
        ]

    def test_junk_received_while_the_port_opens_is_dropped(self):
        replay = replay_of(UNIT_CYCLE)

        assert chunks_of(UNIT_CYCLE)[0][1].startswith(b"\x02\x02\x02\x02\xa2\x82")
        assert replay.decoder.dropped_bytes == 13
        assert replay.decoder.resyncs == 1
        assert replay.readings[0].raw == b"+    40.6g  \r\n"

    @pytest.mark.parametrize("frame", [b"+    40.6g  \r\n", b"+    3.48T  \r\n", b"+   203.0ct \r\n"])
    def test_gram_tola_and_carat_agree(self, frame: bytes):
        grams = parse_frame(frame).value_in_gram

        assert grams is not None
        assert abs(grams - OBJECT) <= D("0.06"), "within half a display step of the tola reading"

    def test_pkt_shows_the_gram_value_and_has_no_known_factor(self):
        pkt = [reading for reading in replay_of(UNIT_CYCLE).readings if reading.unit is Unit.PKT]

        assert {reading.value for reading in pkt} == {OBJECT}
        assert {reading.value_in_gram for reading in pkt} == {None}

    @pytest.mark.parametrize(
        ("frame", "actual_unit"), [(b"+   1.432ct \r\n", Unit.OUNCE), (b"+   0.089ct \r\n", Unit.POUND)]
    )
    def test_ounce_and_pound_arrive_labelled_carat(self, frame: bytes, actual_unit: Unit):
        """
        Known quirk of the tested balance: in oz and lb it sends the code `ct`.

        The connector cannot tell these frames from carat and converts them as carat, so a client gets a weight
        that is far too small. Keep the display on g, T or ct.
        """

        reading = parse_frame(frame)
        actual = to_gram(reading.value, actual_unit)

        assert reading.unit is Unit.CARAT
        assert actual is not None
        assert abs(actual - OBJECT) < D("0.5")
        assert reading.value_in_gram == reading.value * D("0.2")

    def test_a_unit_switch_can_send_one_frame_with_a_shifted_decimal_point(self):
        replay = replay_of(UNIT_CYCLE)
        glitches = [(raw, count) for raw, count in runs(replay.readings) if count == 1]

        assert glitches == [(b"+   20.30T  \r\n", 1), (b"+   143.2ct \r\n", 1)]
        assert D("20.30") * 10 == D("203.0"), "the carat value, one place off, still labelled T"
        assert D("143.2") / 100 == D("1.432"), "the ounce value, two places off, still labelled ct"
        assert (D("20.30"), Unit.TOLA) not in replay.stable
        assert (D("143.2"), Unit.CARAT) not in replay.stable

    def test_only_settled_values_are_reported_stable(self):
        assert replay_of(UNIT_CYCLE).stable == [
            (OBJECT, Unit.GRAM),
            (OBJECT, Unit.PKT),
            (D("3.48"), Unit.TOLA),
            (D("203.0"), Unit.CARAT),
            (D("1.432"), Unit.CARAT),
            (D("0.089"), Unit.CARAT),
            (OBJECT, Unit.GRAM),
        ]

    def test_a_unit_switch_causes_no_gap(self):
        assert max(chunk_gaps(UNIT_CYCLE)) < 0.2
        assert [cadence for _, cadence in replay_of(UNIT_CYCLE).cadences] == [Cadence.UNKNOWN, Cadence.STREAMING]
