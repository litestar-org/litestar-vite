"""Utilities for logging, environment setup, and route detection."""

__all__ = (
    "build_litestar_route_prefixes",
    "check_h2_available",
    "configure_proxy_logging",
    "console",
    "create_proxy_client",
    "get_bridge_proxy_token",
    "get_litestar_route_prefixes",
    "infer_host_from_argv",
    "infer_port_from_argv",
    "is_litestar_route",
    "is_non_serving_assets_cli",
    "is_non_serving_context",
    "is_proxy_debug",
    "log_fail",
    "log_warn",
    "normalize_prefix",
    "pick_free_port",
    "resolve_litestar_version",
    "set_app_environment",
    "set_environment",
    "static_not_found_handler",
    "write_runtime_config_file",
)


import contextlib
import importlib.metadata
import logging
import os
import secrets
import sys
import tempfile
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast, overload
from urllib.parse import urlparse

import httpx2
from litestar import MediaType, Response
from litestar.config.csrf import CSRFConfig

from litestar_vite._compat import console, get_plugin
from litestar_vite.codegen import asyncapi_docs_paths
from litestar_vite.config import InertiaConfig, TypeGenConfig
from litestar_vite.utils import read_bridge_config

_CLICK_UNSET: Any = object()
click: Any = _CLICK_UNSET

if TYPE_CHECKING:
    from litestar import Litestar
    from litestar.connection import Request
    from litestar.exceptions import NotFoundException

    from litestar_vite.config import ViteConfig

_WARN = "[yellow]![/]"
_FAIL = "[red]x[/]"


_vite_proxy_debug: bool | None = None


def is_proxy_debug() -> bool:
    """Check if VITE_PROXY_DEBUG is enabled (cached).

    Returns:
        True if VITE_PROXY_DEBUG is set to a truthy value, else False.
    """
    global _vite_proxy_debug  # noqa: PLW0603
    if _vite_proxy_debug is None:
        _vite_proxy_debug = os.environ.get("VITE_PROXY_DEBUG", "").lower() in {"1", "true", "yes"}
    return _vite_proxy_debug


def configure_proxy_logging() -> None:
    """Suppress verbose proxy-related logging unless debug is enabled.

    Suppresses INFO-level logs from:
    - httpx2: logs every HTTP request
    - websockets: logs connection events
    - uvicorn.protocols.websockets: logs "connection open/closed"

    Only show these logs when VITE_PROXY_DEBUG is enabled.
    """

    if not is_proxy_debug():
        for logger_name in ("httpx2", "websockets", "uvicorn.protocols.websockets"):
            logging.getLogger(logger_name).setLevel(logging.WARNING)


configure_proxy_logging()


_h2_available: bool | None = None


def _check_h2_available() -> bool:
    """Check if the h2 package is installed for HTTP/2 support.

    Returns:
        True if h2 is installed, False otherwise.
    """
    global _h2_available  # noqa: PLW0603
    if _h2_available is None:
        try:
            __import__("h2")
            _h2_available = True
        except ImportError:
            _h2_available = False
    return _h2_available


def check_h2_available() -> bool:
    """Check whether optional HTTP/2 support is available."""
    return _check_h2_available()


def create_proxy_client(
    http2: bool = True,
    timeout: float = 30.0,
    max_keepalive: int = 20,
    max_connections: int = 40,
    keepalive_expiry: float = 60.0,
) -> "httpx2.AsyncClient":
    """Create the development HTTP client without environment proxy routing."""

    return httpx2.AsyncClient(
        http2=http2 and check_h2_available(),
        timeout=httpx2.Timeout(timeout),
        limits=httpx2.Limits(
            max_keepalive_connections=max_keepalive, max_connections=max_connections, keepalive_expiry=keepalive_expiry
        ),
        trust_env=False,
    )


def infer_port_from_argv() -> str | None:
    """Best-effort extraction of `--port/-p` from process argv.

    Returns:
        The port as a string if found, else None.
    """

    argv = sys.argv[1:]
    for i, arg in enumerate(argv):
        if arg in {"-p", "--port"} and i + 1 < len(argv) and argv[i + 1].isdigit():
            return argv[i + 1]
        if arg.startswith("--port="):
            _, _, value = arg.partition("=")
            if value.isdigit():
                return value
    return None


