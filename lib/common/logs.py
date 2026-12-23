"""What the app writes to the log, so a diagnostic report can be read.

Homey keeps what ``log`` and ``error`` print and attaches it to a diagnostic
report; ``debug`` is only shown while the app runs from the CLI. So the log
follows a few rules:

* it records changes (login, availability, capabilities, writes), not every poll;
* a failure that repeats every poll is written once, then again when it
  changes or after a while, and a recovery is written when it ends;
* an exception is never interpolated with ``!r``: the repr of aiohttp's
  ``ClientResponseError`` holds the request headers, and with them the token.
  ``describe_error`` is the only way an exception gets into a message;
* nothing identifies the user: no e-mail, password or token, and no pool name,
  only the pool id.

Do not turn on DEBUG for the root or the API logger: pypoolstation logs the
token and the request headers there.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import ClientError, ClientResponseError
from pypoolstation import AuthenticationException

if TYPE_CHECKING:
    from homey.homey import Homey

# Errors that say something about the network or the account, not about this
# app. They are logged as one line; any other error is logged with its traceback.
_EXPECTED_ERRORS = (ClientError, TimeoutError, AuthenticationException)

_MAX_LENGTH = 300


def _http_error(error: ClientResponseError) -> str:
    text = f"HTTP {error.status}"
    if error.message:
        text += f" {error.message}"
    info = getattr(error, "request_info", None)
    method = getattr(info, "method", None)
    path = getattr(getattr(info, "url", None), "path", None)
    if isinstance(method, str) and isinstance(path, str):
        text += f" ({method} {path})"
    return text


def describe_error(error: BaseException) -> str:
    """One safe line about an exception: what it is, and for HTTP what came back.

    Never contains request headers (see the module docstring). The type is
    always named, because ``str(TimeoutError())`` is empty. A wrapped HTTP
    error is added, as ``AuthenticationException`` stands for a 401, 403 or 410.
    """
    if isinstance(error, ClientResponseError):
        return _http_error(error)[:_MAX_LENGTH]
    name = type(error).__name__
    text = str(error).strip()
    description = f"{name}: {text}" if text else name
    cause = error.__cause__
    if isinstance(cause, ClientResponseError):
        description += f" ({_http_error(cause)})"
    return description[:_MAX_LENGTH]


def app_banner(homey: Homey, poll_interval: int) -> str:
    """The first line of a log: which app version runs on which Homey."""
    version = (getattr(homey, "manifest", None) or {}).get("version")
    return (
        f"net.poolstation v{version if isinstance(version, str) else 'unknown'} "
        f"started on Homey {getattr(homey, 'version', 'unknown')} "
        f"({getattr(homey, 'platform', 'unknown')}); polling every {poll_interval}s"
    )


@dataclass
class _Streak:
    count: int
    summary: str
    logged_at: float


class FailureTracker:
    """Counts failures in a row per key and says which are worth a log line.

    A poll that fails writes the same line every minute for as long as an
    outage lasts, which pushes everything else out of a diagnostic report. A
    failure is due for a line when it is the first, when its summary changed,
    at ``always_at`` failures, and after ``repeat_after`` seconds of silence.
    """

    def __init__(
        self,
        repeat_after: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._repeat_after = repeat_after
        self._clock = clock
        self._streaks: dict[str, _Streak] = {}

    def failed(
        self, key: str, summary: str, *, always_at: int | None = None
    ) -> tuple[int, bool]:
        """Record a failure; returns the failures in a row and whether to log it."""
        now = self._clock()
        streak = self._streaks.get(key)
        if streak is None:
            self._streaks[key] = _Streak(1, summary, now)
            return 1, True
        streak.count += 1
        due = (
            summary != streak.summary
            or streak.count == always_at
            or now - streak.logged_at >= self._repeat_after
        )
        if due:
            streak.summary = summary
            streak.logged_at = now
        return streak.count, due

    def recovered(self, key: str) -> int:
        """End a streak; returns how many failures it had (0 when there was none)."""
        streak = self._streaks.pop(key, None)
        return streak.count if streak else 0

    def clear(self) -> None:
        self._streaks.clear()


def log_failure(logger: Any, message: str, error: BaseException) -> None:
    """Log ``message``; an unexpected error also gets its traceback.

    ``logger.error(message, error)`` makes the SDK print the traceback, which
    is what a bug report needs. A network error only needs its one line.
    """
    if isinstance(error, _EXPECTED_ERRORS):
        logger.log(message)
    else:
        logger.error(message, error)
