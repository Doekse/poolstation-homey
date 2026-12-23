"""Polling, re-login and escalation rules of the account."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientResponseError
from conftest import make_app
from pypoolstation import Account as ApiAccount
from pypoolstation import (
    AuthenticationException,
    Pool,
    TwoFactorAuthRequiredException,
)

from app.lib.common.account import (
    AUTH_RETRIES,
    CONNECTION_ERROR_THRESHOLD,
    Account,
    AuthRequiredError,
)

STORED = {"email": "a@b.c", "password": "pw", "token": "old"}


def http_error(status: int) -> ClientResponseError:
    return ClientResponseError(MagicMock(), (), status=status)


class Subscriber:
    def __init__(self) -> None:
        self.updates: list[Any] = []
        self.unavailable: list[str] = []

    async def on_pool_update(self, pool: Pool) -> None:
        self.updates.append(pool)

    async def on_pool_unavailable(self, message: str) -> None:
        self.unavailable.append(message)


def make_account(monkeypatch, settings=STORED):
    app = make_app(settings)
    account = Account(app)
    _made.append(account)
    # Never poll in the background during tests; refresh_all is called directly.
    monkeypatch.setattr(account._poller, "start", lambda: None)
    return account, app


_loop: asyncio.AbstractEventLoop | None = None
_made: list[Account] = []


@pytest.fixture(autouse=True)
def event_loop_per_test():
    """One loop per test: the aiohttp session binds to the loop it was made in."""
    global _loop
    _loop = asyncio.new_event_loop()
    yield
    for account in _made:
        _loop.run_until_complete(account.cleanup())
    _made.clear()
    _loop.run_until_complete(_loop.shutdown_asyncgens())
    _loop.close()
    _loop = None


def run(coro):
    assert _loop is not None
    return _loop.run_until_complete(coro)


def follow(account, pool_id=42) -> tuple[Subscriber, Pool]:
    subscriber = Subscriber()
    run(account.subscribe(pool_id, subscriber))
    return subscriber, account.get_pool(pool_id)


def test_startup_creates_pool_without_get_all_pools(monkeypatch):
    get_all = AsyncMock()
    monkeypatch.setattr(Pool, "get_all_pools", get_all)
    account, _ = make_account(monkeypatch)
    _, pool = follow(account)
    assert pool is not None and pool.id == 42
    assert pool._token == "old"
    get_all.assert_not_called()


def test_successful_sync_updates_subscriber(monkeypatch):
    account, _ = make_account(monkeypatch)
    subscriber, pool = follow(account)
    pool.sync_info = AsyncMock()
    run(account.refresh_all())
    assert subscriber.updates == [pool]


def test_expired_token_is_renewed_silently(monkeypatch):
    account, app = make_account(monkeypatch)
    subscriber, pool = follow(account)
    pool.sync_info = AsyncMock(side_effect=[AuthenticationException(), None])
    monkeypatch.setattr(ApiAccount, "login", AsyncMock(return_value="new"))

    run(account.refresh_all())

    assert subscriber.updates == [pool]
    assert pool._token == "new"
    assert app.homey.settings.values["token"] == "new"
    assert not account._auth_required


def test_two_factor_during_relogin_escalates_at_once(monkeypatch):
    account, app = make_account(monkeypatch)
    subscriber, pool = follow(account)
    pool.sync_info = AsyncMock(side_effect=AuthenticationException())
    monkeypatch.setattr(
        ApiAccount, "login", AsyncMock(side_effect=TwoFactorAuthRequiredException())
    )

    run(account.refresh_all())

    assert account._auth_required
    assert subscriber.unavailable == ["t:errors.repair_required"]
    app.homey.notifications.create_notification.assert_awaited_once()


def test_auth_required_only_after_retries(monkeypatch):
    account, app = make_account(monkeypatch)
    subscriber, pool = follow(account)
    pool.sync_info = AsyncMock(side_effect=AuthenticationException())
    # Wrong password: Poolstation answers 500, which must count as auth failure.
    monkeypatch.setattr(ApiAccount, "login", AsyncMock(side_effect=http_error(500)))

    for _ in range(AUTH_RETRIES - 1):
        run(account.refresh_all())
    assert not account._auth_required
    assert subscriber.unavailable == []

    run(account.refresh_all())
    assert account._auth_required
    assert subscriber.unavailable == ["t:errors.repair_required"]
    app.homey.notifications.create_notification.assert_awaited_once()


def test_auth_counter_resets_after_success(monkeypatch):
    account, _ = make_account(monkeypatch)
    _, pool = follow(account)
    monkeypatch.setattr(ApiAccount, "login", AsyncMock(side_effect=http_error(500)))
    pool.sync_info = AsyncMock(side_effect=AuthenticationException())
    for _ in range(AUTH_RETRIES - 1):
        run(account.refresh_all())
    pool.sync_info = AsyncMock()
    run(account.refresh_all())
    pool.sync_info = AsyncMock(side_effect=AuthenticationException())
    run(account.refresh_all())
    assert not account._auth_required


def test_server_errors_count_toward_unavailable(monkeypatch):
    account, _ = make_account(monkeypatch)
    subscriber, pool = follow(account)
    pool.sync_info = AsyncMock(side_effect=http_error(500))
    login = AsyncMock()
    monkeypatch.setattr(ApiAccount, "login", login)

    for _ in range(CONNECTION_ERROR_THRESHOLD - 1):
        run(account.refresh_all())
    assert subscriber.unavailable == []

    run(account.refresh_all())
    assert subscriber.unavailable == ["t:errors.cannot_connect"]
    login.assert_not_called()  # a 5xx is not an authentication problem
    assert not account._auth_required


def test_login_after_repair_resumes(monkeypatch):
    account, app = make_account(monkeypatch)
    _, pool = follow(account)
    run(account._escalate())
    monkeypatch.setattr(ApiAccount, "login", AsyncMock(return_value="fresh"))

    run(account.login("x@y.z", "secret"))

    assert not account._auth_required
    assert pool._token == "fresh"
    assert app.homey.settings.values == {
        "email": "x@y.z",
        "password": "secret",
        "token": "fresh",
    }


def test_discover_merges_existing_pools(monkeypatch):
    account, _ = make_account(monkeypatch)
    _, existing = follow(account, pool_id=42)
    existing.sync_info = AsyncMock()

    new_same = MagicMock(spec=Pool, id=42)
    new_other = MagicMock(spec=Pool, id=7)
    new_other.sync_info = AsyncMock()
    monkeypatch.setattr(
        Pool, "get_all_pools", AsyncMock(return_value=[new_same, new_other])
    )

    pools = run(account.discover_pools())

    assert pools[0] is existing
    assert pools[1] is new_other
    assert account.get_pool(42) is existing
    assert account.get_pool(7) is new_other
    new_other.update_token.assert_called_once_with("old")


def test_discover_without_account_needs_login(monkeypatch):
    account, _ = make_account(monkeypatch, settings={})
    with pytest.raises(AuthRequiredError):
        run(account.discover_pools())


def test_poll_loop_skips_while_auth_required(monkeypatch):
    account, _ = make_account(monkeypatch)
    _, pool = follow(account)
    pool.sync_info = AsyncMock()
    run(account._escalate())
    run(account.refresh_all())
    pool.sync_info.assert_not_called()


def test_unsubscribe_last_stops_polling(monkeypatch):
    account, _ = make_account(monkeypatch)
    subscriber, _ = follow(account)
    stop = AsyncMock()
    monkeypatch.setattr(account._poller, "stop", stop)
    run(account.unsubscribe(42, subscriber))
    stop.assert_awaited_once()


def test_sign_out_forgets_the_account(monkeypatch):
    account, app = make_account(monkeypatch)
    follow(account)
    run(account._escalate())
    stop = AsyncMock()
    monkeypatch.setattr(account._poller, "stop", stop)

    run(account.sign_out())

    stop.assert_awaited_once()
    assert app.homey.settings.values == {}
    assert account.get_pool(42) is None
    assert not account._auth_required
    assert account._current_account() is None


def test_devices_of_one_pool_share_a_sync(monkeypatch):
    # A controller and its accessories share one sync; removing one keeps the rest.
    account, _ = make_account(monkeypatch)
    first, pool = follow(account)
    second, _ = follow(account)
    third, _ = follow(account)
    pool.sync_info = AsyncMock()
    stop = AsyncMock()
    monkeypatch.setattr(account._poller, "stop", stop)

    run(account.unsubscribe(42, first))
    run(account.refresh_all())

    stop.assert_not_awaited()
    pool.sync_info.assert_awaited_once()
    assert first.updates == []
    assert second.updates == [pool]
    assert third.updates == [pool]


def test_pairing_hiccup_never_escalates(monkeypatch):
    # get_all_pools turns a 5xx into AuthenticationException; on a 2FA account
    # the silent login then asks for a code. Paired devices must stay up.
    account, app = make_account(monkeypatch)
    subscriber, _ = follow(account)
    monkeypatch.setattr(
        Pool, "get_all_pools", AsyncMock(side_effect=AuthenticationException())
    )
    monkeypatch.setattr(
        ApiAccount, "login", AsyncMock(side_effect=TwoFactorAuthRequiredException())
    )

    with pytest.raises(AuthRequiredError):
        run(account.discover_pools())
    assert not run(account.has_valid_session())

    assert not account._auth_required
    assert subscriber.unavailable == []
    app.homey.notifications.create_notification.assert_not_awaited()


def test_unexpected_parse_error_counts_and_other_pools_continue(monkeypatch):
    account, _ = make_account(monkeypatch)
    broken_sub, broken = follow(account, pool_id=1)
    ok_sub, ok = follow(account, pool_id=2)
    broken.sync_info = AsyncMock(side_effect=KeyError("nombre"))
    ok.sync_info = AsyncMock()

    for _ in range(CONNECTION_ERROR_THRESHOLD):
        run(account.refresh_all())

    assert len(ok_sub.updates) == CONNECTION_ERROR_THRESHOLD
    assert broken_sub.unavailable == ["t:errors.cannot_connect"]
