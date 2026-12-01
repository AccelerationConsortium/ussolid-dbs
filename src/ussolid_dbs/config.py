"""
Configuration of the USS DBS Balance connector.

Technical settings such as the serial port, the baud rate and the timeouts live here, not in the SiLA
features, so the features stay the same whatever the balance is connected through.
"""

import dataclasses
import decimal
import math
import typing
from importlib.metadata import version

from unitelabs.cdk import ConfigurationError, ConnectorBaseConfig, Field, SiLAServerConfig, validate_field
from unitelabs.cdk.config.config import Config

from .io import (
    DEFAULT_BAUDRATE,
    FTDI_PRODUCT_ID,
    FTDI_VENDOR_ID,
    OutputMode,
    ReconnectPolicy,
    SerialSettings,
    StabilityConfig,
)

__version__ = version("ussolid-dbs")

DEFAULT_SILA_PORT = 50052
"""
The port the SiLA server listens on unless the configuration says otherwise. A fixed port lets clients find
the server again after a restart; the CDK's own default of 0 picks a random free port at every start.
"""

DEFAULT_MODEL = "USS-DBS51"
"""The balance model the connector was developed and tested with."""

SERVER_DESCRIPTION = """
A SiLA server for precision balances that send their display value over a serial line, such as the
U.S. Solid USS-DBS series. The server reads the stream of weight values, derives stable weights from
it and provides the common weighing commands. The balance accepts no commands, so zero and tare are
emulated by the server: the net weight it reports is the displayed value in gram minus a zero offset
and a tare weight stored by the server. Pressing TARE or ZERO on the balance panel changes the
displayed value directly and is invisible to the server. The server can run in a simulation mode
without a balance.
"""


@dataclasses.dataclass
class SerialConfig(Config):
    """How the balance is connected."""

    port: str = ""
    """
    The serial port of the balance, for example "/dev/cu.usbserial-XXXXXXXX" on macOS or "COM3" on Windows.
    Leave empty to find the port by the USB ids of the serial adapter below.
    """

    baudrate: typing.Annotated[int, Field(ge=1200, le=115200)] = DEFAULT_BAUDRATE
    """The baud rate configured on the balance. USS-DBS balances are fixed to 9600."""

    vendor_id: int | None = FTDI_VENDOR_ID
    """
    USB vendor id of the serial adapter, used to find the port when `port` is empty. The default is the
    FTDI adapter the connector was tested with. Set to null to not filter by vendor.
    """

    product_id: int | None = FTDI_PRODUCT_ID
    """USB product id of the serial adapter, used to find the port when `port` is empty. Set to null to not filter."""

    serial_number: str | None = None
    """USB serial number of the adapter, to pick one of several identical adapters. Null matches any."""

    reconnect_delay: typing.Annotated[float, Field(gt=0)] = 5.0
    """
    Seconds to wait before the first attempt to open the serial port again while the balance is not available.
    Every failed attempt doubles the wait, up to `reconnect_max_delay`. The server never stops trying.
    """

    reconnect_max_delay: typing.Annotated[float, Field(gt=0)] = 60.0
    """Longest wait in seconds between two attempts to open the serial port. At least `reconnect_delay`."""


@dataclasses.dataclass
class WeighingConfig(Config):
    """How readings are interpreted."""

    output_mode: str = OutputMode.CONTINUOUS.value
    """
    The output mode set on the balance panel: "Continuous" (menu C5-0, about ten readings per second) or
    "Key" (menu C5-2, one reading per press of the UNIT key). The mode cannot be detected on the wire.
    """

    stable_timeout: typing.Annotated[float, Field(gt=0)] = 5.0
    """Seconds to wait for a stable weight before the command fails with Unstable."""

    reading_timeout: typing.Annotated[float, Field(gt=0)] = 2.0
    """Seconds to wait for any reading before a command fails with NoReading."""

    stability_window: typing.Annotated[int, Field(ge=2)] = 10
    """How many consecutive readings must agree for the weight to count as stable."""

    stability_tolerance: typing.Annotated[float, Field(ge=0)] = 0.1
    """Largest difference in gram between the readings of the stability window. One display digit by default."""

    stability_min_span: typing.Annotated[float, Field(ge=0)] = 0.5
    """Seconds the stability window must cover at least, so that a burst of readings cannot fake stability."""

    model: str = DEFAULT_MODEL
    """The balance model, reported by the status feature. It cannot be read from the balance."""

    @validate_field("output_mode")
    @classmethod
    def _validate_output_mode(cls, value: str) -> str:
        """
        Reject output modes the connector does not know.

        Args:
          value: The configured output mode.

        Returns:
          The value, unchanged.

        Raises:
          ConfigurationError: If the value is not one of the known output modes.
        """

        allowed = [mode.value for mode in OutputMode]
        if value not in allowed:
            msg = f"Unknown output mode {value!r}, expected one of {allowed}."
            raise ConfigurationError(msg)

        return value


