"""SPA mode handler for Vite integration.

This module provides :class:`~litestar_vite.handler.AppHandler` which manages serving
the Single Page Application (SPA) HTML in both development and production modes.

In dev mode, it proxies requests to the Vite dev server for HMR support.
In production, it serves the built index.html with async caching.
"""

import logging
import time
from contextlib import suppress
from functools import lru_cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, overload

import anyio
from litestar import HttpMethod, get, route
from litestar.exceptions import ImproperlyConfiguredException, NotFoundException, SerializationException
from litestar.serialization import decode_json, encode_json

from litestar_vite._compat import get_csrf_token
from litestar_vite._http import create_sync_http_client, http_error_types
from litestar_vite.config import InertiaConfig
from litestar_vite.handler._routing import spa_cache_key_builder, spa_handler_dev, spa_handler_prod
from litestar_vite.html_transform import (
    escape_json_for_html,
    inject_head_script,
    inject_page_script,
    inject_vite_dev_scripts,
    set_data_attribute,
    transform_asset_urls,
)
from litestar_vite.loader import ViteAssetLoader, post_vite_transform_index_sync
from litestar_vite.plugin._static import (
    _is_blocked_normalized_static_path,
    _normalize_static_relative_path,
    build_blocked_static_paths,
)
from litestar_vite.utils import get_static_resource_path, read_hotfile_url

if TYPE_CHECKING:
    from collections.abc import Collection

    from litestar.config.csrf import CSRFConfig
    from litestar.connection import Request
    from litestar.handlers.http_handlers import HTTPRouteHandler
    from litestar.types import Guard

    from litestar_vite._http import HttpBackend
    from litestar_vite.config import SPAConfig, ViteConfig
    from litestar_vite.plugin._static import StaticFilesConfig

logger = logging.getLogger("litestar_vite")

_SERVER_STARTING_PATH = get_static_resource_path("server-starting.html")


@lru_cache(maxsize=1)
def _load_server_starting_template() -> str:
    """Load the server starting HTML template once."""
    try:
        return _SERVER_STARTING_PATH.read_text()
    except (FileNotFoundError, IsADirectoryError, OSError):
        logger.warning("Server starting page not found at %s", _SERVER_STARTING_PATH)
        return """<!DOCTYPE html>
<html><head><meta http-equiv="refresh" content="2"><title>Starting...</title></head>
<body style="background:#202235;color:#dcdfe4;font-family:system-ui;display:flex;align-items:center;justify-content:center;height:100vh;margin:0">
<div style="text-align:center"><h1>Server starting...</h1><p>Connecting to {{ vite_url }}</p></div>
</body></html>"""


def _get_server_starting_html(vite_url: str) -> str:
    """Load and format the server starting page.

    The HTML is loaded from a pre-built static file that ships with the package.
    Uses module-level caching to avoid repeated file I/O.

    Args:
        vite_url: The Vite dev server URL to display.

    Returns:
        Formatted HTML string with the vite_url substituted.
    """
    return _load_server_starting_template().replace("{{ vite_url }}", vite_url)


