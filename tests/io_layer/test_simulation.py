import asyncio
import collections.abc
import decimal
import itertools

import pytest

from ussolid_dbs.io import (
    Cadence,
    CadenceConfig,
    NoReading,
    Overloaded,
    SerialSettings,
    StabilityConfig,
    StreamSettings,
    Underloaded,
    Unit,
    Unstable,
    UssDbsBalanceProtocol,
    WeighingMode,
    parse_frame,
)
from ussolid_dbs.io.simulation import (
    LoadSequence,
    SimulatedTransport,
    chain,
    constant,
    create_simulated_connection,
    drift,
    format_frame,
    key_presses,
    overload,
    overload_frame,
    settle,
    silence,
    step_load,
    underload,
    underload_frame,
)

from .helpers import ZERO_FRAME

D = decimal.Decimal
FAST_STABILITY = StabilityConfig(window=5, min_span=0.05, max_age=2.0)
FAST_CADENCE = CadenceConfig(window=5, streaming_max_gap=0.1, sporadic_min_gap=0.2, silence_timeout=0.4)


def parsed_values(scenario: collections.abc.Iterable[bytes | None]) -> list[decimal.Decimal]:
    """Parse every frame of a scenario, skipping quiet ticks."""

    return [parse_frame(frame).value for frame in scenario if frame is not None]


async def read_readings(protocol: UssDbsBalanceProtocol, count: int) -> None:
    """Wait for `count` readings, each within 0.5 s, so that a fault in between is raised."""

    for _ in range(count):
        await protocol.wait_for_reading(timeout=0.5)


def simulated(scenario, **transport_kwargs) -> UssDbsBalanceProtocol:
    transport_kwargs.setdefault("rate_hz", 50.0)
    stream = StreamSettings(stability=FAST_STABILITY, cadence=FAST_CADENCE, tick_interval=0.05)
    return UssDbsBalanceProtocol(
        create_simulated_connection,
        serial=SerialSettings(port="simulated"),
        stream=stream,
        scenario=scenario,
        **transport_kwargs,
    )


class TestFormatFrame:
    def test_matches_the_frame_verified_on_hardware(self):
        assert format_frame(D("0.0")) == ZERO_FRAME

    @pytest.mark.parametrize(
        ("value", "unit"),
        [
            ("0.0", Unit.GRAM),
            ("-12.3", Unit.GRAM),
            ("10000.0", Unit.GRAM),
            ("1.234", Unit.KILOGRAM),
            ("42", Unit.PIECES),
        ],
    )
    def test_round_trips_through_the_parser(self, value: str, unit: Unit):
        frame = format_frame(D(value), unit)

        reading = parse_frame(frame)

        assert len(frame) == 14
        assert reading.value == D(value)
        assert reading.unit is unit

    def test_rejects_values_that_do_not_fit(self):
        with pytest.raises(ValueError, match="does not fit"):
            format_frame(D("123456.78"))

    def test_fault_frames_parse_as_faults(self):
        with pytest.raises(Overloaded):
            parse_frame(overload_frame())
        with pytest.raises(Underloaded):
            parse_frame(underload_frame())


class TestScenarios:
    def test_constant(self):
        frames = list(constant(D("5"), count=3))

        assert frames == [format_frame(D("5.0"))] * 3

    def test_constant_is_endless_by_default(self):
        scenario = constant(D("5"))

        assert [next(scenario) for _ in range(100)] == [format_frame(D("5.0"))] * 100

    def test_settle_reaches_and_holds_the_target(self):
        frames = list(settle(D("0"), D("10"), steps=5, hold=3))

        readings = parsed_values(frames)
        assert len(readings) == 8
        assert readings[-4:] == [D("10.0")] * 4
        assert readings[0] != D("10.0")

    def test_settle_is_reproducible(self):
        assert list(settle(D("0"), D("10"), hold=0)) == list(settle(D("0"), D("10"), hold=0))

    def test_drift(self):
        values = parsed_values(drift(D("1"), D("0.5"), count=4))

        assert values == [D("1.0"), D("1.5"), D("2.0"), D("2.5")]

    def test_step_load(self):
        values = parsed_values(step_load([D("1"), D("2")], hold=2))

        assert values == [D("1.0"), D("1.0"), D("2.0"), D("2.0")]

    def test_fault_scenarios(self):
        assert list(overload(count=2)) == [overload_frame()] * 2
        assert list(underload(count=1)) == [underload_frame()]

    def test_silence_and_key_presses(self):
        frames = list(key_presses([D("1"), D("2")], gap=2))

        assert frames == [format_frame(D("1.0")), None, None, format_frame(D("2.0")), None, None]
        assert list(silence(3)) == [None, None, None]

    def test_chain(self):
        frames = list(chain(constant(D("1"), count=1), silence(1), constant(D("2"), count=1)))

        assert frames == [format_frame(D("1.0")), None, format_frame(D("2.0"))]


