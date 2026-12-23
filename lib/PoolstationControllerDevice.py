"""A Poolstation controller: its measurements, setpoints, problems and inputs."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import TYPE_CHECKING, Any

from app.lib.common.capabilities import (
    DIGITAL_INPUT_PREFIX,
    PROBLEM_CAPABILITIES,
    TARGET_SETTERS,
    alarm_card_id,
    capability_values,
    digital_input_titles,
    supported_capabilities,
)
from app.lib.common.logs import describe_error
from app.lib.PoolstationDevice import PoolstationDevice

if TYPE_CHECKING:
    from pypoolstation import Pool


# Device trigger card fired when a digital input turns on or off.
DIGITAL_INPUT_TRIGGERS: Mapping[bool, str] = {
    True: "digital_input_true",
    False: "digital_input_false",
}


class PoolstationControllerDevice(PoolstationDevice):
    """Mirrors a pool's controller; values come from the app's account."""

    _reported = False

    async def on_init(self) -> None:
        # Registered even for a setpoint the pool does not report yet: the
        # capability may be added by a later sync.
        for capability_id in TARGET_SETTERS:
            self.register_capability_listener(
                capability_id, partial(self._on_target, capability_id)
            )
        await super().on_init()

    async def on_pool_update(self, pool: Pool) -> None:
        await self._add_missing_capabilities(pool)
        await self._apply_input_titles(pool)
        for capability_id, value in capability_values(pool).items():
            await self._set_value(capability_id, value)
        self._log_report(pool)
        await self._mark_available()
        await self._sync_device_info(self._device_info(pool))

    def _device_info(self, pool: Pool) -> dict[str, str]:
        return {
            "pool_id": str(pool.id),
            "pool_name": pool.alias or "-",
            "uv_installed": self._t(
                "settings.yes" if pool.uv_available is True else "settings.no"
            ),
            "relay_count": str(len(pool.relays)),
        }

    async def set_target(self, capability_id: str, value: float) -> None:
        """Flow action: write a setpoint as if its slider moved."""
        await self.trigger_capability_listener(capability_id, value)

    def is_capability_on(self, capability_id: str | None) -> bool:
        """Flow conditions ``uv_lamp_is``, ``alarm_problem_*`` and ``digital_input_is``.

        False for a capability this pool does not have.
        """
        if not capability_id or not self.has_capability(capability_id):
            return False
        return self.get_capability_value(capability_id) is True

    def autocomplete_digital_inputs(self, query: str) -> list[dict[str, str]]:
        """The digital inputs whose name contains ``query``, for Flow cards."""
        query_lower = query.lower()
        results: list[dict[str, str]] = []
        for capability_id in self.get_capabilities():
            if not capability_id.startswith(DIGITAL_INPUT_PREFIX):
                continue
            name = self._input_title(capability_id)
            if query_lower in name.lower():
                results.append({"id": capability_id, "name": name})
        return results

    async def _add_missing_capabilities(self, pool: Pool) -> None:
        # Only adds what the pool reports: Poolstation sometimes leaves a value
        # out of one response, and removing a capability would also drop its
        # Insights history.
        for capability_id in supported_capabilities(pool):
            if not self.has_capability(capability_id):
                self.log(f"Adding capability {capability_id} ({self._label()})")
                await self.add_capability(capability_id)

    def _log_report(self, pool: Pool) -> None:
        """Once per start: what the pool reports, for "my tile is missing" reports."""
        if self._reported:
            return
        self._reported = True
        capabilities = self.get_capabilities()
        empty = [c for c in capabilities if self.get_capability_value(c) is None]
        self.log(
            f"First sync of {self._label()}: capabilities {', '.join(capabilities)}"
            f"; without a value: {', '.join(empty) or 'none'}"
        )

    async def _apply_input_titles(self, pool: Pool) -> None:
        for capability_id, title in digital_input_titles(pool).items():
            if not self.has_capability(capability_id):
                continue
            current = self.get_capability_options(capability_id).get("title")
            if current != title:
                await self.set_capability_options(capability_id, {"title": title})

    async def _set_value(self, capability_id: str, value: Any) -> None:
        """Write a value; a changed digital input or problem fires its trigger.

        Homey fires ``<capability>_changed`` / ``_true`` / ``_false`` app cards
        by itself (homey-core Device.mjs), which covers ``measure_*_changed``,
        ``target_*_changed`` and ``uv_lamp_true/false``. A sub-capability such as
        ``digital_input.1`` would fire ``digital_input.1_true``, an id compose
        cannot declare, so these and the ``alarm_problem_*`` triggers are fired
        here (the io.esphome pattern).
        """
        previous = self.get_capability_value(capability_id)
        await self.set_capability_value(capability_id, value)
        # The first value is not a change.
        if previous is None or previous == value:
            return
        if capability_id.startswith(DIGITAL_INPUT_PREFIX):
            card_id = DIGITAL_INPUT_TRIGGERS[value]
            tokens = {"name": self._input_title(capability_id)}
        elif capability_id in PROBLEM_CAPABILITIES:
            card_id = alarm_card_id(capability_id, value)
            tokens = {}
        else:
            return
        card = self.homey.flow.get_device_trigger_card(card_id)
        await card.trigger(self, tokens)

    def _input_title(self, capability_id: str) -> str:
        """The name the user gave the input, else its capability id."""
        return self.get_capability_options(capability_id).get("title") or capability_id

    async def _on_target(self, capability_id: str, value: float, **_opts: Any) -> None:
        pool = self._pool()
        if pool is None:
            raise ValueError(self._t("errors.not_ready"))
        try:
            await TARGET_SETTERS[capability_id](pool, value)
        except Exception as err:
            # pypoolstation has already rolled back its local value.
            self.error(
                f"Setting {capability_id} to {value} failed: {describe_error(err)}"
            )
            raise ValueError(self._t("errors.set_failed")) from err
        self.log(f"Set {capability_id} to {value} ({self._label()})")
