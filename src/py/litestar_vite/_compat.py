"""Feature-detected compatibility helpers for Litestar 2.25+ and Litestar 3.0."""

import importlib
import inspect
import re
import sys
import types
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, MutableMapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast

from litestar import Controller, Router
from litestar import di as litestar_di
from litestar.dto import AbstractDTO
from litestar.handlers import HTTPRouteHandler, WebsocketRouteHandler
from litestar.handlers.base import BaseRouteHandler
from litestar.response import Response
from litestar.response.base import ASGIResponse
from litestar.routes import HTTPRoute, WebSocketRoute
from litestar.static_files import create_static_files_router
from litestar.template.base import csrf_token as litestar_csrf_token

from litestar_vite._typing import module_installed
from litestar_vite.exceptions import MissingDependencyError

if TYPE_CHECKING:
    from litestar._openapi.schema_generation import SchemaCreator
    from litestar.config.app import AppConfig
    from litestar.connection import Request
    from litestar.openapi.spec import Reference, Schema
    from litestar.types import TypeEncodersMap
    from litestar.typing import FieldDefinition

__all__ = (
    "DTO_SCHEMA_TAKES_HANDLER",
    "HAS_OWNERSHIP_LAYERS",
    "HAS_V3_DI",
    "HAS_V3_RESPONSE",
    "STATIC_ROUTER_HAS_SYMLINK_OPTION",
    "LitestarCLIPrimitives",
    "RouteInventory",
    "_FallbackConsole",
    "_LazyConsole",
    "build_middleware_constraints",
    "collect_route_inventory",
    "console",
    "create_asgi_response",
    "create_dto_openapi_schema",
    "create_openapi_parameters",
    "create_static_files_router_compat",
    "get_csrf_token",
    "get_openapi_context_types",
    "get_plugin",
    "get_response_type_handler",
    "has_inherited_route_opt",
    "is_channels_plugin_ws_handler",
    "iter_router_handlers",
    "iter_router_http_paths",
    "load_litestar_cli_primitives",
    "register_typed_provider",
    "resolve_include_in_schema",
    "resolve_return_dto",
    "resolve_to_asgi_request",
    "resolve_type_encoders",
    "set_handler_fn",
    "set_response_type_handler",
    "strip_rich_markup",
    "to_asgi_response",
)

PluginT = TypeVar("PluginT")

HAS_V3_DI: bool = hasattr(litestar_di, "Provider")
HAS_V3_RESPONSE: bool = (
    "app" not in inspect.signature(cast("Callable[..., Any]", cast("Any", Response).to_asgi_response)).parameters
)
DTO_SCHEMA_TAKES_HANDLER: bool = "route_handler" in inspect.signature(AbstractDTO.create_openapi_schema).parameters
HAS_OWNERSHIP_LAYERS: bool = hasattr(BaseRouteHandler, "ownership_layers")
STATIC_ROUTER_HAS_SYMLINK_OPTION: bool = (
    "allow_symlinks_outside_directory" in inspect.signature(create_static_files_router).parameters
)

_RICH_MARKUP_RE: re.Pattern[str] = re.compile(r"((\\*)\[(?:/[^\]]*|[a-zA-Z#@][^\]]*)\])")


def _normalize_inventory_path(path: str) -> str:
    """Normalize a route path with a single leading slash and no trailing slash."""
    segments = [part for part in path.split("/") if part]
    return "/" + "/".join(segments)


def _join_route_path(prefix: str, path: str, *, deduplicate_prefix: bool = False) -> str:
    """Combine a parent route prefix and child path, avoiding Litestar 3 prefix doubling."""
    norm_prefix = _normalize_inventory_path(prefix) if prefix else ""
    norm_path = _normalize_inventory_path(path)
    if not norm_prefix or norm_prefix == "/":
        return norm_path
    if deduplicate_prefix and (norm_path == norm_prefix or norm_path.startswith(f"{norm_prefix}/")):
        return norm_path
    if norm_path == "/":
        return norm_prefix
    return f"{norm_prefix}{norm_path}"


def _iter_controller_handlers(controller_cls: type[Controller]) -> Iterator[HTTPRouteHandler | WebsocketRouteHandler]:
    """Yield HTTP and WebSocket handlers from a controller class without touching slot descriptors."""
    seen_names: set[str] = set()
    for cls in controller_cls.__mro__:
        for name, value in cls.__dict__.items():
            if name in seen_names:
                continue
            seen_names.add(name)
            if isinstance(value, types.MemberDescriptorType):
                continue
            if isinstance(value, (HTTPRouteHandler, WebsocketRouteHandler)):
                yield value


