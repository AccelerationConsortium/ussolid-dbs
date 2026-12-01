"""Tests of the `Balance` facade on simulated transports, without SiLA."""

import asyncio
import decimal
import errno
import re

import pytest
import serial

from ussolid_dbs import Balance, BalanceConfig, LoadState, NotInWeighingMode, SerialConfig, WeighingConfig
from ussolid_dbs.balance import default_scenario
from ussolid_dbs.io import (
    Cadence,
    CadenceConfig,
    DeviceNotConnected,
    NoReading,
    Overloaded,
    Unit,
    Unstable,
    UnsupportedUnit,
    WeighingMode,
    parse_frame,
)
from ussolid_dbs.io.simulation import (
    chain,
    constant,
    create_simulated_connection,
    drift,
    format_frame,
    overload,
    settle,
    silence,
    step_load,
)

D = decimal.Decimal
RATE_HZ = 50.0
FAST_CADENCE = CadenceConfig(window=5, streaming_max_gap=0.1, sporadic_min_gap=0.2, silence_timeout=0.4)


def make_config(*, simulation: bool = True) -> BalanceConfig:
    return BalanceConfig(
        discovery=None,
        simulation=simulation,
        serial=SerialConfig(port="simulated", reconnect_delay=0.05),
        weighing=WeighingConfig(stable_timeout=1.0, reading_timeout=0.5, stability_window=5, stability_min_span=0.05),
    )


async def failing_connection(protocol_factory, /, **kwargs):
    del protocol_factory, kwargs
    msg = "no such port"
    raise OSError(msg)


@pytest.fixture
async def make_balance():
    created: list[Balance] = []

    async def _make(scenario=None, *, start: bool = True, **kwargs) -> Balance:
        config = kwargs.pop("config", None) or make_config()
        kwargs.setdefault("scenario_factory", lambda: scenario if scenario is not None else default_scenario())
        kwargs.setdefault("rate_hz", RATE_HZ)
        kwargs.setdefault("validation_timeout", 0.5)
        kwargs.setdefault("cadence", FAST_CADENCE)
        balance = Balance(config, **kwargs)
        created.append(balance)
        if start:
            await balance.start()
        return balance

    yield _make

    for balance in created:
        await balance.stop()


async def wait_for_net(balance: Balance, expected: decimal.Decimal, *, timeout: float = 3.0) -> decimal.Decimal:
    """Read stable net weights until the expected one arrives."""

    deadline = asyncio.get_running_loop().time() + timeout
    value = await balance.read_net_stable()
    while value != expected and asyncio.get_running_loop().time() < deadline:
        value = await balance.read_net_stable()
    return value


class TestNetArithmetic:
    async def test_net_is_gross_without_offsets(self, make_balance):
        balance = await make_balance(constant(D("12.3")))

        assert await balance.read_net() == D("12.3")
        assert await balance.read_net_stable() == D("12.3")

    async def test_zero_tare_and_clear(self, make_balance):
        balance = await make_balance(chain(constant(D("10.0"), count=60), constant(D("30.0"))))

        await balance.zero(stable=True)
        assert await balance.read_net_stable() == D("0.0")

        assert await wait_for_net(balance, D("20.0")) == D("20.0")
        assert await balance.tare(stable=True) == D("20.0")
        assert balance.tare_weight.current == D("20.0")
        assert await balance.read_net_stable() == D("0.0")

        balance.set_tare(D("5"))
        assert await balance.read_net_stable() == D("15.0")

        balance.clear_tare()
        assert await balance.read_net_stable() == D("20.0")

        await balance.zero(stable=False)
        assert balance.tare_weight.current == D("0")
        assert await balance.read_net_stable() == D("0.0")

    async def test_tare_immediate_uses_the_next_reading(self, make_balance):
        balance = await make_balance(step_load([D("4.0"), D("4.0")], hold=1000))

        assert await balance.tare(stable=False) == D("4.0")
        assert await balance.read_net() == D("0.0")

    async def test_tare_publishes_the_tare_weight(self, make_balance):
        balance = await make_balance(constant(D("2.5")))
        subscription = balance.tare_weight.subscribe(replay=1)

        assert await subscription.get(timeout=1.0) == D("0")
        await balance.tare(stable=True)
        assert await subscription.get(timeout=1.0) == D("2.5")
        balance.clear_tare()
        assert await subscription.get(timeout=1.0) == D("0")
        subscription.terminate()

    async def test_set_tare_rejects_negative_values(self, make_balance):
        balance = await make_balance(constant(D("1")))

        with pytest.raises(ValueError, match="negative"):
            balance.set_tare(D("-1"))

    async def test_concurrent_tares_are_serialised(self, make_balance, monkeypatch: pytest.MonkeyPatch):
        balance = await make_balance(constant(D("1")))
        active = 0
        overlaps = 0
        original = balance.protocol.wait_for_stable_reading

        async def slow_wait(timeout=None):
            nonlocal active, overlaps
            active += 1
            overlaps = max(overlaps, active)
            try:
                await asyncio.sleep(0.05)
                return await original(timeout)
            finally:
                active -= 1

        monkeypatch.setattr(balance.protocol, "wait_for_stable_reading", slow_wait)

        results = await asyncio.gather(balance.tare(stable=True), balance.tare(stable=True), balance.zero(stable=True))

        assert overlaps == 1
        assert results[0] == D("1.0")


