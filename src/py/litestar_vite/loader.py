"""Vite Asset Loader.

This module provides the ViteAssetLoader class for loading and rendering
Vite-managed assets. The loader handles both development mode (with HMR)
and production mode (with manifest-based asset resolution).

Key features:
- Async initialization for non-blocking I/O during app startup
- Manifest parsing for production asset resolution
- HMR client script generation for development
- React Fast Refresh support
"""

import contextlib
import hashlib
import html
import re
from functools import cached_property, partial
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import unquote, urljoin, urlsplit

import anyio
import markupsafe
from litestar.connection import Request
from litestar.exceptions import ImproperlyConfiguredException, SerializationException
from litestar.serialization import decode_json, encode_json, get_serializer

from litestar_vite._compat import get_plugin
from litestar_vite._http import create_sync_http_client, load_http_module
from litestar_vite.codegen import generate_routes_json
from litestar_vite.exceptions import AssetNotFoundError, HTMLEntryResolutionError, ManifestNotFoundError
from litestar_vite.html_transform import escape_json_for_html, extract_asset_crossorigin_modes
from litestar_vite.utils import read_bridge_config, read_hotfile_url

if TYPE_CHECKING:
    from collections.abc import Mapping

    from litestar_vite._http import HttpBackend
    from litestar_vite.config import ViteConfig
    from litestar_vite.plugin import VitePlugin

_SCRIPT_OR_LINK_TAG_RE = re.compile(r"<(?:script|link)\b[^>]*>", re.IGNORECASE)
_MODULE_TYPE_ATTR_RE = re.compile(r"\btype\s*=\s*(['\"])module\1", re.IGNORECASE)
_REL_ATTR_RE = re.compile(r"\brel\s*=\s*(['\"])([^'\"]+)\1", re.IGNORECASE)
_SRC_ATTR_RE = re.compile(r"\bsrc\s*=\s*(['\"])([^'\"]+)\1", re.IGNORECASE)
_HREF_ATTR_RE = re.compile(r"\bhref\s*=\s*(['\"])([^'\"]+)\1", re.IGNORECASE)
_REACT_REFRESH_FROM_RE = re.compile(r"(\bfrom\s+)(['\"])(/@react-refresh(?:[^'\"]*)?)\2")


def _get_request_from_context(context: "Mapping[str, Any]") -> "Request[Any, Any, Any]":
    """Get the request from the template context.

    Args:
        context: The template context.

    Returns:
        The request object from the template context.

    Raises:
        ValueError: If 'request' is not found in the template context.
        TypeError: If 'request' is not a Litestar Request object.
    """
    request = context.get("request")
    if request is None:
        msg = "Request not found in template context. Ensure 'request' is passed to the template."
        raise ValueError(msg)
    if not isinstance(request, Request):
        msg = f"Expected Request object, got {type(request)}"
        raise TypeError(msg)
    return request


def _get_vite_plugin(context: "Mapping[str, Any]") -> "VitePlugin | None":
    """Return the VitePlugin from the template context, if registered.

    Returns:
        The VitePlugin instance, or None if not registered.
    """
    from litestar_vite.plugin import VitePlugin

    request = _get_request_from_context(context)
    return get_plugin(request.app, VitePlugin)


def resolve_context_csp_nonce(context: "Mapping[str, Any]", explicit_nonce: "str | None" = None) -> "str | None":
    """Resolve a per-request CSP nonce from explicit argument, template context, or request state.

    Args:
        context: The Jinja2 template context.
        explicit_nonce: Explicit CSP nonce passed to the callable.

    Returns:
        Resolved CSP nonce string, or ``None`` if not set on the request or context.
    """
    if explicit_nonce is not None:
        return explicit_nonce
    ctx_nonce = context.get("csp_nonce")
    if isinstance(ctx_nonce, str) and ctx_nonce:
        return ctx_nonce
    request = context.get("request")
    if request is not None:
        state_obj = getattr(request, "state", None)
        state_nonce = getattr(state_obj, "csp_nonce", None) if state_obj is not None else None
        if isinstance(state_nonce, str) and state_nonce:
            return state_nonce
    return None


def post_vite_transform_index_sync(
    endpoint: str, payload: dict[str, Any], *, http_backend: "HttpBackend" = "httpx"
) -> str:
    """POST a JSON payload to the Vite ``/__litestar__/transform-index`` endpoint.

    Imports ``get_bridge_proxy_token`` lazily to avoid a
    ``plugin._core -> loader -> plugin._utils`` import cycle.

    Args:
        endpoint: Full URL for the Vite transform-index endpoint.
        payload: JSON-serializable request payload.
        http_backend: HTTP client backend name (``"httpx"`` or ``"httpx2"``).

    Returns:
        Transformed HTML text returned by Vite.
    """
    from litestar_vite.plugin._utils import get_bridge_proxy_token

    headers = {"X-Litestar-Proxy-Token": token} if (token := get_bridge_proxy_token()) else None
    client = create_sync_http_client(http_backend, timeout=5.0, trust_env=False)
    with client:
        response = client.post(endpoint, json=payload, headers=headers)
        response.raise_for_status()
        return str(response.text)


def render_hmr_client(context: "Mapping[str, Any]", /, *, csp_nonce: "str | None" = None) -> "markupsafe.Markup":
    """Render the HMR client script tag.

    This is a Jinja2 template callable that renders the Vite HMR client
    script tag for development mode.

    Args:
        context: The template context containing the request.
        csp_nonce: Optional per-request Content Security Policy nonce override.

    Returns:
        HTML markup for the HMR client script, or empty markup if
        VitePlugin is not registered.
    """
    vite_plugin = _get_vite_plugin(context)
    if vite_plugin is None:
        return markupsafe.Markup("")
    resolved_nonce = resolve_context_csp_nonce(context, csp_nonce)
    return vite_plugin.asset_loader.render_hmr_client(csp_nonce=resolved_nonce)