class AppHandler:
    """Handler for serving SPA HTML in both dev and production modes."""

    __slots__ = (
        "_blocked_static_paths",
        "_cached_bytes",
        "_cached_html",
        "_cached_transformed_html",
        "_config",
        "_csrf_cookie_name",
        "_csrf_header_name",
        "_initialized",
        "_manifest",
        "_preload_headers",
        "_serve_root_static",
        "_shell_cache_expires_at",
        "_spa_config",
        "_static_files_config",
        "_vite_url",
    )

    def __init__(
        self,
        config: "ViteConfig",
        *,
        csrf_config: "CSRFConfig | None" = None,
        serve_root_static: bool = False,
        static_files_config: "StaticFilesConfig | None" = None,
    ) -> None:
        """Initialize the SPA handler.

        Args:
            config: The Vite configuration.
            csrf_config: The app's Litestar CSRF configuration, if enabled.
            serve_root_static: Serve matching production static files from ``bundle_dir``
                inside ``spa_handler_prod`` when ``asset_url="/"`` skips mounting a duplicate
                root static files router.
            static_files_config: Optional static files configuration for root asset headers.
        """
        self._config = config
        self._spa_config: "SPAConfig | None" = config.spa_config
        self._csrf_cookie_name = csrf_config.cookie_name if csrf_config is not None else None
        self._csrf_header_name = csrf_config.header_name if csrf_config is not None else None
        self._serve_root_static = serve_root_static
        self._static_files_config = static_files_config
        self._blocked_static_paths = build_blocked_static_paths(
            manifest_name=config.manifest_name, hot_file=config.hot_file
        )
        self._cached_html: "str | None" = None
        self._cached_bytes: "bytes | None" = None
        self._cached_transformed_html: "str | None" = None
        self._initialized = False
        self._vite_url: "str | None" = None
        self._manifest: "dict[str, Any]" = {}
        self._preload_headers: "list[str] | None" = None
        self._shell_cache_expires_at: "float | None" = None

    @property
    def static_files_config(self) -> "StaticFilesConfig | None":
        """Return optional static file settings used when serving root static assets."""
        return self._static_files_config

    def resolve_root_static_file(self, request_path: str) -> "Path | None":
        """Resolve a safe static file under ``bundle_dir`` for root production SPA serving.

        Enforces the same blocked metadata, dotfile, NUL-byte, path-traversal, and symlink
        guards as the dedicated static files router both before and after symlink resolution
        so internal files never leak and never fall back to ``index.html``.

        Args:
            request_path: Incoming HTTP request path.

        Raises:
            NotFoundException: When ``request_path`` contains a NUL byte or targets a
                blocked metadata file, dotfile, path traversal segment, or symlink escaping
                ``bundle_dir`` or resolving to a blocked path inside ``bundle_dir``.

        Returns:
            Resolved file path inside ``bundle_dir``, or ``None`` when no static file
            exists at ``request_path`` (so SPA routing may serve ``index.html``).
        """
        if not self._serve_root_static or request_path in {"", "/"}:
            return None

        relative = request_path.lstrip("/")
        if _is_blocked_normalized_static_path(relative, self._blocked_static_paths):
            raise NotFoundException

        normalized = _normalize_static_relative_path(relative)
        if not normalized or normalized == "index.html":
            return None

        bundle_dir = self._config.bundle_dir
        if not bundle_dir.is_absolute():
            bundle_dir = self._config.root_dir / bundle_dir
        resolved_root = bundle_dir.resolve()
        candidate_raw = resolved_root / normalized
        candidate_resolved = candidate_raw.resolve(strict=False)
        if not candidate_resolved.is_relative_to(resolved_root):
            raise NotFoundException
        resolved_rel = candidate_resolved.relative_to(resolved_root).as_posix()
        if _is_blocked_normalized_static_path(resolved_rel, self._blocked_static_paths):
            raise NotFoundException
        if candidate_resolved.is_file():
            return candidate_resolved
        return None

    @property
    def is_initialized(self) -> bool:
        """Whether the handler has been initialized.

        Returns:
            True when initialized, otherwise False.
        """
        return self._initialized

    @property
    def inject_csrf(self) -> bool:
        """Whether CSRF token injection is enabled on SPAConfig.

        Returns:
            True if inject_csrf is enabled on SPAConfig, otherwise False.
        """
        return self._spa_config is not None and self._spa_config.inject_csrf

    async def initialize_async(self, vite_url: "str | None" = None, manifest: "dict[str, Any] | None" = None) -> None:
        """Initialize the handler asynchronously.

        Args:
            vite_url: Optional Vite server URL to use for proxying.
            manifest: Optional pre-parsed manifest from the shared asset loader. This avoids
                reading and parsing the same file again during worker startup. It is ignored
                when hot development or an external development server skips manifest loading.
        """
        if self._initialized:
            return

        if self._config.is_dev_mode and self._config.hot_reload:
            self._init_http_clients(vite_url)
        elif manifest is not None and self._config.runtime.external_dev_server is None:
            self._manifest = manifest
            await self._load_index_html_async()
        else:
            await self._load_production_assets_async()

        self._initialized = True

    def initialize_sync(self, vite_url: "str | None" = None) -> None:
        """Initialize the handler synchronously.

        Args:
            vite_url: Optional Vite server URL to use for proxying.
        """
        if self._initialized:
            return

        if self._config.is_dev_mode and self._config.hot_reload:
            self._init_http_clients(vite_url)
        else:
            self._load_production_assets_sync()

        self._initialized = True

    def _init_http_clients(self, vite_url: "str | None" = None) -> None:
        """Resolve Vite server URL for dev mode proxying."""
        self._vite_url = vite_url or self._resolve_vite_url()

    async def shutdown_async(self) -> None:
        """Shutdown the handler asynchronously."""
        return

    def _load_production_assets_sync(self) -> None:
        """Load manifest and index.html synchronously in production modes."""
        if self._config.runtime.external_dev_server is None:
            self._load_manifest_sync()
        self._load_index_html_sync()

    async def _load_production_assets_async(self) -> None:
        """Load manifest and index.html asynchronously in production modes."""
        if self._config.runtime.external_dev_server is None:
            await self._load_manifest_async()
        await self._load_index_html_async()

    def _transform_html(
        self, html: str, page_data: "dict[str, Any] | None" = None, csrf_token: "str | None" = None
    ) -> str:
        """Transform HTML by injecting CSRF token and/or page data.

        Returns:
            The transformed HTML.
        """
        if self._spa_config is None:
            if page_data is not None:
                json_data = encode_json(page_data).decode("utf-8")
                html = set_data_attribute(html, "#app", "data-page", json_data)
            return html

        if self._spa_config.inject_csrf and csrf_token:
            serialized_token = escape_json_for_html(encode_json(csrf_token).decode("utf-8"))
            script_lines = [f"window.{self._spa_config.csrf_var_name} = {serialized_token};"]
            if self._csrf_header_name:
                serialized_header = escape_json_for_html(encode_json(self._csrf_header_name).decode("utf-8"))
                script_lines.append(f"window.__LITESTAR_CSRF_HEADER_NAME__ = {serialized_header};")
            if self._csrf_cookie_name:
                serialized_cookie = escape_json_for_html(encode_json(self._csrf_cookie_name).decode("utf-8"))
                script_lines.append(f"window.__LITESTAR_CSRF_COOKIE_NAME__ = {serialized_cookie};")
            script = "\n".join(script_lines)
            html = inject_head_script(html, script, escape=False, nonce=self._config.csp_nonce)

        if page_data is not None:
            json_data = encode_json(page_data).decode("utf-8")
            inertia = self._config.inertia
            use_script_element = isinstance(inertia, InertiaConfig) and inertia.use_script_element
            if use_script_element:
                app_id = "app"
                if self._spa_config.app_selector.startswith("#") and len(self._spa_config.app_selector) > 1:
                    app_id = self._spa_config.app_selector[1:]
                html = inject_page_script(html, json_data, app_id=app_id, nonce=self._config.csp_nonce)
            else:
                html = set_data_attribute(html, self._spa_config.app_selector, "data-page", json_data)

        return html

    def _update_shell_cache_expiry(self) -> None:
        """Update the monotonic expiration timestamp for the cached pre-CSRF HTML shell."""
        if self._spa_config is not None and self._spa_config.cache_duration > 0:
            self._shell_cache_expires_at = time.monotonic() + self._spa_config.cache_duration
        else:
            self._shell_cache_expires_at = None

    def _is_shell_cache_expired(self) -> bool:
        """Return whether the cached pre-CSRF HTML shell TTL has elapsed.

        Returns:
            True when an expiration timestamp is set and monotonic time has reached it.
        """
        return self._shell_cache_expires_at is not None and time.monotonic() >= self._shell_cache_expires_at

    def _apply_loaded_index_html(self, raw_bytes: bytes) -> None:
        """Decode, transform, and store loaded ``index.html`` bytes."""
        html = self._transform_asset_urls_in_html(raw_bytes.decode("utf-8"))
        self._cached_html = html
        self._cached_bytes = html.encode("utf-8")
        self._cached_transformed_html = None
        self._preload_headers = None
        self._update_shell_cache_expiry()

    async def _load_index_html_async(self) -> None:
        """Load and cache index.html asynchronously."""
        resolved_path: anyio.Path | None = None
        for candidate in self._config.candidate_index_html_paths():
            candidate_path = anyio.Path(candidate)
            if await candidate_path.exists():
                resolved_path = candidate_path
                break

        if resolved_path is None:
            self._raise_index_not_found()

        self._apply_loaded_index_html(await resolved_path.read_bytes())

    def _load_index_html_sync(self) -> None:
        """Load and cache index.html synchronously."""
        resolved_path: Path | None = None
        for candidate in self._config.candidate_index_html_paths():
            candidate_path = Path(candidate)
            if candidate_path.exists():
                resolved_path = candidate_path
                break

        if resolved_path is None:
            self._raise_index_not_found()

        self._apply_loaded_index_html(resolved_path.read_bytes())

    def _raise_index_not_found(self) -> NoReturn:
        """Raise an exception when index.html is not found.

        Raises:
            ImproperlyConfiguredException: Always raised.
        """
        joined_paths = ", ".join(str(path) for path in self._config.candidate_index_html_paths())
        msg = (
            "index.html not found. "
            f"Checked: {joined_paths}. "
            "SPA mode requires index.html in one of the expected locations. "
            "Did you forget to build your assets?"
        )
        raise ImproperlyConfiguredException(msg)

    def _get_manifest_path(self) -> Path:
        """Get the path to the Vite manifest file.

        Returns:
            Absolute path to the manifest file location.
        """
        return self._config.resolve_manifest_path()

    def _parse_manifest_bytes(self, content: bytes) -> None:
        """Decode raw Vite manifest JSON bytes into ``self._manifest``."""
        try:
            self._manifest = decode_json(content)
        except SerializationException as exc:
            logger.warning("Failed to parse Vite manifest JSON: %s", exc)

    async def _load_manifest_async(self) -> None:
        """Asynchronously load the Vite manifest for asset URL transformation."""
        manifest_path = anyio.Path(self._get_manifest_path())
        try:
            if await manifest_path.exists():
                self._parse_manifest_bytes(await manifest_path.read_bytes())
            else:
                self._manifest = {}
        except OSError as exc:
            logger.warning("Failed to read Vite manifest file: %s", exc)

    def _load_manifest_sync(self) -> None:
        """Synchronously load the Vite manifest for asset URL transformation."""
        manifest_path = self._get_manifest_path()
        try:
            if manifest_path.exists():
                self._parse_manifest_bytes(manifest_path.read_bytes())
            else:
                self._manifest = {}
        except OSError as exc:
            logger.warning("Failed to read Vite manifest file: %s", exc)

    def _transform_asset_urls_in_html(self, html: str) -> str:
        """Transform source asset URLs to production hashed URLs using manifest.

        Args:
            html: The HTML to transform.

        Returns:
            The transformed HTML (or original HTML when no manifest is loaded).
        """
        if not self._manifest:
            return html
        if self._config.csp_nonce is not None:
            return transform_asset_urls(
                html, self._manifest, asset_url=self._config.asset_url, base_url=None, csp_nonce=self._config.csp_nonce
            )
        return transform_asset_urls(html, self._manifest, asset_url=self._config.asset_url, base_url=None)

    @property
    def config(self) -> "ViteConfig":
        """Return the ViteConfig associated with this handler."""
        return self._config

    def get_preload_headers(self) -> list[str]:
        """Return RFC 8288 Link preload header values for the served HTML entry.

        The list is computed once from the manifest and cached for the lifetime
        of the handler. When the manifest contains an entry for the served
        ``index.html`` only that entry's graph is preloaded; otherwise every
        ``isEntry`` chunk is used. Returns an empty list in development mode or
        when both ``link_preload_headers`` and ``early_hints`` are disabled.
        """
        if self._preload_headers is not None:
            return self._preload_headers
        if self._config.is_dev_mode or not (self._config.link_preload_headers or self._config.early_hints):
            self._preload_headers = []
            return self._preload_headers
        if not self._manifest and not self._initialized:
            self._load_manifest_sync()
        if not self._manifest:
            return []
        if self._cached_html is None and not self._initialized:
            with suppress(ImproperlyConfiguredException):
                self._load_index_html_sync()
        loader = ViteAssetLoader(self._config)
        entry_key = self._served_entry_key()
        self._preload_headers = loader.render_preload_headers(
            entry_key, manifest=self._manifest, html=self._cached_html
        )
        return self._preload_headers

    def _served_entry_key(self) -> "str | None":
        """Return the manifest key of the HTML entry this handler serves, if present.

        Vite keys HTML entries relative to its root (``index.html``), so SPA
        builds expose a single entry whose import graph is what the browser
        actually needs; multi-page builds without that key fall back to every
        ``isEntry`` chunk.
        """
        for candidate in ("index.html", "./index.html"):
            if candidate in self._manifest:
                return candidate
        return None

    def _inject_dev_scripts(self, html: str) -> str:
        """Inject Vite dev scripts for hybrid mode HTML served by Litestar.

        Returns:
            The HTML with Vite dev scripts injected.
        """
        resource_dir = self._config.resource_dir
        try:
            resource_dir_str = resource_dir.relative_to(self._config.root_dir).as_posix()
        except ValueError:
            resource_dir_str = resource_dir.name
        return inject_vite_dev_scripts(
            html,
            self._vite_url or self._resolve_vite_url(),
            asset_url=self._config.asset_url,
            is_react=self._config.is_react,
            csp_nonce=self._config.csp_nonce,
            resource_dir=resource_dir_str,
        )

    @staticmethod
    def _fetch_vite_url_sync(target_url: str, *, http_backend: "HttpBackend" = "httpx") -> str:
        """Fetch HTML from Vite, following its development redirects."""
        client = create_sync_http_client(http_backend, timeout=5.0, trust_env=False)
        with client:
            response = client.get(target_url, follow_redirects=True)
            response.raise_for_status()
            return str(response.text)

    async def _transform_html_with_vite(self, html: str, url: str) -> str:
        """Transform HTML using the Vite dev server pipeline.

        Returns:
            The transformed HTML.
        """
        if self._vite_url is None:
            msg = "Vite URL not resolved. Ensure initialize_async() was called for dev mode."
            raise ImproperlyConfiguredException(msg)
        endpoint = f"{self._vite_url.rstrip('/')}/__litestar__/transform-index"
        return await anyio.to_thread.run_sync(
            partial(
                post_vite_transform_index_sync,
                endpoint,
                {"url": url, "html": html},
                http_backend=self._config.http_backend,
            )
        )

    def _transform_html_with_vite_sync(self, html: str, url: str) -> str:
        """Transform HTML using the Vite dev server pipeline (sync).

        Raises:
            ImproperlyConfiguredException: If the Vite URL is not resolved.

        Returns:
            The transformed HTML.
        """
        if self._vite_url is None:
            msg = "Vite URL not resolved. Ensure initialize_sync() was called for dev mode."
            raise ImproperlyConfiguredException(msg)
        endpoint = f"{self._vite_url.rstrip('/')}/__litestar__/transform-index"
        return post_vite_transform_index_sync(
            endpoint, {"url": url, "html": html}, http_backend=self._config.http_backend
        )

    async def _get_dev_html(self, request: "Request[Any, Any, Any]") -> str:
        """Resolve dev HTML for SPA or hybrid modes.

        Returns:
            The HTML to serve in development.
        """
        if self._config.mode == "hybrid":
            if self._cached_html is None:
                await self._load_index_html_async()
            base_html = self._cached_html or ""
            path = request.url.path or "/"
            query = getattr(request.url, "query", None)
            request_url = f"{path}?{query}" if isinstance(query, str) and query else path
            try:
                return await self._transform_html_with_vite(base_html, request_url)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Falling back to manual Vite script injection: %s", exc)
                return self._inject_dev_scripts(base_html)
        return await self._proxy_to_dev_server(request)

    def _get_dev_html_sync(self, page_url: str | None = None) -> str:
        """Resolve dev HTML synchronously for SPA or hybrid modes.

        Returns:
            The HTML to serve in development.
        """
        if self._config.mode == "hybrid":
            if self._cached_html is None:
                self._load_index_html_sync()
            base_html = self._cached_html or ""
            request_url = page_url or "/"
            try:
                return self._transform_html_with_vite_sync(base_html, request_url)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Falling back to manual Vite script injection: %s", exc)
                return self._inject_dev_scripts(base_html)
        return self._proxy_to_dev_server_sync()

    def _sync_csrf_config_from_request(self, request: "Request[Any, Any, Any]") -> None:
        """Populate cached CSRF cookie/header names from ``request.app.csrf_config``."""
        if (self._csrf_cookie_name is None or self._csrf_header_name is None) and hasattr(request, "app"):
            app_csrf = getattr(request.app, "csrf_config", None)
            if (
                app_csrf is not None
                and hasattr(app_csrf, "cookie_name")
                and hasattr(app_csrf, "header_name")
                and type(app_csrf).__name__ not in ("Mock", "MagicMock", "AsyncMock")
            ):
                if self._csrf_cookie_name is None:
                    self._csrf_cookie_name = getattr(app_csrf, "cookie_name", None)
                if self._csrf_header_name is None:
                    self._csrf_header_name = getattr(app_csrf, "header_name", None)

    def needs_async_html_load(self) -> bool:
        """Return whether loading the base SPA HTML requires async I/O.

        Returns:
            True when uninitialized, in dev hot-reload mode, or the cached HTML
            shell is missing or expired.
        """
        return (
            not self._initialized
            or (self._config.is_dev_mode and self._config.hot_reload)
            or self._cached_html is None
            or self._is_shell_cache_expired()
        )

    async def get_base_html(self, request: "Request[Any, Any, Any]") -> str:
        """Asynchronously load the base SPA HTML shell without injecting page data.

        Args:
            request: Incoming request.

        Returns:
            Base SPA HTML string ready for synchronous transformation.
        """
        if not self._initialized:
            await self.initialize_async()
        self._sync_csrf_config_from_request(request)
        if self._config.is_dev_mode and self._config.hot_reload:
            return await self._get_dev_html(request)
        if self._cached_html is None or self._is_shell_cache_expired():
            await self._load_index_html_async()
        return self._cached_html or ""

    def render_with_base_html(
        self, base_html: str, *, page_data: "dict[str, Any] | None" = None, csrf_token: "str | None" = None
    ) -> str:
        """Transform a pre-loaded base HTML shell synchronously without I/O.

        Args:
            base_html: Pre-loaded SPA HTML shell.
            page_data: Optional page data to inject (e.g., Inertia page props).
            csrf_token: Optional CSRF token to inject.

        Returns:
            The rendered HTML string.
        """
        if self._spa_config is None and page_data is None:
            return base_html
        return self._transform_html(base_html, page_data, csrf_token)

    async def get_html(self, request: "Request[Any, Any, Any]", *, page_data: "dict[str, Any] | None" = None) -> str:
        """Get the HTML for the SPA with optional transformations.

        Args:
            request: Incoming request.
            page_data: Optional page data to inject (e.g., Inertia page props).

        Returns:
            The rendered HTML.

        Raises:
            ImproperlyConfiguredException: If the handler is not initialized.
        """
        if not self._initialized:
            msg = "AppHandler not initialized. Call initialize() during app startup."
            raise ImproperlyConfiguredException(msg)

        needs_transform = self._spa_config is not None or page_data is not None
        needs_csrf = self._spa_config is not None and self._spa_config.inject_csrf
        csrf_token = (get_csrf_token(request) or None) if needs_csrf else None

        base_html = await self.get_base_html(request)

        if not needs_transform:
            return base_html

        if (self._config.is_dev_mode and self._config.hot_reload) or page_data is not None or csrf_token is not None:
            return self._transform_html(base_html, page_data, csrf_token)

        if self._spa_config is not None and self._spa_config.cache_transformed_html:
            if self._cached_transformed_html is not None:
                return self._cached_transformed_html
            self._cached_transformed_html = self._transform_html(base_html, None, None)
            return self._cached_transformed_html

        return self._transform_html(base_html, None, None)

    def get_html_sync(self, *, page_data: "dict[str, Any] | None" = None, csrf_token: "str | None" = None) -> str:
        """Get the HTML for the SPA synchronously.

        Args:
            page_data: Optional page data to inject (e.g., Inertia page props).
            csrf_token: Optional CSRF token to inject.

        Returns:
            The rendered HTML.
        """
        if not self._initialized:
            logger.warning(
                "AppHandler lazy init triggered - lifespan may not have run. "
                "Consider calling initialize_sync() explicitly during app startup."
            )
            self.initialize_sync()

        needs_transform = self._spa_config is not None or page_data is not None
        if not needs_transform:
            if self._config.is_dev_mode and self._config.hot_reload:
                return self._get_dev_html_sync()
            if self._cached_html is None or self._is_shell_cache_expired():
                self._load_index_html_sync()
            return self._cached_html or ""

        if self._config.is_dev_mode and self._config.hot_reload:
            page_url = None
            if page_data is not None:
                url_value = page_data.get("url")
                if isinstance(url_value, str) and url_value:
                    page_url = url_value
            html = self._get_dev_html_sync(page_url)
            return self._transform_html(html, page_data, csrf_token)

        if self._cached_html is None or self._is_shell_cache_expired():
            self._load_index_html_sync()
        base_html = self._cached_html or ""
        return self._transform_html(base_html, page_data, csrf_token)

    async def get_bytes(self, request: "Request[Any, Any, Any] | None" = None) -> bytes:
        """Get cached or transformed index.html bytes (production).

        Args:
            request: Optional incoming request for per-request CSRF token injection.

        Returns:
            Cached or transformed HTML bytes.
        """
        if request is not None and self.inject_csrf:
            html = await self.get_html(request)
            return html.encode("utf-8")

        if not self._initialized:
            logger.warning(
                "AppHandler lazy init triggered - lifespan may not have run. "
                "Consider calling initialize_async() explicitly during app startup."
            )
            await self.initialize_async()

        if self._cached_bytes is None or self._is_shell_cache_expired():
            await self._load_index_html_async()

        return self._cached_bytes or b""

    async def _proxy_to_dev_server(self, request: "Request[Any, Any, Any]") -> str:
        """Proxy request to Vite dev server and return HTML.

        Args:
            request: Incoming request.

        Returns:
            HTML from the Vite dev server, or a friendly "server starting" page
            if the server is not yet ready.

        Raises:
            ImproperlyConfiguredException: If the Vite URL is not resolved.
        """
        del request
        if self._vite_url is None:
            msg = "Vite URL not resolved. Ensure initialize_sync() or initialize_async() was called."
            raise ImproperlyConfiguredException(msg)

        target_url = f"{self._vite_url}/"
        http_backend = self._config.http_backend
        try:
            return await anyio.to_thread.run_sync(
                partial(self._fetch_vite_url_sync, target_url, http_backend=http_backend)
            )
        except Exception as exc:
            if not isinstance(exc, (OSError, *http_error_types(http_backend))):
                raise
            logger.debug("Vite server not ready at %s, showing startup page", target_url)
            return _get_server_starting_html(target_url)

    def _proxy_to_dev_server_sync(self) -> str:
        """Proxy request to Vite dev server synchronously.

        Returns:
            HTML from the Vite dev server, or a friendly "server starting" page
            if the server is not yet ready.

        Raises:
            ImproperlyConfiguredException: If the Vite URL is not resolved.
        """
        if self._vite_url is None:
            msg = "Vite URL not resolved. Ensure initialize_sync() or initialize_async() was called."
            raise ImproperlyConfiguredException(msg)

        target_url = f"{self._vite_url}/"
        http_backend = self._config.http_backend
        try:
            return self._fetch_vite_url_sync(target_url, http_backend=http_backend)
        except Exception as exc:
            if not isinstance(exc, (OSError, *http_error_types(http_backend))):
                raise
            logger.debug("Vite server not ready at %s, showing startup page", target_url)
            return _get_server_starting_html(target_url)

    def _resolve_vite_url(self) -> str:
        """Resolve the Vite server URL from hotfile or config.

        Returns:
            The base Vite URL without a trailing slash.
        """
        hotfile = self._config.bundle_dir / self._config.hot_file
        if not hotfile.is_absolute():
            hotfile = self._config.root_dir / hotfile

        if hotfile.exists():
            try:
                url = read_hotfile_url(hotfile)
                if url:
                    return url.rstrip("/")
            except OSError:
                pass

        return f"{self._config.protocol}://{self._config.host}:{self._config.port}"

    @staticmethod
    def _normalize_route_path(path: str) -> str:
        """Normalize a route path for collision comparison while preserving root."""
        return path.rstrip("/") or "/"

    @overload
    def create_route_handler(self, *, exclude_paths: None = None) -> "HTTPRouteHandler": ...

    @overload
    def create_route_handler(self, *, exclude_paths: "Collection[str]") -> "HTTPRouteHandler | None": ...

    def create_route_handler(self, *, exclude_paths: "Collection[str] | None" = None) -> "HTTPRouteHandler | None":
        """Create a Litestar route handler for the SPA.

        Args:
            exclude_paths: Route paths already registered by the application that
                should be omitted from the SPA handler's path list.

        Returns:
            A Litestar route handler suitable for registering on an application,
            or ``None`` if every candidate SPA path was excluded.
        """
        is_dev = self._config.is_dev_mode and self._config.hot_reload

        opt: dict[str, Any] = {}
        if self._config.exclude_static_from_auth:
            opt["exclude_from_auth"] = True
        if self._serve_root_static and self._static_files_config is not None and self._static_files_config.opt:
            opt = {**opt, **self._static_files_config.opt}
        opt["_vite_spa_handler"] = self

        guards: "list[Guard] | None" = list(self._config.guards) if self._config.guards else None

        asset_url = self._config.asset_url
        spa_path = self._config.spa_path
        effective_spa_path = spa_path if spa_path is not None else "/"
        include_root = self._config.include_root_spa_paths

        if effective_spa_path and effective_spa_path != "/":
            base = effective_spa_path.rstrip("/")
            paths: list[str] = [f"{base}/", f"{base}/{{path:path}}"]
            if include_root:
                paths.extend(["/", "/{path:path}"])
        else:
            paths = ["/", "/{path:path}"]

        if exclude_paths:
            excluded = {self._normalize_route_path(path) for path in exclude_paths}
            paths = [path for path in paths if self._normalize_route_path(path) not in excluded]
            if not paths:
                return None

        needs_exclusion = asset_url and asset_url != "/" and (effective_spa_path == "/" or include_root)
        asset_prefix = asset_url.rstrip("/") if needs_exclusion else None
        if asset_prefix:
            opt["_vite_asset_prefix"] = asset_prefix

        if is_dev:
            return get(path=paths, name="vite_spa", opt=opt, include_in_schema=False, guards=guards)(spa_handler_dev)

        cache_duration = self._spa_config.cache_duration if self._spa_config else 0
        if self._serve_root_static:
            if cache_duration > 0 and not self.inject_csrf:
                return route(
                    path=paths,
                    http_method=[HttpMethod.GET, HttpMethod.HEAD],
                    name="vite_spa",
                    opt=opt,
                    include_in_schema=False,
                    cache=cache_duration,
                    cache_key_builder=spa_cache_key_builder,
                    guards=guards,
                )(spa_handler_prod)
            return route(
                path=paths,
                http_method=[HttpMethod.GET, HttpMethod.HEAD],
                name="vite_spa",
                opt=opt,
                include_in_schema=False,
                guards=guards,
            )(spa_handler_prod)
        if cache_duration > 0 and not self.inject_csrf:
            return get(
                path=paths,
                name="vite_spa",
                opt=opt,
                include_in_schema=False,
                cache=cache_duration,
                cache_key_builder=spa_cache_key_builder,
                guards=guards,
            )(spa_handler_prod)
        return get(path=paths, name="vite_spa", opt=opt, include_in_schema=False, guards=guards)(spa_handler_prod)
