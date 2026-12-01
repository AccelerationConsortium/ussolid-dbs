"""
Errors raised by the USS-DBS balance I/O layer.

The docstring of every error is written for the operator: in the SiLA feature layer it becomes the
description of the corresponding Defined Execution Error, so it states the cause and how to recover.
"""


class BalanceError(Exception):
    """Base class of all errors raised by the balance I/O layer."""


class FrameError(BalanceError):
    """
    A frame received from the balance could not be interpreted.

    The raw bytes are attached for diagnostics. If this happens repeatedly, check the serial settings
    (9600 baud, 8 data bits, no parity, 1 stop bit) and the cable between balance and computer.
    """

    def __init__(self, message: str, raw: bytes) -> None:
        super().__init__(message)
        self.raw = raw

    def __str__(self) -> str:
        return f"{super().__str__()} Raw frame: {self.raw!r}."


class UnsupportedUnit(FrameError):
    """
    The balance reports a unit this connector does not know.

    Press the UNIT key on the balance until a supported unit (for example g or kg) is displayed, or
    extend the unit table of the connector with the reported unit code.
    """

    def __init__(self, code: str, raw: bytes) -> None:
        message = f"Unsupported unit code {code!r} reported by the balance."
        super().__init__(message, raw)
        self.code = code


class Overloaded(FrameError):
    """
    The balance is in the overload range.

    Remove weight from the pan until the balance shows a value again. Loads above the capacity of the
    balance can damage the load cell.
    """


class Underloaded(FrameError):
    """
    The balance is in the underload range.

    Make sure the weighing pan is in place and nothing pulls on it, then press TARE on the balance.
    """


class NoReading(BalanceError):
    """
    No reading was received from the balance within the allowed time.

    In continuous output mode the balance sends about ten readings per second. If none arrive, the
    balance is switched off, the cable is unplugged on the balance side, the balance is in a menu, or
    its output mode is set to key output (menu C5-2) while the connector expects continuous output.
    """


class Unstable(BalanceError):
    """
    The reading did not become stable within the allowed time.

    Protect the balance from draughts and vibrations, wait for the load to settle, and try again.
    """


class DeviceNotConnected(BalanceError):
    """
    The serial connection to the balance is not open.

    Check that the balance is connected to the configured serial port, or that a matching USB serial
    adapter is plugged in when the port is detected automatically.
    """
