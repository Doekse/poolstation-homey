"""Controller and accessory devices driven by account updates."""

from __future__ import annotations

import asyncio
import copy
from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import make_homey, synced_pool

from app.lib.common.capabilities import TARGET_SETTERS, supported_capabilities
from app.lib.PoolstationAccessoryDevice import PoolstationAccessoryDevice
from app.lib.PoolstationAccessoryDriver import PoolstationAccessoryDriver
from app.lib.PoolstationControllerDevice import PoolstationControllerDevice
from app.lib.PoolstationControllerDriver import PoolstationControllerDriver


def run(coro):
    return asyncio.run(coro)


def attach(device, data, pool=None):
    homey = make_homey()
    account = MagicMock()
    account.subscribe = AsyncMock()
    account.unsubscribe = AsyncMock()
    account.get_pool = MagicMock(return_value=pool)
    homey.app.account = account
    homey.flow.get_device_trigger_card.return_value.trigger = AsyncMock()
    device.homey = homey
    device._data = data
    run(device.on_init())
    return homey


def _pool_device(pool, pool_id=42):
    device = PoolstationControllerDevice()
    homey = attach(device, {"pool_id": pool_id}, pool)
    return device, homey


def test_pool_device_gets_every_capability_the_pool_reports(pool_info):
    pool = synced_pool(pool_info)
    device, homey = _pool_device(pool)
    homey.app.account.subscribe.assert_awaited_once_with(42, device)

    run(device.on_pool_update(pool))

    assert device.get_capabilities() == tuple(supported_capabilities(pool))
    assert device.get_capability_value("measure_temperature") == 27.4
    assert device.get_capability_value("measure_ph") == 7.25
    assert device.get_capability_value("target_ph") == 7.2
    assert device.get_capability_value("uv_lamp") is True
    assert not device.has_capability("digital_input.3")


def test_pool_device_input_titles_and_no_first_trigger(pool_info):
    pool = synced_pool(pool_info)
    device, homey = _pool_device(pool)
    run(device.on_pool_update(pool))

    assert device.get_capability_options("digital_input.1") == {"title": "Cover"}
    # First value is not a change: no trigger yet.
    homey.flow.get_device_trigger_card.return_value.trigger.assert_not_called()


def test_pool_device_triggers_on_digital_input_change(pool_info):
    pool = synced_pool(pool_info)
    device, homey = _pool_device(pool)
    run(device.on_pool_update(pool))

    info = copy.deepcopy(pool_info)
    info["vars"]["d2"] = "1"
    run(device.on_pool_update(synced_pool(info)))

    homey.flow.get_device_trigger_card.assert_called_with("digital_input_true")
    homey.flow.get_device_trigger_card.return_value.trigger.assert_awaited_once_with(
        device, {"name": "digital_input.2"}
    )


def test_a_problem_raises_its_own_alarm(pool_info):
    info = copy.deepcopy(pool_info)
    info["vars"]["ac"] = "0"
    pool = synced_pool(info)
    device, _ = _pool_device(pool)
    run(device.on_pool_update(pool))
    assert device.get_capability_value("alarm_problem.waterflow") is True


def test_pool_device_triggers_when_a_problem_starts_and_ends(pool_info):
    pool = synced_pool(pool_info)
    device, homey = _pool_device(pool)
    run(device.on_pool_update(pool))
    cards = homey.flow.get_device_trigger_card
    # The first sync is not a change.
    cards.return_value.trigger.assert_not_called()

    info = copy.deepcopy(pool_info)
    info["vars"]["ac"] = "0"
    run(device.on_pool_update(synced_pool(info)))
    cards.assert_called_with("alarm_problem_waterflow_true")
    cards.return_value.trigger.assert_awaited_once_with(device, {})

    # Still the same problem on the next sync: no second trigger.
    run(device.on_pool_update(synced_pool(info)))
    assert cards.return_value.trigger.await_count == 1

    run(device.on_pool_update(pool))
    cards.assert_called_with("alarm_problem_waterflow_false")
    assert cards.return_value.trigger.await_count == 2


