"""Pairs one Homey device per relay (accessory) of a Poolstation pool."""

from __future__ import annotations

from typing import Any

from app.lib.PoolstationDriver import PoolstationDriver


class PoolstationAccessoryDriver(PoolstationDriver):
    """Lists every relay of every pool on the account as an accessory."""

    async def list_devices(self) -> list[dict[str, Any]]:
        pools = await self._account.discover_pools()
        entries = [
            {
                "name": relay.name or f"{pool.alias or pool.id} {relay.id}",
                "data": {"pool_id": pool.id, "relay_id": relay.id},
            }
            for pool in pools
            for relay in pool.relays
        ]
        self.log(f"Account has {len(pools)} pool(s) with {len(entries)} relay(s)")
        return entries
