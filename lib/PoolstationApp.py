"""App entry logic for Poolstation.

Keeps ``app.py`` as a thin Homey shim so the app's logic lives under ``lib/``.
The app owns what controllers and accessories share: the account and
the Flow cards. Every card hands ``args["device"]`` the work; the device decides what
it does.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homey.app import App

from app.lib.common.account import POLL_INTERVAL, Account
from app.lib.common.capabilities import (
    PROBLEM_CAPABILITIES,
    TARGET_SETTERS,
    alarm_card_id,
)
from app.lib.common.logs import app_banner


class PoolstationApp(App):
    """Holds the account and registers the Flow cards."""

    account: Account

    async def on_init(self) -> None:
        self.log(app_banner(self.homey, POLL_INTERVAL))
        self.account = Account(self)
        self._register_condition_cards()
        self._register_action_cards()
        self.log("Poolstation app has been initialized")

    async def on_uninit(self) -> None:
        await self.account.cleanup()
        self.log("Poolstation app has been destroyed")

    def _register_condition_cards(self) -> None:
        flow = self.homey.flow

        async def uv_lamp_is(args: Mapping[str, Any], **_state: Any) -> bool:
            return args["device"].is_capability_on("uv_lamp")

        async def digital_input_is(args: Mapping[str, Any], **_state: Any) -> bool:
            selected = args.get("name") or {}
            return args["device"].is_capability_on(selected.get("id"))

        async def autocomplete_inputs(query: str, **args: Any) -> list[dict[str, str]]:
            return args["device"].autocomplete_digital_inputs(query)

        flow.get_condition_card("uv_lamp_is").register_run_listener(uv_lamp_is)
        # One condition per problem: alarm_problem_waterflow, ...
        for capability_id in PROBLEM_CAPABILITIES:
            flow.get_condition_card(alarm_card_id(capability_id)).register_run_listener(
                self._alarm_listener(capability_id)
            )
        flow.get_condition_card(
            "digital_input_is"
        ).register_argument_autocomplete_listener(
            "name", autocomplete_inputs
        ).register_run_listener(digital_input_is)

    @staticmethod
    def _alarm_listener(capability_id: str):
        async def run(args: Mapping[str, Any], **_state: Any) -> bool:
            return args["device"].is_capability_on(capability_id)

        return run

    def _register_action_cards(self) -> None:
        # One card per setpoint: set_target_ph, set_target_orp, ...
        for capability_id in TARGET_SETTERS:
            self.homey.flow.get_action_card(
                f"set_{capability_id}"
            ).register_run_listener(self._set_target_listener(capability_id))

    @staticmethod
    def _set_target_listener(capability_id: str):
        async def run(args: Mapping[str, Any], **_state: Any) -> None:
            await args["device"].set_target(capability_id, args[capability_id])

        return run