def render_asset_tag(
    context: "Mapping[str, Any]",
    /,
    path: "str | list[str]",
    scripts_attrs: "dict[str, str] | None" = None,
    *,
    csp_nonce: "str | None" = None,
) -> "markupsafe.Markup":
    """Render asset tags for the specified path(s).

    This is a Jinja2 template callable that renders script/link tags
    for Vite-managed assets. Also works for HTMX partial responses.

    Args:
        context: The template context containing the request.
        path: Single path or list of paths to assets.
        scripts_attrs: Optional attributes for script tags.
        csp_nonce: Optional per-request Content Security Policy nonce override.

    Returns:
        HTML markup for the asset tags, or empty markup if VitePlugin
        is not registered.

    Example:
        In a Jinja2 template:
        {{ vite_asset("src/main.ts") }}
        {{ vite_asset("src/components/UserProfile.tsx") }}
    """
    vite_plugin = _get_vite_plugin(context)
    if vite_plugin is None:
        return markupsafe.Markup("")
    resolved_nonce = resolve_context_csp_nonce(context, csp_nonce)
    return vite_plugin.asset_loader.render_asset_tag(path, scripts_attrs, csp_nonce=resolved_nonce)


def render_static_asset(context: "Mapping[str, Any]", /, path: str) -> str:
    """Render a static asset URL.

    This is a Jinja2 template callable that returns the URL for a static asset.

    Args:
        context: The template context containing the request.
        path: Path to the static asset.

    Returns:
        The full URL to the static asset, or empty string if VitePlugin
        is not registered.
    """
    vite_plugin = _get_vite_plugin(context)
    if vite_plugin is None:
        return ""
    return vite_plugin.asset_loader.get_static_asset(path)


def render_routes(
    context: "Mapping[str, Any]",
    /,
    *,
    only: "list[str] | None" = None,
    exclude: "list[str] | None" = None,
    include_components: bool = False,
    csp_nonce: "str | None" = None,
) -> "markupsafe.Markup":
    """Render inline script tag with route definitions.

    This is a Jinja2 template callable that renders an inline script tag
    containing route metadata for client-side type-safe routing.

    The script defines a global `window.Litestar.routes` object that can be
    used by frontend routers.

    Uses Litestar's built-in serializers, picking up any custom type encoders
    configured on the app.

    Args:
        context: The template context containing the request.
        only: Optional list of route patterns to include.
        exclude: Optional list of route patterns to exclude.
        include_components: Include Inertia component names.
        csp_nonce: Optional per-request Content Security Policy nonce override.

    Returns:
        HTML markup for the inline routes script containing route metadata
        as a JSON object.

    Example:
        In a Jinja2 template:
        {{ vite_routes() }}
        {{ vite_routes(exclude=['/api/internal']) }}
    """
    request = _get_request_from_context(context)
    app = request.app

    vite_plugin = _get_vite_plugin(context)
    default_nonce = vite_plugin.config.csp_nonce if vite_plugin is not None else None
    resolved_nonce = resolve_context_csp_nonce(context, csp_nonce) or default_nonce
    nonce_attr = f' nonce="{html.escape(resolved_nonce, quote=True)}"' if resolved_nonce else ""

    routes_data = generate_routes_json(app, only=only, exclude=exclude, include_components=include_components)

    serializer = get_serializer(app.type_encoders)
    routes_json = escape_json_for_html(encode_json(routes_data, serializer=serializer).decode("utf-8"))

    script = dedent(f"""\
        <script type="text/javascript"{nonce_attr}>
        (function() {{
            window.Litestar = window.Litestar || {{}};
            window.Litestar.routes = {routes_json};
        }})();
        </script>""")

    return markupsafe.Markup(script)