class RouteInventory:
    """Collected HTTP and WebSocket routes across Litestar 2 and 3.

    Attributes:
        http_methods_by_path: Mapping from normalized HTTP path to uppercase method names.
        websocket_paths: Set of normalized WebSocket route paths.
    """

    __slots__ = ("http_methods_by_path", "websocket_paths")

    def __init__(
        self, http_methods_by_path: dict[str, set[str]] | None = None, websocket_paths: set[str] | None = None
    ) -> None:
        self.http_methods_by_path: dict[str, set[str]] = (
            http_methods_by_path if http_methods_by_path is not None else {}
        )
        self.websocket_paths: set[str] = websocket_paths if websocket_paths is not None else set()

    def has_http_path(self, path: str, methods: Iterable[str] | None = None) -> bool:
        """Return whether ``path`` is registered for any HTTP method or any method in ``methods``.

        Args:
            path: Route path to look up.
            methods: Optional iterable of HTTP method names (case-insensitive).

        Returns:
            ``True`` when a matching HTTP registration exists, otherwise ``False``.
        """
        registered = self.http_methods_by_path.get(_normalize_inventory_path(path))
        if not registered:
            return False
        if methods is None:
            return True
        wanted = {str(method).upper() for method in methods}
        return bool(registered & wanted)

    def has_websocket_path(self, path: str) -> bool:
        """Return whether ``path`` is registered as a WebSocket route.

        Args:
            path: WebSocket route path to look up.

        Returns:
            ``True`` when a matching WebSocket registration exists, otherwise ``False``.
        """
        return _normalize_inventory_path(path) in self.websocket_paths

    def has_path_param_at_prefix(self, prefix: str) -> bool:
        """Return whether any registered route has a dynamic ``{...}`` segment immediately under ``prefix``.

        Args:
            prefix: Parent path prefix to inspect (for example, ``"/"`` or ``"/users"``).

        Returns:
            ``True`` if an HTTP or WebSocket route has a ``{...}`` segment directly beneath ``prefix``.
        """
        normalized_prefix = _normalize_inventory_path(prefix)
        child_prefix = "/" if normalized_prefix == "/" else f"{normalized_prefix}/"
        for path in (*self.http_methods_by_path, *self.websocket_paths):
            if not path.startswith(child_prefix):
                continue
            remainder = path[len(child_prefix) :]
            if not remainder:
                continue
            segment = remainder.split("/", 1)[0]
            if segment.startswith("{") and segment.endswith("}") and len(segment) > 2:
                return True
        return False


def _record_route_item(
    item: Any, inventory: RouteInventory, prefix: str = "", *, deduplicate_prefix: bool = False
) -> None:
    """Recursively collect route paths and methods from handlers, controllers, and routers."""
    if isinstance(item, HTTPRouteHandler):
        methods = {str(method).upper() for method in item.http_methods}
        for path in item.paths:
            normalized = _join_route_path(prefix, path, deduplicate_prefix=deduplicate_prefix)
            inventory.http_methods_by_path.setdefault(normalized, set()).update(methods)
        return

    if isinstance(item, WebsocketRouteHandler):
        for path in item.paths:
            normalized = _join_route_path(prefix, path, deduplicate_prefix=deduplicate_prefix)
            inventory.websocket_paths.add(normalized)
        return

    if isinstance(item, type) and issubclass(item, Controller):
        ctrl_path_attr = getattr(item, "path", "")
        ctrl_path = ctrl_path_attr if isinstance(ctrl_path_attr, str) else ""
        ctrl_prefix = _join_route_path(prefix, ctrl_path, deduplicate_prefix=deduplicate_prefix)
        for handler in _iter_controller_handlers(item):
            _record_route_item(handler, inventory, ctrl_prefix, deduplicate_prefix=deduplicate_prefix)
        return

    if hasattr(item, "routes"):
        for route in item.routes:
            if isinstance(route, HTTPRoute):
                normalized = _join_route_path(prefix, route.path, deduplicate_prefix=False)
                methods = {str(method).upper() for method in route.methods}
                inventory.http_methods_by_path.setdefault(normalized, set()).update(methods)
            elif isinstance(route, WebSocketRoute):
                normalized = _join_route_path(prefix, route.path, deduplicate_prefix=False)
                inventory.websocket_paths.add(normalized)
        return

    if isinstance(item, Router) or hasattr(item, "route_handlers"):
        raw_router_path = getattr(item, "path", "")
        router_path = raw_router_path if isinstance(raw_router_path, str) else ""
        router_prefix = _join_route_path(prefix, router_path, deduplicate_prefix=True)
        for child in getattr(item, "route_handlers", ()):
            _record_route_item(child, inventory, router_prefix, deduplicate_prefix=True)


