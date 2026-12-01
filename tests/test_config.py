import decimal
import json
import pathlib
import typing

import pytest
from click.testing import CliRunner
from unitelabs.cdk import ConfigurationError
from unitelabs.cdk.cli import config as config_cli

from ussolid_dbs import BalanceConfig, SerialConfig, WeighingConfig
from ussolid_dbs.io import OutputMode, ReconnectPolicy, SerialSettings, StabilityConfig

APP = "ussolid_dbs:create_app"


class TestDefaults:
    def test_defaults(self):
        config = BalanceConfig()

        assert config.serial.port == ""
        assert config.serial.baudrate == 9600
        assert config.serial.vendor_id == 0x0403
        assert config.serial.product_id == 0x6001
        assert config.serial.serial_number is None
        assert config.serial.reconnect_delay == 5.0
        assert config.serial.reconnect_max_delay == 60.0
        assert config.weighing.output_mode == "Continuous"
        assert config.weighing.stable_timeout == 5.0
        assert config.weighing.reading_timeout == 2.0
        assert config.weighing.model == "USS-DBS51"
        assert config.simulation is False
        assert config.sila_server.port == 50052
        assert config.sila_server.name == "USS DBS Balance"
        assert config.sila_server.type == "Balance"
        assert "tare" in config.sila_server.description.lower()

    def test_helpers(self):
        config = BalanceConfig()

        assert config.output_mode() is OutputMode.CONTINUOUS
        assert config.stability() == StabilityConfig()
        assert config.serial_settings() == SerialSettings()
        assert config.reconnect_policy() == ReconnectPolicy(initial_delay=5.0, max_delay=60.0)

    def test_helpers_follow_the_serial_section(self):
        config = BalanceConfig(
            serial=SerialConfig(
                port="COM3", baudrate=19200, serial_number="A1B2C3D4", reconnect_delay=2.0, reconnect_max_delay=30.0
            )
        )

        assert config.serial_settings() == SerialSettings(
            port="COM3", baudrate=19200, vendor_id=0x0403, product_id=0x6001, serial_number="A1B2C3D4"
        )
        assert config.reconnect_policy() == ReconnectPolicy(initial_delay=2.0, max_delay=30.0)

    def test_helpers_follow_the_weighing_section(self):
        config = BalanceConfig(
            weighing=WeighingConfig(
                output_mode="Key", stability_window=4, stability_tolerance=0.3, stability_min_span=1.5
            )
        )

        assert config.output_mode() is OutputMode.KEY
        stability = config.stability()
        assert stability.window == 4
        assert stability.tolerance == decimal.Decimal("0.3")
        assert stability.min_span == 1.5

    def test_dict_sections_are_converted(self):
        serial = typing.cast("SerialConfig", {"port": "COM3"})
        weighing = typing.cast("WeighingConfig", {"model": "USS-DBS30"})

        config = BalanceConfig(serial=serial, weighing=weighing)

        assert isinstance(config.serial, SerialConfig)
        assert config.serial.port == "COM3"
        assert isinstance(config.weighing, WeighingConfig)
        assert config.weighing.model == "USS-DBS30"


class TestLoadSequence:
    def test_there_is_no_sequence_by_default(self):
        config = BalanceConfig()

        assert config.load_sequence_g is None
        assert config.load_sequence() is None

    def test_the_sequence_is_read_as_exact_decimals(self):
        config = BalanceConfig.validate({"simulation": True, "load_sequence_g": [25.4, 26.8, 28.2]})

        assert config.load_sequence() == [decimal.Decimal("25.4"), decimal.Decimal("26.8"), decimal.Decimal("28.2")]

    @pytest.mark.parametrize(
        "values",
        [
            {"load_sequence_g": []},
            {"load_sequence_g": ["heavy"]},
            {"load_sequence_g": [25.4, None]},
            {"load_sequence_g": [-0.1]},
            {"load_sequence_g": [float("nan")]},
            {"load_sequence_g": [float("inf")]},
            {"load_sequence_g": 25.4},
        ],
    )
    def test_invalid_sequences_are_rejected(self, values: dict):
        with pytest.raises(ConfigurationError):
            BalanceConfig.validate(values)

    def test_an_empty_sequence_names_what_is_expected(self):
        with pytest.raises(ConfigurationError, match="at least one load"):
            BalanceConfig.validate({"load_sequence_g": []})


