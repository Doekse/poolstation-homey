"""The log must help with a diagnostic report, and must never hold the token."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientConnectionError, ClientResponseError
from aiohttp.client_reqrep import RequestInfo
from conftest import make_app, make_homey, synced_pool
from multidict import CIMultiDict, CIMultiDictProxy
from pypoolstation import Account as ApiAccount
from pypoolstation import AuthenticationException, Pool
from yarl import URL

from app.lib.common.account import (
    CONNECTION_ERROR_THRESHOLD,
    POLL_INTERVAL,
    Account,
)
from app.lib.common.logs import FailureTracker, app_banner, describe_error
from app.lib.PoolstationAccessoryDevice import PoolstationAccessoryDevice
from app.lib.PoolstationApp import PoolstationApp
from app.lib.PoolstationControllerDevice import PoolstationControllerDevice
from app.lib.PoolstationControllerDriver import PoolstationControllerDriver

SECRET = "SECRET-TOKEN-VALUE"
STORED = {"email": "a@b.c", "password": "pw", "token": "old"}


def http_error(status: int, message: str = "Internal Server Error"):
    """A ClientResponseError the way aiohttp raises it: with the auth headers."""
    url = URL("https://api.example/pool/info/42")
    headers = CIMultiDictProxy(
        CIMultiDict({"Authorization": f"Bearer {SECRET}", "Q": SECRET})
    )
    info = RequestInfo(url, "POST", headers, url)
    return ClientResponseError(info, (), status=status, message=message)


def run(coro):
    return asyncio.run(coro)


# describe_error --------------------------------------------------------------


def test_describe_error_has_no_request_headers():
    # The failure this guards against: repr() of the error holds the token.
    assert SECRET in repr(http_error(500))
    text = describe_error(http_error(500))
    assert SECRET not in text
    assert text == "HTTP 500 Internal Server Error (POST /pool/info/42)"


def test_describe_error_names_the_type_when_the_message_is_empty():
    assert describe_error(TimeoutError()) == "TimeoutError"
    assert describe_error(ClientConnectionError("down")) == (
        "ClientConnectionError: down"
    )


def test_describe_error_shows_the_http_error_behind_an_auth_error():
    try:
        raise AuthenticationException("Request failed") from http_error(401, "")
    except AuthenticationException as err:
        text = describe_error(err)
    assert text.startswith("AuthenticationException: Request failed")
    assert "HTTP 401" in text
    assert SECRET not in text


def test_describe_error_is_bounded():
    assert len(describe_error(RuntimeError("x" * 5000))) <= 300


# FailureTracker --------------------------------------------------------------


def test_tracker_logs_the_first_change_threshold_and_hourly_repeat():
    now = [0.0]
    tracker = FailureTracker(repeat_after=3600, clock=lambda: now[0])

    assert tracker.failed("a", "HTTP 500", always_at=3) == (1, True)
    assert tracker.failed("a", "HTTP 500", always_at=3) == (2, False)
    assert tracker.failed("a", "HTTP 500", always_at=3) == (3, True)
    assert tracker.failed("a", "HTTP 500", always_at=3) == (4, False)
    assert tracker.failed("a", "Timeout", always_at=3) == (5, True)  # changed
    now[0] = 3599
    assert tracker.failed("a", "Timeout", always_at=3) == (6, False)
    now[0] = 3601
    assert tracker.failed("a", "Timeout", always_at=3) == (7, True)  # an hour on


def test_tracker_keys_are_independent_and_recovery_reports_the_streak():
    tracker = FailureTracker()
    tracker.failed("a", "x")
    tracker.failed("a", "x")
    assert tracker.failed("b", "x") == (1, True)
    assert tracker.recovered("a") == 2
    assert tracker.recovered("a") == 0


# Account -----------------------------------------------------------------


def lines(app) -> list[str]:
    """Everything the app wrote with log() or error(), exceptions included."""
    calls = app.log.call_args_list + app.error.call_args_list
    return [" ".join(str(a) for a in call.args) for call in calls]


def make_account(monkeypatch):
    app = make_app(STORED)
    account = Account(app)
    monkeypatch.setattr(account._poller, "start", lambda: None)
    return account, app


def with_loop(test):
    """Run a coroutine function on one loop; the aiohttp session binds to it."""

    def wrapper(monkeypatch):
        async def main():
            account, app = make_account(monkeypatch)
            try:
                await test(account, app, monkeypatch)
            finally:
                await account.cleanup()

        asyncio.run(main())

    wrapper.__name__ = test.__name__
    return wrapper


class Subscriber:
    async def on_pool_update(self, pool: Pool) -> None:
        pass

    async def on_pool_unavailable(self, message: str) -> None:
        pass


@with_loop
async def test_an_outage_is_logged_without_the_token_and_without_flooding(
    account, app, monkeypatch
):
    await account.subscribe(42, Subscriber())
    pool = account.get_pool(42)
    pool.sync_info = AsyncMock(side_effect=http_error(500))

    for _ in range(100):
        await account.refresh_all()

    written = lines(app)
    assert not any(SECRET in line for line in written)
    # First failure, and the one that marks the devices unavailable.
    assert len(written) == 2
    assert "sync failed (1x): HTTP 500 Internal Server Error" in written[0]
    assert f"({CONNECTION_ERROR_THRESHOLD}x)" in written[1]
    assert "unavailable" in written[1]


@with_loop
async def test_recovery_after_an_outage_is_logged(account, app, monkeypatch):
    await account.subscribe(42, Subscriber())
    pool = account.get_pool(42)
    pool.sync_info = AsyncMock(side_effect=http_error(500))
    for _ in range(3):
        await account.refresh_all()
    app.log.reset_mock()

    pool.sync_info = AsyncMock()
    await account.refresh_all()
    await account.refresh_all()

    assert [c.args[0] for c in app.log.call_args_list] == [
        "Pool 42 synced again after 3 failed attempts"
    ]


@with_loop
async def test_an_unexpected_error_is_logged_with_its_traceback(
    account, app, monkeypatch
):
    await account.subscribe(42, Subscriber())
    error = KeyError("nombre")
    account.get_pool(42).sync_info = AsyncMock(side_effect=error)

    await account.refresh_all()

    # error(message, exception): the SDK prints the traceback of an exception.
    (call,) = app.error.call_args_list
    assert call.args[1] is error
    assert "KeyError: 'nombre'" in call.args[0]


@with_loop
async def test_a_failing_device_is_logged_once_not_every_poll(
    account, app, monkeypatch
):
    broken = Subscriber()
    broken.on_pool_update = AsyncMock(side_effect=ValueError("bad capability"))
    await account.subscribe(42, broken)
    account.get_pool(42).sync_info = AsyncMock()

    for _ in range(10):
        await account.refresh_all()
    assert len(app.error.call_args_list) == 1
    assert "bad capability" in app.error.call_args_list[0].args[0]

    broken.on_pool_update = AsyncMock()
    await account.refresh_all()
    assert "Updating the devices of pool 42 works again" in lines(app)


@with_loop
async def test_a_refused_relogin_says_why_and_leaves_out_the_token(
    account, app, monkeypatch
):
    await account.subscribe(42, Subscriber())
    pool = account.get_pool(42)
    pool.sync_info = AsyncMock(side_effect=AuthenticationException())
    monkeypatch.setattr(ApiAccount, "login", AsyncMock(side_effect=http_error(500)))

    await account.refresh_all()

    written = lines(app)
    assert not any(SECRET in line for line in written)
    assert any("Renewing the token was refused: HTTP 500" in line for line in written)
    assert any("Authentication failed (1/" in line for line in written)


# Devices, pairing, app -------------------------------------------------------


def attach(device, data, pool=None):
    homey = make_homey()
    homey.app.account = MagicMock(
        subscribe=AsyncMock(),
        unsubscribe=AsyncMock(),
        get_pool=MagicMock(return_value=pool),
    )
    homey.flow.get_device_trigger_card.return_value.trigger = AsyncMock()
    device.homey = homey
    device._data = data
    run(device.on_init())


def test_device_lines_say_which_pool_and_relay(pool_info):
    device = PoolstationAccessoryDevice()
    device._capabilities = ["onoff"]
    attach(device, {"pool_id": 42, "relay_id": 11}, synced_pool(pool_info))
    assert device.logs == ["PoolstationAccessoryDevice initialized (pool 42, relay 11)"]


def test_controller_logs_what_the_pool_reports_once(pool_info):
    pool = synced_pool(pool_info)
    device = PoolstationControllerDevice()
    attach(device, {"pool_id": 42}, pool)

    run(device.on_pool_update(pool))
    run(device.on_pool_update(pool))

    reports = [line for line in device.logs if line.startswith("First sync of pool 42")]
    assert len(reports) == 1
    assert "measure_ph" in reports[0]
    assert "without a value:" in reports[0]
    assert any(line.startswith("Adding capability measure_ph") for line in device.logs)


def test_unavailable_and_available_are_logged_on_change_only(pool_info):
    pool = synced_pool(pool_info)
    device = PoolstationControllerDevice()
    attach(device, {"pool_id": 42}, pool)
    run(device.on_pool_update(pool))
    device.logs.clear()

    for _ in range(20):
        run(device.on_pool_unavailable("t:errors.cannot_connect"))
    run(device.on_pool_update(pool))

    assert device.logs == [
        'Unavailable (pool 42), shows "t:errors.cannot_connect"',
        "Available again (pool 42)",
    ]


def test_a_missing_relay_lists_the_relays_the_pool_has(pool_info):
    pool = synced_pool(pool_info)
    device = PoolstationAccessoryDevice()
    device._capabilities = ["onoff"]
    attach(device, {"pool_id": 42, "relay_id": 99}, pool)

    for _ in range(3):
        run(device.on_pool_update(pool))

    (line,) = [x for x in device.logs if x.startswith("Unavailable")]
    assert "pool 42, relay 99" in line
    assert "pool reports relays: 11, 12" in line


def test_writes_are_logged_and_a_failed_write_keeps_the_token_out(pool_info):
    pool = synced_pool(pool_info)
    pool.set_target_ph = AsyncMock()
    device = PoolstationControllerDevice()
    attach(device, {"pool_id": 42}, pool)
    run(device.on_pool_update(pool))

    run(device.trigger_capability_listener("target_ph", 7.3))
    assert "Set target_ph to 7.3 (pool 42)" in device.logs

    pool.set_target_ph = AsyncMock(side_effect=http_error(500))
    with pytest.raises(ValueError):
        run(device.trigger_capability_listener("target_ph", 7.4))
    (error,) = device.errors
    assert SECRET not in error
    assert error == (
        "Setting target_ph to 7.4 failed: "
        "HTTP 500 Internal Server Error (POST /pool/info/42)"
    )


def test_a_failed_relay_write_keeps_the_token_out(pool_info):
    pool = synced_pool(pool_info)
    pool.post = AsyncMock(side_effect=http_error(500))
    device = PoolstationAccessoryDevice()
    device._capabilities = ["onoff"]
    attach(device, {"pool_id": 42, "relay_id": 12}, pool)

    with pytest.raises(ValueError):
        run(device.trigger_capability_listener("onoff", True))

    (error,) = device.errors
    assert SECRET not in error
    assert "Switching on failed (pool 42, relay 12): HTTP 500" in error


def test_the_driver_logs_how_many_pools_the_account_has(pool_info):
    driver = PoolstationControllerDriver()
    driver.homey = make_homey()
    driver.homey.app.account.discover_pools = AsyncMock(
        return_value=[synced_pool(pool_info)]
    )
    run(driver.list_devices())
    assert driver.logs == ["Account has 1 pool(s)"]


def test_the_app_starts_with_its_version_and_homey_version():
    homey = make_homey()
    homey.manifest = {"version": "1.2.3"}
    homey.version = "13.1.0"
    homey.platform = "local"
    assert app_banner(homey, POLL_INTERVAL) == (
        "net.poolstation v1.2.3 started on Homey 13.1.0 (local); polling every 60s"
    )

    app = PoolstationApp()
    app.homey = homey
    run(app.on_init())
    assert app.logs[0].startswith("net.poolstation v1.2.3 started")