def test_pool_device_keeps_capabilities_when_a_value_goes_missing(pool_info):
    pool = synced_pool(pool_info)
    device, _ = _pool_device(pool)
    run(device.on_pool_update(pool))

    info = copy.deepcopy(pool_info)
    del info["vars"]["mh"]
    run(device.on_pool_update(synced_pool(info)))

    assert device.has_capability("measure_chlorine")


def test_pool_device_adds_capabilities_of_equipment_added_later(pool_info):
    info = copy.deepcopy(pool_info)
    del info["vars"]["lu"]
    first = synced_pool(info)
    device, _ = _pool_device(first)
    run(device.on_pool_update(first))
    assert not device.has_capability("uv_lamp")

    run(device.on_pool_update(synced_pool(pool_info)))
    assert device.has_capability("uv_lamp")


def test_pool_device_unavailable_and_back(pool_info):
    pool = synced_pool(pool_info)
    device, _ = _pool_device(pool)
    run(device.on_pool_unavailable("t:errors.cannot_connect"))
    assert not device.get_available()
    run(device.on_pool_update(pool))
    assert device.get_available()


def test_pool_device_registers_every_setpoint(pool_info):
    device, _ = _pool_device(synced_pool(pool_info))
    assert set(device._listeners) == set(TARGET_SETTERS)


def test_target_listener_writes_and_translates_errors(pool_info):
    pool = synced_pool(pool_info)
    pool.set_target_ph = AsyncMock()
    device, _ = _pool_device(pool)
    run(device.on_pool_update(pool))

    run(device.trigger_capability_listener("target_ph", 7.3))
    pool.set_target_ph.assert_awaited_once_with(7.3)

    pool.set_target_ph = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(ValueError, match="t:errors.set_failed"):
        run(device.trigger_capability_listener("target_ph", 7.3))


def test_target_listener_before_first_sync():
    device, _ = _pool_device(None)
    with pytest.raises(ValueError, match="t:errors.not_ready"):
        run(device.trigger_capability_listener("target_ph", 7.3))


def test_flow_card_methods(pool_info):
    pool = synced_pool(pool_info)
    device, _ = _pool_device(pool)
    run(device.on_pool_update(pool))

    assert device.is_capability_on("uv_lamp") is pool.uv_on
    assert device.is_capability_on("digital_input.1") is pool.binary_input_1
    assert device.is_capability_on("digital_input.9") is False
    assert device.is_capability_on(None) is False
    assert device.is_capability_on("alarm_problem.waterflow") is False
    assert device.is_capability_on("alarm_problem.nope") is False
    assert device.autocomplete_digital_inputs("cov") == [
        {"id": "digital_input.1", "name": "Cover"}
    ]


def test_set_target_writes_and_updates_the_tile(pool_info):
    pool = synced_pool(pool_info)
    pool.set_target_orp = AsyncMock()
    device, _ = _pool_device(pool)
    run(device.on_pool_update(pool))

    run(device.set_target("target_orp", 700.4))

    pool.set_target_orp.assert_awaited_once_with(700)
    assert device.get_capability_value("target_orp") == 700.4


def _accessory_device(pool, relay_id=11):
    device = PoolstationAccessoryDevice()
    device._capabilities = ["onoff"]
    attach(device, {"pool_id": 42, "relay_id": relay_id}, pool)
    return device


def test_accessory_follows_pool(pool_info):
    pool = synced_pool(pool_info)
    device = _accessory_device(pool)
    run(device.on_pool_update(pool))
    assert device.get_capability_value("onoff") is True


def test_accessory_missing_goes_unavailable(pool_info):
    pool = synced_pool(pool_info)
    device = _accessory_device(pool, relay_id=99)
    run(device.on_pool_update(pool))
    assert not device.get_available()
    assert device._unavailable_message == "t:errors.accessory_missing"