def collect_route_inventory(route_handlers: Iterable[Any]) -> RouteInventory:
    """Walk route handlers, controllers, and routers into a normalized ``RouteInventory``.

    Supports Litestar 2 (``Router.routes``) and Litestar 3 (``Router.route_handlers``
    with slotted ``Controller`` classes and joined ``handler.paths``).

    Args:
        route_handlers: Iterable of handlers, controllers, or routers.

    Returns:
        A populated ``RouteInventory`` instance.
    """
    inventory = RouteInventory()
    for item in route_handlers:
        _record_route_item(item, inventory)
    return inventory


def create_static_files_router_compat(**kwargs: Any) -> Router:
    """Create a Litestar static files router across Litestar 2 and 3.

    Defaults ``allow_symlinks_outside_directory`` to ``False`` on Litestar 3 when
    not supplied, and drops that keyword argument on Litestar 2 where it is absent.

    Args:
        **kwargs: Keyword arguments forwarded to ``litestar.static_files.create_static_files_router``.

    Returns:
        Configured Litestar ``Router`` serving static files.
    """
    resolved_kwargs = dict(kwargs)
    if STATIC_ROUTER_HAS_SYMLINK_OPTION:
        resolved_kwargs.setdefault("allow_symlinks_outside_directory", False)
    else:
        resolved_kwargs.pop("allow_symlinks_outside_directory", None)
    return create_static_files_router(**resolved_kwargs)


class LitestarCLIPrimitives:
    """Resolved Litestar CLI exception, environment, and group classes."""

    __slots__ = ("cli_exception", "env", "group")

    def __init__(self, *, cli_exception: Any, env: Any, group: Any) -> None:
        self.cli_exception = cli_exception
        self.env = env
        self.group = group


def get_plugin(app: Any, plugin_type: type[PluginT]) -> PluginT | None:
    """Return a registered plugin instance by class (or subclass), or ``None`` when absent.

    Args:
        app: Litestar application instance (or object exposing ``plugins``).
        plugin_type: Plugin class to look up in the application's plugin registry.

    Returns:
        The registered plugin instance, or ``None`` if not registered.
    """
    plugins = getattr(app, "plugins", None)
    if plugins is None:
        return None
    getter = getattr(plugins, "get", None)
    if callable(getter):
        try:
            return cast("PluginT | None", getter(plugin_type))
        except KeyError:
            pass
    if isinstance(plugins, Iterable):
        for plugin in plugins:
            if isinstance(plugin, plugin_type):
                return plugin
    return None


def get_csrf_token(request: Any) -> str:
    """Read the active CSRF token for ``request`` using Litestar's public helper.

    Args:
        request: Active ``Request`` or ``ASGIConnection`` instance.

    Returns:
        The CSRF token string, or ``""`` when CSRF middleware did not set one.
    """
    return litestar_csrf_token({"request": request})


def build_middleware_constraints(*, before: Sequence[Any] = ()) -> Any:
    """Build a Litestar 3 ``MiddlewareConstraints`` instance when supported.

    Args:
        before: Middlewares this middleware must run before.

    Returns:
        A configured ``MiddlewareConstraints`` instance, or ``None`` on Litestar 2.
    """
    try:
        constraints_module = importlib.import_module("litestar.middleware.constraints")
    except ImportError:
        return None
    constraints_cls = getattr(constraints_module, "MiddlewareConstraints", None)
    if constraints_cls is None:
        return None
    constraints: Any = constraints_cls()
    for target in before:
        constraints = constraints.apply_before(target)
    return constraints


def iter_router_handlers(router: Any) -> Iterator[Any]:
    """Yield route handlers registered on a ``Router`` across Litestar 2 and 3.

    Litestar 2 stores compiled routes on ``Router.routes`` and does not expose
    ``Router.route_handlers``; Litestar 3 exposes ``Router.route_handlers`` and
    removes ``Router.routes``.

    Args:
        router: Litestar ``Router`` instance.

    Yields:
        Route handler instances registered on ``router`` (including nested routers).
    """
    if hasattr(router, "routes"):
        for route in router.routes:
            route_handlers = getattr(route, "route_handlers", None)
            if route_handlers is not None:
                yield from route_handlers
            else:
                route_handler = getattr(route, "route_handler", None)
                if route_handler is not None:
                    yield route_handler
        return

    for item in getattr(router, "route_handlers", ()):
        if isinstance(item, Router):
            yield from iter_router_handlers(item)
        else:
            yield item


