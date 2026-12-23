"""Flow cards registered by the app hand the work to the device."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from conftest import make_homey

from app.lib.common.capabilities import PROBLEM_CAPABILITIES, TARGET_SETTERS
from app.lib.PoolstationApp import PoolstationApp


def run(coro):
    return asyncio.run(coro)


def registered_app():
    app = PoolstationApp()
    app.homey = make_homey()
    run(app.on_init())
    return app, app.homey.flow


def run_listener(card):
    return card.register_run_listener.call_args.args[0]


def test_action_cards_set_the_target():
    _, flow = registered_app()
    assert {c.args[0] for c in flow.get_action_card.call_args_list} == {
        f"set_{capability_id}" for capability_id in TARGET_SETTERS
    }
    device = MagicMock()
    device.set_target = AsyncMock()

    listener = run_listener(flow.get_action_card.return_value)
    run(listener({"device": device, "target_production": 55}))

    # The card registered last is set_target_production.
    device.set_target.assert_awaited_once_with("target_production", 55)


def test_digital_input_condition_and_autocomplete():
    _, flow = registered_app()
    card = flow.get_condition_card.return_value
    chained = card.register_argument_autocomplete_listener.return_value
    device = MagicMock()
    device.is_capability_on.return_value = True
    device.autocomplete_digital_inputs.return_value = [{"id": "x", "name": "y"}]

    condition = chained.register_run_listener.call_args.args[0]
    assert run(condition({"device": device, "name": {"id": "digital_input.2"}}))
    device.is_capability_on.assert_called_once_with("digital_input.2")

    name, autocomplete = card.register_argument_autocomplete_listener.call_args.args
    assert name == "name"
    assert run(autocomplete("co", device=device)) == [{"id": "x", "name": "y"}]
    device.autocomplete_digital_inputs.assert_called_once_with("co")


def test_condition_cards_cover_the_lamp_the_inputs_and_every_problem():
    _, flow = registered_app()
    assert {c.args[0] for c in flow.get_condition_card.call_args_list} == {
        "uv_lamp_is",
        "digital_input_is",
        *(c.replace(".", "_") for c in PROBLEM_CAPABILITIES),
    }


def test_problem_conditions_ask_the_device_about_their_own_alarm():
    _, flow = registered_app()
    card = flow.get_condition_card.return_value
    device = MagicMock()
    device.is_capability_on.return_value = True
    listeners = [c.args[0] for c in card.register_run_listener.call_args_list]
    # uv_lamp_is, then one per problem in PROBLEM_CAPABILITIES order.
    assert len(listeners) == 1 + len(PROBLEM_CAPABILITIES)
    for capability_id, listener in zip(
        PROBLEM_CAPABILITIES, listeners[1:], strict=True
    ):
        assert run(listener({"device": device})) is True
        device.is_capability_on.assert_called_with(capability_id)


def test_uninit_cleans_up_the_account():
    app, _ = registered_app()
    app.account.cleanup = AsyncMock()
    run(app.on_uninit())
    app.account.cleanup.assert_awaited_once()
