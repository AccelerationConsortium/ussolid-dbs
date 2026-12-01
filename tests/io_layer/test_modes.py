import pytest

from ussolid_dbs.io import Cadence, CadenceClassifier, CadenceConfig, OutputMode, Unit, WeighingMode


class TestEnums:
    def test_values_are_stable_strings(self):
        """These strings become part of the SiLA interface, so they must not change silently."""

        assert [mode.value for mode in OutputMode] == ["Continuous", "Key"]
        assert [cadence.value for cadence in Cadence] == ["Unknown", "Streaming", "Sporadic", "Silent"]
        assert [mode.value for mode in WeighingMode] == ["Weighing", "Counting", "Percent"]

    def test_enums_are_strings(self):
        assert isinstance(OutputMode.KEY, str)
        assert OutputMode("Key") is OutputMode.KEY

    @pytest.mark.parametrize("unit", list(Unit))
    def test_weighing_mode_from_every_unit(self, unit: Unit):
        mode = WeighingMode.from_unit(unit)

        if unit is Unit.PIECES:
            assert mode is WeighingMode.COUNTING
        elif unit is Unit.PERCENT:
            assert mode is WeighingMode.PERCENT
        else:
            assert mode is WeighingMode.WEIGHING


class TestCadenceConfig:
    def test_defaults_are_ordered(self):
        config = CadenceConfig()

        assert 0 < config.streaming_max_gap < config.sporadic_min_gap <= config.silence_timeout

    @pytest.mark.parametrize(
        "build",
        [
            lambda: CadenceConfig(window=1),
            lambda: CadenceConfig(streaming_max_gap=0.0),
            lambda: CadenceConfig(streaming_max_gap=1.5),
            lambda: CadenceConfig(sporadic_min_gap=3.0),
        ],
    )
    def test_rejects_invalid_thresholds(self, build):
        with pytest.raises(ValueError, match="must"):
            build()


class TestCadenceClassifier:
    def test_unknown_before_any_frame(self):
        classifier = CadenceClassifier()

        assert classifier.cadence is Cadence.UNKNOWN
        assert classifier.tick(100.0) is Cadence.UNKNOWN

    def test_unknown_until_a_full_window(self):
        classifier = CadenceClassifier(CadenceConfig(window=5))

        results = [classifier.observe(0.1 * index) for index in range(5)]

        assert results[:4] == [Cadence.UNKNOWN] * 4
        assert results[4] is Cadence.STREAMING

    def test_steady_frames_are_streaming(self):
        classifier = CadenceClassifier()

        for index in range(20):
            classifier.observe(0.1 * index)

        assert classifier.cadence is Cadence.STREAMING

    def test_median_gap_exactly_at_threshold_is_streaming(self):
        classifier = CadenceClassifier(CadenceConfig(window=5, streaming_max_gap=0.3))

        for index in range(5):
            classifier.observe(0.3 * index)

        assert classifier.cadence is Cadence.STREAMING

    def test_median_gap_above_threshold_is_not_streaming(self):
        classifier = CadenceClassifier(CadenceConfig(window=5, streaming_max_gap=0.3))

        for index in range(5):
            classifier.observe(0.31 * index)

        assert classifier.cadence is Cadence.UNKNOWN

    def test_silence_after_streaming(self):
        classifier = CadenceClassifier()
        for index in range(5):
            classifier.observe(0.1 * index)

        assert classifier.tick(0.4 + 1.9) is Cadence.STREAMING
        assert classifier.tick(0.4 + 2.0) is Cadence.SILENT

    def test_isolated_frames_are_sporadic(self):
        classifier = CadenceClassifier()

        assert classifier.observe(0.0) is Cadence.UNKNOWN
        assert classifier.observe(5.0) is Cadence.SPORADIC
        assert classifier.observe(10.0) is Cadence.SPORADIC

    def test_frame_after_silence_is_sporadic_then_streaming_again(self):
        classifier = CadenceClassifier(CadenceConfig(window=5))
        for index in range(5):
            classifier.observe(0.1 * index)
        classifier.tick(5.0)

        assert classifier.observe(5.0) is Cadence.SPORADIC
        for index in range(1, 4):
            assert classifier.observe(5.0 + 0.1 * index) is Cadence.SPORADIC
        assert classifier.observe(5.4) is Cadence.STREAMING

    def test_tick_does_not_change_a_fresh_stream(self):
        classifier = CadenceClassifier()
        for index in range(5):
            classifier.observe(0.1 * index)

        assert classifier.tick(0.5) is Cadence.STREAMING

    def test_reset(self):
        classifier = CadenceClassifier()
        for index in range(5):
            classifier.observe(0.1 * index)

        classifier.reset()

        assert classifier.cadence is Cadence.UNKNOWN
        assert classifier.observe(10.0) is Cadence.UNKNOWN, "no previous frame, so not sporadic"