class TestValidation:
    def test_valid_values(self):
        config = BalanceConfig.validate(
            {
                "serial": {"port": "/dev/tty.usb", "baudrate": 19200},
                "weighing": {"output_mode": "Key"},
                "simulation": True,
            }
        )

        assert config.serial.port == "/dev/tty.usb"
        assert config.serial.baudrate == 19200
        assert config.output_mode() is OutputMode.KEY
        assert config.simulation is True

    @pytest.mark.parametrize(
        "values",
        [
            {"serial": {"baudrate": 300}},
            {"serial": {"reconnect_delay": 0}},
            {"serial": {"reconnect_max_delay": 0}},
            {"serial": {"reconnect_delay": 10, "reconnect_max_delay": 5}},
            {"weighing": {"stable_timeout": -1}},
            {"weighing": {"reading_timeout": 0}},
            {"weighing": {"stability_window": 1}},
            {"weighing": {"output_mode": "Bogus"}},
            {"bogus": True},
        ],
    )
    def test_invalid_values_are_rejected(self, values: dict):
        with pytest.raises(ConfigurationError):
            BalanceConfig.validate(values)

    def test_unknown_output_mode_names_the_allowed_values(self):
        with pytest.raises(ConfigurationError, match="Continuous"):
            BalanceConfig.validate({"weighing": {"output_mode": "Bogus"}})


class TestRoundTrip:
    @pytest.mark.parametrize("name", ["config.json", "config.yaml"])
    def test_dump_and_load(self, tmp_path: pathlib.Path, name: str):
        path = tmp_path / name
        original = BalanceConfig(
            serial=SerialConfig(port="/dev/cu.usbserial-XXXXXXXX", serial_number="A1B2C3D4"),
            weighing=WeighingConfig(model="USS-DBS30", stable_timeout=7.5),
            simulation=True,
            discovery=None,
        )

        original.dump(path)
        loaded = BalanceConfig.load(path)

        assert isinstance(loaded.serial, SerialConfig)
        assert isinstance(loaded.weighing, WeighingConfig)
        assert loaded.serial.port == "/dev/cu.usbserial-XXXXXXXX"
        assert loaded.serial.serial_number == "A1B2C3D4"
        assert loaded.weighing.model == "USS-DBS30"
        assert loaded.weighing.stable_timeout == 7.5
        assert loaded.simulation is True
        assert loaded.output_mode() is OutputMode.CONTINUOUS

    def test_dumped_json_has_the_sections(self, tmp_path: pathlib.Path):
        path = tmp_path / "config.json"

        BalanceConfig().dump(path)
        data = json.loads(path.read_text())

        assert set(data["serial"]) == {
            "port",
            "baudrate",
            "vendor_id",
            "product_id",
            "serial_number",
            "reconnect_delay",
            "reconnect_max_delay",
        }
        assert set(data["weighing"]) == {
            "output_mode",
            "stable_timeout",
            "reading_timeout",
            "stability_window",
            "stability_tolerance",
            "stability_min_span",
            "model",
        }
        assert data["simulation"] is False
        assert data["load_sequence_g"] is None


@pytest.mark.slow
class TestCli:
    def test_config_create_and_show(self, tmp_path: pathlib.Path):
        runner = CliRunner()
        path = tmp_path / "config.json"

        created = runner.invoke(config_cli, ["create", "--app", APP, "--path", str(path)])
        assert created.exit_code == 0, created.output
        data = json.loads(path.read_text())
        assert data["serial"]["baudrate"] == 9600
        assert data["weighing"]["output_mode"] == "Continuous"

        shown = runner.invoke(config_cli, ["show", "--app", APP])
        assert shown.exit_code == 0, shown.output
        assert "serial" in shown.output
        assert "weighing" in shown.output
        assert "simulation" in shown.output
