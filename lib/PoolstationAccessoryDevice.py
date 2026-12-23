"""An accessory of a Poolstation pool, switched with onoff.

The API calls these relays and does not say what is attached to one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.lib.common.logs import describe_error
from app.lib.PoolstationDevice import PoolstationDevice

if TYPE_CHECKING:
    from pypoolstation import Pool, Relay


class PoolstationAccessoryDevice(PoolstationDevice):
    """Follows its pool's state; toggling writes the relay."""

    async def on_init(self) -> None:
        self._relay_id = self.get_data()["relay_id"]
        self.register_capability_listener("onoff", self._on_onoff)
        await super().on_init()

    async def on_pool_update(self, pool: Pool) -> None:
        relay = self._find_relay(pool)
        if relay is None:
            # Name what the pool does report, to tell a removed relay from a bad id.
            ids = ", ".join(str(r.id) for r in pool.relays) or "none"
            await self._set_unavailable(
                self._t("errors.accessory_missing"),
                detail=f"pool reports relays: {ids}",
            )
            return
        await self.set_capability_value("onoff", bool(relay.active))
        await self._mark_available()
        await self._sync_device_info(self._device_info(pool, relay))

    def _device_info(self, pool: Pool, relay: Relay) -> dict[str, str]:
        return {
            "pool_id": str(pool.id),
            "pool_name": pool.alias or "-",
            "relay_id": str(self._relay_id),
            "relay_name": relay.name or "-",
        }

    def _label(self) -> str:
        return f"pool {self._pool_id}, relay {self._relay_id}"

    def _find_relay(self, pool: Pool | None) -> Relay | None:
        if pool is None:
            return None
        for relay in pool.relays:
            # Compared as text: the id round-trips through device data.
            if str(relay.id) == str(self._relay_id):
                return relay
        return None

    async def _on_onoff(self, value: bool, **_opts: Any) -> None:
        relay = self._find_relay(self._pool())
        if relay is None:
            raise ValueError(self._t("errors.not_ready"))
        try:
            await relay.set_active(bool(value))
        except Exception as err:
            # pypoolstation has already rolled back relay.active.
            self.error(
                f"Switching {'on' if value else 'off'} failed"
                f" ({self._label()}): {describe_error(err)}"
            )
            raise ValueError(self._t("errors.set_failed")) from err
        self.log(f"Switched {'on' if value else 'off'} ({self._label()})")
