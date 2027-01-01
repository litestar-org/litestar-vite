"""Selectable HTTP client backend helpers for development and IPC traffic."""

import importlib
import os
import sys
from typing import Any, Literal, cast

from litestar_vite.exceptions import MissingDependencyError

__all__ = (
    "HTTP_CLIENT_LOGGERS",
    "VALID_HTTP_BACKENDS",
    "HttpBackend",
    "create_async_http_client",
    "create_sync_http_client",
    "format_http_url",
    "http_error_types",
    "infer_http_backend",
    "is_connect_error",
    "is_http_status_error",
    "is_timeout_error",
    "load_http_module",
    "resolve_http_backend",
)

HttpBackend = Literal["httpx", "httpx2"]

VALID_HTTP_BACKENDS: frozenset[str] = frozenset({"httpx", "httpx2"})

HTTP_CLIENT_LOGGERS: tuple[str, ...] = ("httpx", "httpcore", "httpx2")

_VALID_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})


def resolve_http_backend(value: str | None = None) -> HttpBackend:
    """Resolve and validate the configured HTTP client backend name.

    Reads ``VITE_HTTP_BACKEND`` when ``value`` is ``None``, defaulting to ``"httpx"``.

    Args:
        value: Optional explicit backend name.

    Returns:
        Validated backend name (``"httpx"`` or ``"httpx2"``).

    Raises:
        ValueError: If the backend name is not supported.
    """
    raw = os.getenv("VITE_HTTP_BACKEND", "httpx") if value is None else value
    normalized = raw.strip().lower()
    if normalized not in VALID_HTTP_BACKENDS:
        allowed = ", ".join(sorted(VALID_HTTP_BACKENDS))
        msg = f"Invalid HTTP backend {raw!r}. Expected one of: {allowed}."
        raise ValueError(msg)
    return cast("HttpBackend", normalized)


def load_http_module(backend: HttpBackend = "httpx") -> Any:
    """Lazily import the selected HTTP client library.

    Args:
        backend: Backend name to import (``"httpx"`` or ``"httpx2"``).

    Returns:
        The imported HTTP client module.

    Raises:
        ValueError: If ``backend`` is not supported.
        MissingDependencyError: If the requested package is not installed.
    """
    resolved = resolve_http_backend(backend)
    try:
        return importlib.import_module(resolved)
    except ImportError as exc:
        raise MissingDependencyError(package=resolved, extra=resolved) from exc


def infer_http_backend(client: Any, default: HttpBackend = "httpx") -> HttpBackend:
    """Infer the HTTP client backend from an instantiated client object.

    Args:
        client: Existing sync or async HTTP client instance.
        default: Fallback backend when the client module is not a supported backend.

    Returns:
        Detected backend name or ``default``.
    """
    root_module = type(client).__module__.split(".", maxsplit=1)[0]
    if root_module in VALID_HTTP_BACKENDS:
        return cast("HttpBackend", root_module)
    return default


def format_http_url(*, scheme: str, host: str, port: int, path: str) -> str:
    """Build an HTTP or HTTPS URL without importing an HTTP client library.

    IPv6 literals are wrapped in brackets, normalizing any existing brackets.

    Args:
        scheme: URL scheme (``"http"`` or ``"https"``).
        host: Hostname or IP address.
        port: TCP port number.
        path: Endpoint path, prefixed with ``/`` if absent.

    Returns:
        Formatted URL string.

    Raises:
        ValueError: If ``scheme`` is not ``"http"`` or ``"https"``.
    """
    if scheme not in _VALID_URL_SCHEMES:
        msg = "SSR transport scheme must be http or https"
        raise ValueError(msg)
    normalized_path = path if path.startswith("/") else f"/{path}"
    clean_host = host.strip().strip("[]")
    formatted_host = f"[{clean_host}]" if ":" in clean_host else clean_host
    return f"{scheme}://{formatted_host}:{port}{normalized_path}"