class ViteAssetLoader:
    """Vite asset loader for managing frontend assets.

    This class handles loading and rendering of Vite-managed assets.
    It supports both development mode (with HMR) and production mode
    (with manifest-based asset resolution).

    The loader is designed to be instantiated per-app (not a singleton)
    and supports async initialization for non-blocking file I/O.

    Attributes:
        config: The Vite configuration.

    Example:
        loader = ViteAssetLoader(config)
        await loader.initialize()
        html = loader.render_asset_tag("src/main.ts")
    """

    __slots__ = (
        "__dict__",
        "_config",
        "_initialized",
        "_is_hot_dev",
        "_manifest",
        "_manifest_content",
        "_vite_base_path",
    )

    def __init__(self, config: "ViteConfig") -> None:
        """Initialize the asset loader.

        Args:
            config: The Vite configuration.
        """
        self._config = config
        self._manifest: dict[str, Any] = {}
        self._manifest_content: str = ""
        self._vite_base_path: "str | None" = None
        self._initialized: bool = False
        self._is_hot_dev = self._config.hot_reload and self._config.is_dev_mode

    @staticmethod
    def _validate_html_entry(entry: str) -> str:
        """Validate and normalize a local Vite HTML entry path."""
        if not entry or "\x00" in entry or "\\" in entry:
            msg = "HTML entry must be a non-empty local .html path."
            raise ValueError(msg)
        decoded = entry
        for _ in range(10):
            next_value = unquote(decoded)
            if next_value == decoded:
                break
            decoded = next_value
        else:
            msg = "HTML entry is encoded too deeply."
            raise ValueError(msg)
        if "\x00" in decoded or "\\" in decoded:
            msg = "HTML entry contains invalid path characters."
            raise ValueError(msg)
        parsed = urlsplit(decoded)
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or decoded.startswith("//"):
            msg = "HTML entry must not be a URL or contain query or fragment components."
            raise ValueError(msg)
        normalized = decoded.lstrip("/")
        parts = Path(normalized).parts
        if not normalized or any(part in {"", ".", ".."} for part in parts) or not normalized.lower().endswith(".html"):
            msg = "HTML entry must be a nested local .html path without traversal."
            raise ValueError(msg)
        return normalized.replace("//", "/")

    def _read_hot_target(self) -> str | None:
        """Read and validate the current hot-file target without caching it."""
        try:
            value = read_hotfile_url(self._get_hot_file_path())
        except OSError:
            return None
        return value or None

    def _resolve_production_path(self, production_path: Path | str) -> Path:
        """Resolve a production path safely handling multi-drive Windows paths.

        Args:
            production_path: Production path string or Path object.

        Returns:
            Resolved absolute Path.
        """
        path = Path(production_path)
        if path.is_absolute():
            return path
        try:
            return self._config.root_dir / path
        except ValueError:
            return path

    def _read_production_html(self, entry: str, production_path: Path | str) -> str:
        path = self._resolve_production_path(production_path)
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise HTMLEntryResolutionError(entry, production_path=path, cause=exc) from exc

    async def _read_production_html_async(self, entry: str, production_path: Path | str) -> str:
        path = self._resolve_production_path(production_path)
        try:
            return await anyio.Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise HTMLEntryResolutionError(entry, production_path=path, cause=exc) from exc

    @staticmethod
    def _browser_origin(hot_target: str) -> str:
        bridge = read_bridge_config()
        app_url = bridge.get("appUrl") if bridge is not None else None
        candidate = app_url if isinstance(app_url, str) and app_url else hot_target
        parsed = urlsplit(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            parsed = urlsplit(hot_target)
        return f"{parsed.scheme}://{parsed.netloc}"

    @classmethod
    def _rewrite_dev_asset_urls(cls, value: str, origin: str) -> str:
        def absolute(url: str) -> str:
            parsed = urlsplit(url)
            if parsed.scheme or parsed.netloc or url.startswith(("//", "#")):
                return url
            return urljoin(f"{origin}/", url.lstrip("/"))

        def rewrite_tag(match: re.Match[str]) -> str:
            tag = match.group(0)
            lowered = tag.lower()
            is_module_script = lowered.startswith("<script") and _MODULE_TYPE_ATTR_RE.search(tag) is not None
            rel_match = _REL_ATTR_RE.search(tag)
            is_asset_link = (
                lowered.startswith("<link")
                and rel_match is not None
                and any(item.lower() in {"stylesheet", "modulepreload"} for item in rel_match.group(2).split())
            )
            if is_module_script:
                return _SRC_ATTR_RE.sub(
                    lambda attr: f"src={attr.group(1)}{absolute(attr.group(2))}{attr.group(1)}", tag, count=1
                )
            if is_asset_link:
                return _HREF_ATTR_RE.sub(
                    lambda attr: f"href={attr.group(1)}{absolute(attr.group(2))}{attr.group(1)}", tag, count=1
                )
            return tag

        value = _SCRIPT_OR_LINK_TAG_RE.sub(rewrite_tag, value)
        return _REACT_REFRESH_FROM_RE.sub(
            lambda match: f"{match.group(1)}{match.group(2)}{absolute(match.group(3))}{match.group(2)}", value
        )

    @staticmethod
    def _post_transform_index_sync(
        endpoint: str, payload: dict[str, Any], entry: str, hot_target: str, *, http_backend: "HttpBackend" = "httpx"
    ) -> str:
        """Resolve an HTML entry through the Vite transform endpoint."""
        mod = load_http_module(http_backend)
        try:
            return post_vite_transform_index_sync(endpoint, payload, http_backend=http_backend)
        except mod.HTTPError as exc:
            status = exc.response.status_code if isinstance(exc, mod.HTTPStatusError) else None
            raise HTMLEntryResolutionError(entry, development_url=hot_target, status_code=status, cause=exc) from exc

    async def resolve_html_entry(
        self, entry: str, *, production_path: Path | str, absolute_dev_asset_urls: bool = False
    ) -> str:
        """Resolve an exact Vite HTML entry from development or production."""
        normalized_entry = self._validate_html_entry(entry)
        hot_target = self._read_hot_target() if self._is_hot_dev else None
        if hot_target is None:
            return await self._read_production_html_async(normalized_entry, production_path)

        endpoint = f"{hot_target}/__litestar__/transform-index"
        result = await anyio.to_thread.run_sync(
            partial(
                self._post_transform_index_sync,
                endpoint,
                {"entry": normalized_entry},
                normalized_entry,
                hot_target,
                http_backend=self._config.http_backend,
            )
        )
        return (
            self._rewrite_dev_asset_urls(result, self._browser_origin(hot_target))
            if absolute_dev_asset_urls
            else result
        )

    def resolve_html_entry_sync(
        self, entry: str, *, production_path: Path | str, absolute_dev_asset_urls: bool = False
    ) -> str:
        """Synchronously resolve an exact Vite HTML entry."""
        normalized_entry = self._validate_html_entry(entry)
        hot_target = self._read_hot_target() if self._is_hot_dev else None
        if hot_target is None:
            return self._read_production_html(normalized_entry, production_path)

        endpoint = f"{hot_target}/__litestar__/transform-index"
        result = self._post_transform_index_sync(
            endpoint, {"entry": normalized_entry}, normalized_entry, hot_target, http_backend=self._config.http_backend
        )
        return (
            self._rewrite_dev_asset_urls(result, self._browser_origin(hot_target))
            if absolute_dev_asset_urls
            else result
        )

    @classmethod
    def initialize_loader(cls, config: "ViteConfig") -> "ViteAssetLoader":
        """Synchronously initialize a loader instance.

        This is a convenience method for synchronous initialization.
        For async contexts, prefer using `initialize()` after construction.

        Args:
            config: The Vite configuration.

        Returns:
            An initialized ViteAssetLoader instance.
        """
        loader = cls(config=config)
        loader.parse_manifest()
        return loader

    async def initialize(self) -> None:
        """Asynchronously initialize the loader.

        This method performs async file I/O to load the manifest or hot file.
        Call this during app startup in an async context.
        """
        if self._initialized:
            return

        await (self._load_hot_file_async() if self._is_hot_dev else self._load_manifest_async())
        self._initialized = True

    def parse_manifest(self) -> None:
        """Synchronously parse the Vite manifest file.

        This method reads the manifest.json file in production mode
        or the hot file in development mode.

        Note: For async contexts, use `initialize()` instead.
        """
        (self._load_hot_file_sync() if self._is_hot_dev else self._load_manifest_sync())

    def _get_manifest_path(self) -> Path:
        """Get the path to the manifest file.

        Returns:
            Absolute path to the Vite manifest file.
        """
        return self._config.resolve_manifest_path()

    def _get_hot_file_path(self) -> Path:
        """Get the path to the hot file.

        Returns:
            Path to the Vite hot file used for dev server URL discovery.
        """
        bundle_dir = self._config.bundle_dir
        if not bundle_dir.is_absolute():
            with contextlib.suppress(ValueError):
                bundle_dir = self._config.root_dir / bundle_dir
        return bundle_dir / self._config.hot_file

    @staticmethod
    def _normalize_manifest(raw_manifest: "dict[str, Any]") -> "dict[str, Any]":
        """Normalize manifest dictionary keys and file paths for cross-platform compatibility.

        Windows paths often contain backslashes that do not match POSIX manifest keys.
        This ensures all keys, file paths, CSS paths, and imported paths use POSIX
        forward slashes.

        Args:
            raw_manifest: The decoded JSON manifest dictionary.

        Returns:
            A normalized manifest dictionary with POSIX paths throughout.
        """
        normalized: dict[str, Any] = {}
        for key, value in raw_manifest.items():
            norm_key = key.replace("\\", "/")
            if isinstance(value, dict):
                entry = dict(cast("dict[str, Any]", value))
                file_val = entry.get("file")
                if isinstance(file_val, str):
                    entry["file"] = file_val.replace("\\", "/")
                src_val = entry.get("src")
                if isinstance(src_val, str):
                    entry["src"] = src_val.replace("\\", "/")
                css_val = entry.get("css")
                if isinstance(css_val, list):
                    entry["css"] = [c.replace("\\", "/") for c in css_val if isinstance(c, str)]
                imports_val = entry.get("imports")
                if isinstance(imports_val, list):
                    entry["imports"] = [i.replace("\\", "/") for i in imports_val if isinstance(i, str)]
                normalized[norm_key] = entry
            else:
                normalized[norm_key] = value
        return normalized

    async def _load_manifest_async(self) -> None:
        """Asynchronously load and parse the Vite manifest file.

        Raises:
            ManifestNotFoundError: If the manifest file cannot be read or parsed.
        """
        manifest_path = anyio.Path(self._get_manifest_path())
        try:
            if await manifest_path.exists():
                content = await manifest_path.read_text()
                self._manifest_content = content
                raw_manifest = decode_json(content)
                self._manifest = self._normalize_manifest(raw_manifest)
            else:
                self._manifest = {}
        except (OSError, UnicodeDecodeError, SerializationException) as exc:
            raise ManifestNotFoundError(str(manifest_path)) from exc

    def _load_manifest_sync(self) -> None:
        """Synchronously load and parse the Vite manifest file.

        Raises:
            ManifestNotFoundError: If the manifest file cannot be read or parsed.
        """
        manifest_path = self._get_manifest_path()
        try:
            if manifest_path.exists():
                self._manifest_content = manifest_path.read_text()
                raw_manifest = decode_json(self._manifest_content)
                self._manifest = self._normalize_manifest(raw_manifest)
            else:
                self._manifest = {}
        except (OSError, UnicodeDecodeError, SerializationException) as exc:
            raise ManifestNotFoundError(str(manifest_path)) from exc

    async def _load_hot_file_async(self) -> None:
        """Asynchronously read the hot file for dev server URL."""
        hot_file_path = anyio.Path(self._get_hot_file_path())
        if await hot_file_path.exists():
            self._vite_base_path = (await hot_file_path.read_text()).strip() or None

    def _load_hot_file_sync(self) -> None:
        """Synchronously read the hot file for dev server URL."""
        hot_file_path = self._get_hot_file_path()
        if hot_file_path.exists():
            self._vite_base_path = hot_file_path.read_text().strip() or None

    @property
    def manifest_content(self) -> str:
        """Get the raw manifest content.

        Returns:
            The raw JSON string content of the Vite manifest file.
        """
        return self._manifest_content

    @manifest_content.setter
    def manifest_content(self, value: str) -> None:
        """Set the raw JSON manifest content."""
        self._manifest_content = value

    @property
    def manifest(self) -> "dict[str, Any]":
        """The parsed Vite manifest.

        Returns:
            The parsed manifest dict, or an empty dict in hot-dev mode or before initialization.
        """
        return self._manifest

    @cached_property
    def version_id(self) -> str:
        """Get the version ID of the manifest.

        The version ID is used for cache busting and Inertia.js asset versioning.

        Returns:
            A hash of the manifest content, or "1.0" if no manifest.
        """
        if self._manifest_content:
            return hashlib.sha256(self._manifest_content.encode("utf-8")).hexdigest()
        return "1.0"

    def render_hmr_client(self, *, csp_nonce: "str | None" = None) -> "markupsafe.Markup":
        """Render the HMR client script tags.

        Args:
            csp_nonce: Optional per-request Content Security Policy nonce override.

        Returns:
            HTML markup containing React HMR and Vite client script tags.
        """
        return markupsafe.Markup(
            f"{self.generate_react_hmr_tags(csp_nonce=csp_nonce)}{self.generate_ws_client_tags(csp_nonce=csp_nonce)}"
        )

    def render_asset_tag(
        self, path: "str | list[str]", scripts_attrs: "dict[str, str] | None" = None, *, csp_nonce: "str | None" = None
    ) -> "markupsafe.Markup":
        """Render asset tags for the specified path(s).

        Args:
            path: Single path or list of paths to assets.
            scripts_attrs: Optional attributes for script tags.
            csp_nonce: Optional per-request Content Security Policy nonce override.

        Returns:
            HTML markup for script and link tags.
        """
        paths = [str(p) for p in path] if isinstance(path, list) else [str(path)]
        return markupsafe.Markup(self.generate_asset_tags(paths, scripts_attrs=scripts_attrs, csp_nonce=csp_nonce))

    def get_static_asset(self, path: str) -> str:
        """Get the URL for a static asset.

        Args:
            path: The path to the asset.

        Returns:
            The full URL to the asset.

        Raises:
            AssetNotFoundError: If the asset is not in the manifest.
        """
        normalized_path = path.replace("\\", "/")
        if self._is_hot_dev:
            return self._vite_server_url(normalized_path)

        if normalized_path not in self._manifest:
            raise AssetNotFoundError(normalized_path, str(self._get_manifest_path()))

        return urljoin(self._config.asset_url, self._manifest[normalized_path]["file"])

    def generate_ws_client_tags(self, *, csp_nonce: "str | None" = None) -> str:
        """Generate the Vite HMR client script tag.

        Only generates output in development mode with hot reload enabled.

        Args:
            csp_nonce: Optional per-request Content Security Policy nonce override.

        Returns:
            Script tag HTML or empty string in production.
        """
        if self._is_hot_dev:
            nonce = csp_nonce if csp_nonce is not None else self._config.csp_nonce
            attrs: dict[str, str] = {"type": "module"}
            if nonce:
                attrs["nonce"] = nonce
            return self._script_tag(self._vite_server_url("@vite/client"), attrs)
        return ""

    def generate_react_hmr_tags(self, *, csp_nonce: "str | None" = None) -> str:
        """Generate React Fast Refresh preamble script.

        Only generates output when React mode is enabled in development.

        Args:
            csp_nonce: Optional per-request Content Security Policy nonce override.

        Returns:
            React refresh script HTML or empty string.
        """
        if self._config.is_react and self._is_hot_dev:
            nonce = csp_nonce if csp_nonce is not None else self._config.csp_nonce
            nonce_attr = f' nonce="{html.escape(nonce, quote=True)}"' if nonce else ""
            refresh_url = f"{self._vite_server_url()}@react-refresh"
            return dedent(f"""
                <script type="module"{nonce_attr}>
                import RefreshRuntime from '{refresh_url}'
                RefreshRuntime.injectIntoGlobalHook(window)
                window.$RefreshReg$ = () => {{}}
                window.$RefreshSig$ = () => (type) => type
                window.__vite_plugin_react_preamble_installed__=true
                </script>
                """)
        return ""

    def _collect_manifest_graph(
        self, paths: list[str], visited_entries: "set[str] | None" = None, *, manifest: "dict[str, Any] | None" = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        """Collect entry chunks, transitive imported chunks, and CSS files in deterministic order.

        Traverses the Vite manifest graph starting from ``paths`` while preventing
        cycles via a visited key set and deduplicating entries and stylesheets.

        Args:
            paths: Normalized manifest entry keys.
            visited_entries: Optional shared set of visited manifest keys.
            manifest: Optional manifest override; defaults to the loaded manifest.

        Returns:
            A tuple of ``(entry_items, import_items, css_files)``.
        """
        active_manifest = self._manifest if manifest is None else manifest
        visited: set[str] = set() if visited_entries is None else visited_entries
        entry_keys = set(paths)
        entry_items: list[dict[str, Any]] = []
        import_items: list[dict[str, Any]] = []
        seen_imports: set[str] = set()
        css_files: list[str] = []
        seen_css: set[str] = set()

        def _append_css(manifest_entry: dict[str, Any]) -> None:
            for css_path in manifest_entry.get("css", []):
                if isinstance(css_path, str) and css_path not in seen_css:
                    seen_css.add(css_path)
                    css_files.append(css_path)

        def _walk_imports(import_keys: list[str]) -> None:
            for imp_key in import_keys:
                if imp_key in visited or imp_key not in active_manifest:
                    continue
                visited.add(imp_key)
                raw_imp = active_manifest[imp_key]
                if not isinstance(raw_imp, dict):
                    continue
                imp_entry = cast("dict[str, Any]", raw_imp)
                _append_css(imp_entry)
                if imp_key not in entry_keys and imp_key not in seen_imports:
                    seen_imports.add(imp_key)
                    import_items.append(imp_entry)
                raw_nested = imp_entry.get("imports", [])
                if isinstance(raw_nested, list):
                    _walk_imports([str(item) for item in raw_nested])

        for entry_key in paths:
            if not entry_key or entry_key in visited:
                continue
            visited.add(entry_key)
            raw_entry = active_manifest.get(entry_key)
            if not isinstance(raw_entry, dict):
                continue
            entry = cast("dict[str, Any]", raw_entry)
            entry_items.append(entry)
            _append_css(entry)
            raw_direct = entry.get("imports", [])
            if isinstance(raw_direct, list):
                _walk_imports([str(item) for item in raw_direct])

        return entry_items, import_items, css_files

    def _find_integrity_for_file(self, file_path: str, *, manifest: "dict[str, Any] | None" = None) -> "str | None":
        """Look up an SRI integrity hash in the manifest for a built file path."""
        active_manifest = self._manifest if manifest is None else manifest
        for raw_val in active_manifest.values():
            if isinstance(raw_val, dict):
                item = cast("dict[str, Any]", raw_val)
                if item.get("file") == file_path:
                    integrity = item.get("integrity")
                    if isinstance(integrity, str) and integrity:
                        return integrity
        return None

    def generate_asset_tags(
        self,
        path: "str | list[str]",
        scripts_attrs: "dict[str, str] | None" = None,
        _visited: "set[str] | None" = None,
        *,
        csp_nonce: "str | None" = None,
    ) -> str:
        """Generate all asset tags for the specified file(s).

        Follows the official Vite Backend Integration specification:
        1. Emits ``<link rel="stylesheet">`` tags for entry and transitive imported CSS.
        2. Emits ``<script type="module">`` tags (without default ``async``) for entry scripts.
        3. Emits ``<link rel="modulepreload" crossorigin>`` tags for transitive imported chunks.

        Args:
            path: Path or list of paths to assets.
            scripts_attrs: Optional attributes for script tags.
            _visited: Optional set of already visited paths for cycle prevention.
            csp_nonce: Optional per-request Content Security Policy nonce override.

        Returns:
            HTML string with all necessary script and link tags.

        Raises:
            ImproperlyConfiguredException: If asset not found in manifest.
        """
        raw_paths = [path] if isinstance(path, str) else list(path)
        paths = [p.replace("\\", "/") for p in raw_paths]

        nonce = csp_nonce if csp_nonce is not None else self._config.csp_nonce
        base_script_attrs = dict(scripts_attrs) if scripts_attrs else {"type": "module"}
        if nonce and "nonce" not in base_script_attrs:
            base_script_attrs["nonce"] = nonce
        base_style_attrs: dict[str, str] = {"nonce": nonce} if nonce else {}

        if self._is_hot_dev:
            return "".join(
                self._style_tag(self._vite_server_url(p), attrs=base_style_attrs)
                if p.endswith(".css")
                else self._script_tag(self._vite_server_url(p), base_script_attrs)
                for p in paths
            )

        missing = [p for p in paths if p not in self._manifest]
        if missing:
            msg = "Cannot find %s in the Vite manifest. Run 'litestar assets build' and retry."
            raise ImproperlyConfiguredException(msg, missing)

        entry_items, import_items, css_files = self._collect_manifest_graph(paths, visited_entries=_visited)
        return self._render_production_asset_tags(
            entry_items=entry_items,
            import_items=import_items,
            css_files=css_files,
            scripts_attrs=scripts_attrs,
            nonce=nonce,
            base_style_attrs=base_style_attrs,
        )

    def _render_production_asset_tags(
        self,
        *,
        entry_items: list[dict[str, Any]],
        import_items: list[dict[str, Any]],
        css_files: list[str],
        scripts_attrs: "dict[str, str] | None",
        nonce: "str | None",
        base_style_attrs: dict[str, str],
    ) -> str:
        """Render production HTML tags for resolved manifest entry, import, and CSS items."""
        asset_url_base = self._config.asset_url
        tags: list[str] = []
        emitted_css_urls: set[str] = set()

        for css_path in css_files:
            resolved_css_url = urljoin(asset_url_base, css_path)
            emitted_css_urls.add(resolved_css_url)
            css_attrs = dict(base_style_attrs)
            css_integrity = self._find_integrity_for_file(css_path)
            if css_integrity:
                css_attrs["integrity"] = css_integrity
                css_attrs.setdefault("crossorigin", "anonymous")
            tags.append(self._style_tag(resolved_css_url, attrs=css_attrs))

        for entry in entry_items:
            file_path = entry.get("file", "")
            if not isinstance(file_path, str) or not file_path:
                continue
            resolved_url = urljoin(asset_url_base, file_path)
            integrity_val = entry.get("integrity")
            entry_integrity = integrity_val if isinstance(integrity_val, str) and integrity_val else None

            if file_path.endswith(".css"):
                if resolved_url not in emitted_css_urls:
                    emitted_css_urls.add(resolved_url)
                    css_attrs = dict(base_style_attrs)
                    if entry_integrity:
                        css_attrs["integrity"] = entry_integrity
                        css_attrs.setdefault("crossorigin", "anonymous")
                    tags.append(self._style_tag(resolved_url, attrs=css_attrs))
            else:
                entry_script_attrs = dict(scripts_attrs) if scripts_attrs else {"type": "module"}
                if entry_integrity:
                    entry_script_attrs["integrity"] = entry_integrity
                    entry_script_attrs.setdefault("crossorigin", "anonymous")
                if nonce and "nonce" not in entry_script_attrs:
                    entry_script_attrs["nonce"] = nonce
                tags.append(self._script_tag(resolved_url, attrs=entry_script_attrs))

        for imp_entry in import_items:
            imp_file = imp_entry.get("file", "")
            if not isinstance(imp_file, str) or not imp_file or imp_file.endswith(".css"):
                continue
            preload_attrs: dict[str, str] = {}
            imp_integrity = imp_entry.get("integrity")
            if isinstance(imp_integrity, str) and imp_integrity:
                preload_attrs["crossorigin"] = "anonymous"
                preload_attrs["integrity"] = imp_integrity
            if nonce:
                preload_attrs["nonce"] = nonce
            tags.append(self._modulepreload_tag(urljoin(asset_url_base, imp_file), attrs=preload_attrs))

        return "".join(tags)

    def _vite_server_url(self, path: "str | None" = None) -> str:
        """Generate a URL to an asset on the Vite development server.

        Args:
            path: Optional path to append to the dev server base URL.

        Returns:
            The resolved dev server URL string.
        """
        bridge = read_bridge_config()
        app_url = bridge.get("appUrl") if bridge is not None else None
        if isinstance(app_url, str) and app_url:
            base_path = app_url
        else:
            if self._vite_base_path is None:
                self._load_hot_file_sync()
            base_path = self._vite_base_path or f"{self._config.protocol}://{self._config.host}:{self._config.port}"
        return urljoin(base_path, urljoin(self._config.asset_url, path if path is not None else ""))

    @staticmethod
    def _script_tag(src: str, attrs: "dict[str, str] | None" = None) -> str:
        """Generate an HTML script tag with HTML-escaped attribute values.

        Args:
            src: The source URL for the script.
            attrs: Optional attributes for the script tag.

        Returns:
            HTML script tag string.
        """
        if attrs is None:
            attrs = {}
        attrs_str = " ".join(f'{key}="{html.escape(str(value), quote=True)}"' for key, value in attrs.items())
        attrs_prefix = f"{attrs_str} " if attrs_str else ""
        return f'<script {attrs_prefix}src="{html.escape(src, quote=True)}"></script>'

    @staticmethod
    def _style_tag(href: str, attrs: "dict[str, str] | None" = None) -> str:
        """Generate an HTML link tag for CSS with HTML-escaped attribute values.

        Args:
            href: The URL to the CSS file.
            attrs: Optional attributes for the link tag.

        Returns:
            HTML link tag string.
        """
        extra_attrs = " ".join(f'{key}="{html.escape(str(value), quote=True)}"' for key, value in (attrs or {}).items())
        extra_suffix = f" {extra_attrs}" if extra_attrs else ""
        return f'<link rel="stylesheet"{extra_suffix} href="{html.escape(href, quote=True)}" />'

    @staticmethod
    def _modulepreload_tag(href: str, attrs: "dict[str, str] | None" = None) -> str:
        """Generate an HTML link tag for ES module preloading with HTML-escaped attribute values.

        Args:
            href: The URL to the imported module chunk.
            attrs: Optional attributes for the link tag.

        Returns:
            HTML modulepreload link tag string.
        """
        merged = dict(attrs) if attrs else {}
        crossorigin_val = merged.pop("crossorigin", None)
        crossorigin_str = (
            "crossorigin"
            if crossorigin_val is None or crossorigin_val == ""
            else f'crossorigin="{html.escape(str(crossorigin_val), quote=True)}"'
        )
        extra_attrs = " ".join(f'{key}="{html.escape(str(value), quote=True)}"' for key, value in merged.items())
        extra_suffix = f" {extra_attrs}" if extra_attrs else ""
        return f'<link rel="modulepreload" {crossorigin_str}{extra_suffix} href="{html.escape(href, quote=True)}" />'

    def render_preload_headers(
        self,
        path: "str | list[str] | None" = None,
        *,
        manifest: "dict[str, Any] | None" = None,
        html: "str | None" = None,
    ) -> list[str]:
        """Generate RFC 8288 HTTP Link header values for preloading entry scripts, chunks, and stylesheets.

        Matches each stylesheet's ``crossorigin`` parameter to the corresponding
        ``<link rel="stylesheet">`` tag when ``html`` is provided, falling back to
        manifest SRI ``integrity`` entries and ``.html`` manifest entries so browser
        preload credentials modes stay aligned.

        Args:
            path: Optional manifest entry key or list of keys. When omitted, all manifest
                entries marked with ``isEntry=True`` (or all non-chunk manifest keys) are used.
            manifest: Optional manifest dictionary override.
            html: Optional rendered HTML document used to align ``crossorigin`` modes
                with the served stylesheet and module tags.

        Returns:
            List of RFC 8288 ``Link`` header values (empty in development mode or when no manifest is loaded).
        """
        active_manifest = manifest if manifest is not None else self._manifest
        if self._is_hot_dev or not active_manifest:
            return []

        paths = self._resolve_preload_entry_paths(path, active_manifest)
        if not paths:
            return []

        entry_items, import_items, css_files = self._collect_manifest_graph(paths, manifest=active_manifest)
        html_entry_paths = [
            entry_key for entry_key in paths if self._is_html_manifest_entry(entry_key, active_manifest.get(entry_key))
        ]
        html_entry_css: set[str] = set()
        if html_entry_paths:
            _, _, html_css_files = self._collect_manifest_graph(html_entry_paths, manifest=active_manifest)
            html_entry_css.update(html_css_files)

        html_stylesheets, html_scripts = extract_asset_crossorigin_modes(html) if html is not None else ({}, {})
        asset_url_base = self._config.asset_url
        links: list[str] = []
        seen_links: set[str] = set()

        def _append_link(value: str) -> None:
            if value not in seen_links:
                seen_links.add(value)
                links.append(value)

        for entry in entry_items:
            file_path = entry.get("file", "")
            if not isinstance(file_path, str) or not file_path:
                continue
            resolved_url = urljoin(asset_url_base, file_path)
            if file_path.endswith(".css"):
                integrity_val = entry.get("integrity")
                entry_integrity = integrity_val if isinstance(integrity_val, str) and integrity_val else None
                style_mode = self._resolve_style_crossorigin(
                    resolved_url,
                    file_path,
                    asset_url_base,
                    manifest=active_manifest,
                    html_stylesheets=html_stylesheets,
                    from_html_entry=file_path in html_entry_css,
                    entry_integrity=entry_integrity,
                )
                _append_link(self._format_style_preload_header(resolved_url, style_mode))
            else:
                _, script_mode = self._lookup_html_crossorigin(resolved_url, asset_url_base, html_scripts)
                _append_link(self._format_script_preload_header(resolved_url, script_mode))

        for imp_entry in import_items:
            imp_file = imp_entry.get("file", "")
            if not isinstance(imp_file, str) or not imp_file or imp_file.endswith(".css"):
                continue
            resolved_imp = urljoin(asset_url_base, imp_file)
            _, script_mode = self._lookup_html_crossorigin(resolved_imp, asset_url_base, html_scripts)
            _append_link(self._format_script_preload_header(resolved_imp, script_mode))

        for css_path in css_files:
            resolved_css = urljoin(asset_url_base, css_path)
            style_mode = self._resolve_style_crossorigin(
                resolved_css,
                css_path,
                asset_url_base,
                manifest=active_manifest,
                html_stylesheets=html_stylesheets,
                from_html_entry=css_path in html_entry_css,
            )
            _append_link(self._format_style_preload_header(resolved_css, style_mode))

        return links

    @staticmethod
    def _resolve_preload_entry_paths(path: "str | list[str] | None", active_manifest: dict[str, Any]) -> list[str]:
        """Resolve normalized manifest entry keys for preload header generation."""
        if path is not None:
            raw_paths = [path] if isinstance(path, str) else list(path)
            return [p.replace("\\", "/") for p in raw_paths if p.replace("\\", "/") in active_manifest]
        entry_keys = [
            key
            for key, raw_val in active_manifest.items()
            if isinstance(raw_val, dict) and cast("dict[str, Any]", raw_val).get("isEntry") is True
        ]
        if entry_keys:
            return entry_keys
        return [
            key for key, raw_val in active_manifest.items() if isinstance(raw_val, dict) and not key.startswith("_")
        ]

    @staticmethod
    def _is_html_manifest_entry(entry_key: str, raw_entry: Any) -> bool:
        """Return True when a manifest key or its ``src`` denotes a Vite HTML entry."""
        if entry_key.lower().endswith(".html"):
            return True
        if isinstance(raw_entry, dict):
            src = cast("dict[str, Any]", raw_entry).get("src")
            if isinstance(src, str) and src.lower().endswith(".html"):
                return True
        return False

    @staticmethod
    def _lookup_html_crossorigin(
        resolved_url: str, asset_url_base: str, html_modes: dict[str, str | None]
    ) -> tuple[bool, str | None]:
        """Look up an asset URL's ``crossorigin`` mode from parsed HTML tags."""
        if not html_modes:
            return False, None
        if resolved_url in html_modes:
            return True, html_modes[resolved_url]
        for href, mode in html_modes.items():
            parsed_href = urlsplit(href)
            if (
                not parsed_href.scheme
                and not parsed_href.netloc
                and not href.startswith("/")
                and urljoin(asset_url_base, href) == resolved_url
            ):
                return True, mode
        resolved_path = urlsplit(resolved_url).path
        for href, mode in html_modes.items():
            parsed_href = urlsplit(href)
            if (parsed_href.scheme or parsed_href.netloc) and parsed_href.path == resolved_path:
                return True, mode
        return False, None

    def _resolve_style_crossorigin(
        self,
        resolved_url: str,
        css_path: str,
        asset_url_base: str,
        *,
        manifest: dict[str, Any],
        html_stylesheets: dict[str, str | None],
        from_html_entry: bool,
        entry_integrity: str | None = None,
    ) -> str | None:
        """Resolve the RFC 8288 ``crossorigin`` mode for a stylesheet preload header."""
        found, html_mode = self._lookup_html_crossorigin(resolved_url, asset_url_base, html_stylesheets)
        if found:
            return html_mode
        if entry_integrity or self._find_integrity_for_file(css_path, manifest=manifest):
            return "anonymous"
        if from_html_entry:
            return "anonymous"
        return None

    @staticmethod
    def _format_style_preload_header(resolved_url: str, crossorigin_mode: str | None) -> str:
        """Format an RFC 8288 stylesheet preload Link value."""
        if crossorigin_mode == "use-credentials":
            return f"<{resolved_url}>; rel=preload; as=style; crossorigin=use-credentials"
        if crossorigin_mode == "anonymous":
            return f"<{resolved_url}>; rel=preload; as=style; crossorigin"
        return f"<{resolved_url}>; rel=preload; as=style"

    @staticmethod
    def _format_script_preload_header(resolved_url: str, crossorigin_mode: str | None) -> str:
        """Format an RFC 8288 modulepreload Link value."""
        if crossorigin_mode == "use-credentials":
            return f"<{resolved_url}>; rel=modulepreload; as=script; crossorigin=use-credentials"
        return f"<{resolved_url}>; rel=modulepreload; as=script; crossorigin"


async def send_early_hints(scope: Any, send: Any, preload_headers: list[str]) -> None:
    """Send an ASGI 103 Early Hints informational frame when supported by the server scope.

    Args:
        scope: The ASGI connection scope.
        send: The ASGI send callable.
        preload_headers: List of RFC 8288 ``Link`` header values to include.
    """
    if not preload_headers or not isinstance(scope, dict):
        return
    scope_dict = cast("dict[str, Any]", scope)
    extensions = scope_dict.get("extensions")
    if not isinstance(extensions, dict):
        return
    ext_dict = cast("dict[str, Any]", extensions)
    if "http.response.early_hint" not in ext_dict:
        return
    await send({"type": "http.response.early_hint", "links": [header.encode("latin-1") for header in preload_headers]})


class EarlyHintsASGIResponse:
    """ASGI response wrapper that emits 103 Early Hints before delegating to the inner response."""

    __slots__ = ("_inner", "_preload_headers")

    def __init__(self, inner: Any, preload_headers: list[str]) -> None:
        self._inner = inner
        self._preload_headers = preload_headers

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await send_early_hints(scope, send, self._preload_headers)
        await self._inner(scope, receive, send)