def iter_router_http_paths(router: Any, prefix: str = "") -> Iterator[str]:
    """Yield HTTP route paths defined under a router, controller, or handler across Litestar 2 and 3.

    Args:
        router: Litestar ``Router``, ``Controller`` subclass, or ``HTTPRouteHandler``.
        prefix: Optional ancestor path prefix to prepend.

    Yields:
        Combined HTTP route path strings.
    """
    if isinstance(router, HTTPRouteHandler):
        for path in router.paths:
            yield prefix.rstrip("/") + "/" + path.lstrip("/")
        return

    if isinstance(router, type) and issubclass(router, Controller):
        ctrl_path_attr = getattr(router, "path", "")
        ctrl_path = ctrl_path_attr if isinstance(ctrl_path_attr, str) else ""
        ctrl_prefix = prefix.rstrip("/") + "/" + ctrl_path.lstrip("/")
        for _, member in inspect.getmembers(router):
            if isinstance(member, HTTPRouteHandler):
                for path in member.paths:
                    yield ctrl_prefix.rstrip("/") + "/" + path.lstrip("/")
        return

    target: Any = cast("Any", router)
    if hasattr(target, "routes"):
        for route in target.routes:
            if isinstance(route, HTTPRoute):
                yield prefix.rstrip("/") + "/" + route.path.lstrip("/")
        return

    router_path = getattr(target, "path", "")
    router_prefix = prefix.rstrip("/") + "/" + (router_path if isinstance(router_path, str) else "").lstrip("/")
    for item in getattr(target, "route_handlers", ()):
        if isinstance(item, (HTTPRouteHandler, Router)) or (isinstance(item, type) and issubclass(item, Controller)):
            yield from iter_router_http_paths(item, router_prefix)


def is_channels_plugin_ws_handler(route_handler: Any, app: Any) -> bool:
    """Return whether ``route_handler`` was generated by Litestar's ``ChannelsPlugin``.

    Args:
        route_handler: WebSocket route handler to inspect.
        app: Active Litestar application instance.

    Returns:
        ``True`` when ``route_handler`` belongs to an installed ``ChannelsPlugin``.
    """
    channels_module = sys.modules.get("litestar.channels")
    channels_plugin_cls = getattr(channels_module, "ChannelsPlugin", None) if channels_module is not None else None
    if channels_plugin_cls is None:
        return False

    channels_plugin = get_plugin(app, channels_plugin_cls)
    if channels_plugin is None:
        return False

    fn: Any = getattr(route_handler, "fn", None)
    inner: Any = getattr(fn, "_fn", fn)
    if hasattr(inner, "func"):
        inner = inner.func

    ws_handler_func = getattr(channels_plugin_cls, "_ws_handler_func", None)
    if (
        ws_handler_func is not None
        and getattr(inner, "__self__", None) is channels_plugin
        and getattr(inner, "__func__", None) is ws_handler_func
    ):
        return True

    closure = getattr(inner, "__closure__", None)
    code = getattr(inner, "__code__", None)
    factory_code = getattr(getattr(channels_plugin_cls, "_create_ws_handler_func", None), "__code__", None)
    if closure is None or code is None or factory_code is None or code not in factory_code.co_consts:
        return False
    for cell in closure:
        try:
            if cell.cell_contents is channels_plugin:
                return True
        except ValueError:
            continue
    return False


def get_openapi_context_types() -> tuple[type[Any], type[Any]]:
    """Resolve ``OpenAPIContext`` and ``SchemaCreator``, trying public ``litestar.openapi`` first.

    Returns:
        Tuple of ``(OpenAPIContext, SchemaCreator)`` classes.
    """
    public_openapi = importlib.import_module("litestar.openapi")
    context_cls = getattr(public_openapi, "OpenAPIContext", None)
    creator_cls = getattr(public_openapi, "SchemaCreator", None)
    if context_cls is not None and creator_cls is not None:
        return cast("type[Any]", context_cls), cast("type[Any]", creator_cls)

    datastructures = importlib.import_module("litestar._openapi.datastructures")
    schema_generation = importlib.import_module("litestar._openapi.schema_generation")
    return cast("type[Any]", datastructures.OpenAPIContext), cast("type[Any]", schema_generation.SchemaCreator)