def create_async_http_client(
    backend: HttpBackend = "httpx",
    *,
    http2: bool = False,
    timeout: float | None = None,
    max_keepalive: int | None = None,
    max_connections: int | None = None,
    keepalive_expiry: float | None = None,
    trust_env: bool = False,
) -> Any:
    """Create an async client for the selected HTTP backend.

    Args:
        backend: Backend name (``"httpx"`` or ``"httpx2"``).
        http2: Whether to enable HTTP/2 support.
        timeout: Optional request timeout in seconds.
        max_keepalive: Optional maximum keep-alive connections.
        max_connections: Optional maximum total connections.
        keepalive_expiry: Optional keep-alive expiry in seconds.
        trust_env: Whether to honor environment proxy settings.

    Returns:
        An ``AsyncClient`` instance from the selected backend.
    """
    module = load_http_module(backend)
    kwargs: dict[str, Any] = {"trust_env": trust_env}
    if http2:
        kwargs["http2"] = True
    if timeout is not None:
        kwargs["timeout"] = module.Timeout(timeout)
    limits_kwargs: dict[str, Any] = {}
    if max_keepalive is not None:
        limits_kwargs["max_keepalive_connections"] = max_keepalive
    if max_connections is not None:
        limits_kwargs["max_connections"] = max_connections
    if keepalive_expiry is not None:
        limits_kwargs["keepalive_expiry"] = keepalive_expiry
    if limits_kwargs:
        kwargs["limits"] = module.Limits(**limits_kwargs)
    return module.AsyncClient(**kwargs)


def create_sync_http_client(backend: HttpBackend = "httpx", *, timeout: float = 5.0, trust_env: bool = False) -> Any:
    """Create a synchronous client for the selected HTTP backend.

    Args:
        backend: Backend name (``"httpx"`` or ``"httpx2"``).
        timeout: Request timeout in seconds.
        trust_env: Whether to honor environment proxy settings.

    Returns:
        A ``Client`` instance from the selected backend.
    """
    module = load_http_module(backend)
    return module.Client(timeout=timeout, trust_env=trust_env)


def http_error_types(backend: HttpBackend = "httpx") -> tuple[type[BaseException], ...]:
    """Return base HTTP error types for ``backend`` if its module is already loaded.

    Avoids triggering imports when checking exception tuples on cold paths or
    after a dependency import failure.

    Args:
        backend: Backend name (``"httpx"`` or ``"httpx2"``).

    Returns:
        A tuple containing the backend's ``HTTPError`` type, or an empty tuple
        when the module is not loaded.
    """
    resolved = resolve_http_backend(backend)
    module = sys.modules.get(resolved)
    if module is None:
        return ()
    error_type = getattr(module, "HTTPError", None)
    return (error_type,) if isinstance(error_type, type) and issubclass(error_type, BaseException) else ()


def _is_backend_exception(exc: BaseException, attr_name: str) -> bool:
    """Check whether ``exc`` matches ``attr_name`` on its already-loaded backend module."""
    root_module = type(exc).__module__.split(".", maxsplit=1)[0]
    if root_module not in VALID_HTTP_BACKENDS:
        return False
    module = sys.modules.get(root_module)
    if module is None:
        return False
    error_type = getattr(module, attr_name, None)
    return isinstance(error_type, type) and issubclass(error_type, BaseException) and isinstance(exc, error_type)


def is_connect_error(exc: BaseException) -> bool:
    """Return True when ``exc`` is a ``ConnectError`` from a loaded HTTP backend."""
    return _is_backend_exception(exc, "ConnectError")


def is_timeout_error(exc: BaseException) -> bool:
    """Return True when ``exc`` is a ``TimeoutException`` from a loaded HTTP backend."""
    return _is_backend_exception(exc, "TimeoutException")


def is_http_status_error(exc: BaseException) -> bool:
    """Return True when ``exc`` is an ``HTTPStatusError`` from a loaded HTTP backend."""
    return _is_backend_exception(exc, "HTTPStatusError")
