import decimal

import pytest

from ussolid_dbs.io import Reading, StabilityConfig, StabilityDetector, Unit

from .helpers import make_reading

FAST = StabilityConfig(window=5, tolerance=decimal.Decimal("0.1"), min_span=0.3, max_age=2.0)


def push_all(detector: StabilityDetector, readings: list[Reading]) -> list[Reading | None]:
    return [detector.push(reading, now=reading.monotonic) for reading in readings]


class TestStabilityConfig:
    def test_defaults_cover_the_frame_rate_of_the_balance(self):
        """Ten frames at ten per second span 0.9 s, which must satisfy the default minimum span."""

        config = StabilityConfig()

        assert (config.window - 1) * 0.1 >= config.min_span

    @pytest.mark.parametrize(
        "build",
        [
            lambda: StabilityConfig(window=1),
            lambda: StabilityConfig(tolerance=decimal.Decimal("-0.1")),
            lambda: StabilityConfig(min_span=-1.0),
            lambda: StabilityConfig(max_age=0.0),
        ],
    )
    def test_rejects_invalid_values(self, build):
        with pytest.raises(ValueError, match="must"):
            build()


class TestStabilityDetector:
    def test_settling_ramp_becomes_stable_once_the_window_agrees(self):
        detector = StabilityDetector(FAST)
        series = ["5.3", "4.9", "5.2", "5.0", "5.0", "5.0", "5.0", "5.0"]
        readings = [make_reading(value, 0.1 * index) for index, value in enumerate(series)]

        results = push_all(detector, readings)

        assert results[:7] == [None] * 7
        assert results[7] is readings[7], "the first window of five agreeing readings ends at index 7"

    def test_noise_within_tolerance_is_stable(self):
        detector = StabilityDetector(FAST)
        readings = [make_reading(value, 0.1 * index) for index, value in enumerate(["5.0", "5.1", "5.0", "5.1", "5.0"])]

        assert push_all(detector, readings)[-1] is readings[-1]

    def test_spread_exactly_at_tolerance_is_stable(self):
        detector = StabilityDetector(FAST)
        readings = [make_reading(value, 0.1 * index) for index, value in enumerate(["5.0", "5.1", "5.1", "5.1", "5.1"])]

        assert push_all(detector, readings)[-1] is not None

    def test_spread_above_tolerance_is_not_stable(self):
        detector = StabilityDetector(FAST)
        readings = [make_reading(value, 0.1 * index) for index, value in enumerate(["5.0", "5.2", "5.1", "5.1", "5.1"])]

        assert push_all(detector, readings)[-1] is None

    def test_unit_change_restarts_the_window(self):
        detector = StabilityDetector(FAST)
        grams = [make_reading("5.0", 0.1 * index) for index in range(4)]
        push_all(detector, grams)

        result = detector.push(make_reading("5.0", 0.4, Unit.KILOGRAM), now=0.4)

        assert result is None
        assert len(detector.window) == 1
        assert detector.window[0].unit is Unit.KILOGRAM

    def test_stale_newest_reading_is_not_stable(self):
        detector = StabilityDetector(FAST)
        readings = [make_reading("5.0", 0.1 * index) for index in range(5)]
        push_all(detector, readings[:-1])

        assert detector.push(readings[-1], now=readings[-1].monotonic + 5.0) is None

    def test_old_readings_drop_out_of_the_window(self):
        detector = StabilityDetector(FAST)
        push_all(detector, [make_reading("5.0", 0.0), make_reading("5.0", 0.1)])

        detector.push(make_reading("5.0", 10.0), now=10.0)

        assert [reading.monotonic for reading in detector.window] == [10.0]

    def test_window_shorter_than_min_span_is_not_stable(self):
        detector = StabilityDetector(StabilityConfig(window=5, min_span=1.0))
        readings = [make_reading("5.0", 0.1 * index) for index in range(5)]

        assert push_all(detector, readings)[-1] is None

    def test_burst_of_identical_readings_is_not_stable(self):
        detector = StabilityDetector(FAST)
        readings = [make_reading("5.0", 0.001 * index) for index in range(5)]

        assert push_all(detector, readings)[-1] is None

    def test_returns_the_newest_reading(self):
        detector = StabilityDetector(FAST)
        readings = [make_reading("5.0", 0.1 * index) for index in range(5)]

        assert push_all(detector, readings)[-1] is readings[-1]

    def test_stays_stable_while_readings_keep_agreeing(self):
        detector = StabilityDetector(FAST)
        readings = [make_reading("5.0", 0.1 * index) for index in range(8)]

        results = push_all(detector, readings)

        assert results[4:] == readings[4:]

    def test_reset_forgets_readings(self):
        detector = StabilityDetector(FAST)
        push_all(detector, [make_reading("5.0", 0.1 * index) for index in range(5)])

        detector.reset()

        assert detector.window == ()
        assert detector.push(make_reading("5.0", 0.5), now=0.5) is None

    def test_uses_current_time_by_default(self):
        detector = StabilityDetector(FAST)
        readings = [make_reading("5.0", 0.1 * index) for index in range(5)]

        assert all(detector.push(reading) is None for reading in readings), "readings from the epoch are stale now"
