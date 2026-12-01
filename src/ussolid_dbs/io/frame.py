r"""
Wire format of USS-DBS balances and the decoder that turns a byte stream into frames.

Every frame is 14 bytes, verified against a USS-DBS51 on 2026-10-14::

    pos  1     sign, ``+`` or ``-``
    pos  2     space
    pos  3-9   value, right aligned, space padded, with a decimal point
    pos 10-12  unit code, left aligned, space padded
    pos 13-14  CR LF

Example: ``b"+     0.0g  \r\n"``.
"""

import datetime as dt
import decimal
import re
import time

from .errors import FrameError, Overloaded, Underloaded, UnsupportedUnit
from .reading import Reading
from .units import Unit

FRAME_LENGTH = 14
"""Total length of a frame in bytes, terminator included."""

TERMINATOR = b"\r\n"
"""The two bytes that end every frame."""

BODY_LENGTH = FRAME_LENGTH - len(TERMINATOR)
"""Length of a frame without its terminator."""

VALUE_SLICE = slice(2, 9)
"""Position of the value field within the frame."""

UNIT_SLICE = slice(9, 12)
"""Position of the unit field within the frame."""

OVERLOAD_FIELD = "-------"
"""
Value field assumed to be sent in the overload range.

This has not been verified on a real balance yet. It is the representation the simulator uses.
"""

UNDERLOAD_FIELD = "UL"
"""
Value field assumed to be sent in the underload range.

This has not been verified on a real balance yet. It is the representation the simulator uses.
"""

_OVERLOAD_TOKENS = frozenset({OVERLOAD_FIELD, "OL", "O-L", "O.L", "ERR", "E", "H"})
_UNDERLOAD_TOKENS = frozenset({UNDERLOAD_FIELD, "U-L", "LO", "L"})
_VALUE_PATTERN = re.compile(r"^\d+(?:\.\d+)?$")
_SIGNS = frozenset(b"+-")


def _classify_special_field(field: str, frame: bytes) -> None:
    """
    Raise the matching device state error if the value field is a special token.

    Args:
      field: The stripped value field.
      frame: The complete raw frame, attached to the error.

    Raises:
      Overloaded: If the field is one of the assumed overload tokens.
      Underloaded: If the field is one of the assumed underload tokens.
    """

    is_dashes = bool(field) and set(field) <= {"-"}
    if is_dashes or field.upper() in _OVERLOAD_TOKENS:
        msg = "The balance reports an overload."
        raise Overloaded(msg, frame)
    if field.upper() in _UNDERLOAD_TOKENS:
        msg = "The balance reports an underload."
        raise Underloaded(msg, frame)


def parse_frame(
    frame: bytes,
    *,
    monotonic: float | None = None,
    received_at: dt.datetime | None = None,
) -> Reading:
    """
    Parse one complete frame into a `Reading`.

    Args:
      frame: The 14 raw bytes of the frame, terminator included.
      monotonic: Monotonic receive time in seconds, defaults to now.
      received_at: Wall clock receive time, defaults to now in UTC.

    Returns:
      The parsed reading.

    Raises:
      FrameError: If the frame has the wrong length, terminator, sign or value field.
      UnsupportedUnit: If the unit code is unknown.
      Overloaded: If the balance signals an overload instead of a value.
      Underloaded: If the balance signals an underload instead of a value.
    """

    if len(frame) != FRAME_LENGTH:
        msg = f"Expected a frame of {FRAME_LENGTH} bytes, got {len(frame)}."
        raise FrameError(msg, frame)
    if not frame.endswith(TERMINATOR):
        msg = "The frame does not end with CR LF."
        raise FrameError(msg, frame)
    if frame[0] not in _SIGNS:
        msg = "The frame does not start with a sign."
        raise FrameError(msg, frame)
    if frame[1:2] != b" ":
        msg = "The second byte of the frame is not a space."
        raise FrameError(msg, frame)

    try:
        text = frame.decode("ascii")
    except UnicodeDecodeError:
        msg = "The frame contains non-ASCII bytes."
        raise FrameError(msg, frame) from None

    field = text[VALUE_SLICE].strip()
    _classify_special_field(field, frame)
    if not _VALUE_PATTERN.match(field):
        msg = f"The value field {field!r} is not a number."
        raise FrameError(msg, frame)

    unit_code = text[UNIT_SLICE]
    unit = Unit.from_code(unit_code)
    if unit is None:
        raise UnsupportedUnit(unit_code.strip(), frame)

    value = decimal.Decimal(field)
    if text[0] == "-":
        value = -value

    return Reading(
        value=value,
        unit=unit,
        raw=frame,
        monotonic=time.monotonic() if monotonic is None else monotonic,
        received_at=dt.datetime.now(dt.UTC) if received_at is None else received_at,
    )