def infer_host_from_argv() -> str | None:
    """Best-effort extraction of ``--host/-H`` from process argv.

    Returns:
        The host string if found, else None.
    """
    argv = sys.argv[1:]
    for i, arg in enumerate(argv):
        if arg in {"-H", "--host"} and i + 1 < len(argv) and argv[i + 1]:
            return argv[i + 1]
        if arg.startswith("--host="):
            _, _, value = arg.partition("=")
            return value or None
    return None


def _normalize_port(value: Any) -> str | None:
    """Validate and normalize a TCP port value to a decimal string.

    Args:
        value: Candidate port value from Click params or ``LitestarEnv``.

    Returns:
        A valid port string in ``1..65535``, or ``None``.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 0 < value < 65536:
        return str(value)
    if isinstance(value, str) and value.isdigit() and 0 < int(value) < 65536:
        return value
    return None


def _is_tls_param_enabled(value: Any) -> bool:
    """Return whether a Click TLS certificate option carries a non-empty path.

    Args:
        value: Raw option value from ``click.Context.params``.

    Returns:
        ``True`` for non-empty strings or path-like values, otherwise ``False``.
    """
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, os.PathLike):
        return bool(os.fsdecode(cast("os.PathLike[Any]", value)).strip())
    return False


def _resolve_backend_port_from_env(vite_port: int | None = None) -> str | None:
    """Return the backend port from environment variables, ignoring Vite sidecar ports.

    Args:
        vite_port: Configured Vite dev server port to exclude when ``PORT`` mirrors it.

    Returns:
        The backend port string, or ``None`` when no non-sidecar port is set.
    """
    if litestar_port := os.environ.get("LITESTAR_PORT"):
        return litestar_port

    port = os.environ.get("PORT")
    if not port:
        return None

    sidecar_ports = {value for name in ("VITE_PORT", "NUXT_PORT", "NITRO_PORT") if (value := os.environ.get(name))}
    if vite_port is not None:
        sidecar_ports.add(str(vite_port))
    if port in sidecar_ports:
        return None
    return port


def _infer_bind_from_click_context() -> tuple[str | None, str | None, bool]:
    """Return the effective host, port, and TLS flag from an active Litestar ``run`` command.

    Falls back to ``host`` and ``port`` attributes on ``context.obj`` when Click
    ``params`` omit them (for example, custom wrapper commands using
    ``LitestarEnv``). Callable ``context.obj`` factories are left uninvoked.

    Returns:
        A ``(host, port, use_tls)`` tuple inferred from the active Click context.
    """
    click_module = sys.modules.get("click") if click is _CLICK_UNSET else click
    if click_module is None:
        return None, None, False
    context = click_module.get_current_context(silent=True)
    if context is None or (context.info_name != "run" and getattr(context.command, "name", None) != "run"):
        return None, None, False

    raw_params = getattr(context, "params", None)
    params: Mapping[str, Any] = cast("Mapping[str, Any]", raw_params) if isinstance(raw_params, Mapping) else {}
    context_obj = getattr(context, "obj", None)

    host_value = params.get("host")
    if not (isinstance(host_value, str) and host_value):
        host_value = getattr(context_obj, "host", None)
    host = host_value if isinstance(host_value, str) and host_value else None

    port = _normalize_port(params.get("port"))
    if port is None:
        port = _normalize_port(getattr(context_obj, "port", None))

    use_tls = (
        _is_tls_param_enabled(params.get("ssl_certfile"))
        or _is_tls_param_enabled(params.get("ssl_certificate"))
        or params.get("create_self_signed_cert") is True
    )
    return host, port, use_tls


def _resolve_litestar_bind(vite_port: int | None = None) -> tuple[str, str, str]:
    """Resolve the effective backend host, port, and scheme for frontend sidecars.

    Args:
        vite_port: Configured Vite dev server port to exclude when falling back to ``PORT``.

    Returns:
        A ``(host, port, scheme)`` tuple for the Litestar backend server.
    """
    context_host, context_port, context_tls = _infer_bind_from_click_context()
    host = context_host or os.environ.get("LITESTAR_HOST") or infer_host_from_argv() or "127.0.0.1"
    port = context_port or _resolve_backend_port_from_env(vite_port=vite_port) or infer_port_from_argv() or "8000"
    scheme = "https" if context_tls else "http"
    return host, str(port), scheme


def is_non_serving_assets_cli() -> bool:
    """Return True when running CLI assets commands that don't start a server.

    This suppresses dev-proxy setup/logging for commands like `assets build`
    where only a Vite build is performed and no proxy should be initialized.

    Returns:
        True when the current process is running a non-serving `litestar assets ...` command, otherwise False.
    """

    argv_str = " ".join(sys.argv)
    non_serving_commands = (
        " assets build",
        " assets serve",
        " assets install",
        " assets deploy",
        " assets doctor",
        " assets generate-types",
        " assets export-routes",
        " assets status",
        " assets init",
    )
    return any(cmd in argv_str for cmd in non_serving_commands)


def is_non_serving_context() -> bool:
    """Return True for high-confidence non-HTTP-serving process contexts.

    This is used only when ViteConfig.enabled is left in auto mode. Ambiguous
    contexts should opt out explicitly with ``enabled=False`` or ``VITE_ENABLED=false``.
    """
    return is_non_serving_assets_cli()


logger = logging.getLogger("litestar_vite")


def log_warn(message: str, *, level: str = "normal") -> None:
    """Print a warning message with consistent styling, or log if non-TTY."""
    if level == "quiet":
        return
    if getattr(console, "is_terminal", False):
        console.print(f"{_WARN} {message}")
    else:
        logger.warning(message)


def log_fail(message: str) -> None:
    """Print an error message with consistent styling, or log if non-TTY."""
    if getattr(console, "is_terminal", False):
        console.print(f"{_FAIL} {message}")
    else:
        logger.error(message)


def _path_for_bridge(path: Path, root_dir: Path) -> str:
    """Convert a path to a relative string for the JS bridge config.

    The JavaScript plugin expects relative paths without leading slashes
    and using forward slashes for cross-platform consistency.
    This function converts absolute paths to relative paths (relative to root_dir)
    when possible.

    Args:
        path: The path to convert.
        root_dir: The project root directory.

    Returns:
        A relative path string suitable for .litestar.json using forward slashes.
        If the path cannot be made relative (outside root_dir), returns
        a relative path using os.path.relpath (e.g., "../external").
    """
    if not path.is_absolute():
        return str(path).lstrip("/").replace("\\", "/")

    resolved_path = path.resolve()
    resolved_root = root_dir.resolve()
    try:
        relative = resolved_path.relative_to(resolved_root)
        return str(relative).replace("\\", "/")
    except ValueError:
        return os.path.relpath(resolved_path, resolved_root).replace("\\", "/")


def _normalize_browser_host(host: str) -> str:
    """Return a host safe to emit into browser-facing URLs."""
    normalized = host.strip()
    if normalized in {"0.0.0.0", "::", "[::]"}:  # noqa: S104
        return "localhost"
    if ":" in normalized and not normalized.startswith("["):
        return f"[{normalized}]"
    return normalized


def _normalize_browser_url(url: str) -> str:
    """Normalize bind-only hosts in URLs meant for browser navigation."""
    from urllib.parse import urlsplit, urlunsplit

    try:
        parsed = urlsplit(url)
    except ValueError:
        return url

    if not parsed.scheme or not parsed.netloc or parsed.hostname is None:
        return url

    host = _normalize_browser_host(parsed.hostname)
    if host == parsed.hostname:
        return url

    try:
        port = parsed.port
    except ValueError:
        return url

    userinfo = ""
    if parsed.username:
        userinfo = parsed.username
        if parsed.password:
            userinfo = f"{userinfo}:{parsed.password}"
        userinfo = f"{userinfo}@"

    netloc = f"{userinfo}{host}"
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _derive_bridge_app_url(vite_port: int | None = None) -> str | None:
    """Derive the canonical backend URL for the JS bridge config.

    Args:
        vite_port: Configured Vite dev server port to exclude when falling back to ``PORT``.

    Returns:
        The explicit ``APP_URL`` value, a host/port-derived URL, or ``None``
        when no backend address is available.
    """
    if explicit := os.environ.get("APP_URL"):
        return _normalize_browser_url(explicit)

    host = os.environ.get("LITESTAR_HOST")
    port = _resolve_backend_port_from_env(vite_port=vite_port)
    if not host and not port:
        return None
    _, _, use_tls = _infer_bind_from_click_context()
    scheme = "https" if use_tls else "http"
    return f"{scheme}://{_normalize_browser_host(host or '127.0.0.1')}:{port or '8000'}"


_DEFAULT_PORT_BY_SCHEME = {"http": 80, "https": 443}


def _derive_bridge_litestar_port(vite_port: int | None = None) -> int | None:
    """Derive the Litestar listen port for the JS bridge config.

    Framework integrations need this to route HMR WebSockets through the Litestar port,
    enforcing the single-port-via-ASGI contract (browser must never see the framework
    dev server's port).

    Resolution order:
        1. ``APP_URL`` env var (parsed for explicit port; default 80/443 by scheme).
        2. ``LITESTAR_PORT`` / non-sidecar ``PORT`` env var.
        3. ``None`` when no signal is available.

    Args:
        vite_port: Configured Vite dev server port to exclude when falling back to ``PORT``.

    Returns:
        The port number as an integer, or None when no port information is available.

    """
    if explicit := os.environ.get("APP_URL"):
        parsed = urlparse(explicit)
        try:
            port = parsed.port
        except ValueError:
            pass
        else:
            if port is not None:
                return port
            if parsed.scheme in _DEFAULT_PORT_BY_SCHEME:
                return _DEFAULT_PORT_BY_SCHEME[parsed.scheme]

    raw = _resolve_backend_port_from_env(vite_port=vite_port)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


@lru_cache(maxsize=1)
def _get_or_create_bridge_proxy_token() -> str:
    """Return the per-process bridge proxy token, generating one on first use.

    Returns:
        A URL-safe token reused across repeat runtime config writes in this process.
    """
    return secrets.token_urlsafe(32)


def _write_all_bytes(fd: int, content: bytes, path: Path) -> None:
    """Write all bytes to an open file descriptor, raising on zero-length writes."""
    view = memoryview(content)
    written = 0
    while written < len(view):
        chunk = os.write(fd, view[written:])
        if chunk <= 0:
            msg = f"Failed to write runtime config file: {path}"
            raise OSError(msg)
        written += chunk


def _write_runtime_config_atomic(path: Path, content: bytes) -> bool:
    """Atomically write ``.litestar.json`` with ``0o600`` POSIX permissions.

    Ensures a trailing newline, skips rewriting when content matches while still
    tightening POSIX permissions to ``0o600`` on a best-effort basis (a file the
    process does not own or a read-only filesystem leaves the mode as is), writes
    through a same-directory temporary file using ``os.fchmod`` when available,
    and clears the cached bridge config upon replacement.

    Args:
        path: Target runtime config file path.
        content: Serialized JSON bytes to persist.

    Returns:
        ``True`` if the file was rewritten, ``False`` if unchanged.
    """
    content_bytes = content if content.endswith(b"\n") else content + b"\n"
    if path.exists():
        try:
            existing = path.read_bytes()
        except OSError:
            existing = None
        if existing == content_bytes:
            if os.name == "posix":
                with contextlib.suppress(OSError):
                    if (path.stat().st_mode & 0o777) != 0o600:
                        path.chmod(0o600)
            return False

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    tmp_path = Path(tmp_name)
    fchmod = getattr(os, "fchmod", None)
    closed = False
    try:
        if callable(fchmod):
            fchmod(fd, 0o600)
        _write_all_bytes(fd, content_bytes, path)
        os.close(fd)
        closed = True
        tmp_path.replace(path)
    except BaseException:
        if not closed:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise

    if os.name == "posix" and not callable(fchmod):
        path.chmod(0o600)

    cache_clear = getattr(read_bridge_config, "cache_clear", None)
    if callable(cache_clear):
        cache_clear()
    return True


def get_bridge_proxy_token(path: Path | None = None) -> str | None:
    """Return the per-run proxy token from ``.litestar.json``, if present.

    Args:
        path: Optional explicit path to ``.litestar.json``. When omitted,
            resolution follows ``read_bridge_config``.

    Returns:
        The non-empty ``proxyToken`` string when present, otherwise ``None``.
    """
    bridge = read_bridge_config(path)
    if bridge is not None and isinstance(token := bridge.get("proxyToken"), str) and bool(token):
        return token
    return None


@overload
def write_runtime_config_file(
    config: "ViteConfig",
    *,
    asset_url_override: str | None = None,
    csrf_cookie_name: str | None = None,
    csrf_header_name: str | None = None,
    proxy_token: str | None = None,
) -> str: ...


@overload
def write_runtime_config_file(
    config: "ViteConfig",
    *,
    asset_url_override: str | None = None,
    csrf_cookie_name: str | None = None,
    csrf_header_name: str | None = None,
    proxy_token: str | None = None,
    return_status: bool,
) -> tuple[str, bool]: ...


def write_runtime_config_file(
    config: "ViteConfig",
    *,
    asset_url_override: str | None = None,
    csrf_cookie_name: str | None = None,
    csrf_header_name: str | None = None,
    proxy_token: str | None = None,
    return_status: bool = False,
) -> str | tuple[str, bool]:
    """Write a JSON handoff file for the Vite plugin and return its path.

    The runtime config file is read by the JS plugin. We serialize with Litestar's JSON encoder for
    consistency and format output deterministically for easier debugging.

    A bridge token is generated only in development mode, where the Vite dev
    server verifies it. Outside development mode the token already stored in
    the file is carried over, so repeat writes from production workers and
    CLI commands leave an unchanged file untouched.

    Returns:
        The path to the written config file, or a ``(path, changed)`` tuple when
        ``return_status`` is ``True``.
    """
    import msgspec
    from litestar.serialization import encode_json

    root = config.root_dir or Path.cwd()
    path = Path(root) / ".litestar.json"
    types = config.types if isinstance(config.types, TypeGenConfig) else None
    resource_dir_value = _path_for_bridge(config.resource_dir, root)
    bundle_dir_value = _path_for_bridge(config.bundle_dir, root)
    static_dir_value = _path_for_bridge(config.static_dir, root)
    ssr_out_dir_value = _path_for_bridge(config.ssr_output_dir, root) if config.ssr_output_dir else None

    litestar_version = os.environ.get("LITESTAR_VERSION") or resolve_litestar_version()

    deploy_asset_url = None
    deploy = config.deploy_config
    if deploy is not None and deploy.asset_url:
        deploy_asset_url = deploy.asset_url

    if proxy_token is not None:
        resolved_token: str | None = proxy_token
    elif config.is_dev_mode:
        resolved_token = _get_or_create_bridge_proxy_token()
    else:
        resolved_token = get_bridge_proxy_token(path)

    payload = {
        "assetUrl": config.asset_url,
        "deployAssetUrl": deploy_asset_url,
        "appUrl": _derive_bridge_app_url(vite_port=config.port),
        "litestarPort": _derive_bridge_litestar_port(vite_port=config.port),
        "bundleDir": bundle_dir_value,
        "hotFile": config.hot_file,
        "resourceDir": resource_dir_value,
        "staticDir": static_dir_value,
        "manifest": config.manifest_name,
        "mode": config.mode,
        "proxyMode": config.proxy_mode,
        "csrfCookieName": csrf_cookie_name,
        "csrfHeaderName": csrf_header_name,
        "proxyToken": resolved_token,
        "port": config.port,
        "host": config.host,
        "ssrOutDir": ssr_out_dir_value,
        "types": {
            "enabled": True,
            "output": _path_for_bridge(types.output, root),
            "openapiPath": _path_for_bridge(cast("Path", types.openapi_path), root),
            "routesPath": _path_for_bridge(cast("Path", types.routes_path), root),
            "pagePropsPath": _path_for_bridge(cast("Path", types.page_props_path), root),
            "routesTsPath": _path_for_bridge(types.routes_ts_path, root) if types.routes_ts_path else None,
            "schemasTsPath": _path_for_bridge(types.schemas_ts_path, root) if types.schemas_ts_path else None,
            "asyncapiPath": _path_for_bridge(types.asyncapi_path, root) if types.asyncapi_path else None,
            "channelsTsPath": _path_for_bridge(types.channels_ts_path, root) if types.channels_ts_path else None,
            "generateZod": types.generate_zod,
            "generateSdk": types.generate_sdk,
            "generateRoutes": types.generate_routes,
            "generatePageProps": types.generate_page_props,
            "generateChannels": types.generate_channels,
            "generateSchemas": types.generate_schemas,
            "globalRoute": types.global_route,
            "failOnError": types.fail_on_error,
        }
        if types
        else None,
        "logging": {
            "level": config.logging_config.level,
            "showPathsAbsolute": config.logging_config.show_paths_absolute,
            "suppressNpmOutput": config.logging_config.suppress_npm_output,
            "suppressViteBanner": config.logging_config.suppress_vite_banner,
            "timestamps": config.logging_config.timestamps,
        },
        "spa": {"useScriptElement": config.inertia.use_script_element}
        if isinstance(config.inertia, InertiaConfig)
        else None,
        "executor": config.runtime.executor,
        "litestarVersion": litestar_version,
        "staticProps": config.static_props or None,
    }

    content = msgspec.json.format(encode_json(payload), indent=2)
    changed = _write_runtime_config_atomic(path, content)
    if return_status:
        return str(path), changed
    return str(path)


def set_environment(config: "ViteConfig", asset_url_override: str | None = None, app: "Litestar | None" = None) -> None:
    """Configure environment variables for Vite integration.

    Sets environment variables that can be used by both the Python backend
    and the Vite frontend during development.

    Args:
        config: The Vite configuration.
        asset_url_override: Optional asset URL to force (e.g., CDN base during build).
        app: Optional Litestar app supplying the configured CSRF names.
    """
    litestar_version = os.environ.get("LITESTAR_VERSION") or resolve_litestar_version()
    asset_url = asset_url_override or config.asset_url
    if asset_url:
        os.environ.setdefault("ASSET_URL", asset_url)
    if config.base_url:
        os.environ.setdefault("VITE_BASE_URL", config.base_url)

    backend_host, backend_port, backend_scheme = _resolve_litestar_bind(vite_port=config.port)
    os.environ["LITESTAR_HOST"] = backend_host
    os.environ["LITESTAR_PORT"] = backend_port
    os.environ.setdefault("APP_URL", f"{backend_scheme}://{_normalize_browser_host(backend_host)}:{backend_port}")

    os.environ.setdefault("VITE_PROTOCOL", config.protocol)
    if config.proxy_mode is not None:
        os.environ.setdefault("VITE_PROXY_MODE", config.proxy_mode)

    os.environ.setdefault("VITE_HOST", config.host)
    os.environ.setdefault("VITE_PORT", str(config.port))
    os.environ.setdefault("NUXT_HOST", config.host)
    os.environ.setdefault("NUXT_PORT", str(config.port))
    os.environ.setdefault("NITRO_HOST", config.host)
    os.environ.setdefault("NITRO_PORT", str(config.port))
    os.environ.setdefault("HOST", config.host)
    os.environ.setdefault("PORT", str(config.port))

    os.environ["LITESTAR_VERSION"] = litestar_version
    os.environ.setdefault("LITESTAR_VITE_RUNTIME", config.runtime.executor or "node")
    os.environ.setdefault("LITESTAR_VITE_INSTALL_CMD", " ".join(config.install_command))

    if config.is_dev_mode:
        os.environ.setdefault("VITE_DEV_MODE", str(config.is_dev_mode))

    raw_csrf = getattr(app, "csrf_config", None) if app is not None else None
    csrf_config = raw_csrf if isinstance(raw_csrf, CSRFConfig) else None
    csrf_cookie_name = csrf_config.cookie_name if csrf_config is not None else None
    csrf_header_name = csrf_config.header_name if csrf_config is not None else None
    config_path = write_runtime_config_file(
        config, csrf_cookie_name=csrf_cookie_name, csrf_header_name=csrf_header_name
    )
    os.environ["LITESTAR_VITE_CONFIG_PATH"] = config_path


def set_app_environment(app: "Litestar") -> None:
    """Set environment variables derived from the Litestar app instance.

    This is called after set_environment() once the app is available,
    to export app-specific configuration like OpenAPI paths.

    Args:
        app: The Litestar application instance.
    """
    openapi_config = getattr(app, "openapi_config", None)
    if openapi_config is not None and isinstance(openapi_config.path, str) and openapi_config.path:
        os.environ.setdefault("LITESTAR_OPENAPI_PATH", openapi_config.path)


def resolve_litestar_version() -> str:
    """Return the installed Litestar version string.

    Returns:
        The installed Litestar version, or "unknown" when unavailable.
    """
    try:
        return importlib.metadata.version("litestar")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def pick_free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def normalize_prefix(prefix: str) -> str:
    if not prefix.startswith("/"):
        prefix = f"/{prefix}"
    if not prefix.endswith("/"):
        prefix = f"{prefix}/"
    return prefix


def _normalize_route_prefix(prefix: str) -> str | None:
    """Normalize route prefixes for SPA/proxy route exclusion."""
    normalized = prefix.strip()
    if not normalized:
        return None
    if not normalized.startswith("/"):
        normalized = f"/{normalized}"
    normalized = normalized.rstrip("/")
    return normalized or None


def _route_is_vite_internal(route: Any) -> bool:
    """Return whether a route belongs to the Vite SPA handler or static router.

    Litestar exposes a single ``route_handler`` on most route types and a list on
    HTTPRoute; check both to stay version-agnostic.
    """
    handlers = getattr(route, "route_handlers", None)
    if not handlers:
        single = getattr(route, "route_handler", None)
        handlers = [single] if single is not None else []
    for handler in handlers:
        opt = getattr(handler, "opt", None)
        if opt and ("_vite_spa_handler" in opt or opt.get("_vite_static_handler")):
            return True
    return False


def build_litestar_route_prefixes(app: "Litestar", extra_route_prefixes: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Build Litestar route prefixes from registered routes and explicit configuration.

    This function collects all registered route paths from the Litestar application.

    Includes:
    - All registered Litestar route paths
    - OpenAPI schema/docs paths registered by Litestar
    - AsyncAPI documentation paths (when an AsyncAPI plugin is registered)
    - Explicit RuntimeConfig.extra_route_prefixes values

    Args:
        app: The Litestar application instance.
        extra_route_prefixes: Explicit backend prefixes configured on VitePlugin.

    Returns:
        A tuple of route prefix strings (without trailing slashes).
    """
    from litestar.routes import WebSocketRoute

    prefixes: list[str] = []
    has_root_route = False
    for route in app.routes:
        if isinstance(route, WebSocketRoute):
            continue
        if _route_is_vite_internal(route):
            continue
        prefix = _normalize_route_prefix(route.path)
        if prefix is not None:
            prefixes.append(prefix)
            segments = prefix.split("/")
            static_segments = [segment for segment in segments if segment and not segment.startswith("{")]
            parameter_index = next((index for index, segment in enumerate(segments) if segment.startswith("{")), None)
            if parameter_index is not None and static_segments:
                static_prefix = _normalize_route_prefix("/".join(segments[:parameter_index]))
                if static_prefix is not None:
                    prefixes.append(static_prefix)
        elif route.path == "/":
            has_root_route = True

    openapi_config = getattr(app, "openapi_config", None)
    if openapi_config is not None:
        schema_path = openapi_config.path
        if schema_path:
            prefix = _normalize_route_prefix(schema_path)
            if prefix is not None:
                prefixes.append(prefix)

    for asyncapi_path in asyncapi_docs_paths(app):
        prefix = _normalize_route_prefix(asyncapi_path)
        if prefix is not None:
            prefixes.append(prefix)

    prefixes.extend(
        prefix for raw_prefix in extra_route_prefixes if (prefix := _normalize_route_prefix(raw_prefix)) is not None
    )

    unique_prefixes = sorted(set(prefixes), key=len, reverse=True)
    if has_root_route:
        unique_prefixes.append("/")
    return tuple(unique_prefixes)


def get_litestar_route_prefixes(app: "Litestar") -> tuple[str, ...]:
    """Return route prefixes, using VitePlugin-owned caching when available.

    Args:
        app: The Litestar application instance.

    Returns:
        A tuple of route prefix strings (without trailing slashes).
    """
    from litestar_vite.plugin._core import VitePlugin

    plugin = get_plugin(app, VitePlugin)
    result = build_litestar_route_prefixes(app) if plugin is None else plugin.get_route_prefixes(app)

    if is_proxy_debug():
        console.print(f"[dim][route-detection] Cached prefixes: {result}[/]")

    return result


def is_litestar_route(path: str, app: "Litestar") -> bool:
    """Check if a path matches a registered Litestar route.

    This function determines if a request path should be handled by Litestar
    rather than proxied to the Vite dev server or served as SPA content.

    A path matches if it equals a registered prefix or starts with prefix + "/".

    Args:
        path: The request path to check (e.g., "/schema", "/api/users").
        app: The Litestar application instance.

    Returns:
        True if the path matches a Litestar route, False otherwise.
    """
    excluded = get_litestar_route_prefixes(app)
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in excluded)


def static_not_found_handler(_request: "Request[Any, Any, Any]", _exc: "NotFoundException") -> Response[bytes]:
    """Return an empty plain-text 404 response for static files routing misses.

    Returns:
        An empty 404 response with a ``text/plain`` media type.
    """
    return Response(status_code=404, content=b"", media_type=MediaType.TEXT)