def create_openapi_parameters(openapi_context: Any, route_handler: Any, path_parameters: Any) -> Any:
    """Call Litestar's ``create_parameters_for_handler``, trying public ``litestar.openapi`` first.

    Args:
        openapi_context: Active Litestar ``OpenAPIContext``.
        route_handler: Route handler whose parameters are extracted.
        path_parameters: Route path parameter definitions.

    Returns:
        Sequence of OpenAPI parameter objects.
    """
    public_openapi = importlib.import_module("litestar.openapi")
    helper = getattr(public_openapi, "create_parameters_for_handler", None)
    if helper is None:
        parameters_module = importlib.import_module("litestar._openapi.parameters")
        helper = parameters_module.create_parameters_for_handler
    return helper(openapi_context, route_handler, path_parameters)


def load_litestar_cli_primitives() -> LitestarCLIPrimitives:
    """Resolve Litestar CLI base classes, preferring public ``litestar.cli`` exports.

    Checks ``litestar.cli`` first for forward compatibility with public CLI re-exports,
    then falls back to ``litestar.cli._utils`` for Litestar 2.25+.

    Raises:
        MissingDependencyError: When Litestar CLI dependencies are unavailable.

    Returns:
        Resolved ``LitestarCLIException``, ``LitestarEnv``, and ``LitestarGroup`` classes.
    """
    last_error: ImportError | None = None
    for module_name in ("litestar.cli", "litestar.cli._utils"):
        try:
            cli_module = importlib.import_module(module_name)
        except ImportError as exc:
            last_error = exc
            continue

        exc_cls = getattr(cli_module, "LitestarCLIException", None)
        env_cls = getattr(cli_module, "LitestarEnv", None)
        group_cls = getattr(cli_module, "LitestarGroup", None)
        if exc_cls is not None and env_cls is not None and group_cls is not None:
            return LitestarCLIPrimitives(cli_exception=exc_cls, env=env_cls, group=group_cls)

    missing_name = getattr(last_error, "name", None) if last_error is not None else None
    if not missing_name and last_error is not None:
        missing_name = getattr(getattr(last_error, "__cause__", None), "name", None)
    package = (
        missing_name
        if isinstance(missing_name, str) and missing_name and not missing_name.startswith("litestar")
        else "click"
    )
    if last_error is not None:
        raise MissingDependencyError(package=package, extra="cli") from last_error
    raise MissingDependencyError(package=package, extra="cli")


def resolve_to_asgi_request(app: Any = None, request: Any = None) -> "Request[Any, Any, Any]":
    """Normalize Litestar 2 ``(app, request)`` and Litestar 3 ``(request,)`` call shapes.

    Args:
        app: Litestar application instance in v2 or the positional ``request`` in v3.
        request: Request instance when supplied as the second positional or keyword argument.

    Raises:
        TypeError: When both ``app`` and ``request`` are ``None``.

    Returns:
        The resolved ``Request`` instance.
    """
    if request is not None:
        return cast("Request[Any, Any, Any]", request)
    if app is not None:
        return cast("Request[Any, Any, Any]", app)
    msg = "to_asgi_response requires a request argument."
    raise TypeError(msg)


def to_asgi_response(target: Any, request: Any, **kwargs: Any) -> ASGIResponse:
    """Invoke ``to_asgi_response`` across Litestar 2 and Litestar 3 signatures.

    Litestar 2.25 emits deprecation warnings when ``app`` is non-``None`` or when
    ``encoded_headers`` is passed, and Litestar 3 drops both parameters. Any
    non-empty ``encoded_headers`` are decoded as Latin-1 and merged into a copy of
    ``headers`` without overwriting case-insensitive matches before forwarding.

    Args:
        target: A ``Response`` instance or a bound ``to_asgi_response`` callable.
        request: The active request object.
        **kwargs: Additional keyword arguments forwarded to ``to_asgi_response``.

    Returns:
        The resulting ``ASGIResponse`` instance.
    """
    fn: Callable[..., Any] = cast("Any", target).to_asgi_response if isinstance(target, Response) else target
    raw_encoded_headers = kwargs.pop("encoded_headers", None)
    if raw_encoded_headers is not None:
        encoded_items = list(raw_encoded_headers)
        if encoded_items:
            existing = kwargs.get("headers")
            merged_headers: dict[str, Any] = dict(existing) if existing is not None else {}
            existing_lower = {str(name).lower() for name in merged_headers}
            for key_bytes, value_bytes in encoded_items:
                header_name = key_bytes.decode("latin-1")
                lower_name = header_name.lower()
                if lower_name not in existing_lower:
                    merged_headers[header_name] = value_bytes.decode("latin-1")
                    existing_lower.add(lower_name)
            kwargs["headers"] = merged_headers
    if HAS_V3_RESPONSE:
        return cast("ASGIResponse", fn(request=request, **kwargs))
    return cast("ASGIResponse", fn(app=None, request=request, **kwargs))


