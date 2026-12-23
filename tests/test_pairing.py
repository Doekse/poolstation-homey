"""Pair and repair view routing."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientConnectionError, ClientResponseError
from conftest import make_homey
from pypoolstation import AuthenticationException, TwoFactorAuthRequiredException

from app.lib.common.account import AuthRequiredError
from app.lib.PoolstationDriver import PoolstationDriver


def run(coro):
    return asyncio.run(coro)


def make_driver(login=None, valid=True, devices=None):
    driver = PoolstationDriver()
    driver.homey = make_homey()
    driver.list_devices = devices or AsyncMock(return_value=[])
    account = driver.homey.app.account
    account.login = login or AsyncMock()
    account.has_valid_session = AsyncMock(return_value=valid)
    return driver, account


def wired(entry_point, driver):
    """Runs ``on_pair`` or ``on_repair`` and returns the session and its handlers."""
    session = MagicMock()
    session.show_view = AsyncMock()
    session.done = AsyncMock()
    handlers = {}
    session.set_handler = lambda name, fn: handlers.__setitem__(name, fn)
    run(getattr(driver, entry_point)(session))
    return session, handlers


def test_pair_login_without_code_skips_two_factor():
    driver, account = make_driver()
    session, handlers = wired("on_pair", driver)
    assert run(handlers["login"]({"username": " a@b.c ", "password": "pw"})) is True
    account.login.assert_awaited_once_with("a@b.c", "pw")
    run(handlers["showView"]("two_factor"))
    session.show_view.assert_awaited_once_with("list_devices")


def test_pair_login_asks_for_code_then_lists():
    login = AsyncMock(side_effect=[TwoFactorAuthRequiredException(), None])
    driver, account = make_driver(login=login)
    session, handlers = wired("on_pair", driver)
    assert run(handlers["login"]({"username": "a@b.c", "password": "pw"})) is True
    run(handlers["showView"]("two_factor"))
    session.show_view.assert_not_called()
    assert run(handlers["pincode"](list("123456"))) is True
    account.login.assert_awaited_with("a@b.c", "pw", "123456")


def test_repair_without_code_ends_with_done():
    driver, _ = make_driver()
    session, handlers = wired("on_repair", driver)
    assert run(handlers["login"]({"username": "a@b.c", "password": "pw"})) is True
    run(handlers["showView"]("two_factor"))
    session.done.assert_awaited_once()
    assert "list_devices" not in handlers


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (AuthenticationException(), "t:errors.login_failed"),
        (ClientResponseError(MagicMock(), (), status=500), "t:errors.login_failed"),
        (ClientConnectionError(), "t:errors.cannot_connect"),
        (TimeoutError(), "t:errors.cannot_connect"),
    ],
)
def test_login_errors_are_translated(error, key):
    driver, _ = make_driver(login=AsyncMock(side_effect=error))
    _, handlers = wired("on_pair", driver)
    with pytest.raises(ValueError, match=key):
        run(handlers["login"]({"username": "a@b.c", "password": "pw"}))


def test_missing_fields():
    driver, _ = make_driver()
    _, handlers = wired("on_pair", driver)
    with pytest.raises(ValueError, match="missing_credentials"):
        run(handlers["login"]({"username": "", "password": "pw"}))
    with pytest.raises(ValueError, match="missing_code"):
        run(handlers["pincode"]([]))
    with pytest.raises(ValueError, match="session_expired"):
        run(handlers["pincode"](["1"]))


def test_wrong_code():
    login = AsyncMock(
        side_effect=[TwoFactorAuthRequiredException(), AuthenticationException()]
    )
    driver, _ = make_driver(login=login)
    _, handlers = wired("on_pair", driver)
    run(handlers["login"]({"username": "a@b.c", "password": "pw"}))
    with pytest.raises(ValueError, match="invalid_code"):
        run(handlers["pincode"](list("000")))


@pytest.mark.parametrize(("valid", "view"), [(True, "list_devices"), (False, "login")])
def test_loading_routes_on_session(valid, view):
    driver, _ = make_driver(valid=valid)
    session, handlers = wired("on_pair", driver)
    run(handlers["showView"]("loading"))
    session.show_view.assert_awaited_once_with(view)


def test_other_views_are_not_routed():
    driver, _ = make_driver()
    session, handlers = wired("on_pair", driver)
    run(handlers["showView"]("list_devices"))
    session.show_view.assert_not_called()


def test_list_devices_comes_from_the_driver():
    driver, _ = make_driver(devices=AsyncMock(return_value=[{"name": "Pool"}]))
    _, handlers = wired("on_pair", driver)
    assert run(handlers["list_devices"](None)) == [{"name": "Pool"}]


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (AuthRequiredError(), "t:errors.session_expired"),
        (ClientConnectionError(), "t:errors.cannot_connect"),
        (ClientResponseError(MagicMock(), (), status=500), "t:errors.cannot_connect"),
    ],
)
def test_list_devices_errors_are_translated(error, key):
    driver, _ = make_driver(devices=AsyncMock(side_effect=error))
    _, handlers = wired("on_pair", driver)
    with pytest.raises(ValueError, match=key):
        run(handlers["list_devices"](None))


def test_pairing_logs_the_steps_without_credentials():
    login = AsyncMock(
        side_effect=[
            TwoFactorAuthRequiredException(),
            None,
            ClientResponseError(MagicMock(), (), status=500, message="Oops"),
        ]
    )
    driver, _ = make_driver(login=login)
    _, handlers = wired("on_pair", driver)

    run(handlers["login"]({"username": "a@b.c", "password": "hunter2"}))
    run(handlers["pincode"](list("123456")))
    with pytest.raises(ValueError):
        run(handlers["login"]({"username": "a@b.c", "password": "hunter2"}))

    written = list(driver.logs)
    assert written == [
        "Login needs a two-factor code",
        "Two-factor code accepted",
        "Login failed: HTTP 500 Oops",  # the status tells a refusal from an outage
    ]
    assert not any("hunter2" in line or "a@b.c" in line for line in written)
