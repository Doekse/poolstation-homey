"""Base driver shared by controllers and accessories: same account, same pair views.

Views (see .homeycompose/drivers/templates/poolstation-account.json):

* pair:   loading -> login -> two_factor -> list_devices -> add_devices
* repair: login -> two_factor

``login`` is Homey's ``login_credentials`` template: it sends ``username`` and
``password`` and moves on to ``two_factor`` once the handler returns ``True``.
``two_factor`` is Homey's ``pincode`` view: it sends the digits as a list, and
Homey moves on by itself once the handler returns ``True``. When the account
asks for no code, entering ``two_factor`` is routed past from Python
(``showView``), like ``loading`` is for pairing. Only these views are routed
from Python, with ``session.show_view`` inside the ``showView`` handler, as
homey-esphomedriver does.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from aiohttp import ClientError, ClientResponseError
from homey.driver import Driver
from pypoolstation import AuthenticationException, TwoFactorAuthRequiredException

from app.lib.common.account import AuthRequiredError
from app.lib.common.localize import translate
from app.lib.common.logs import describe_error

if TYPE_CHECKING:
    from homey.device import Device
    from homey.pair_session import PairSession

    from app.lib.common.account import Account
    from app.lib.PoolstationApp import PoolstationApp


# Exceptions a pair view turns into a message; anything else propagates as is.
PAIRING_ERRORS = (
    AuthenticationException,
    TwoFactorAuthRequiredException,
    AuthRequiredError,
    ClientError,
    TimeoutError,
)


@dataclass
class _Login:
    """The credentials of one pair or repair session that still wait for a code."""

    pending: tuple[str, str] | None = None


class PoolstationDriver(Driver):
    """Pairs and repairs through the account; subclasses only list devices."""

    async def on_init(self) -> None:
        self.log(f"{type(self).__name__} has been initialized")

    @property
    def app(self) -> PoolstationApp:
        """The app, typed, for its account."""
        return cast("PoolstationApp", self.homey.app)

    @property
    def _account(self) -> Account:
        return self.app.account

    async def list_devices(self) -> list[dict[str, Any]]:
        """The devices the account offers, as the pair view lists them."""
        raise NotImplementedError

    # Pairing ----------------------------------------------------------------

    async def on_pair(self, session: PairSession) -> None:
        """Reuses a working stored login or logs in, then lists the devices."""
        login = _Login()

        async def on_show_view(view_id: str) -> None:
            # Skips the login view when the stored session still works.
            if view_id == "loading":
                valid = await self._account.has_valid_session()
                await session.show_view("list_devices" if valid else "login")
            elif view_id == "two_factor" and login.pending is None:
                await session.show_view("list_devices")

        session.set_handler("showView", on_show_view)
        self._attach_login_handlers(session, login)
        session.set_handler("list_devices", self._on_list_devices)

    async def _on_list_devices(self, _data: Any = None) -> list[dict[str, Any]]:
        try:
            return await self.list_devices()
        except PAIRING_ERRORS as err:
            # A login that no longer works means pairing has to start over.
            raise self._user_error(
                "Listing devices", err, "errors.cannot_connect"
            ) from err

    # Repair -----------------------------------------------------------------

    async def on_repair(
        self, session: PairSession, device: Device | None = None
    ) -> None:
        """Logs the account in again; the account then resumes polling."""
        login = _Login()

        async def on_show_view(view_id: str) -> None:
            if view_id == "two_factor" and login.pending is None:
                await session.done()

        session.set_handler("showView", on_show_view)
        self._attach_login_handlers(session, login)

    # Login and two-factor, shared by pair and repair ------------------------

    def _attach_login_handlers(self, session: PairSession, login: _Login) -> None:
        async def on_login(data: Any = None) -> bool:
            return await self._on_login(login, data)

        async def on_pincode(digits: Any = None) -> bool:
            return await self._on_pincode(login, digits)

        session.set_handler("login", on_login)
        session.set_handler("pincode", on_pincode)

    async def _on_login(self, login: _Login, data: Any = None) -> bool:
        data = data or {}
        email = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        if not email or not password:
            raise ValueError(translate(self.homey, "errors.missing_credentials"))
        login.pending = None
        try:
            await self._account.login(email, password)
        except TwoFactorAuthRequiredException:
            login.pending = (email, password)
            self.log("Login needs a two-factor code")
        except PAIRING_ERRORS as err:
            raise self._user_error("Login", err, "errors.login_failed") from err
        else:
            self.log("Login accepted")
        return True

    async def _on_pincode(self, login: _Login, digits: Any = None) -> bool:
        code = "".join(str(digit) for digit in digits or []).strip()
        if not code:
            raise ValueError(translate(self.homey, "errors.missing_code"))
        if login.pending is None:
            raise ValueError(translate(self.homey, "errors.session_expired"))
        email, password = login.pending
        try:
            await self._account.login(email, password, code)
        except PAIRING_ERRORS as err:
            raise self._user_error("Code check", err, "errors.invalid_code") from err
        login.pending = None
        self.log("Two-factor code accepted")
        return True

    def _user_error(
        self, step: str, error: BaseException, refused_key: str
    ) -> ValueError:
        """Logs a failed step and returns the message its view shows.

        ``refused_key`` is the message for a refused login or code. Poolstation
        answers a wrong password with HTTP 500, not 401, so any HTTP error counts
        as refused; that status also tells a refused login from a connection problem.
        """
        self.log(f"{step} failed: {describe_error(error)}")
        if isinstance(error, AuthRequiredError):
            key = "errors.session_expired"
        elif isinstance(
            error,
            (
                AuthenticationException,
                TwoFactorAuthRequiredException,
                ClientResponseError,
            ),
        ):
            key = refused_key
        else:
            key = "errors.cannot_connect"
        return ValueError(translate(self.homey, key))
