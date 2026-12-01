"""
Retrying to open the balance: the wait schedule, the retry loop and reconnecting a lost connection.

The connector used to give up after a fixed number of attempts and then stayed disconnected until it was
restarted. These tests pin that it keeps trying for as long as it runs.
"""

import asyncio
import itertools
import logging
import unittest.mock

import pytest
from unitelabs.bus.testing.mock_factory import create_mock_connection

from ussolid_dbs.io import (
    DeviceNotConnected,
    NoReading,
    ReconnectPolicy,
    SerialSettings,
    UssDbsBalanceProtocol,
    retry_until_open,
)

from .helpers import ZERO_FRAME

FAST = ReconnectPolicy(initial_delay=0.001, max_delay=0.001)
LOGGER = logging.getLogger("tests.reconnect")


class TestReconnectPolicy:
    def test_waits_double_up_to_the_ceiling(self):
        waits = list(itertools.islice(ReconnectPolicy(initial_delay=5.0, max_delay=60.0).delays(), 7))

        assert waits == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0, 60.0]

    def test_defaults(self):
        policy = ReconnectPolicy()

        assert policy.initial_delay == 5.0
        assert policy.max_delay == 60.0
        assert policy.report_interval == 600.0

    @pytest.mark.parametrize(
        "values",
        [
            {"initial_delay": 0.0},
            {"initial_delay": -1.0},
            {"initial_delay": 10.0, "max_delay": 5.0},
            {"report_interval": -1.0},
        ],
    )
    def test_rejects_unusable_waits(self, values: dict):
        with pytest.raises(ValueError, match=r"wait|interval"):
            ReconnectPolicy(**values)


class TestRetryUntilOpen:
    async def test_keeps_trying_until_an_attempt_succeeds(self):
        attempt = unittest.mock.AsyncMock(side_effect=[DeviceNotConnected("unplugged")] * 50 + [None])

        opened = await retry_until_open(attempt, FAST, LOGGER)

        assert opened is True
        assert attempt.await_count == 51

    async def test_retries_after_os_errors(self):
        attempt = unittest.mock.AsyncMock(side_effect=[PermissionError("not yet readable"), NoReading("silent"), None])

        opened = await retry_until_open(attempt, FAST, LOGGER)

        assert opened is True
        assert attempt.await_count == 3

    async def test_other_errors_are_not_swallowed(self):
        attempt = unittest.mock.AsyncMock(side_effect=RuntimeError("bug"))

        with pytest.raises(RuntimeError, match="bug"):
            await retry_until_open(attempt, FAST, LOGGER)

    async def test_stops_when_told_to(self):
        attempt = unittest.mock.AsyncMock()

        opened = await retry_until_open(attempt, FAST, LOGGER, keep_going=lambda: False)

        assert opened is False
        attempt.assert_not_awaited()

    async def test_reports_at_most_once_per_interval(self, caplog: pytest.LogCaptureFixture):
        attempt = unittest.mock.AsyncMock(side_effect=[DeviceNotConnected("unplugged")] * 20 + [None])

        with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
            await retry_until_open(attempt, FAST, LOGGER)

        assert [record.levelno for record in caplog.records].count(logging.DEBUG) == 20
        assert [record.levelno for record in caplog.records].count(logging.INFO) == 0

    async def test_reports_every_failure_without_an_interval(self, caplog: pytest.LogCaptureFixture):
        policy = ReconnectPolicy(initial_delay=0.001, max_delay=0.001, report_interval=0.0)
        attempt = unittest.mock.AsyncMock(side_effect=[DeviceNotConnected("unplugged")] * 3 + [None])

        with caplog.at_level(logging.INFO, logger=LOGGER.name):
            await retry_until_open(attempt, policy, LOGGER)

        messages = [record.getMessage() for record in caplog.records if record.levelno == logging.INFO]
        assert len(messages) == 3
        assert messages[2].startswith("The balance is still not available after 3 attempts")


class TestProtocolReconnect:
    async def test_lost_connection_is_retried_beyond_any_attempt_limit(self, monkeypatch: pytest.MonkeyPatch):
        protocol = UssDbsBalanceProtocol(create_mock_connection, serial=SerialSettings(port="mock"), reconnect=FAST)
        opening = asyncio.ensure_future(_feed_until_open(protocol))
        await protocol.open(validation_timeout=1.0)
        await opening
        reopen = unittest.mock.AsyncMock(side_effect=[DeviceNotConnected("unplugged")] * 50 + [None])
        monkeypatch.setattr(protocol, "open", reopen)
        assert protocol.transport is not None

        protocol.transport.close()
        for _ in range(200):
            if reopen.await_count == 51:
                break
            await asyncio.sleep(0.01)

        assert reopen.await_count == 51
        protocol.close()

    async def test_close_stops_a_running_retry(self, monkeypatch: pytest.MonkeyPatch):
        slow = ReconnectPolicy(initial_delay=0.05, max_delay=0.05)
        protocol = UssDbsBalanceProtocol(create_mock_connection, serial=SerialSettings(port="mock"), reconnect=slow)
        opening = asyncio.ensure_future(_feed_until_open(protocol))
        await protocol.open(validation_timeout=1.0)
        await opening
        reopen = unittest.mock.AsyncMock(side_effect=DeviceNotConnected("unplugged"))
        monkeypatch.setattr(protocol, "open", reopen)
        assert protocol.transport is not None

        protocol.transport.close()
        await asyncio.sleep(0.12)
        protocol.close()
        attempts = reopen.await_count
        await asyncio.sleep(0.15)

        assert attempts >= 1
        assert reopen.await_count == attempts

    async def test_loss_is_logged_once_as_a_warning(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ):
        protocol = UssDbsBalanceProtocol(create_mock_connection, serial=SerialSettings(port="mock"), reconnect=FAST)
        opening = asyncio.ensure_future(_feed_until_open(protocol))
        await protocol.open(validation_timeout=1.0)
        await opening
        reopen = unittest.mock.AsyncMock(side_effect=[DeviceNotConnected("unplugged")] * 10 + [None])
        monkeypatch.setattr(protocol, "open", reopen)
        assert protocol.transport is not None

        with caplog.at_level(logging.INFO, logger="ussolid_dbs.io.uss_dbs_balance_protocol"):
            protocol.transport.close()
            for _ in range(100):
                if reopen.await_count == 11:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.01)

        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        infos = [record.getMessage() for record in caplog.records if record.levelno == logging.INFO]
        assert len(warnings) == 1
        assert warnings[0].getMessage().startswith("Lost the connection to the balance")
        assert infos[-1] == "Reconnected to the balance on mock."
        protocol.close()


async def _feed_until_open(protocol: UssDbsBalanceProtocol) -> None:
    """Push frames like the balance would, until the protocol has validated the connection."""

    await protocol.is_open.wait()
    while not protocol.is_validated.is_set():
        protocol.data_received(ZERO_FRAME)
        await asyncio.sleep(0.01)