@dataclasses.dataclass
class BalanceConfig(ConnectorBaseConfig):
    """Configuration of the USS DBS Balance connector."""

    sila_server: SiLAServerConfig = dataclasses.field(
        default_factory=lambda: SiLAServerConfig(
            port=DEFAULT_SILA_PORT,
            name="USS DBS Balance",
            type="Balance",
            description=SERVER_DESCRIPTION,
            version=str(__version__),
            vendor_url="https://github.com/AccelerationConsortium/ussolid-dbs",
        )
    )

    serial: SerialConfig = dataclasses.field(default_factory=SerialConfig)
    """How the balance is connected."""

    weighing: WeighingConfig = dataclasses.field(default_factory=WeighingConfig)
    """How readings are interpreted."""

    simulation: bool = False
    """Start in simulation mode, without a balance. The mode can be changed at runtime with the SimulationController."""

    load_sequence_g: list[float] | None = None
    """
    Loads in gram that the simulation puts on the pan one after another: every stable weight that is read
    returns the next one, and the last one repeats. Null keeps the constant load of the default simulation.
    Used in simulation mode only.
    """

    @validate_field("load_sequence_g")
    @classmethod
    def _validate_load_sequence(cls, value: list[float] | None) -> list[float] | None:
        """
        Reject load sequences the simulation cannot play.

        Args:
          value: The configured loads in gram, or None.

        Returns:
          The value, unchanged.

        Raises:
          ConfigurationError: If the list is empty or a load is negative or not finite.
        """

        if value is None:
            return None
        if not value:
            msg = "load_sequence_g needs at least one load in gram; use null for the constant load."
            raise ConfigurationError(msg)
        if any(not math.isfinite(load) or load < 0 for load in value):
            msg = f"load_sequence_g must hold finite loads of 0 g or more, got {value}."
            raise ConfigurationError(msg)

        return value

    def __post_init__(self) -> None:
        super().__post_init__()
        if isinstance(self.serial, dict):
            self.serial = SerialConfig(**self.serial)
        if isinstance(self.weighing, dict):
            self.weighing = WeighingConfig(**self.weighing)
        if self.serial.reconnect_max_delay < self.serial.reconnect_delay:
            msg = (
                f"serial.reconnect_max_delay ({self.serial.reconnect_max_delay} s) must be at least "
                f"serial.reconnect_delay ({self.serial.reconnect_delay} s)."
            )
            raise ConfigurationError(msg)

    def serial_settings(self) -> SerialSettings:
        """
        Build the serial link settings from the serial section.

        Returns:
          Where to find the balance and how its serial line is set up.
        """

        return SerialSettings(
            port=self.serial.port,
            baudrate=self.serial.baudrate,
            vendor_id=self.serial.vendor_id,
            product_id=self.serial.product_id,
            serial_number=self.serial.serial_number,
        )

    def reconnect_policy(self) -> ReconnectPolicy:
        """
        Build the reconnect policy from the serial section.

        Returns:
          How to retry opening the balance while it is not available.
        """

        return ReconnectPolicy(initial_delay=self.serial.reconnect_delay, max_delay=self.serial.reconnect_max_delay)

    def stability(self) -> StabilityConfig:
        """
        Build the stability criteria from the weighing section.

        Returns:
          The criteria for the stability detector.
        """

        return StabilityConfig(
            window=self.weighing.stability_window,
            tolerance=decimal.Decimal(str(self.weighing.stability_tolerance)),
            min_span=self.weighing.stability_min_span,
        )

    def load_sequence(self) -> list[decimal.Decimal] | None:
        """
        Read the loads of the simulation as exact decimals.

        Returns:
          The loads in gram in order, or None if the simulation plays its constant load.
        """

        if self.load_sequence_g is None:
            return None

        return [decimal.Decimal(str(load)) for load in self.load_sequence_g]

    def output_mode(self) -> OutputMode:
        """
        Read the configured output mode.

        Returns:
          The output mode enum member.
        """

        return OutputMode(self.weighing.output_mode)
