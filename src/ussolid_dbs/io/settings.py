"""
Settings of the serial link and of the frame stream.

They are grouped so the protocol takes each group as a whole, and so the server configuration maps onto
them one to one.
"""

import dataclasses

from .modes import CadenceConfig, OutputMode
from .stability import StabilityConfig

FTDI_VENDOR_ID = 0x0403
"""USB vendor id of the FTDI adapter the balance is connected through."""

FTDI_PRODUCT_ID = 0x6001
"""USB product id of the FTDI FT232 adapter."""

DEFAULT_BAUDRATE = 9600
"""Factory default baud rate of the balance."""


@dataclasses.dataclass(frozen=True)
class SerialSettings:
    """
    Where to find the balance and how its serial line is set up.

    Attributes:
      port: The serial port. Leave empty to find the port by `vendor_id`, `product_id` and `serial_number`
        when opening.
      baudrate: The baud rate configured on the balance.
      vendor_id: USB vendor id used to find the port when `port` is empty, or None to not filter by it.
      product_id: USB product id used to find the port when `port` is empty, or None to not filter by it.
      serial_number: USB serial number used to find the port when `port` is empty, or None to match any.
    """

    port: str = ""
    baudrate: int = DEFAULT_BAUDRATE
    vendor_id: int | None = FTDI_VENDOR_ID
    product_id: int | None = FTDI_PRODUCT_ID
    serial_number: str | None = None

    def device_filter(self) -> dict[str, int | str]:
        """
        Build the USB filter that finds the port when none is configured.

        Returns:
          The filter for `SerialDeviceManager.filter`, without the ids that are None.
        """

        candidates: dict[str, int | str | None] = {
            "vid": self.vendor_id,
            "pid": self.product_id,
            "serial_number": self.serial_number,
        }
        return {key: value for key, value in candidates.items() if value is not None}


@dataclasses.dataclass(frozen=True)
class StreamSettings:
    """
    How the frame stream of the balance is interpreted.

    Attributes:
      output_mode: The output mode configured on the balance panel. This cannot be detected.
      stability: Criteria for stable readings.
      cadence: Thresholds for the cadence classification.
      tick_interval: Seconds between cadence re-evaluations while no frame arrives.
    """

    output_mode: OutputMode = OutputMode.CONTINUOUS
    stability: StabilityConfig = dataclasses.field(default_factory=StabilityConfig)
    cadence: CadenceConfig = dataclasses.field(default_factory=CadenceConfig)
    tick_interval: float = 0.5