def create_asgi_response(
    *,
    background: Any = None,
    body: bytes | str = b"",
    content_length: int | None = None,
    cookies: Any = None,
    encoded_headers: Iterable[tuple[bytes, bytes]] | None = None,
    encoding: str = "utf-8",
    headers: dict[str, Any] | Iterable[tuple[str, str]] | None = None,
    is_head_response: bool = False,
    media_type: Any = None,
    status_code: int | None = None,
) -> ASGIResponse:
    """Construct an ``ASGIResponse`` while preserving raw Latin-1 headers across Litestar 2 and 3.

    Decoded Latin-1 pairs from ``encoded_headers`` are placed before caller-supplied
    ``headers`` in a ``list[tuple[str, str]]`` so repeated header names (such as
    ``Set-Cookie`` or ``Link``) are preserved without mutating the caller's mapping
    or passing the deprecated/removed ``encoded_headers`` argument to ``ASGIResponse``.

    Args:
        background: Optional background task or tasks.
        body: Response body bytes or string.
        content_length: Optional explicit content length.
        cookies: Optional iterable of cookies.
        encoded_headers: Optional iterable of raw Latin-1 ``(name, value)`` byte pairs.
        encoding: Text encoding name.
        headers: Optional header mapping or iterable of string pairs.
        is_head_response: Whether the response corresponds to a ``HEAD`` request.
        media_type: Optional response media type.
        status_code: Optional HTTP status code.

    Returns:
        A configured ``ASGIResponse`` instance.
    """
    resolved_headers: dict[str, Any] | Iterable[tuple[str, str]] | None = headers
    if encoded_headers is not None:
        encoded_items = list(encoded_headers)
        if encoded_items:
            merged_headers: list[tuple[str, str]] = [
                (key_bytes.decode("latin-1"), value_bytes.decode("latin-1")) for key_bytes, value_bytes in encoded_items
            ]
            if headers is not None:
                header_items: Iterable[tuple[Any, Any]] = (
                    cast("Mapping[Any, Any]", headers).items() if isinstance(headers, Mapping) else headers
                )
                merged_headers.extend((str(key), str(value)) for key, value in header_items)
            resolved_headers = merged_headers

    return ASGIResponse(
        background=background,
        body=body,
        content_length=content_length,
        cookies=cookies,
        encoding=encoding,
        headers=resolved_headers,
        is_head_response=is_head_response,
        media_type=media_type,
        status_code=status_code,
    )


def set_handler_fn(handler: Any, fn: Callable[..., Any]) -> None:
    """Assign a wrapped handler callable on both Litestar 2 and Litestar 3 handlers.

    Args:
        handler: Route handler instance.
        fn: Callable to install as the handler implementation.
    """
    if hasattr(handler, "_fn"):
        handler._fn = fn
    else:
        handler.fn = fn


def get_response_type_handler(handler: Any) -> Callable[..., Awaitable[Any]]:
    """Read the response-type converter callable from a Litestar 2 or 3 handler.

    Args:
        handler: Route handler instance.

    Returns:
        The asynchronous response-type conversion callable.
    """
    if hasattr(handler, "get_response_handler"):
        return cast("Callable[..., Awaitable[Any]]", handler.get_response_handler(is_response_type_data=True))
    return cast("Callable[..., Awaitable[Any]]", handler._response_type_handler)


def set_response_type_handler(handler: Any, converter: Callable[..., Awaitable[Any]]) -> None:
    """Replace the response-type converter callable on a Litestar 2 or 3 handler.

    Args:
        handler: Route handler instance.
        converter: Replacement asynchronous response-type conversion callable.
    """
    if hasattr(handler, "_response_handler_mapping"):
        handler._response_handler_mapping["response_type_handler"] = converter
    else:
        handler._response_type_handler = converter


