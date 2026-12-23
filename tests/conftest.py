"""Test bootstrap.

The app's code imports the Homey SDK, which only exists on a Homey. Provide
small in-memory stand-ins for the classes the imports need, and register the
app root as the ``app`` package, the way the Homey runtime loads it.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _install_homey_stub() -> None:
    try:
        import homey.device  # noqa: F401
    except ModuleNotFoundError:
        pass
    else:
        return

    class Device:
        """Keeps capabilities, values, options and availability in memory."""

        def __init__(self) -> None:
            self._capabilities: list[str] = []
            self._values: dict[str, Any] = {}
            self._options: dict[str, dict[str, Any]] = {}
            self._available = True
            self._unavailable_message: str | None = None
            self._listeners: dict[str, Any] = {}
            self._data: dict[str, Any] = {}
            self._settings: dict[str, Any] = {}
            self.homey: Any = None
            self.errors: list[str] = []
            self.logs: list[str] = []

        def get_data(self) -> dict[str, Any]:
            return self._data

        def has_capability(self, capability_id: str) -> bool:
            return capability_id in self._capabilities

        def get_capabilities(self) -> tuple[str, ...]:
            return tuple(self._capabilities)

        async def add_capability(self, capability_id: str) -> None:
            if capability_id not in self._capabilities:
                self._capabilities.append(capability_id)

        async def remove_capability(self, capability_id: str) -> None:
            if capability_id in self._capabilities:
                self._capabilities.remove(capability_id)
                self._values.pop(capability_id, None)

        async def set_capability_value(self, capability_id: str, value: Any) -> None:
            if capability_id not in self._capabilities:
                raise KeyError(capability_id)
            self._values[capability_id] = value

        def get_capability_value(self, capability_id: str) -> Any:
            if capability_id not in self._capabilities:
                raise KeyError(capability_id)
            return self._values.get(capability_id)

        def get_capability_options(self, capability_id: str) -> dict[str, Any]:
            return dict(self._options.get(capability_id, {}))

        async def set_capability_options(
            self, capability_id: str, options: dict[str, Any]
        ) -> None:
            self._options[capability_id] = dict(options)

        def register_capability_listener(
            self, capability_id: str, listener: Any
        ) -> None:
            self._listeners[capability_id] = listener

        async def trigger_capability_listener(
            self, capability_id: str, value: Any
        ) -> Any:
            # Like the SDK: run the listener, then store the value.
            await self._listeners[capability_id](value)
            await self.set_capability_value(capability_id, value)

        def get_setting(self, key: str) -> Any:
            return self._settings.get(key)

        def get_settings(self) -> dict[str, Any]:
            return dict(self._settings)

        async def set_settings(self, settings: dict[str, Any]) -> None:
            self._settings.update(settings)

        def get_available(self) -> bool:
            return self._available

        async def set_available(self) -> None:
            self._available = True
            self._unavailable_message = None

        async def set_unavailable(self, message: str | None = None) -> None:
            self._available = False
            self._unavailable_message = message

        def log(self, *args: Any) -> None:
            self.logs.append(" ".join(str(a) for a in args))

        def error(self, *args: Any) -> None:
            self.errors.append(" ".join(str(a) for a in args))

        def debug(self, *args: Any) -> None:
            pass

    class Driver:
        def __init__(self) -> None:
            self.homey: Any = None
            self.devices: list[Any] = []
            self.logs: list[str] = []

        def get_devices(self) -> list[Any]:
            return list(self.devices)

        def log(self, *args: Any) -> None:
            self.logs.append(" ".join(str(a) for a in args))

        def debug(self, *args: Any) -> None:
            pass

    class App:
        def __init__(self) -> None:
            self.homey: Any = None
            self.logs: list[str] = []

        def log(self, *args: Any) -> None:
            self.logs.append(" ".join(str(a) for a in args))

        def error(self, *args: Any) -> None:
            self.logs.append(" ".join(str(a) for a in args))

        def debug(self, *args: Any) -> None:
            pass

    modules = {
        "homey": types.ModuleType("homey"),
        "homey.app": types.ModuleType("homey.app"),
        "homey.device": types.ModuleType("homey.device"),
        "homey.driver": types.ModuleType("homey.driver"),
        "homey.pair_session": types.ModuleType("homey.pair_session"),
        "homey.homey": types.ModuleType("homey.homey"),
    }
    modules["homey.app"].App = App
    modules["homey.device"].Device = Device
    modules["homey.driver"].Driver = Driver
    modules["homey.pair_session"].PairSession = type("PairSession", (), {})
    modules["homey.homey"].Homey = type("Homey", (), {})
    for name, module in modules.items():
        if name != "homey":
            setattr(modules["homey"], name.split(".", 1)[1], module)
    sys.modules.update(modules)


_install_homey_stub()


def _install_app_package() -> None:
    # Homey imports the app root as the ``app`` package; mirror that here.
    app = types.ModuleType("app")
    app.__path__ = [str(ROOT)]
    sys.modules.setdefault("app", app)


_install_app_package()


class FakeSettings:
    """``homey.settings``: synchronous get, async set."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values: dict[str, Any] = dict(values or {})

    def get(self, key: str) -> Any:
        return self.values.get(key)

    async def set(self, key: str, value: Any) -> None:
        self.values[key] = value

    async def unset(self, key: str) -> None:
        self.values.pop(key, None)


def make_homey(settings: dict[str, Any] | None = None) -> MagicMock:
    homey = MagicMock()
    homey.settings = FakeSettings(settings)
    homey.translate = lambda key, **_tags: f"t:{key}"
    homey.notifications.create_notification = AsyncMock()
    return homey


def make_app(settings: dict[str, Any] | None = None) -> MagicMock:
    app = MagicMock()
    app.homey = make_homey(settings)
    return app


def load_pool_info(name: str = "pool_info_synthetic.json") -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def pool_info() -> dict[str, Any]:
    return load_pool_info()


def synced_pool(info: dict[str, Any], pool_id: Any = 42) -> Any:
    """A real pypoolstation Pool, synced from ``info`` without network."""
    import asyncio
    import logging

    from pypoolstation import Pool

    pool = Pool(None, "token", pool_id, logging.getLogger("test"))
    pool.post = AsyncMock(return_value=info)
    asyncio.run(pool.sync_info())
    return pool
