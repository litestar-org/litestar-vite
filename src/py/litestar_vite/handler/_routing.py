"""SPA route handlers and routing helpers."""

import math
import mimetypes
from contextlib import suppress
from typing import TYPE_CHECKING, Any, ClassVar, cast

from litestar import MediaType, Response
from litestar.config.response_cache import ResponseCacheConfig, default_cache_key_builder
from litestar.exceptions import ImproperlyConfiguredException, NotFoundException
from litestar.response import File

from litestar_vite._compat import resolve_to_asgi_request, to_asgi_response
from litestar_vite.loader import EarlyHintsASGIResponse
from litestar_vite.plugin import is_litestar_route
from litestar_vite.plugin._static import IMMUTABLE_CACHE_CONTROL, is_hashed_asset_path

if TYPE_CHECKING:
    from collections.abc import Callable

    from litestar.connection import Request
    from litestar.response.base import ASGIResponse

    from litestar_vite.handler._app import AppHandler


_HTML_MEDIA_RANGE_SPECIFICITY: dict[str, int] = {"text/html": 2, "text/*": 1, "*/*": 0}


class _PreloadHTMLResponse(Response[bytes]):
    """HTML response that optionally emits ASGI 103 Early Hints before 200 OK.

    Marks ``is_cacheable`` as ``False`` because ``to_asgi_response`` returns
    ``EarlyHintsASGIResponse`` rather than ``ASGIResponse`` when ``early_hints``
    is enabled. ``spa_handler_prod`` returns a standard ``Response`` when early
    hints are disabled so ``SPAConfig.cache_duration`` remains cacheable.
    """

    __slots__ = ("_early_hints", "_preload_headers")
    is_cacheable: ClassVar[bool] = False

    def __init__(self, content: bytes, *, preload_headers: list[str], early_hints: bool, **kwargs: Any) -> None:
        super().__init__(content=content, **kwargs)
        self._preload_headers = preload_headers
        self._early_hints = early_hints

    def to_asgi_response(self, app: Any = None, request: Any = None, **kwargs: Any) -> "ASGIResponse":
        resolved_request = resolve_to_asgi_request(app, request)
        asgi_response = to_asgi_response(super().to_asgi_response, resolved_request, **kwargs)
        if self._early_hints and self._preload_headers:
            return cast("ASGIResponse", EarlyHintsASGIResponse(asgi_response, self._preload_headers))
        return asgi_response


def is_static_asset_path(request_path: str, asset_prefix: str | None) -> bool:
    """Check if a request path targets static assets rather than SPA routes.

    Args:
        request_path: Incoming request path.
        asset_prefix: Normalized asset URL prefix (e.g., ``/static``) or None.

    Returns:
        True when ``request_path`` matches the asset prefix (or a descendant path), otherwise False.
    """
    if not asset_prefix:
        return False
    return request_path == asset_prefix or request_path.startswith(f"{asset_prefix}/")


def get_route_opt(request: "Request[Any, Any, Any]") -> "dict[str, Any] | None":
    """Return the current route handler opt dict when available.

    Returns:
        The route handler ``opt`` mapping, or None if unavailable.
    """
    route_handler = request.scope.get("route_handler")
    with suppress(AttributeError):
        opt_any = cast("Any", route_handler).opt
        return cast("dict[str, Any] | None", opt_any)
    return None  # pragma: no cover


def get_route_asset_prefix(request: "Request[Any, Any, Any]", opt: "dict[str, Any] | None" = None) -> str | None:
    """Get the static asset prefix for the current SPA route handler.

    Returns:
        The asset URL prefix for this SPA route, or None if not configured.
    """
    if opt is None:
        opt = get_route_opt(request)
    if opt is None:
        return None
    asset_prefix = opt.get("_vite_asset_prefix")
    if isinstance(asset_prefix, str) and asset_prefix:
        return asset_prefix
    return None


def get_spa_handler_from_request(
    request: "Request[Any, Any, Any]", opt: "dict[str, Any] | None" = None
) -> "AppHandler":
    """Resolve the SPA handler instance for the current request.

    This is stored on the SPA route handler's ``opt`` when the route is created.

    Args:
        request: Incoming request.
        opt: Optional pre-resolved route handler opt mapping.

    Returns:
        The configured SPA handler instance.

    Raises:
        ImproperlyConfiguredException: If the SPA handler is not available on the route metadata.
    """
    from litestar_vite.handler._app import AppHandler

    if opt is None:
        opt = get_route_opt(request)
    handler = opt.get("_vite_spa_handler") if opt is not None else None

    if isinstance(handler, AppHandler):
        return handler
    msg = "SPA handler is not available for this route. Ensure AppHandler.create_route_handler() was used."
    raise ImproperlyConfiguredException(msg)


def request_accepts_html(request: "Request[Any, Any, Any]") -> bool:
    """Return whether the request ``Accept`` header permits an HTML SPA response.

    Missing or empty ``Accept`` headers default to allowing HTML so browsers,
    ``curl``, and test clients work without extra headers. When an explicit
    ``Accept`` header is present, the most specific media range matching
    ``text/html`` (``text/html`` > ``text/*`` > ``*/*``) determines acceptance
    and must carry a quality value greater than zero.

    Args:
        request: Incoming Litestar request.

    Returns:
        True when the client accepts ``text/html`` or sent no ``Accept`` preference.
    """
    accept_headers = request.headers.getall("accept", [])
    raw_accept = ",".join(value for value in accept_headers if value.strip())
    if not raw_accept:
        return True

    best_specificity = -1
    best_quality = 0.0
    has_media_range = False

    for raw_range in raw_accept.split(","):
        token = raw_range.strip()
        if not token:
            continue
        has_media_range = True
        parts = token.split(";")
        specificity = _HTML_MEDIA_RANGE_SPECIFICITY.get(parts[0].strip().lower())
        if specificity is None:
            continue

        quality = _parse_accept_quality(parts[1:])
        if specificity > best_specificity:
            best_specificity = specificity
            best_quality = quality
        elif specificity == best_specificity:
            best_quality = max(best_quality, quality)

    if not has_media_range:
        return True
    return best_specificity >= 0 and best_quality > 0.0