class FrameDecoder:
    """
    Split an arbitrarily chunked byte stream into complete frames.

    The decoder tolerates starting in the middle of a frame and garbage between frames: it keeps the
    last `BODY_LENGTH` bytes before each terminator when a segment is too long and starts with a sign,
    and discards a leading partial segment. Everything it drops is counted so the protocol can report it.

    Args:
      max_buffer: How many bytes to buffer without seeing a terminator before dropping old data.
    """

    def __init__(self, max_buffer: int = 4 * FRAME_LENGTH) -> None:
        if max_buffer < FRAME_LENGTH:
            msg = f"The decoder buffer must hold at least one frame ({FRAME_LENGTH} bytes), got {max_buffer}."
            raise ValueError(msg)

        self._max_buffer = max_buffer
        self._buffer = b""
        self._synchronised = False
        self.frames = 0
        """Number of complete frames returned so far."""
        self.resyncs = 0
        """Number of times leading bytes had to be discarded to find a frame boundary."""
        self.dropped_bytes = 0
        """Total number of bytes discarded."""

    def reset(self) -> None:
        """Discard buffered bytes and counters, for example after a reconnect."""

        self._buffer = b""
        self._synchronised = False
        self.frames = 0
        self.resyncs = 0
        self.dropped_bytes = 0

    @property
    def pending(self) -> bytes:
        """Bytes received after the last terminator, waiting for the rest of their frame."""

        return self._buffer

    def feed(self, data: bytes) -> list[bytes]:
        """
        Add received bytes and return every complete frame they finish.

        Args:
          data: The bytes received from the transport, in any chunking.

        Returns:
          The complete frames, each including its terminator, in the order received.
        """

        self._buffer += data
        frames: list[bytes] = []

        while TERMINATOR in self._buffer:
            segment, _, self._buffer = self._buffer.partition(TERMINATOR)
            frame = self._align(segment)
            if frame is None:
                continue
            frames.append(frame)
            self.frames += 1

        if len(self._buffer) > self._max_buffer:
            excess = len(self._buffer) - (FRAME_LENGTH - 1)
            self._buffer = self._buffer[excess:]
            self.dropped_bytes += excess
            self.resyncs += 1

        return frames

    def _align(self, segment: bytes) -> bytes | None:
        """
        Turn a terminated segment into a frame, dropping leading garbage.

        Args:
          segment: The bytes before a terminator.

        Returns:
          The frame including its terminator, or None if the segment is a leading partial frame.
        """

        if len(segment) > BODY_LENGTH and segment[-BODY_LENGTH] in _SIGNS:
            dropped = len(segment) - BODY_LENGTH
            segment = segment[-BODY_LENGTH:]
            self.dropped_bytes += dropped
            self.resyncs += 1

        if not self._synchronised:
            self._synchronised = True
            looks_like_frame = len(segment) == BODY_LENGTH and segment[0] in _SIGNS
            if not looks_like_frame:
                self.dropped_bytes += len(segment) + len(TERMINATOR)
                self.resyncs += 1
                return None

        return segment + TERMINATOR