class TestLoadSequence:
    def test_rests_on_the_first_load_until_advanced(self):
        sequence = LoadSequence([D("25.4"), D("26.8")])

        values = parsed_values(itertools.islice(sequence.scenario(), 3))

        assert values == [D("25.4"), D("25.4"), D("25.4")]

    def test_advance_moves_to_the_next_load(self):
        sequence = LoadSequence([D("25.4"), D("26.8"), D("28.2")])
        scenario = sequence.scenario()
        next(scenario)

        sequence.advance()

        assert parsed_values(itertools.islice(scenario, 2)) == [D("26.8"), D("26.8")]

    def test_the_last_load_repeats(self):
        sequence = LoadSequence([D("25.4"), D("26.8")])
        scenario = sequence.scenario()

        for _ in range(5):
            sequence.advance()

        assert parsed_values(itertools.islice(scenario, 2)) == [D("26.8"), D("26.8")]

    def test_loads_are_rounded_to_the_display_resolution(self):
        sequence = LoadSequence([D("26.84")])

        assert parsed_values(itertools.islice(sequence.scenario(), 1)) == [D("26.8")]

    def test_rejects_an_empty_sequence(self):
        with pytest.raises(ValueError, match="at least one load"):
            LoadSequence([])


class TestSimulatedTransport:
    def test_rejects_invalid_arguments(self):
        with pytest.raises(ValueError, match="frame rate"):
            SimulatedTransport(rate_hz=0)
        with pytest.raises(ValueError, match="chunk size"):
            SimulatedTransport(chunk_size=0)

    async def test_streams_readings(self):
        protocol = simulated(constant(D("12.3")))

        async with protocol:
            reading = await protocol.wait_for_reading(timeout=1.0)
            await asyncio.sleep(0.3)

            assert reading.value == D("12.3")
            assert protocol.is_streaming
            assert protocol.stats.frames >= 10
            assert protocol.stats.errors == 0
            assert 30 < protocol.stats.frames_per_second < 70

    async def test_chunked_delivery_exercises_the_decoder(self):
        protocol = simulated(constant(D("12.3")), chunk_size=5)

        async with protocol:
            reading = await protocol.wait_for_reading(timeout=1.0)
            await asyncio.sleep(0.2)

            assert reading.value == D("12.3")
            assert protocol.stats.errors == 0
            assert protocol.stats.frames >= 5

    async def test_settle_yields_a_stable_reading(self):
        protocol = simulated(settle(D("0"), D("25.4"), steps=10))

        async with protocol:
            reading = await protocol.wait_for_stable_reading(timeout=2.0)

            assert reading.value == D("25.4")

    async def test_drift_never_stabilises(self):
        protocol = simulated(drift(D("0"), D("0.2")))

        async with protocol:
            with pytest.raises(Unstable):
                await protocol.wait_for_stable_reading(timeout=0.5)

    async def test_overload_raises(self):
        protocol = simulated(chain(constant(D("1"), count=3), overload()))

        async with protocol:
            with pytest.raises(Overloaded):
                await read_readings(protocol, 10)

            assert protocol.stats.faults >= 1
            assert protocol.fault is not None

    async def test_unit_switch_changes_the_weighing_mode(self):
        protocol = simulated(chain(constant(D("1"), count=5), constant(D("3"), unit=Unit.PIECES)))
        modes: list[WeighingMode] = []

        async with protocol:
            subscription = protocol.weighing_mode.subscribe()
            reading = await protocol.wait_for_reading(timeout=1.0)
            assert reading.unit is Unit.GRAM
            await asyncio.sleep(0.3)
            while subscription.size:
                modes.append(await subscription.get(timeout=0.1))
            subscription.terminate()

            assert modes == [WeighingMode.COUNTING]
            assert protocol.current_weighing_mode is WeighingMode.COUNTING
            assert protocol.current_unit is Unit.PIECES

    async def test_silence_is_detected(self):
        protocol = simulated(chain(constant(D("1"), count=10), silence(100)))

        async with protocol:
            await protocol.wait_for_reading(timeout=1.0)
            await asyncio.sleep(0.8)

            assert protocol.current_cadence is Cadence.SILENT
            with pytest.raises(NoReading, match="stopped sending"):
                await protocol.wait_for_reading(timeout=1.0)

    async def test_exhausted_scenario_stops_ticking(self):
        protocol = simulated(constant(D("1"), count=5))

        async with protocol:
            await protocol.wait_for_reading(timeout=1.0)
            await asyncio.sleep(0.3)
            transport = protocol.transport

            assert isinstance(transport, SimulatedTransport)
            assert transport.exhausted
            assert protocol.stats.frames == 5

    async def test_written_bytes_are_ignored(self):
        protocol = simulated(constant(D("1")))

        async with protocol:
            await protocol.wait_for_reading(timeout=1.0)
            assert protocol.transport is not None
            protocol.transport.write(b"T\r\n")
            await asyncio.sleep(0.1)

            assert protocol.stats.errors == 0
            assert protocol.is_connected

    async def test_partial_first_frame_is_resynchronised(self):
        scenario = itertools.chain([ZERO_FRAME[5:]], constant(D("0")))
        protocol = simulated(scenario)

        async with protocol:
            await protocol.wait_for_reading(timeout=1.0)

            assert protocol.stats.resyncs == 1
            assert protocol.stats.errors == 0