def spa_cache_key_builder(request: "Request[Any, Any, Any]") -> str:
    """Build a response cache key that separates HTML-accepting requests from non-HTML ones.

    Delegates to the application's configured response cache key builder when
    available, then appends a boolean suffix so cached SPA HTML is never served
    to clients whose ``Accept`` header rejects ``text/html``.

    Args:
        request: Incoming Litestar request.

    Returns:
        Cache key string scoped by HTML acceptance.
    """
    cache_config = getattr(request.app, "response_cache_config", None)
    key_builder: "Callable[[Request[Any, Any, Any]], str]" = (
        cache_config.key_builder if isinstance(cache_config, ResponseCacheConfig) else default_cache_key_builder
    )
    return f"{key_builder(request)}:html={int(request_accepts_html(request))}"


async def spa_handler_dev(request: "Request[Any, Any, Any]") -> Response[str]:
    """Serve the SPA HTML (dev mode - proxied from Vite).

    Returns:
        The HTML response from the Vite dev server.
    """
    spa_handler = _resolve_spa_route(request)
    html = await spa_handler.get_html(request)
    return Response(content=html, status_code=200, media_type=MediaType.HTML, headers={"Vary": "Accept"})


async def spa_handler_prod(request: "Request[Any, Any, Any]") -> Response[bytes] | File:
    """Serve production root static assets (when ``asset_url="/"``) or SPA HTML.

    When ``AppHandler`` owns root static serving because ``asset_url="/"`` would
    collide with a separate root static router on Litestar 3, matching files under
    ``bundle_dir`` are served as inline ``File`` responses before the HTML
    ``Accept`` check so scripts, stylesheets, and images receive their real media
    types and cache headers rather than ``index.html``.

    Returns:
        An inline ``File`` response for matching root assets or an HTML bytes response.
    """
    spa_handler = _resolve_spa_handler(request)
    if (static_file := spa_handler.resolve_root_static_file(request.url.path)) is not None:
        media_type = mimetypes.guess_type(static_file.name)[0] or "application/octet-stream"
        file_headers: dict[str, str] = {}
        if spa_handler.config.immutable_cache_headers and is_hashed_asset_path(static_file):
            file_headers["cache-control"] = IMMUTABLE_CACHE_CONTROL
        elif spa_handler.static_files_config is not None and spa_handler.static_files_config.cache_control is not None:
            file_headers["cache-control"] = spa_handler.static_files_config.cache_control.to_header()
        return File(
            path=static_file, media_type=media_type, content_disposition_type="inline", headers=file_headers or None
        )
    if not request_accepts_html(request):
        raise NotFoundException
    body = await spa_handler.get_bytes(request)
    preload_headers = spa_handler.get_preload_headers()
    headers: dict[str, str] = {"Vary": "Accept"}
    if preload_headers and spa_handler.config.link_preload_headers:
        headers["Link"] = ", ".join(preload_headers)
    if preload_headers and spa_handler.config.early_hints:
        return _PreloadHTMLResponse(
            content=body,
            status_code=200,
            media_type=MediaType.HTML,
            headers=headers,
            preload_headers=preload_headers,
            early_hints=True,
        )
    return Response(content=body, status_code=200, media_type=MediaType.HTML, headers=headers)


def _parse_accept_quality(params: list[str]) -> float:
    """Parse the RFC 9110 ``q`` quality parameter from media-range parameters.

    Returns:
        Parsed quality value in ``[0.0, 1.0]``, or ``1.0`` when omitted or invalid.
    """
    for raw_param in params:
        key, sep, value = raw_param.partition("=")
        if not sep or key.strip().lower() != "q":
            continue
        try:
            quality = float(value.strip())
        except ValueError:
            return 1.0
        if math.isnan(quality):
            return 1.0
        return max(0.0, min(1.0, quality))
    return 1.0


def _resolve_spa_handler(request: "Request[Any, Any, Any]") -> "AppHandler":
    """Reject non-SPA static/Litestar routes and resolve the configured ``AppHandler``."""
    path = request.url.path
    opt = get_route_opt(request)
    asset_prefix = get_route_asset_prefix(request, opt=opt)
    if is_static_asset_path(path, asset_prefix):
        raise NotFoundException
    if path != "/" and is_litestar_route(path, request.app):
        raise NotFoundException
    return get_spa_handler_from_request(request, opt=opt)


def _resolve_spa_route(request: "Request[Any, Any, Any]") -> "AppHandler":
    """Reject non-SPA requests and resolve the handler for an SPA request.

    Both the dev and production handlers apply identical routing guards; only the body
    they produce differs.

    Args:
        request: Incoming request.

    Returns:
        The SPA handler configured for this route.

    Raises:
        NotFoundException: If the path matches a static asset or a Litestar route,
            or the request ``Accept`` header rejects HTML.
    """
    spa_handler = _resolve_spa_handler(request)
    if not request_accepts_html(request):
        raise NotFoundException
    return spa_handler