def has_inherited_route_opt(handler: Any, key: str, *, app: Any = None) -> bool:
    """Return whether ``key`` was set on an ancestor layer rather than only on ``handler``.

    On Litestar 2 (where ``ownership_layers`` is present), checks every ancestor layer
    excluding ``handler`` itself. On Litestar 3 (where ``ownership_layers`` was removed),
    checks ``app.opt`` when ``app`` is provided.

    Args:
        handler: Route handler instance.
        key: Route ``opt`` dictionary key to inspect.
        app: Optional ``Litestar`` application instance used on Litestar 3.

    Returns:
        ``True`` if an ancestor layer (or ``app.opt`` on Litestar 3) defines ``key``.
    """
    if HAS_OWNERSHIP_LAYERS and hasattr(handler, "ownership_layers"):
        return any(key in (layer.opt or {}) for layer in handler.ownership_layers[:-1])
    if app is not None:
        app_opt = getattr(app, "opt", None)
        if isinstance(app_opt, Mapping) and key in app_opt:
            return True
    return False


def resolve_type_encoders(handler: Any) -> "TypeEncodersMap":
    """Read merged ``type_encoders`` without triggering Litestar 3 deprecation warnings.

    Args:
        handler: Route handler instance.

    Returns:
        Resolved mapping of type encoders.
    """
    if HAS_OWNERSHIP_LAYERS:
        return cast("TypeEncodersMap", handler.resolve_type_encoders())
    if hasattr(handler, "type_encoders"):
        return cast("TypeEncodersMap", dict(handler.type_encoders or {}))
    return cast("TypeEncodersMap", handler.resolve_type_encoders())


def resolve_return_dto(handler: Any) -> "type[AbstractDTO[Any]] | None":
    """Read merged ``return_dto`` without triggering Litestar 3 deprecation warnings.

    Args:
        handler: Route handler instance.

    Returns:
        The resolved return DTO class, or ``None`` if unset.
    """
    if HAS_OWNERSHIP_LAYERS:
        return cast("type[AbstractDTO[Any]] | None", handler.resolve_return_dto())
    if hasattr(handler, "return_dto"):
        return cast("type[AbstractDTO[Any]] | None", handler.return_dto)
    return cast("type[AbstractDTO[Any]] | None", handler.resolve_return_dto())


def resolve_include_in_schema(handler: Any) -> bool:
    """Read merged ``include_in_schema`` without triggering Litestar 3 deprecation warnings.

    Args:
        handler: Route handler instance.

    Returns:
        ``True`` if the handler is included in the OpenAPI schema.
    """
    if HAS_OWNERSHIP_LAYERS:
        return bool(handler.resolve_include_in_schema())
    if hasattr(handler, "include_in_schema"):
        return handler.include_in_schema is not False
    return bool(handler.resolve_include_in_schema())


def create_dto_openapi_schema(
    dto_type: type[AbstractDTO[Any]],
    *,
    field_definition: "FieldDefinition",
    route_handler: BaseRouteHandler,
    schema_creator: "SchemaCreator",
) -> "Schema | Reference":
    """Call ``AbstractDTO.create_openapi_schema`` with the Litestar 2 or 3 signature.

    Args:
        dto_type: Concrete ``AbstractDTO`` subclass.
        field_definition: Field definition describing the response payload.
        route_handler: Owning route handler instance.
        schema_creator: Litestar ``SchemaCreator`` instance.

    Returns:
        The generated OpenAPI ``Schema`` or ``Reference``.
    """
    if DTO_SCHEMA_TAKES_HANDLER:
        return cast(
            "Schema | Reference",
            cast("Any", dto_type).create_openapi_schema(
                field_definition=field_definition, route_handler=route_handler, schema_creator=schema_creator
            ),
        )
    return dto_type.create_openapi_schema(
        field_definition=field_definition, handler_id=route_handler.handler_id, schema_creator=schema_creator
    )


