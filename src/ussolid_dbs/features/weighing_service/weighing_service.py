"""The published UniteLabs weighing feature, implemented on top of the balance facade."""

import collections.abc
import decimal
import typing

from unitelabs.cdk import Replay, Subscription, sila
from unitelabs.cdk.features.weighing.weighing_service import WeighingServiceBase
from unitelabs.cdk.features.weighing.weighing_service.weighing_service_base import Overloaded, Underloaded, Unstable

from ussolid_dbs import io
from ussolid_dbs.balance import Balance


async def _as_floats(subscription: Subscription[decimal.Decimal]) -> collections.abc.AsyncIterator[float]:
    """
    Yield the values of a subscription as floats, raising the errors the base feature publishes.

    Args:
      subscription: The subscription to drain.

    Yields:
      Every value as a float.

    Raises:
      Overloaded: If the balance reports an overload.
      Underloaded: If the balance reports an underload.
    """

    try:
        async for value in subscription:
            yield float(value)
    except io.Overloaded as error:
        raise Overloaded(str(error)) from error
    except io.Underloaded as error:
        raise Underloaded(str(error)) from error
    finally:
        subscription.terminate()


class WeighingService(WeighingServiceBase):
    """
    Weigh with a balance that sends its display value over a serial line and accepts no commands.

    The feature gives access to the current net weight, continuously and once it is stable, and to the
    tare weight, and offers commands for zeroing and taring. Because the balance accepts no commands,
    zero and tare are emulated by this server: the net weight is the value shown on the display,
    converted to gram, minus the zero offset and the tare weight stored by the server. TARE or ZERO
    pressed on the balance panel change the display value directly and are invisible here. The balance
    has no stability flag; a weight is stable when consecutive readings agree within one display digit
    over at least half a second. All weights are in gram.
    """

    def __init__(self, balance: Balance) -> None:
        super().__init__()
        self._balance = balance

    @typing.override
    async def subscribe_weight(self) -> sila.Stream[float]:
        """
        Subscribe to the current net weight in gram, accessed immediately.

        A value is sent for every reading of the balance, about ten times per second in continuous
        output mode and once per press of the UNIT key in key output mode. The subscription ends with
        an error when the balance leaves its weighing range, leaves the weighing mode, falls silent or
        gets disconnected; subscribe again once the cause is resolved.

        Raises:
          Overloaded: The balance is in the overload range. Remove weight from the pan until the balance
            shows a value again; loads above its capacity can damage the load cell.
          Underloaded: The balance is in the underload range. Make sure the weighing pan is in place and
            nothing pulls on it, then press TARE on the balance.
          NotInWeighingMode: The balance is in counting or percent mode. Press the UNIT key on the
            balance until a mass unit such as g or kg is displayed.
          UnsupportedUnit: The balance displays a mass unit this server cannot convert to gram. Press the
            UNIT key on the balance until g or kg is displayed.
          DeviceNotConnected: The connection to the balance is not open. Check that the balance is
            switched on and plugged in; the server reconnects automatically.
          NoReading: The balance has stopped sending readings. It is switched off, unplugged on the
            balance side, in a menu, or set to key output (menu C5-2) while the server expects
            continuous output.
        """

        return _as_floats(self._balance.subscribe_net_weight())

    @typing.override
    async def subscribe_tare_weight(self) -> sila.Stream[float]:
        """
        Subscribe to the stored tare weight in gram.

        The current value is sent immediately, then every change made with Tare, TareStable,
        SetTareWeight, ClearTareWeight, Zero or ZeroStable.
        """

        return _as_floats(self._balance.tare_weight.subscribe(replay=Replay.CURRENT))

    @typing.override
    async def get_stable_weight(self) -> float:
        """
        Get the stable net weight in gram.

        Waits until consecutive readings agree within one display digit over at least half a second,
        for at most the configured stable timeout.

        Returns:
          Weight: The stable net weight in gram.

        Raises:
          Unstable: The weight did not become stable within the configured time. Protect the balance
            from draughts and vibrations, wait for the load to settle, and try again.
          Overloaded: The balance is in the overload range. Remove weight from the pan until the balance
            shows a value again; loads above its capacity can damage the load cell.
          Underloaded: The balance is in the underload range. Make sure the weighing pan is in place and
            nothing pulls on it, then press TARE on the balance.
          NotInWeighingMode: The balance is in counting or percent mode. Press the UNIT key on the
            balance until a mass unit such as g or kg is displayed.
          UnsupportedUnit: The balance displays a mass unit this server cannot convert to gram. Press the
            UNIT key on the balance until g or kg is displayed.
          DeviceNotConnected: The connection to the balance is not open. Check that the balance is
            switched on and plugged in; the server reconnects automatically.
          NoReading: No reading arrived from the balance within the allowed time. The balance is switched
            off, unplugged on the balance side, in a menu, or set to key output (menu C5-2) while the
            server expects continuous output.
        """

        try:
            return float(await self._balance.read_net_stable())
        except io.Unstable as error:
            raise Unstable(str(error)) from error
        except io.Overloaded as error:
            raise Overloaded(str(error)) from error
        except io.Underloaded as error:
            raise Underloaded(str(error)) from error

    @typing.override
    async def tare(self) -> float:
        """
        Tare with the current net weight, executed immediately (Not stable).

        The next reading of the balance above the zero offset becomes the stored tare weight, so the
        net weight is zero from now on. The display of the balance does not change.

        Returns:
          TareWeight: The stored tare weight in gram.

        Raises:
          Overloaded: The balance is in the overload range. Remove weight from the pan until the balance
            shows a value again; loads above its capacity can damage the load cell.
          Underloaded: The balance is in the underload range. Make sure the weighing pan is in place and
            nothing pulls on it, then press TARE on the balance.
          NotInWeighingMode: The balance is in counting or percent mode. Press the UNIT key on the
            balance until a mass unit such as g or kg is displayed.
          UnsupportedUnit: The balance displays a mass unit this server cannot convert to gram. Press the
            UNIT key on the balance until g or kg is displayed.
          DeviceNotConnected: The connection to the balance is not open. Check that the balance is
            switched on and plugged in; the server reconnects automatically.
          NoReading: No reading arrived from the balance within the allowed time. The balance is switched
            off, unplugged on the balance side, in a menu, or set to key output (menu C5-2) while the
            server expects continuous output.
        """

        try:
            return float(await self._balance.tare(stable=False))
        except io.Overloaded as error:
            raise Overloaded(str(error)) from error
        except io.Underloaded as error:
            raise Underloaded(str(error)) from error

    @typing.override
    async def tare_stable(self) -> float:
        """
        Tare with the stable net weight.

        Waits for a stable reading, then stores its value above the zero offset as the tare weight, so
        the net weight is zero from now on. The display of the balance does not change.

        Returns:
          TareWeight: The stored tare weight in gram.

        Raises:
          Unstable: The weight did not become stable within the configured time. Protect the balance
            from draughts and vibrations, wait for the load to settle, and try again.
          Overloaded: The balance is in the overload range. Remove weight from the pan until the balance
            shows a value again; loads above its capacity can damage the load cell.
          Underloaded: The balance is in the underload range. Make sure the weighing pan is in place and
            nothing pulls on it, then press TARE on the balance.
          NotInWeighingMode: The balance is in counting or percent mode. Press the UNIT key on the
            balance until a mass unit such as g or kg is displayed.
          UnsupportedUnit: The balance displays a mass unit this server cannot convert to gram. Press the
            UNIT key on the balance until g or kg is displayed.
          DeviceNotConnected: The connection to the balance is not open. Check that the balance is
            switched on and plugged in; the server reconnects automatically.
          NoReading: No reading arrived from the balance within the allowed time. The balance is switched
            off, unplugged on the balance side, in a menu, or set to key output (menu C5-2) while the
            server expects continuous output.
        """

        try:
            return float(await self._balance.tare(stable=True))
        except io.Unstable as error:
            raise Unstable(str(error)) from error
        except io.Overloaded as error:
            raise Overloaded(str(error)) from error
        except io.Underloaded as error:
            raise Underloaded(str(error)) from error

    @typing.override
    def set_tare_weight(self, tare_weight: typing.Annotated[float, sila.constraints.MinimalInclusive(0.0)]) -> None:
        """
        Set a new, custom tare weight in gram.

        The value replaces the stored tare weight; the net weight is the displayed value minus the zero
        offset minus this value from now on.

        Args:
          TareWeight: The tare weight to be stored in gram.
        """

        self._balance.set_tare(decimal.Decimal(str(tare_weight)))

    @typing.override
    def clear_tare_weight(self) -> None:
        """Clear the currently stored tare weight, so the net weight is the displayed value minus the zero offset."""

        self._balance.clear_tare()

    @typing.override
    async def zero(self) -> None:
        """
        Zero the balance immediately.

        The next reading of the balance becomes the zero offset and the tare weight is cleared, so the
        net weight is zero from now on. The display of the balance does not change.

        Raises:
          Overloaded: The balance is in the overload range. Remove weight from the pan until the balance
            shows a value again; loads above its capacity can damage the load cell.
          Underloaded: The balance is in the underload range. Make sure the weighing pan is in place and
            nothing pulls on it, then press TARE on the balance.
          NotInWeighingMode: The balance is in counting or percent mode. Press the UNIT key on the
            balance until a mass unit such as g or kg is displayed.
          UnsupportedUnit: The balance displays a mass unit this server cannot convert to gram. Press the
            UNIT key on the balance until g or kg is displayed.
          DeviceNotConnected: The connection to the balance is not open. Check that the balance is
            switched on and plugged in; the server reconnects automatically.
          NoReading: No reading arrived from the balance within the allowed time. The balance is switched
            off, unplugged on the balance side, in a menu, or set to key output (menu C5-2) while the
            server expects continuous output.
        """

        try:
            await self._balance.zero(stable=False)
        except io.Overloaded as error:
            raise Overloaded(str(error)) from error
        except io.Underloaded as error:
            raise Underloaded(str(error)) from error

    @typing.override
    async def zero_stable(self) -> None:
        """
        Zero the balance with a stable measurement.

        Waits for a stable reading, takes it as the zero offset and clears the tare weight, so the net
        weight is zero from now on. The display of the balance does not change.

        Raises:
          Unstable: The weight did not become stable within the configured time. Protect the balance
            from draughts and vibrations, wait for the load to settle, and try again.
          Overloaded: The balance is in the overload range. Remove weight from the pan until the balance
            shows a value again; loads above its capacity can damage the load cell.
          Underloaded: The balance is in the underload range. Make sure the weighing pan is in place and
            nothing pulls on it, then press TARE on the balance.
          NotInWeighingMode: The balance is in counting or percent mode. Press the UNIT key on the
            balance until a mass unit such as g or kg is displayed.
          UnsupportedUnit: The balance displays a mass unit this server cannot convert to gram. Press the
            UNIT key on the balance until g or kg is displayed.
          DeviceNotConnected: The connection to the balance is not open. Check that the balance is
            switched on and plugged in; the server reconnects automatically.
          NoReading: No reading arrived from the balance within the allowed time. The balance is switched
            off, unplugged on the balance side, in a menu, or set to key output (menu C5-2) while the
            server expects continuous output.
        """

        try:
            await self._balance.zero(stable=True)
        except io.Unstable as error:
            raise Unstable(str(error)) from error
        except io.Overloaded as error:
            raise Overloaded(str(error)) from error
        except io.Underloaded as error:
            raise Underloaded(str(error)) from error
