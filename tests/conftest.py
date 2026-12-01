import pathlib

import pytest

pytest_plugins = ["unitelabs.bus.testing.fixtures"]

FRAME_FIXTURES = pathlib.Path(__file__).parent / "io_layer" / "fixtures" / "frames"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--record-captures",
        action="store_true",
        default=False,
        help="Save the raw bytes received during hardware tests as new golden captures.",
    )


@pytest.fixture
def golden_capture() -> bytes:
    """
    1150 bytes reconstructed from the first read-only capture of a USS-DBS51 on 2026-10-14.

    Continuous mode, empty pan, every frame ``b"+     0.0g  \\r\\n"``; the stream starts and ends mid-frame
    exactly like the original capture did, so the decoder has to resynchronise.
    """

    return (FRAME_FIXTURES / "continuous_empty_pan_20261014_reconstructed.bin").read_bytes()


@pytest.fixture
def raw_capture() -> bytes:
    """Unmodified bytes recorded with ``scripts/capture_raw.py`` from a USS-DBS51 on 2026-10-14, empty pan."""

    return (FRAME_FIXTURES / "continuous_empty_pan_20261014_raw.bin").read_bytes()


@pytest.fixture
def raw_capture_jsonl() -> pathlib.Path:
    """The chunk timing file that belongs to `raw_capture`: 15 reads of two frames each, 0.2 s apart, 3.05 s."""

    return FRAME_FIXTURES / "continuous_empty_pan_20261014_raw.jsonl"