class TestToNet:
    def test_counting_mode(self, make_balance):
        balance = Balance(make_config())
        reading = parse_frame(format_frame(D("5"), Unit.PIECES))

        with pytest.raises(NotInWeighingMode, match="counting mode"):
            balance.to_net(reading)

    def test_percent_mode(self):
        balance = Balance(make_config())
        reading = parse_frame(format_frame(D("50.0"), Unit.PERCENT))

        with pytest.raises(NotInWeighingMode, match="percent mode"):
            balance.to_net(reading)

    def test_unit_without_gram_factor(self):
        balance = Balance(make_config())
        reading = parse_frame(format_frame(D("1.0"), Unit.TAR))

        with pytest.raises(UnsupportedUnit) as info:
            balance.to_net(reading)
        assert info.value.code == "TAR"
        assert info.value.raw == reading.raw

    def test_mass_units_are_converted_to_gram(self):
        balance = Balance(make_config())
        reading = parse_frame(format_frame(D("1.5"), Unit.KILOGRAM))

        assert balance.to_net(reading) == D("1500.0")


class TestStart:
    async def test_start_without_balance_retries_and_recovers(self, make_balance):
        config = make_config(simulation=False)
        config.serial.port = "/dev/does-not-exist-for-this-test"
        balance = await make_balance(config=config, validation_timeout=0.1)

        assert not balance.is_connected
        assert balance.retrying
        assert balance.connected.current is False
        with pytest.raises(DeviceNotConnected):
            await balance.read_net()

        await balance.switch_to_simulation(constant(D("3")))

        assert balance.simulation_mode
        assert not balance.retrying
        assert balance.is_connected
        assert await balance.read_net_stable() == D("3.0")

    async def test_retry_succeeds_once_the_balance_appears(self, make_balance):
        config = make_config(simulation=False)
        config.serial.port = "later"
        attempts = 0

        async def flaky_connection(protocol_factory, /, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                msg = "not yet"
                raise OSError(msg)
            return await create_simulated_connection(protocol_factory, scenario=constant(D("9")), rate_hz=RATE_HZ)

        balance = await make_balance(config=config, transport_factory=flaky_connection, validation_timeout=0.1)
        assert balance.retrying

        for _ in range(100):
            if balance.is_connected:
                break
            await asyncio.sleep(0.1)

        assert balance.is_connected
        assert not balance.retrying
        assert attempts == 3
        assert await balance.read_net_stable() == D("9.0")

    async def test_port_in_use_keeps_retrying_with_a_clear_error(self, make_balance):
        config = make_config(simulation=False)
        config.serial.port = "/dev/in-use"

        async def locked(protocol_factory, /, **kwargs):
            raise serial.SerialException(errno.EAGAIN, "Could not exclusively lock port /dev/in-use")

        balance = await make_balance(config=config, transport_factory=locked, validation_timeout=0.1)

        assert balance.retrying
        assert not balance.is_connected
        with pytest.raises(DeviceNotConnected):
            await balance.read_net()

    async def test_context_manager(self):
        async with Balance(make_config(), rate_hz=RATE_HZ, scenario_factory=lambda: constant(D("1"))) as balance:
            assert balance.is_connected
            assert await balance.read_net() == D("1.0")

        assert not balance.is_connected

    async def test_stop_is_idempotent_and_leaves_no_tasks(self, make_balance):
        balance = await make_balance(constant(D("1")))

        await balance.stop()
        await balance.stop()
        await asyncio.sleep(0.1)

        assert not balance.is_connected
        assert asyncio.all_tasks() == {asyncio.current_task()}


class TestSwitching:
    async def test_switching_keeps_a_subscriber(self, make_balance):
        balance = await make_balance(
            constant(D("1")),
            transport_factory=create_simulated_connection,
            transport_kwargs={"scenario": constant(D("3")), "rate_hz": RATE_HZ},
        )
        subscription = balance.net_weight.subscribe(distinct=False)
        assert await subscription.get(timeout=1.0) == D("1.0")

        await balance.switch_to_real()
        assert not balance.simulation_mode
        assert await subscription.get(lambda value: value == D("3.0"), timeout=1.0) == D("3.0")

        await balance.switch_to_simulation(constant(D("7")))
        assert balance.simulation_mode
        assert await subscription.get(lambda value: value == D("7.0"), timeout=1.0) == D("7.0")
        subscription.terminate()

    async def test_switching_clears_zero_and_tare(self, make_balance):
        balance = await make_balance(constant(D("10")))
        await balance.zero(stable=True)
        balance.set_tare(D("2"))

        await balance.switch_to_simulation(constant(D("10")))

        assert balance.tare_weight.current == D("0")
        assert await balance.read_net_stable() == D("10.0")

    async def test_switch_to_real_is_a_no_op_when_connected(self, make_balance):
        config = make_config(simulation=False)
        config.serial.port = "fake"
        balance = await make_balance(
            config=config,
            transport_factory=create_simulated_connection,
            transport_kwargs={"scenario": constant(D("3")), "rate_hz": RATE_HZ},
        )
        protocol = balance.protocol

        await balance.switch_to_real()

        assert balance.protocol is protocol
        assert not balance.simulation_mode

    async def test_failed_switch_to_real_keeps_the_simulation(self, make_balance):
        balance = await make_balance(constant(D("1")), transport_factory=failing_connection, validation_timeout=0.1)
        subscription = balance.net_weight.subscribe(distinct=False)

        with pytest.raises(DeviceNotConnected, match="no such port"):
            await balance.switch_to_real()

        assert balance.simulation_mode
        assert balance.is_connected
        assert await subscription.get(timeout=1.0) == D("1.0")
        subscription.terminate()

    async def test_switch_to_real_while_retrying(self, make_balance):
        config = make_config(simulation=False)
        config.serial.port = "/dev/does-not-exist-for-this-test"
        balance = await make_balance(config=config, validation_timeout=0.1)
        assert balance.retrying

        with pytest.raises(DeviceNotConnected):
            await balance.switch_to_real()

        assert balance.retrying
        assert not balance.simulation_mode

    async def test_switch_to_silent_scenario_raises_and_keeps_the_old_one(self, make_balance):
        balance = await make_balance(constant(D("1")))
        protocol = balance.protocol

        with pytest.raises(NoReading):
            await balance.switch_to_simulation(silence(10_000))

        assert balance.protocol is protocol
        assert await balance.read_net() == D("1.0")


class TestSubjects:
    async def test_connected_cadence_mode_and_unit(self, make_balance):
        balance = await make_balance(chain(constant(D("1"), count=10), constant(D("3"), unit=Unit.PIECES)))
        connected = balance.connected.subscribe(replay=1)
        cadence = balance.cadence.subscribe(replay=1)
        modes = balance.weighing_mode.subscribe(replay=1)
        units = balance.display_unit.subscribe(replay=1)

        assert await connected.get(timeout=1.0) is True
        assert await cadence.get(lambda value: value is Cadence.STREAMING, timeout=1.0) is Cadence.STREAMING
        assert [await modes.get(timeout=1.0) for _ in range(2)] == [WeighingMode.WEIGHING, WeighingMode.COUNTING]
        assert [await units.get(timeout=1.0) for _ in range(2)] == ["g", "PCS"]
        for subscription in (connected, cadence, modes, units):
            subscription.terminate()

    async def test_overload_ends_subscriptions_and_recovery_delivers_again(self, make_balance):
        balance = await make_balance(chain(constant(D("1"), count=15), overload(count=15), constant(D("2"))))
        states = balance.load_state.subscribe(replay=1)
        weights = balance.subscribe_net_weight()

        assert await weights.get(timeout=1.0) == D("1.0")
        with pytest.raises(Overloaded):
            async for _ in weights:
                pass

        assert await states.get(lambda value: value is LoadState.OVERLOAD, timeout=1.0) is LoadState.OVERLOAD
        with pytest.raises(Overloaded):
            balance.subscribe_net_weight()

        assert await states.get(lambda value: value is LoadState.NORMAL, timeout=2.0) is LoadState.NORMAL
        again = balance.subscribe_net_weight()
        assert await again.get(timeout=1.0) == D("2.0")
        again.terminate()
        states.terminate()

    async def test_counting_mode_ends_subscriptions(self, make_balance):
        balance = await make_balance(chain(constant(D("1"), count=10), constant(D("3"), unit=Unit.PIECES)))
        weights = balance.subscribe_net_weight()

        with pytest.raises(NotInWeighingMode):
            async for _ in weights:
                pass

    async def test_silence_ends_subscriptions(self, make_balance):
        balance = await make_balance(chain(constant(D("1"), count=10), silence(10_000)))
        weights = balance.subscribe_net_weight()

        with pytest.raises(NoReading, match="stopped sending"):
            async for _ in weights:
                pass
        with pytest.raises(NoReading, match="stopped sending"):
            balance.subscribe_net_weight()

    async def test_disconnect_ends_subscriptions(self, make_balance):
        balance = await make_balance(constant(D("1")))
        weights = balance.subscribe_net_weight()
        connected = balance.connected.subscribe()
        assert await weights.get(timeout=1.0) == D("1.0")
        assert balance.protocol.transport is not None

        balance.protocol.transport.close()

        with pytest.raises(DeviceNotConnected, match="lost"):
            async for _ in weights:
                pass
        assert await connected.get(timeout=1.0) is False
        connected.terminate()

    async def test_stop_ends_subscriptions(self, make_balance):
        balance = await make_balance(constant(D("1")))
        weights = balance.subscribe_net_weight()

        await balance.stop()

        with pytest.raises(DeviceNotConnected, match="shutting down"):
            async for _ in weights:
                pass
        with pytest.raises(DeviceNotConnected):
            balance.subscribe_net_weight()

    async def test_frames_per_second_polls_only_while_subscribed(self, make_balance):
        # The polling task is private to the CDK's Publisher; whether it runs is the behaviour under test.
        balance = await make_balance(constant(D("1")))
        await asyncio.sleep(0.3)
        assert balance.frames_per_second._update_task is None  # noqa: SLF001

        subscription = balance.frames_per_second.subscribe()
        rate = await subscription.get(lambda value: value > 0, timeout=3.0)
        assert balance.frames_per_second._update_task is not None  # noqa: SLF001
        assert 30 < rate < 70

        subscription.terminate()
        assert balance.frames_per_second._update_task is None  # noqa: SLF001


class TestLoadSequence:
    @staticmethod
    def sequence_config(*loads: float) -> BalanceConfig:
        config = make_config()
        config.load_sequence_g = list(loads)
        return config

    async def test_each_stable_reading_returns_the_next_load(self, make_balance):
        balance = await make_balance(config=self.sequence_config(25.4, 26.8, 28.2))

        readings = [await balance.read_net_stable() for _ in range(3)]

        assert readings == [D("25.4"), D("26.8"), D("28.2")]

    async def test_the_last_load_repeats(self, make_balance):
        balance = await make_balance(config=self.sequence_config(25.4, 26.8))

        readings = [await balance.read_net_stable() for _ in range(4)]

        assert readings == [D("25.4"), D("26.8"), D("26.8"), D("26.8")]

    async def test_a_plain_reading_does_not_advance_the_sequence(self, make_balance):
        balance = await make_balance(config=self.sequence_config(25.4, 26.8))

        await balance.read_net()
        await balance.read_net()

        assert await balance.read_net_stable() == D("25.4")

    async def test_a_failed_stable_reading_does_not_advance_the_sequence(self, make_balance):
        balance = await make_balance(config=self.sequence_config(25.4, 26.8))

        with pytest.raises(Unstable):
            await balance.read_net_stable(timeout=0.0001)

        assert await balance.read_net_stable() == D("25.4")

    async def test_the_sequence_starts_again_when_the_simulation_is_restarted(self, make_balance):
        balance = await make_balance(config=self.sequence_config(25.4, 26.8))
        assert await balance.read_net_stable() == D("25.4")
        assert await balance.read_net_stable() == D("26.8")

        await balance.switch_to_simulation()

        assert await balance.read_net_stable() == D("25.4")

    async def test_an_explicit_scenario_replaces_the_sequence(self, make_balance):
        balance = await make_balance(config=self.sequence_config(25.4, 26.8))

        await balance.switch_to_simulation(constant(D("7")))

        assert [await balance.read_net_stable() for _ in range(2)] == [D("7.0"), D("7.0")]

    async def test_without_a_sequence_the_load_stays_constant(self, make_balance):
        balance = await make_balance()

        first = await wait_for_net(balance, D("25.4"))
        readings = [await balance.read_net_stable() for _ in range(2)]

        assert [first, *readings] == [D("25.4"), D("25.4"), D("25.4")]


class TestReads:
    async def test_read_net_timeouts_come_from_the_configuration(self, make_balance):
        balance = await make_balance(drift(D("0"), D("0.2")))

        with pytest.raises(Unstable, match=re.escape("1.0 s")):
            await balance.read_net_stable()
        with pytest.raises(Unstable, match=re.escape("0.2 s")):
            await balance.read_net_stable(timeout=0.2)

    async def test_read_net_in_key_mode_returns_the_next_reading(self, make_balance):
        config = make_config()
        config.weighing.output_mode = "Key"
        balance = await make_balance(settle(D("0"), D("5"), steps=3, hold=None), config=config)

        value = await balance.read_net_stable()

        assert isinstance(value, decimal.Decimal)

    async def test_model_and_output_mode(self, make_balance):
        balance = await make_balance(constant(D("1")))

        assert balance.model == "USS-DBS51"
        assert balance.output_mode.value == "Continuous"