def test_accessory_toggle_and_rollback(pool_info):
    pool = synced_pool(pool_info)
    pool.post = AsyncMock(return_value={})
    device = _accessory_device(pool, relay_id=12)

    run(device.trigger_capability_listener("onoff", True))
    relay = next(r for r in pool.relays if r.id == 12)
    assert relay.active is True

    pool.post = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(ValueError, match="t:errors.set_failed"):
        run(device.trigger_capability_listener("onoff", False))
    assert relay.active is True  # pypoolstation rolled back


def _driver(cls, pools):
    driver = cls()
    driver.homey = make_homey()
    driver.homey.app.account.discover_pools = AsyncMock(return_value=pools)
    return driver


def test_pool_driver_lists_one_device_per_pool(pool_info):
    pool = synced_pool(pool_info)
    devices = run(_driver(PoolstationControllerDriver, [pool]).list_devices())
    assert len(devices) == 1
    device = devices[0]
    assert device["name"] == "Test pool"
    assert device["data"] == {"pool_id": 42}
    assert device["capabilities"] == supported_capabilities(pool)
    assert device["capabilitiesOptions"] == {"digital_input.1": {"title": "Cover"}}


def test_accessory_driver_lists_relays(pool_info):
    pool = synced_pool(pool_info)
    devices = run(_driver(PoolstationAccessoryDriver, [pool]).list_devices())
    assert devices == [
        {"name": "Pump", "data": {"pool_id": 42, "relay_id": 11}},
        {"name": "Lights", "data": {"pool_id": 42, "relay_id": 12}},
    ]


def _delete(device, homey, others):
    """Delete ``device`` while ``others`` stay paired, in one or more drivers."""
    homey.app.account.sign_out = AsyncMock()
    driver = MagicMock()
    driver.get_devices.return_value = (device, *others)
    homey.drivers.get_drivers.return_value = {"controller": driver}
    run(device.on_deleted())
    return homey.app.account.sign_out


def test_deleting_the_last_device_signs_out(pool_info):
    device, homey = _pool_device(synced_pool(pool_info))
    _delete(device, homey, []).assert_awaited_once()


def test_deleting_a_device_keeps_the_login_while_others_remain(pool_info):
    device, homey = _pool_device(synced_pool(pool_info))
    _delete(device, homey, [MagicMock()]).assert_not_awaited()


def test_uninit_alone_keeps_the_login(pool_info):
    # An app restart uninitializes every device; that must not log out.
    device, homey = _pool_device(synced_pool(pool_info))
    homey.app.account.sign_out = AsyncMock()
    run(device.on_uninit())
    homey.app.account.sign_out.assert_not_awaited()


def test_controller_shows_device_information(pool_info):
    pool = synced_pool(pool_info)
    device, _ = _pool_device(pool)

    run(device.on_pool_update(pool))

    assert device.get_settings() == {
        "pool_id": "42",
        "pool_name": "Test pool",
        "uv_installed": "t:settings.yes",
        "relay_count": "2",
    }


def test_accessory_shows_device_information(pool_info):
    pool = synced_pool(pool_info)
    device = PoolstationAccessoryDevice()
    device._capabilities = ["onoff"]
    attach(device, {"pool_id": 42, "relay_id": 12}, pool)

    run(device.on_pool_update(pool))

    assert device.get_settings() == {
        "pool_id": "42",
        "pool_name": "Test pool",
        "relay_id": "12",
        "relay_name": "Lights",
    }


def test_device_information_is_only_written_when_it_changes(pool_info):
    pool = synced_pool(pool_info)
    device, _ = _pool_device(pool)
    device.set_settings = AsyncMock(wraps=device.set_settings)

    run(device.on_pool_update(pool))
    run(device.on_pool_update(pool))

    device.set_settings.assert_awaited_once()