def register_typed_provider(app_config: "AppConfig", dep_type: type[Any], factory: Callable[[], Any]) -> bool:
    """Register a typed ``litestar.di.Provider`` in the app scope on Litestar 3.

    Handles ``None``, mapping (mutable or immutable), and sequence (list or tuple)
    forms of ``app_config.dependencies`` without overwriting pre-existing keys or
    providers targeting ``dep_type``. Prefers ``"app"`` whenever
    ``app_config.dependency_scopes`` is unset, empty, or contains ``"app"``, falling
    back to ``app_config.dependency_scopes[0]`` only when ``"app"`` is absent.

    Args:
        app_config: Litestar ``AppConfig`` passed to ``on_app_init``.
        dep_type: Target dependency type used as the provider key.
        factory: Zero-argument factory callable returning the dependency instance.

    Returns:
        ``True`` if a provider was registered, otherwise ``False``.
    """
    provider_cls = getattr(litestar_di, "Provider", None) if HAS_V3_DI else None
    if provider_cls is None:
        return False

    dependency_scopes = getattr(app_config, "dependency_scopes", None)
    if not dependency_scopes or "app" in dependency_scopes:
        scope: Any = "app"
    else:
        scope = dependency_scopes[0]
    deps: Any = app_config.dependencies
    registered = False
    if deps is None:
        cast("Any", app_config).dependencies = {
            dep_type: provider_cls(factory, key=dep_type, scope=scope, sync_to_thread=False)
        }
        registered = True
    elif isinstance(deps, Mapping):
        if dep_type not in deps and not any(getattr(val, "key", None) == dep_type for val in deps.values()):
            provider = provider_cls(factory, key=dep_type, scope=scope, sync_to_thread=False)
            if isinstance(deps, MutableMapping):
                deps[dep_type] = provider
            else:
                cast("Any", app_config).dependencies = {**deps, dep_type: provider}
            registered = True
    elif (
        isinstance(deps, Sequence)
        and not isinstance(deps, (str, bytes))
        and not any(getattr(val, "key", None) == dep_type for val in deps)
    ):
        provider = provider_cls(factory, key=dep_type, scope=scope, sync_to_thread=False)
        if isinstance(deps, list):
            deps.append(provider)
        else:
            cast("Any", app_config).dependencies = [*deps, provider]
        registered = True

    return registered


def _replace_rich_markup(match: re.Match[str]) -> str:
    """Strip unescaped Rich markup tags while preserving escaped brackets."""
    full_text, escapes = match.groups()
    if not escapes:
        return ""
    backslashes, escaped = divmod(len(escapes), 2)
    prefix = "\\" * backslashes
    if escaped:
        return f"{prefix}{full_text[len(escapes) :]}"
    return prefix


def strip_rich_markup(text: str) -> str:
    """Strip Rich inline markup tags from ``text``, preserving escaped brackets.

    Args:
        text: String that may contain Rich markup tags such as ``[bold]`` or ``[/]``.

    Returns:
        Plain text with unescaped Rich markup tags removed and escaped sequences decoded.
    """
    return _RICH_MARKUP_RE.sub(_replace_rich_markup, text)


class _FallbackConsole:
    """Plain stdout console fallback used when ``litestar-vite[cli]`` or ``rich`` is absent."""

    __slots__ = ()

    is_terminal: ClassVar[bool] = False

    def print(self, *objects: Any, sep: str = " ", end: str = "\n", **kwargs: Any) -> None:
        """Write objects to stdout after stripping Rich markup tags from strings.

        Args:
            *objects: Values to render.
            sep: Separator placed between rendered values.
            end: Trailing string appended after the rendered output.
            **kwargs: Extra Rich keyword arguments ignored in plain mode.
        """
        del kwargs
        rendered = [strip_rich_markup(obj) if isinstance(obj, str) else str(obj) for obj in objects]
        sys.stdout.write(f"{sep.join(rendered)}{end}")

    def rule(self, title: str = "", **kwargs: Any) -> None:
        """Write a non-empty section title to stdout after stripping Rich markup.

        Args:
            title: Optional rule heading text.
            **kwargs: Extra Rich keyword arguments ignored in plain mode.
        """
        del kwargs
        cleaned = strip_rich_markup(title)
        if cleaned:
            sys.stdout.write(f"{cleaned}\n")


class _LazyConsole:
    """Lazy console proxy that defers importing ``rich`` until first console output."""

    __slots__ = ("_console",)

    def __init__(self) -> None:
        self._console: Any = None

    @property
    def is_terminal(self) -> bool:
        """Return whether the resolved console writes to an interactive terminal."""
        return bool(self._resolve().is_terminal)

    def print(self, *objects: Any, **kwargs: Any) -> None:
        """Render objects through the resolved console."""
        self._resolve().print(*objects, **kwargs)

    def rule(self, title: str = "", **kwargs: Any) -> None:
        """Render a horizontal rule heading through the resolved console."""
        self._resolve().rule(title, **kwargs)

    def __getattr__(self, name: str) -> Any:
        """Forward additional Rich console attributes to the resolved console."""
        return getattr(self._resolve(), name)

    def _resolve(self) -> Any:
        if self._console is None:
            self._console = self._load_console()
        return self._console

    @staticmethod
    def _load_console() -> Any:
        for module_name in ("litestar.cli", "litestar.cli._utils"):
            cli_module = sys.modules.get(module_name)
            resolved = getattr(cli_module, "console", None) if cli_module is not None else None
            if resolved is not None:
                return resolved

        try:
            from rich import get_console
        except ImportError:
            return _FallbackConsole()
        return get_console()


console: Any = _LazyConsole() if module_installed("rich") else _FallbackConsole()
