"""Pairs one Homey controller device per Poolstation pool."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.lib.common.capabilities import digital_input_titles, supported_capabilities
from app.lib.PoolstationDriver import PoolstationDriver

if TYPE_CHECKING:
    from pypoolstation import Pool


class PoolstationControllerDriver(PoolstationDriver):
    """Lists the pools of the account.

    Homey hides the ones that are paired already, by their device data.

    Equipment added to a pool later needs no new pairing: the device picks up
    its capabilities on the next sync.
    """

    async def list_devices(self) -> list[dict[str, Any]]:
        pools = await self._account.discover_pools()
        self.log(f"Account has {len(pools)} pool(s)")
        return [self._device_entry(pool) for pool in pools]

    def _device_entry(self, pool: Pool) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": pool.alias or str(pool.id),
            # The pool id is kept as the API returned it: pypoolstation sends
            # it back as-is when writing a setpoint.
            "data": {"pool_id": pool.id},
            "capabilities": supported_capabilities(pool),
        }
        titles = {
            capability_id: title
            for capability_id, title in digital_input_titles(pool).items()
            if capability_id in entry["capabilities"]
        }
        if titles:
            entry["capabilitiesOptions"] = {
                capability_id: {"title": title}
                for capability_id, title in titles.items()
            }
        return entry
