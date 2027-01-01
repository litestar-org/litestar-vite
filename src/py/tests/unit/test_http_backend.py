"""Unit tests for selectable HTTP client backend helpers and related routing checks."""

import importlib
import logging
import subprocess
import sys
from typing import Any, cast

import pytest

from litestar_vite import _http
from litestar_vite._http import HttpBackend
from litestar_vite.config import RuntimeConfig, ViteConfig
from litestar_vite.exceptions import MissingDependencyError
from litestar_vite.handler import AppHandler
from litestar_vite.plugin import _utils


def test_http_module_does_not_import_clients_at_import_time() -> None:
    """Importing litestar_vite._http must leave both httpx and httpx2 unloaded."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            ("import sys, litestar_vite._http; assert 'httpx' not in sys.modules; assert 'httpx2' not in sys.modules"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0


@pytest.mark.parametrize(
    ("explicit", "env_value", "expected"),
    [
        (None, None, "httpx"),
        (None, "httpx2", "httpx2"),
        (None, "  HTTPX2  ", "httpx2"),
        ("httpx", "httpx2", "httpx"),
        ("  HTTPX  ", None, "httpx"),
        ("httpx2", "httpx", "httpx2"),
    ],
)
def test_resolve_http_backend(
    monkeypatch: pytest.MonkeyPatch, explicit: str | None, env_value: str | None, expected: str
) -> None:
    """resolve_http_backend honors explicit values over VITE_HTTP_BACKEND and defaults to httpx."""
    if env_value is None:
        monkeypatch.delenv("VITE_HTTP_BACKEND", raising=False)
    else:
        monkeypatch.setenv("VITE_HTTP_BACKEND", env_value)

    assert _http.resolve_http_backend(explicit) == expected


@pytest.mark.parametrize("invalid_value", ["", "   ", "aiohttp", "urllib3"])
def test_resolve_http_backend_rejects_invalid_values(monkeypatch: pytest.MonkeyPatch, invalid_value: str) -> None:
    """Invalid explicit or environment backend names raise ValueError."""
    with pytest.raises(ValueError, match="Invalid HTTP backend"):
        _http.resolve_http_backend(invalid_value)

    monkeypatch.setenv("VITE_HTTP_BACKEND", invalid_value)
    with pytest.raises(ValueError, match="Invalid HTTP backend"):
        _http.resolve_http_backend(None)


@pytest.mark.parametrize("backend", ["httpx", "httpx2"])
def test_load_http_module_raises_missing_dependency_error_with_extra(
    monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    """Blocked HTTP backend imports raise MissingDependencyError naming the matching extra."""
    monkeypatch.setitem(sys.modules, backend, None)

    with pytest.raises(MissingDependencyError, match=rf"litestar-vite\[{backend}\]") as exc_info:
        _http.load_http_module(cast("HttpBackend", backend))

    assert backend in str(exc_info.value)


@pytest.mark.parametrize("backend", ["httpx", "httpx2"])
def test_create_clients_for_backend(backend: str) -> None:
    """Client factories return sync and async clients belonging to the requested backend."""
    module = importlib.import_module(backend)
    typed_backend = cast("HttpBackend", backend)
    sync_client = _http.create_sync_http_client(typed_backend, timeout=7.0, trust_env=False)
    async_client = _http.create_async_http_client(
        typed_backend,
        http2=False,
        timeout=12.0,
        max_keepalive=5,
        max_connections=10,
        keepalive_expiry=30.0,
        trust_env=False,
    )
    try:
        assert isinstance(sync_client, module.Client)
        assert isinstance(async_client, module.AsyncClient)
        assert _http.infer_http_backend(sync_client) == backend
        assert _http.infer_http_backend(async_client) == backend
        assert sync_client.timeout.read == 7.0
        assert async_client.timeout.read == 12.0
    finally:
        sync_client.close()


def test_infer_http_backend_falls_back_to_default() -> None:
    """Unknown client types return the supplied default backend."""
    assert _http.infer_http_backend(object()) == "httpx"
    assert _http.infer_http_backend(object(), default="httpx2") == "httpx2"


@pytest.mark.parametrize(
    ("scheme", "host", "port", "path", "expected"),
    [
        ("http", "127.0.0.1", 5173, "/__litestar_ssr__", "http://127.0.0.1:5173/__litestar_ssr__"),
        ("https", "::1", 5173, "rpc", "https://[::1]:5173/rpc"),
        ("https", "[::1]", 8443, "/rpc", "https://[::1]:8443/rpc"),
        ("http", "localhost", 3000, "/", "http://localhost:3000/"),
    ],
)
def test_format_http_url_valid(scheme: str, host: str, port: int, path: str, expected: str) -> None:
    """format_http_url normalizes IPv6 bracketing and leading slashes."""
    assert _http.format_http_url(scheme=scheme, host=host, port=port, path=path) == expected


@pytest.mark.parametrize("scheme", ["ftp", "ws", ""])
def test_format_http_url_rejects_invalid_scheme(scheme: str) -> None:
    """Non-HTTP schemes are rejected with ValueError."""
    with pytest.raises(ValueError, match="http or https"):
        _http.format_http_url(scheme=scheme, host="127.0.0.1", port=5173, path="/rpc")


def test_http_error_types_skips_unloaded_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """http_error_types returns an empty tuple when the backend module is not loaded."""
    monkeypatch.delitem(sys.modules, "httpx2", raising=False)
    assert _http.http_error_types("httpx2") == ()


@pytest.mark.parametrize("backend", ["httpx", "httpx2"])
def test_error_predicates_match_backend_exceptions(backend: str) -> None:
    """Exception predicates distinguish ConnectError, TimeoutException, and HTTPStatusError."""
    module = importlib.import_module(backend)
    request = module.Request("GET", "http://127.0.0.1:1/")
    response = module.Response(500, request=request)

    connect_exc = module.ConnectError("boom", request=request)
    timeout_exc = module.ReadTimeout("slow", request=request)
    status_exc = module.HTTPStatusError("err", request=request, response=response)

    assert _http.http_error_types(cast("HttpBackend", backend)) == (module.HTTPError,)
    assert _http.is_connect_error(connect_exc) is True
    assert _http.is_timeout_error(timeout_exc) is True
    assert _http.is_http_status_error(status_exc) is True
    assert _http.is_connect_error(ValueError("not http")) is False
    assert _http.is_timeout_error(ValueError("not http")) is False
    assert _http.is_http_status_error(ValueError("not http")) is False


def test_configure_proxy_logging_suppresses_all_http_loggers(monkeypatch: pytest.MonkeyPatch) -> None:
    """configure_proxy_logging sets WARNING on httpx, httpcore, httpx2, and websocket loggers."""
    monkeypatch.delenv("VITE_PROXY_DEBUG", raising=False)
    monkeypatch.setattr(_utils, "_vite_proxy_debug", None)

    for name in (*_http.HTTP_CLIENT_LOGGERS, "websockets", "uvicorn.protocols.websockets"):
        logging.getLogger(name).setLevel(logging.INFO)

    _utils.configure_proxy_logging()

    assert _http.HTTP_CLIENT_LOGGERS == ("httpx", "httpcore", "httpx2")
    for name in (*_http.HTTP_CLIENT_LOGGERS, "websockets", "uvicorn.protocols.websockets"):
        assert logging.getLogger(name).level == logging.WARNING


@pytest.mark.parametrize(
    ("spa_path", "include_root", "exclude_paths", "expected_paths"),
    [
        ("/", False, (), {"/", "/{path:path}"}),
        ("/", False, ("/",), {"/{path:path}"}),
        ("/app", False, ("/app",), {"/app/{path:path}"}),
        ("/app/", False, ("/app/", "/app/{path:path}"), None),
        ("/app", True, ("/", "/app/"), {"/app/{path:path}", "/{path:path}"}),
    ],
)
def test_app_handler_create_route_handler_exclude_paths(
    spa_path: str, include_root: bool, exclude_paths: tuple[str, ...], expected_paths: set[str] | None
) -> None:
    """AppHandler.create_route_handler excludes matching normalized paths and returns None when empty."""
    config = ViteConfig(
        mode="spa", spa_path=spa_path, include_root_spa_paths=include_root, runtime=RuntimeConfig(dev_mode=False)
    )
    handler: Any = AppHandler(config).create_route_handler(exclude_paths=exclude_paths)
    if expected_paths is None:
        assert handler is None
    else:
        assert handler is not None
        assert set(handler.paths) == expected_paths
