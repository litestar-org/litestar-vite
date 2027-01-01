import inspect
import shutil
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest
from litestar import Litestar
from litestar import di as litestar_di
from litestar.di import Provide
from litestar.exceptions import WebSocketDisconnect
from litestar.plugins.jinja import JinjaTemplateEngine
from litestar.template.config import TemplateConfig
from pytest import TempPathFactory

from litestar_vite._compat import HAS_V3_DI
from litestar_vite.config import PathConfig, RuntimeConfig, ViteConfig

here = Path(__file__).parent

LITESTAR_ACCEPTS_LOGGING_CONFIG: bool = "logging_config" in inspect.signature(Litestar.__init__).parameters


def provide_dependency(key: str, fn: Callable[..., Any]) -> Any:
    """Build a handler-scoped named dependency for Litestar 2 and Litestar 3 tests.

    Args:
        key: Dependency key used in the ``dependencies`` mapping.
        fn: Dependency provider callable or async generator.

    Returns:
        A ``litestar.di.Provider`` on Litestar 3 or ``litestar.di.Provide`` on Litestar 2.
    """
    provider_cls = getattr(litestar_di, "Provider", None) if HAS_V3_DI else None
    if provider_cls is not None:
        return provider_cls(fn, key=key, scope="handler")
    return Provide(fn)


def optional_logging_config_kwargs() -> dict[str, Any]:
    """Return ``logging_config=None`` kwargs when supported by the installed Litestar.

    Returns:
        Keyword arguments dict suitable for unpacking into ``Litestar(...)``.
    """
    return {"logging_config": None} if LITESTAR_ACCEPTS_LOGGING_CONFIG else {}


def unwrap_websocket_disconnect(exc: BaseException) -> WebSocketDisconnect | None:
    """Return a nested ``WebSocketDisconnect`` from direct or grouped exceptions.

    Args:
        exc: Caught exception or exception group.

    Returns:
        The first ``WebSocketDisconnect`` found, or ``None``.
    """
    if isinstance(exc, WebSocketDisconnect):
        return exc
    nested = getattr(exc, "exceptions", None)
    if isinstance(nested, tuple):
        for child in nested:
            if isinstance(child, BaseException):
                match = unwrap_websocket_disconnect(child)
                if match is not None:
                    return match
    return None


# Environment variables that may affect test behavior - clear before each test
_VITE_ENV_VARS = [
    "VITE_PORT",
    "VITE_HOST",
    "VITE_PROTOCOL",
    "VITE_DEV_MODE",
    "VITE_HOT_RELOAD",
    "VITE_PROXY_MODE",
    "VITE_ALLOW_REMOTE",
    "VITE_HEALTH_CHECK",
    "LITESTAR_PORT",
    "LITESTAR_DEBUG",
    "LITESTAR_VITE_RUNTIME",
    "LITESTAR_VITE_INSTALL_CMD",
    "VITE_HTTP_BACKEND",
    "ASSET_URL",
    "LITESTAR_VITE_CONFIG_PATH",
]


@pytest.fixture(autouse=True)
def clean_vite_env(tmp_path_factory: TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Clear Vite-related env vars and bridge cache before each test for isolation.

    Also points ``LITESTAR_VITE_CONFIG_PATH`` at a guaranteed-missing path so
    the bridge-config CWD fallback never picks up a developer's stray
    ``.litestar.json`` from the repo root mid-test.

    Returns:
        The result.
    """
    from litestar_vite.utils import read_bridge_config

    for var in _VITE_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    sentinel = tmp_path_factory.mktemp("no-bridge") / "missing.json"
    monkeypatch.setenv("LITESTAR_VITE_CONFIG_PATH", str(sentinel))
    read_bridge_config.cache_clear()
    yield
    read_bridge_config.cache_clear()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def tmp_path(tmp_path_factory: TempPathFactory) -> Generator[Path, None, None]:
    base_dir = tmp_path_factory.getbasetemp()
    tmp_path = tmp_path_factory.mktemp("pytest")
    yield tmp_path
    if base_dir.exists():
        shutil.rmtree(base_dir, ignore_errors=True)


@pytest.fixture
def test_app_path() -> Generator[Path, None, None]:
    yield Path(here / "test_app" / "web")


@pytest.fixture
def template_config(test_app_path: Path) -> Generator[TemplateConfig[JinjaTemplateEngine], None, None]:
    yield TemplateConfig(engine=JinjaTemplateEngine(directory=test_app_path / "templates"))


# Define a fixture for ViteConfig
@pytest.fixture
def vite_config(test_app_path: Path) -> Generator[ViteConfig, None, None]:
    # Mock the ViteConfig with necessary attributes for testing
    yield ViteConfig(
        paths=PathConfig(bundle_dir=test_app_path / "public", resource_dir=test_app_path / "resources"),
        runtime=RuntimeConfig(dev_mode=True),
    )
