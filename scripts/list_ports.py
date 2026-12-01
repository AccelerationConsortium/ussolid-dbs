"""List the serial ports on this computer and mark the ones that look like the balance's FTDI adapter."""

import click
from unitelabs.bus import SerialDeviceManager

from ussolid_dbs.io import FTDI_PRODUCT_ID, FTDI_VENDOR_ID


@click.command()
def main() -> None:
    """List serial ports; FTDI adapters matching the balance are marked with an asterisk."""

    devices = SerialDeviceManager.get_all()
    if not devices:
        click.echo("No serial ports found.")
        return

    for device in devices:
        is_match = device.vid == FTDI_VENDOR_ID and device.pid == FTDI_PRODUCT_ID
        marker = "*" if is_match else " "
        vid = f"{device.vid:04x}" if isinstance(device.vid, int) else "----"
        pid = f"{device.pid:04x}" if isinstance(device.pid, int) else "----"
        click.echo(f"{marker} {device.device:32} {vid}:{pid} {device.serial_number or ''} {device.description or ''}")


if __name__ == "__main__":
    main()
