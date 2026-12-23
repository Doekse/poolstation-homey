"""Base device shared by the controller and accessories: all follow one pool."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from homey.device import Device

from app.lib.common.localize import translate

if TYPE_CHECKING:
    from pypoolstation import Pool

    from app.lib.common.account import Account
    from app.lib.PoolstationApp import PoolstationApp


class PoolstationDevice(Device):
    """Follows its pool through the app's account.

    Subclasses register their capability listeners, then call
    ``super().on_init()``, and implement ``on_pool_update``.
    """

    # Why the device was last marked unavailable, to log a change and not every poll.
    _unavailable_reason: str | None = None

    async def on_init(self) -> None:
        self._pool_id = self.get_data()["pool_id"]
        # The SDK prefixes a device's lines with its Homey id; this ties it to a pool.
        self.log(f"{type(self).__name__} initialized ({self._label()})")
        await self._account.subscribe(self._pool_id, self)

    async def on_uninit(self) -> None:
        await self._account.unsubscribe(self._pool_id, self)
        self.log(f"{type(self).__name__} uninitialized ({self._label()})")

    async def on_deleted(self) -> None:
        """Sign the account out when this was the last Poolstation device.

        ``on_uninit`` also runs on every app restart, so only a deletion may
        forget the login. The SDK has already dropped this device from its
        driver, but it is excluded explicitly so the check does not depend on it.
        """
        self.log(f"{type(self).__name__} deleted ({self._label()})")
        if not self._other_devices():
            await self._account.sign_out()

    async def _sync_device_info(self, info: dict[str, str]) -> None:
        """Write the read-only "Device information" settings that changed.

        The SDK does not call on_settings for these.
        """
        current = self.get_settings()
        changed = {
            key: value for key, value in info.items() if current.get(key) != value
        }
        if changed:
            await self.set_settings(changed)

    def _other_devices(self) -> list[Device]:
        """Every device of the app's drivers except this one."""
        return [
            device
            for driver in self.homey.drivers.get_drivers().values()
            for device in driver.get_devices()
            if device is not self
        ]

    @property
    def app(self) -> PoolstationApp:
        """The app, typed, for its account."""
        return cast("PoolstationApp", self.homey.app)

    async def on_pool_update(self, pool: Pool) -> None:
        """Called by the account after every successful sync."""
        raise NotImplementedError

    async def on_pool_unavailable(self, message: str) -> None:
        """Called by the account when the pool cannot be read."""
        await self._set_unavailable(message)

    @property
    def _account(self) -> Account:
        return self.app.account

    def _pool(self) -> Pool | None:
        """The synced pool, or None before the first sync."""
        return self._account.get_pool(self._pool_id)

    def _label(self) -> str:
        """What identifies this device in the log, besides its Homey id."""
        return f"pool {self._pool_id}"

    async def _set_unavailable(self, message: str, detail: str = "") -> None:
        # The account repeats this every poll while an outage lasts.
        if message != self._unavailable_reason:
            self._unavailable_reason = message
            suffix = f"; {detail}" if detail else ""
            # The text is translated: it is what the user sees, not the cause
            # (the account logs that).
            self.log(f'Unavailable ({self._label()}), shows "{message}"{suffix}')
        await self.set_unavailable(message)

    async def _mark_available(self) -> None:
        if not self.get_available():
            await self.set_available()
            self.log(f"Available again ({self._label()})")
        self._unavailable_reason = None

    def _t(self, key: str) -> str:
        return translate(self.homey, key)
