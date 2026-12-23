"""One Poolstation account per app: login, polling and re-authentication.

Devices subscribe to a pool id and receive ``on_pool_update(pool)`` after every
successful sync, or ``on_pool_unavailable(message)`` when the pool cannot be
read. Error handling mirrors the Home Assistant integration:

* an expired token is renewed silently with the stored e-mail and password;
* only after ``AUTH_RETRIES`` authentication failures in a row, or when
  Poolstation asks for a 2FA code, is the user asked to repair;
* a wrong password makes Poolstation answer 500 instead of 401, so an HTTP
  error from the silent login also counts as an authentication failure.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Final, Protocol

from aiohttp import ClientResponseError, ClientSession, DummyCookieJar
from pypoolstation import Account as ApiAccount
from pypoolstation import (
    AuthenticationException,
    Pool,
    TwoFactorAuthRequiredException,
)

from app.lib.common.localize import translate
from app.lib.common.logs import FailureTracker, describe_error, log_failure
from app.lib.common.polling import Poller

if TYPE_CHECKING:
    from homey.app import App

# App settings keys. The password is kept so an expired token can be renewed
# without the user, as the Home Assistant integration does.
SETTING_EMAIL: Final = "email"
SETTING_PASSWORD: Final = "password"
SETTING_TOKEN: Final = "token"

# Seconds between polls, matching the Home Assistant integration.
POLL_INTERVAL: Final = 60

# Authentication failures in a row before the user is asked to repair
# (Home Assistant's AUTH_RETRIES).
AUTH_RETRIES: Final = 10

# Connection failures in a row before a pool's devices go unavailable.
CONNECTION_ERROR_THRESHOLD: Final = 5

# Logger handed to pypoolstation. It logs the token at DEBUG, so it stays at WARNING.
API_LOGGER_NAME: Final = "net.poolstation.api"

_API_LOGGER = logging.getLogger(API_LOGGER_NAME)
_API_LOGGER.setLevel(logging.WARNING)


class AuthRequiredError(Exception):
    """The account needs the user to log in again (repair)."""


class ReloginFailedError(Exception):
    """A silent re-login was refused; counts as one authentication failure."""


class PoolSubscriber(Protocol):
    """What a device implements to follow a pool."""

    async def on_pool_update(self, pool: Pool) -> None: ...

    async def on_pool_unavailable(self, message: str) -> None: ...


def pool_key(pool_id: Any) -> str:
    """Dictionary key for a pool id, whatever type the API used for it."""
    return str(pool_id)


class Account:
    """Owns the HTTP session, the account and the polling loop."""

    def __init__(self, app: App) -> None:
        self._app = app
        self._homey = app.homey
        self._session: ClientSession | None = None
        self._account: ApiAccount | None = None
        self._pools: dict[str, Pool] = {}
        self._subscribers: dict[str, set[PoolSubscriber]] = {}
        self._failures = FailureTracker()
        self._auth_failures = 0
        self._auth_required = False
        self._notified = False
        self._relogin_lock = asyncio.Lock()
        self._poller = Poller(self.refresh_all, POLL_INTERVAL, self._on_poll_error)

    async def cleanup(self) -> None:
        """Stop polling and close the HTTP session."""
        await self._poller.stop()
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def sign_out(self) -> None:
        """Forget the account: stored credentials, token, pools and repair state.

        Called when the last device is removed, so no password stays behind in
        the app's settings. The next pairing starts with the login view.
        """
        await self._poller.stop()
        for key in (SETTING_EMAIL, SETTING_PASSWORD, SETTING_TOKEN):
            await self._homey.settings.unset(key)
        self._account = None
        self._pools.clear()
        self._failures.clear()
        self._auth_failures = 0
        self._auth_required = False
        self._notified = False
        self._app.log("Last device removed; signed out of Poolstation")

    async def login(self, email: str, password: str, code: str = "") -> None:
        """Log in and store the credentials.

        Raises ``TwoFactorAuthRequiredException`` when Poolstation wants a code,
        ``AuthenticationException`` or ``ClientResponseError`` when the login
        is refused, and other ``ClientError`` / ``TimeoutError`` when it cannot
        be reached.
        """
        account = self._new_account(email, password)
        token = await account.login(login_code=code)
        await self._homey.settings.set(SETTING_EMAIL, email)
        await self._homey.settings.set(SETTING_PASSWORD, password)
        await self._store_token(account, token)
        was_required = self._auth_required
        self._auth_required = False
        self._notified = False
        self._auth_failures = 0
        self._app.log(
            "Logged in to Poolstation" + ("; resuming polling" if was_required else "")
        )
        self._poller.wake()

    async def has_valid_session(self) -> bool:
        """Whether the stored account can list pools (used by the pair view)."""
        if self._current_account() is None or self._auth_required:
            return False
        try:
            await self.discover_pools()
        except Exception as err:  # noqa: BLE001 - any failure means "log in again"
            self._app.log(f"Stored session not usable: {describe_error(err)}")
            return False
        return True

    async def discover_pools(self) -> list[Pool]:
        """List the account's pools for pairing, synced and merged.

        Pools already followed by devices keep their ``Pool`` object, so the
        devices keep their references.
        """
        account = self._current_account()
        if account is None:
            raise AuthRequiredError
        session = self._get_session()
        try:
            found = await Pool.get_all_pools(session, account=account)
        except AuthenticationException:
            # get_all_pools reports every HTTP error this way, also 5xx, so a
            # failure here must not escalate and take paired devices down.
            try:
                await self._relogin(escalate=False)
            except ReloginFailedError as err:
                raise AuthRequiredError from err
            account = self._current_account()
            found = await Pool.get_all_pools(session, account=account)

        token = await account.token()
        merged: list[Pool] = []
        for new in found:
            key = pool_key(new.id)
            pool = self._pools.get(key)
            if pool is None:
                pool = new
                pool.update_token(token)
                self._pools[key] = pool
            await pool.sync_info()
            merged.append(pool)
        return merged

    def get_pool(self, pool_id: Any) -> Pool | None:
        """The pool for a device, if it has been created."""
        return self._pools.get(pool_key(pool_id))

    async def subscribe(self, pool_id: Any, subscriber: PoolSubscriber) -> None:
        """Follow a pool; the next poll runs straight away."""
        self._ensure_pool(pool_id)
        self._subscribers.setdefault(pool_key(pool_id), set()).add(subscriber)
        if self._auth_required:
            await self._safe_unavailable(subscriber, self._repair_message())
        self._poller.start()
        self._poller.wake()

    async def unsubscribe(self, pool_id: Any, subscriber: PoolSubscriber) -> None:
        """Stop following a pool; polling stops when nothing is followed."""
        key = pool_key(pool_id)
        subscribers = self._subscribers.get(key)
        if subscribers is not None:
            subscribers.discard(subscriber)
            if not subscribers:
                del self._subscribers[key]
        if not self._subscribers:
            await self._poller.stop()

    async def refresh_all(self) -> None:
        """Sync every followed pool once."""
        for key in list(self._subscribers):
            if self._auth_required:
                return
            await self._refresh(key)

    def _on_poll_error(self, error: Exception) -> None:
        self._app.error(f"Poll failed: {describe_error(error)}", error)

    async def _refresh(self, key: str) -> None:
        pool = self._pools[key]
        try:
            await self._sync_with_reauth(pool)
        except AuthRequiredError:
            return
        except AuthenticationException, ReloginFailedError:
            await self._count_auth_failure()
            return
        except Exception as err:  # noqa: BLE001 - one pool must not stop the others
            # ClientResponseError (5xx) lands here: pypoolstation only maps
            # 401/403/410 to AuthenticationException in sync_info. So does an
            # unexpected response shape (e.g. a KeyError while parsing relays),
            # which would otherwise leave stale values without any warning.
            summary = describe_error(err)
            count, due = self._failures.failed(
                key, summary, always_at=CONNECTION_ERROR_THRESHOLD
            )
            unavailable = count >= CONNECTION_ERROR_THRESHOLD
            if due:
                message = f"Pool {key} sync failed ({count}x): {summary}"
                if count == CONNECTION_ERROR_THRESHOLD:
                    message += "; marking its devices unavailable"
                log_failure(self._app, message, err)
            if unavailable:
                await self._broadcast_unavailable(
                    translate(self._homey, "errors.cannot_connect"), keys=[key]
                )
            return
        if failed := self._failures.recovered(key):
            self._app.log(f"Pool {key} synced again after {failed} failed attempts")
        if self._auth_failures:
            self._app.log(f"Authentication works again after {self._auth_failures}x")
        self._auth_failures = 0
        self._app.debug(f"Pool {key} synced")
        await self._notify_subscribers(key, pool)

    async def _notify_subscribers(self, key: str, pool: Pool) -> None:
        """Hand a synced pool to its devices; a device that fails is logged once."""
        update_key = f"update:{key}"
        failed = False
        for subscriber in list(self._subscribers.get(key, ())):
            try:
                await subscriber.on_pool_update(pool)
            except Exception as err:  # noqa: BLE001 - one device must not stop others
                failed = True
                summary = describe_error(err)
                count, due = self._failures.failed(update_key, summary)
                if due:
                    message = f"Updating a device for pool {key} failed ({count}x)"
                    log_failure(self._app, f"{message}: {summary}", err)
        if not failed and self._failures.recovered(update_key):
            self._app.log(f"Updating the devices of pool {key} works again")

    async def _sync_with_reauth(self, pool: Pool) -> None:
        try:
            await pool.sync_info()
        except AuthenticationException as err:
            reason = describe_error(err)
            self._app.log(
                f"Poolstation rejected the token ({reason}); logging in again"
            )
            await self._relogin()
            await pool.sync_info()

    async def _relogin(self, *, escalate: bool = True) -> None:
        """Renew the token with the stored credentials.

        Raises ``AuthRequiredError`` when only the user can fix it (2FA or no
        stored credentials) and ``ReloginFailedError`` when the login was
        refused. Connection errors propagate unchanged. With ``escalate``
        False (pairing), paired devices are left alone: the pair view simply
        asks for a login.
        """
        async with self._relogin_lock:
            email = self._setting(SETTING_EMAIL)
            password = self._setting(SETTING_PASSWORD)
            if not email or not password:
                self._app.log("No stored credentials to renew the token with")
                if escalate:
                    await self._escalate()
                raise AuthRequiredError
            account = self._new_account(email, password)
            try:
                token = await account.login()
            except TwoFactorAuthRequiredException as err:
                self._app.log("Renewing the token needs a two-factor code")
                if escalate:
                    await self._escalate()
                raise AuthRequiredError from err
            except (AuthenticationException, ClientResponseError) as err:
                # A wrong password answers 500, an outage does too: say which.
                self._app.log(f"Renewing the token was refused: {describe_error(err)}")
                raise ReloginFailedError from err
            await self._store_token(account, token)
            self._app.log("Renewed the Poolstation token")

    async def _store_token(self, account: ApiAccount, token: str) -> None:
        self._account = account
        await self._homey.settings.set(SETTING_TOKEN, token)
        for pool in self._pools.values():
            pool.update_token(token)

    async def _count_auth_failure(self) -> None:
        self._auth_failures += 1
        self._app.log(f"Authentication failed ({self._auth_failures}/{AUTH_RETRIES})")
        if self._auth_failures >= AUTH_RETRIES:
            await self._escalate()

    async def _escalate(self) -> None:
        """Ask the user to repair: devices unavailable, one notification."""
        if self._auth_required:
            return
        self._auth_required = True
        self._app.log("Poolstation needs a new login (repair)")
        await self._broadcast_unavailable(self._repair_message())
        if not self._notified:
            self._notified = True
            message = translate(self._homey, "notifications.repair_required")
            try:
                await self._homey.notifications.create_notification(message)
            except Exception as err:  # noqa: BLE001 - a failed notification is not fatal
                self._app.error(f"Could not create notification: {describe_error(err)}")

    def _repair_message(self) -> str:
        return translate(self._homey, "errors.repair_required")

    async def _broadcast_unavailable(
        self, message: str, keys: list[str] | None = None
    ) -> None:
        for key in keys if keys is not None else list(self._subscribers):
            for subscriber in list(self._subscribers.get(key, ())):
                await self._safe_unavailable(subscriber, message)

    async def _safe_unavailable(self, subscriber: PoolSubscriber, message: str) -> None:
        try:
            await subscriber.on_pool_unavailable(message)
        except Exception as err:  # noqa: BLE001
            self._app.error(
                f"Marking a device unavailable failed: {describe_error(err)}", err
            )

    def _get_session(self) -> ClientSession:
        if self._session is None or self._session.closed:
            # Poolstation authenticates with headers only; cookies are not needed.
            self._session = ClientSession(cookie_jar=DummyCookieJar())
        return self._session

    def _setting(self, key: str) -> str:
        value = self._homey.settings.get(key)
        return value if isinstance(value, str) else ""

    def _new_account(
        self, email: str, password: str, token: str | None = None
    ) -> ApiAccount:
        return ApiAccount(
            self._get_session(),
            username=email,
            password=password,
            token=token,
            logger=_API_LOGGER,
        )

    def _current_account(self) -> ApiAccount | None:
        """The account, rebuilt from stored settings on first use.

        Built lazily: the HTTP session needs a running event loop, and no
        network call is made here.
        """
        if self._account is None:
            token = self._setting(SETTING_TOKEN)
            email = self._setting(SETTING_EMAIL)
            if not token and not email:
                return None
            self._account = self._new_account(
                email, self._setting(SETTING_PASSWORD), token or None
            )
        return self._account

    def _ensure_pool(self, pool_id: Any) -> Pool:
        key = pool_key(pool_id)
        pool = self._pools.get(key)
        if pool is None:
            # Created directly from the paired id: get_all_pools would turn a
            # 5xx at start-up into an authentication error.
            pool = Pool(
                self._get_session(), self._setting(SETTING_TOKEN), pool_id, _API_LOGGER
            )
            self._pools[key] = pool
        return pool
