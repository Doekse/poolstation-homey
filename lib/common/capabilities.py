"""Which capabilities a Poolstation pool has, and their values.

This is the Homey counterpart of the Home Assistant integration's entity
descriptions: one row per capability, with a function that reads the value
from a synced ``pypoolstation.Pool`` and one that says whether the pool
reports it at all.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pypoolstation import Pool

DIGITAL_INPUTS = (1, 2, 3, 4)
DIGITAL_INPUT_PREFIX = "digital_input."


@dataclass(frozen=True)
class PoolCapability:
    """A capability, how to read it, and whether a pool has it."""

    capability_id: str
    value_fn: Callable[[Pool], Any]
    has_fn: Callable[[Pool], bool]


def _has_uv(pool: Pool) -> bool:
    # pypoolstation only sets uv_available when the `lu` var is present, and
    # sets it False when that var is "-".
    return pool.uv_available is True


def _reported(attr: str) -> Callable[[Pool], bool]:
    return lambda pool: getattr(pool, attr) is not None


def _raw_var(sign: str) -> Callable[[Pool], bool]:
    # binary inputs and the water-flow flag are always bool after a sync
    # (`v.get(sign) == "1"`), so presence is read from the raw vars instead.
    return lambda pool: sign in (pool.raw_vars or {})


def _digital_input(n: int) -> PoolCapability:
    return PoolCapability(
        f"{DIGITAL_INPUT_PREFIX}{n}",
        lambda pool: getattr(pool, f"binary_input_{n}"),
        _raw_var(f"d{n}"),
    )


def _uv(capability_id: str, attr: str) -> PoolCapability:
    return PoolCapability(
        capability_id,
        lambda pool: getattr(pool, attr),
        lambda pool: _has_uv(pool) and getattr(pool, attr) is not None,
    )


_PROBLEMS: tuple[PoolCapability, ...] = (
    PoolCapability(
        "alarm_problem.waterflow",
        lambda pool: pool.waterflow_problem,
        _raw_var("ac"),
    ),
    _uv("alarm_problem.uv_ballast", "uv_ballast_problem"),
    _uv("alarm_problem.uv_fuse", "uv_fuse_problem"),
)


PROBLEM_CAPABILITIES: tuple[str, ...] = tuple(c.capability_id for c in _PROBLEMS)


def alarm_card_id(capability_id: str, value: bool | None = None) -> str:
    """Flow card id for a problem alarm: ``alarm_problem_uv_fuse`` is the condition,
    with ``_true`` / ``_false`` appended the trigger.

    Homey makes no cards for a sub-capability such as ``alarm_problem.uv_fuse``, and
    would fire ``alarm_problem.uv_fuse_true``, an id the app cannot declare, so the
    app declares and fires these itself.
    """
    card_id = capability_id.replace(".", "_")
    return card_id if value is None else f"{card_id}_{str(value).lower()}"


def _measured(capability_id: str, attr: str) -> PoolCapability:
    return PoolCapability(
        capability_id, lambda pool: getattr(pool, attr), _reported(attr)
    )


# The order is the order of the Homey device tile, and of drivers/controller's
# driver.compose.json (a test keeps the two equal): the water first, each reading
# next to its setpoint, then the equipment, then problems and inputs.
POOL_CAPABILITIES: tuple[PoolCapability, ...] = (
    # water
    _measured("measure_temperature", "temperature"),
    _measured("measure_ph", "current_ph"),
    _measured("target_ph", "target_ph"),
    _measured("measure_orp", "current_orp"),
    _measured("target_orp", "target_orp"),
    _measured("measure_chlorine", "current_clppm"),
    _measured("target_chlorine", "target_clppm"),
    # electrolysis
    _measured("measure_salt", "salt_concentration"),
    _measured("measure_electrolysis", "percentage_electrolysis"),
    _measured("target_production", "target_percentage_electrolysis"),
    # UV lamp
    _uv("uv_lamp", "uv_on"),
    _uv("measure_uv_hours", "current_uv_timer"),
    _uv("meter_uv_hours", "total_uv_timer"),
    # problems
    *_PROBLEMS,
    # inputs
    *(_digital_input(n) for n in DIGITAL_INPUTS),
)


def supported_capabilities(pool: Pool) -> list[str]:
    """Capabilities this pool reports, in the table's order."""
    return [c.capability_id for c in POOL_CAPABILITIES if c.has_fn(pool)]


def capability_values(pool: Pool) -> dict[str, Any]:
    """Current values of the pool's capabilities; None is skipped."""
    values: dict[str, Any] = {}
    for capability in POOL_CAPABILITIES:
        if not capability.has_fn(pool):
            continue
        value = capability.value_fn(pool)
        if value is not None:
            values[capability.capability_id] = value
    return values


def digital_input_titles(pool: Pool) -> dict[str, str]:
    """Names the user gave the digital inputs in Poolstation, where set."""
    titles: dict[str, str] = {}
    for n in DIGITAL_INPUTS:
        name = getattr(pool, f"binary_input_{n}_name", None)
        if isinstance(name, str) and name.strip() and f"d{n}" in (pool.raw_vars or {}):
            titles[f"{DIGITAL_INPUT_PREFIX}{n}"] = name.strip()
    return titles


# Setpoints: capability id -> coroutine that writes it. ORP and production are
# sent as integers, as in the Home Assistant integration's number.py.
TARGET_SETTERS: dict[str, Callable[[Pool, float], Awaitable[Any]]] = {
    "target_ph": lambda pool, v: pool.set_target_ph(round(float(v), 2)),
    "target_orp": lambda pool, v: pool.set_target_orp(int(round(v))),
    "target_chlorine": lambda pool, v: pool.set_target_clppm(round(float(v), 2)),
    "target_production": lambda pool, v: pool.set_target_percentage_electrolysis(
        int(round(v))
    ),
}
