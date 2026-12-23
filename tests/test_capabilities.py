"""Which capabilities a pool has, and their values."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock

from conftest import synced_pool

from app.lib.common.capabilities import (
    POOL_CAPABILITIES,
    TARGET_SETTERS,
    capability_values,
    digital_input_titles,
    supported_capabilities,
)

COMPOSE = (
    Path(__file__).parent.parent / "drivers" / "controller" / "driver.compose.json"
)


def test_full_pool_capabilities(pool_info):
    pool = synced_pool(pool_info)
    assert supported_capabilities(pool) == [
        "measure_temperature",
        "measure_ph",
        "target_ph",
        "measure_orp",
        "target_orp",
        "measure_chlorine",
        "target_chlorine",
        "measure_salt",
        "measure_electrolysis",
        "target_production",
        "uv_lamp",
        "measure_uv_hours",
        "meter_uv_hours",
        "alarm_problem.waterflow",
        "alarm_problem.uv_ballast",
        "alarm_problem.uv_fuse",
        "digital_input.1",
        "digital_input.2",
    ]


def test_compose_lists_the_capabilities_in_the_same_order():
    compose = json.loads(COMPOSE.read_text(encoding="utf-8"))
    assert compose["capabilities"] == [c.capability_id for c in POOL_CAPABILITIES]


def test_capability_ids_are_unique():
    ids = [c.capability_id for c in POOL_CAPABILITIES]
    assert len(ids) == len(set(ids))


def test_values(pool_info):
    pool = synced_pool(pool_info)
    values = capability_values(pool)
    assert values["measure_temperature"] == 27.4
    assert values["alarm_problem.waterflow"] is False  # ac == "1": flow is fine
    assert values["digital_input.1"] is True
    assert values["digital_input.2"] is False
    assert values["measure_salt"] == 4.8
    assert values["measure_electrolysis"] == 60
    assert values["target_production"] == 70
    assert values["measure_ph"] == 7.25
    assert values["target_orp"] == 700
    assert values["uv_lamp"] is True


def test_water_flow_problem_raises_the_alarm(pool_info):
    info = copy.deepcopy(pool_info)
    info["vars"]["ac"] = "0"  # no water flow
    values = capability_values(synced_pool(info))
    assert values["alarm_problem.waterflow"] is True


def test_uv_fault_raises_the_alarm(pool_info):
    info = copy.deepcopy(pool_info)
    info["vars"]["fu"] = "1"
    values = capability_values(synced_pool(info))
    assert values["alarm_problem.uv_fuse"] is True


def test_pool_without_uv_chlorine_or_inputs(pool_info):
    info = copy.deepcopy(pool_info)
    for sign in ("lu", "bu", "hu", "xu", "fu", "d1", "d2", "sh", "mh", "ac"):
        del info["vars"][sign]
    # Without the water-flow flag and the UV lamp there is no problem to report.
    assert supported_capabilities(synced_pool(info)) == [
        "measure_temperature",
        "measure_ph",
        "target_ph",
        "measure_orp",
        "target_orp",
        "measure_salt",
        "measure_electrolysis",
        "target_production",
    ]


def test_uv_not_installed(pool_info):
    info = copy.deepcopy(pool_info)
    info["vars"]["lu"] = "-"
    capabilities = supported_capabilities(synced_pool(info))
    assert "uv_lamp" not in capabilities
    assert "alarm_problem.uv_fuse" not in capabilities


def test_every_setpoint_is_a_capability():
    assert set(TARGET_SETTERS) <= {c.capability_id for c in POOL_CAPABILITIES}


def test_digital_input_titles_only_when_named(pool_info):
    assert digital_input_titles(synced_pool(pool_info)) == {"digital_input.1": "Cover"}


def test_target_setters_round_and_cast():
    pool = AsyncMock()
    asyncio.run(TARGET_SETTERS["target_ph"](pool, 7.199999))
    pool.set_target_ph.assert_awaited_once_with(7.2)
    asyncio.run(TARGET_SETTERS["target_orp"](pool, 701.6))
    pool.set_target_orp.assert_awaited_once_with(702)
    asyncio.run(TARGET_SETTERS["target_production"](pool, 55.0))
    pool.set_target_percentage_electrolysis.assert_awaited_once_with(55)
