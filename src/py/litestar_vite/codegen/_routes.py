"""Route metadata extraction and Ziggy-compatible generation."""

import contextlib
import re
from collections.abc import Generator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from litestar import Litestar
from litestar._openapi.datastructures import OpenAPIContext  # pyright: ignore[reportPrivateUsage]
from litestar._openapi.parameters import create_parameters_for_handler  # pyright: ignore[reportPrivateUsage,reportPrivateImportUsage]
from litestar.handlers import HTTPRouteHandler, WebsocketRouteHandler
from litestar.openapi.config import OpenAPIConfig
from litestar.routes import HTTPRoute, WebSocketRoute

from litestar_vite.codegen._asyncapi import ChannelKeyAllocator, extract_ws_server_url, resolve_asyncapi_document
from litestar_vite.codegen._openapi import inline_schema_refs
from litestar_vite.codegen._refs import extract_schema_ref_name, resolve_component_schema_name
from litestar_vite.codegen._ts import (
    format_ts_property_key,
    is_valid_ts_identifier,
    normalize_path,
    ts_string_literal,
    ts_type_from_openapi,
)
from litestar_vite.typing import ASYNCAPI_INSTALLED

_PATH_PARAM_EXTRACT_PATTERN = re.compile(r"\{([^:}]+)(?::([^}]+))?\}")

_HTTP_METHOD_PRIORITY = ["GET", "POST", "PUT", "PATCH", "DELETE"]
_TS_IDENTIFIER_PATTERN = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_ROUTE_CODEGEN_OPT = "litestar_vite_route"


class RouteNameCollisionError(ValueError):
    """Multiple route handlers claim one generated name."""


def pick_primary_method(methods: list[str]) -> str:
    """Pick the primary HTTP method for Inertia router integration.

    When a route supports multiple HTTP methods, this picks the most
    appropriate one for use with Inertia's router.visit() and form.submit().

    Args:
        methods: List of HTTP methods (e.g., ["GET", "HEAD", "OPTIONS"]).

    Returns:
        The primary method in lowercase (e.g., "get", "post").
    """
    for preferred in _HTTP_METHOD_PRIORITY:
        if preferred in methods:
            return preferred.lower()
    for method in methods:
        if method not in {"HEAD", "OPTIONS"}:
            return method.lower()
    return "get"


_TS_SEMANTIC_ALIASES: dict[str, tuple[str, str]] = {
    "UUID": ("UUID v4 string", "string"),
    "DateTime": ("RFC 3339 date-time string", "string"),
    "DateOnly": ("ISO 8601 date string (YYYY-MM-DD)", "string"),
    "TimeOnly": ("ISO 8601 time string", "string"),
    "Duration": ("ISO 8601 duration string", "string"),
    "Email": ("Email address string", "string"),
    "URI": ("URI/URL string", "string"),
    "IPv4": ("IPv4 address string", "string"),
    "IPv6": ("IPv6 address string", "string"),
}


def str_dict_factory() -> dict[str, str]:
    """Return an empty ``dict[str, str]`` (typed for pyright).

    Returns:
        An empty dictionary.
    """
    return {}


def _resolve_component_schema(ref: str, components_schemas: dict[str, Any] | None) -> dict[str, Any] | None:
    """Resolve an OpenAPI component schema reference."""
    if not components_schemas:
        return None
    ref_name = extract_schema_ref_name(ref)
    if ref_name is None:
        return None
    resolved_name = resolve_component_schema_name(ref_name, components_schemas)
    if resolved_name is None:
        return None
    schema = components_schemas.get(resolved_name)
    return cast("dict[str, Any]", schema) if isinstance(schema, dict) else None


def _schema_contains_ref(schema: Any) -> bool:
    if isinstance(schema, dict):
        schema_dict = cast("dict[str, Any]", schema)
        if isinstance(schema_dict.get("$ref"), str):
            return True
        return any(_schema_contains_ref(value) for value in schema_dict.values())
    if isinstance(schema, list):
        return any(_schema_contains_ref(value) for value in cast("list[Any]", schema))
    return False


def _schema_ref_resolves_to_enum(schema: Any, components_schemas: dict[str, Any] | None) -> bool:
    if isinstance(schema, dict):
        schema_dict = cast("dict[str, Any]", schema)
        ref = schema_dict.get("$ref")
        if isinstance(ref, str):
            resolved = _resolve_component_schema(ref, components_schemas)
            return isinstance(resolved, dict) and isinstance(resolved.get("enum"), list) and bool(resolved["enum"])
        return any(_schema_ref_resolves_to_enum(value, components_schemas) for value in schema_dict.values())
    if isinstance(schema, list):
        return any(_schema_ref_resolves_to_enum(value, components_schemas) for value in cast("list[Any]", schema))
    return False


def _route_param_type_from_schema(schema_dict: dict[str, Any], components_schemas: dict[str, Any] | None) -> str:
    """Return a URL-safe TypeScript type for a route path parameter."""
    ts_type = ts_type_from_openapi(schema_dict, components_schemas=components_schemas)
    if _schema_contains_ref(schema_dict) and not _schema_ref_resolves_to_enum(schema_dict, components_schemas):
        return "string"
    return ts_type


@dataclass(slots=True)
class RouteMetadata:
    """Extracted metadata for a single Litestar route exported to `routes.json` and `routes.ts`."""

    name: str
    """Unique route name used by the Ziggy-style `route()` helper."""
    path: str
    """Normalized URL path pattern with `{param}` placeholders."""
    methods: list[str]
    """HTTP methods (`['GET', 'POST', ...]`) supported by the route."""
    method: str
    """Primary HTTP method (`'get'`, `'post'`, etc.) for the route."""
    params: dict[str, str] = field(default_factory=str_dict_factory)
    """Mapping of URL path parameter names to TypeScript type strings."""
    query_params: dict[str, str] = field(default_factory=str_dict_factory)
    """Mapping of query parameter names to TypeScript type strings."""
    component: "str | None" = None
    """Associated Inertia page component name when the route is an Inertia handler."""
    protocol: Literal["http", "websocket"] = "http"
    """Route transport protocol (`'http'` or `'websocket'`)."""
    channel_key: "str | None" = None
    """Associated AsyncAPI WebSocket channel key when `protocol='websocket'`."""
    wildcard_params: tuple[str, ...] = ()
    """Sorted unique `:path` wildcard parameter names for the route."""
    include_in_openapi: bool = True
    """Whether consumers can associate the route with an OpenAPI operation."""


def extract_path_params(path: str) -> dict[str, str]:
    """Extract path parameters and their types from a route.

    Args:
        path: The route path template.

    Returns:
        Mapping of parameter name to TypeScript type.
    """
    return {match.group(1): "string" for match in _PATH_PARAM_EXTRACT_PATTERN.finditer(path)}


def _resolve_handler_name(route_handler: HTTPRouteHandler | WebsocketRouteHandler) -> str:
    """Resolve the route name for an HTTP or WebSocket route handler.

    Unwraps ``WebsocketListenerRouteHandler`` ``ListenerHandler`` callables so
    ``@websocket_listener`` routes use the user function's ``__name__`` rather
    than ``"ListenerHandler"`` when no explicit ``name=`` was passed.
    """
    if route_handler.name:
        return route_handler.name
    fn: Any = getattr(route_handler, "fn", None)
    inner: Any = getattr(fn, "_fn", None)
    if hasattr(inner, "func"):
        inner = inner.func
    inner_name = getattr(inner, "__name__", None)
    if isinstance(inner_name, str) and inner_name:
        return inner_name
    return route_handler.handler_name or str(route_handler)


_INTERNAL_WS_HANDLER_NAMES: frozenset[str] = frozenset({
    "vite_hmr_proxy",
    "disabled_vite_hmr",
    "ssr_proxy_ws",
    "ws_proxy",
})


def _is_channels_plugin_ws_handler(route_handler: WebsocketRouteHandler, app: Litestar) -> bool:
    """Return True when a WebSocketRoute handler is an internal ChannelsPlugin handler."""
    if ASYNCAPI_INSTALLED:
        with contextlib.suppress(ImportError):
            from litestar_asyncapi._compat import generated_channels_mode

            return generated_channels_mode(route_handler, app) is not None
    return getattr(route_handler, "handler_name", None) == "ws_handler_func"


def route_is_schema_visible(handler: HTTPRouteHandler | WebsocketRouteHandler) -> bool:
    """Check the schema visibility used by frontend route discovery."""
    if isinstance(handler, HTTPRouteHandler) and handler.resolve_include_in_schema() is False:
        return False
    return (handler.opt or {}).get("include_in_schema") is not False


def route_codegen_enabled(handler: HTTPRouteHandler | WebsocketRouteHandler) -> bool:
    """Allow schema-hidden routes only with an explicit registration-local marker."""
    if route_is_schema_visible(handler):
        return True
    marker = (handler.opt or {}).get(_ROUTE_CODEGEN_OPT)
    if not isinstance(marker, str) or not marker or marker != handler.name:
        return False
    return not any(_ROUTE_CODEGEN_OPT in (layer.opt or {}) for layer in handler.ownership_layers[:-1])


def iter_route_handlers(
    app: Litestar,
) -> Generator[tuple["HTTPRoute | WebSocketRoute", HTTPRouteHandler | WebsocketRouteHandler], None, None]:
    """Iterate over HTTP and WebSocket route handlers in an app.

    Returns handlers in deterministic order, sorted by (route_path, handler_name)
    to ensure consistent output across multiple runs.

    Args:
        app: The Litestar application.

    Yields:
        Tuples of (HTTPRoute | WebSocketRoute, HTTPRouteHandler | WebsocketRouteHandler), sorted for determinism.
    """
    handlers: list[tuple[HTTPRoute | WebSocketRoute, HTTPRouteHandler | WebsocketRouteHandler]] = []
    for route in app.routes:
        if isinstance(route, HTTPRoute):
            handlers.extend((route, handler) for handler in route.route_handlers if route_codegen_enabled(handler))
        elif isinstance(route, WebSocketRoute):
            ws_handler = route.route_handler
            if _is_channels_plugin_ws_handler(ws_handler, app):
                continue
            if _resolve_handler_name(ws_handler) in _INTERNAL_WS_HANDLER_NAMES:
                continue
            if route_codegen_enabled(ws_handler):
                handlers.append((route, ws_handler))
    handlers.sort(key=lambda x: (str(x[0].path), _resolve_handler_name(x[1])))
    yield from handlers


def extract_params_from_litestar(
    handler: HTTPRouteHandler | WebsocketRouteHandler,
    http_route: "HTTPRoute | WebSocketRoute",
    openapi_context: OpenAPIContext | None,
    components_schemas: dict[str, Any] | None = None,
    *,
    inline_refs: bool = False,
) -> tuple[dict[str, str], dict[str, str]]:
    """Extract path and query parameters using Litestar's native OpenAPI generation.

    Args:
        handler: The route handler.
        http_route: The HTTP route.
        openapi_context: The OpenAPI context, if available.
        components_schemas: OpenAPI ``components.schemas`` map used to resolve enum refs.
        inline_refs: Expand references without publishing private component schemas.

    Returns:
        A tuple of (path_params, query_params) maps.
    """
    path_params: dict[str, str] = {}
    query_params: dict[str, str] = {}

    if openapi_context is None:
        return path_params, query_params

    try:
        route_path_params = http_route.path_parameters
        params = create_parameters_for_handler(openapi_context, handler, route_path_params)
        if inline_refs:
            registry = openapi_context.schema_registry
            components_schemas = {
                name: schema.to_schema() for name, schema in registry.generate_components_schemas().items()
            }

        for param in params:
            schema_dict = param.schema.to_schema() if param.schema else None
            ts_type = "any"
            if schema_dict:
                if inline_refs:
                    try:
                        schema_dict = cast("dict[str, Any]", inline_schema_refs(schema_dict, components_schemas or {}))
                    except LookupError:
                        schema_dict = {"type": "string"}
                ts_type = (
                    _route_param_type_from_schema(schema_dict, components_schemas)
                    if param.param_in == "path"
                    else ts_type_from_openapi(schema_dict, components_schemas=components_schemas)
                )
            ts_type = ts_type.replace(" | null", "").replace("null | ", "")

            if not param.required and ts_type != "any" and "undefined" not in ts_type:
                ts_type = f"{ts_type} | undefined"

            match param.param_in:
                case "path":
                    path_params[param.name] = ts_type.replace(" | undefined", "")
                case "query":
                    query_params[param.name] = ts_type
                case _:
                    pass

    except (AttributeError, TypeError, ValueError, KeyError):
        pass

    return path_params, query_params


def _update_params_from_openapi(
    params: dict[str, str],
    query_params: dict[str, str],
    openapi_schema: dict[str, Any],
    path: str,
    methods: list[str],
    components_schemas: dict[str, Any] | None = None,
) -> None:
    path_item = openapi_schema.get("paths", {}).get(path)
    if not path_item:
        return
    for method in methods:
        m = method.lower()
        if m in path_item:
            op = path_item[m]
            if "parameters" in op:
                params.clear()
                query_params.clear()
                for param in op["parameters"]:
                    schema_dict = param.get("schema", {})
                    ts_type = (
                        _route_param_type_from_schema(schema_dict, components_schemas)
                        if param.get("in") == "path"
                        else ts_type_from_openapi(schema_dict, components_schemas=components_schemas)
                    )
                    ts_type = ts_type.replace(" | null", "").replace("null | ", "")

                    if not param.get("required") and ts_type != "any" and "undefined" not in ts_type:
                        ts_type = f"{ts_type} | undefined"

                    if param.get("in") == "path":
                        params[param["name"]] = ts_type.replace(" | undefined", "")
                    elif param.get("in") == "query":
                        query_params[param["name"]] = ts_type
            break


def make_unique_name(base_name: str, used_names: set[str], path: str, methods: list[str]) -> str:
    """Generate a unique route name, avoiding collisions.

    Returns:
        A unique route name.
    """
    if base_name not in used_names:
        return base_name

    path_suffix = path.strip("/").replace("/", "_").replace("{", "").replace("}", "").replace("-", "_")
    method_suffix = methods[0].lower() if methods else ""

    candidate = f"{base_name}_{path_suffix}" if path_suffix else base_name
    if candidate not in used_names:
        return candidate

    candidate = f"{base_name}_{path_suffix}_{method_suffix}" if path_suffix else f"{base_name}_{method_suffix}"
    if candidate not in used_names:
        return candidate

    counter = 2
    while f"{candidate}_{counter}" in used_names:
        counter += 1
    return f"{candidate}_{counter}"


def _resolve_ws_channel_key(
    normalized_path: str, allocator: ChannelKeyAllocator, asyncapi_schema: dict[str, Any] | None
) -> str:
    """Resolve the AsyncAPI channel key for a WebSocket route path."""
    if isinstance(asyncapi_schema, dict):
        channels = asyncapi_schema.get("channels")
        if isinstance(channels, dict):
            for key, ch in cast("dict[str, Any]", channels).items():
                if not isinstance(ch, dict):
                    continue
                ch_dict = cast("dict[str, Any]", ch)
                bindings = ch_dict.get("bindings")
                is_ws = isinstance(bindings, dict) and "ws" in bindings
                if ch_dict.get("address") == normalized_path and is_ws:
                    return str(key)
    return allocator.allocate(normalized_path, "websocket")


def _extract_openapi_components_schemas(openapi_schema: dict[str, Any] | None) -> dict[str, Any]:
    """Extract components.schemas map from an OpenAPI schema dictionary."""
    if not isinstance(openapi_schema, dict):
        return {}
    components = openapi_schema.get("components")
    if not isinstance(components, dict):
        return {}
    schemas = cast("dict[str, Any]", components).get("schemas")
    return cast("dict[str, Any]", schemas) if isinstance(schemas, dict) else {}


def _resolve_schema_route_name(full_path: str, schema_names: set[str]) -> str | None:
    """Resolve canonical OpenAPI schema route names or None when a schema UI route should be skipped."""
    if "openapi.json" in full_path:
        return None if "openapi.json" in schema_names else "openapi.json"
    if "openapi.yaml" in full_path or "openapi.yml" in full_path:
        return None if "openapi.yaml" in schema_names else "openapi.yaml"
    return None


def _named_route_handlers(
    app: Litestar,
) -> list[tuple[str, HTTPRoute | WebSocketRoute, HTTPRouteHandler | WebsocketRouteHandler, list[str]]]:
    candidates: list[tuple[str, HTTPRoute | WebSocketRoute, HTTPRouteHandler | WebsocketRouteHandler, list[str]]] = []
    groups: dict[str, list[tuple[HTTPRouteHandler | WebsocketRouteHandler, str]]] = {}
    schema_names: set[str] = set()
    for route, handler in iter_route_handlers(app):
        methods = (
            ["WS"]
            if isinstance(handler, WebsocketRouteHandler)
            else sorted(method.upper() for method in handler.http_methods)
        )
        if methods in (["OPTIONS"], ["HEAD"]):
            continue
        path = str(route.path)
        name = _resolve_handler_name(handler)
        if isinstance(route, HTTPRoute) and path.startswith("/schema") and route_is_schema_visible(handler):
            schema_name = _resolve_schema_route_name(path, schema_names)
            if schema_name is None:
                continue
            name = schema_name
            schema_names.add(name)

        candidates.append((name, route, handler, methods))
        groups.setdefault(name, []).append((handler, f"{', '.join(methods)} {path}"))

    collisions: list[str] = []
    for name, registrations in sorted(groups.items()):
        first_handler = registrations[0][0]
        if any(handler is not first_handler for handler, _ in registrations[1:]):
            destinations = "; ".join(sorted({destination for _, destination in registrations}))
            collisions.append(f"{name!r} ({destinations})")

    if collisions:
        msg = (
            f"Ambiguous generated route names: {', '.join(collisions)}. Set a unique name= on each conflicting handler."
        )
        raise RouteNameCollisionError(msg)
    return candidates


def extract_route_metadata(
    app: Litestar,
    *,
    only: "Sequence[str] | None" = None,
    exclude: "Sequence[str] | None" = None,
    openapi_schema: dict[str, Any] | None = None,
    asyncapi_schema: dict[str, Any] | None = None,
) -> list[RouteMetadata]:
    """Extract route metadata from a Litestar application.

    Note:
        ``openapi_schema`` is used to resolve accurate type component references.
        If not provided, it will be generated from the application automatically.

    Returns:
        A list of RouteMetadata objects.
    """
    routes_metadata: list[RouteMetadata] = []
    named_handlers = _named_route_handlers(app)
    used_names = {name for name, *_ in named_handlers}
    assigned_names: set[str] = set()
    channel_allocator = ChannelKeyAllocator()

    if openapi_schema is None and app.openapi_config is not None:
        with contextlib.suppress(Exception):
            openapi_schema = app.openapi_schema.to_schema()

    if asyncapi_schema is None:
        with contextlib.suppress(Exception):
            asyncapi_schema = resolve_asyncapi_document(app)

    components_schemas = _extract_openapi_components_schemas(openapi_schema)

    openapi_context: OpenAPIContext | None = None
    hidden_config = app.openapi_config
    if app.openapi_config is not None:
        with contextlib.suppress(AttributeError, TypeError, ValueError):
            openapi_context = OpenAPIContext(openapi_config=app.openapi_config, plugins=app.plugins.openapi)

    for base_name, route, route_handler, methods in named_handlers:
        is_websocket = isinstance(route, WebSocketRoute)
        full_path = str(route.path)
        route_name = (
            make_unique_name(base_name, used_names, full_path, methods) if base_name in assigned_names else base_name
        )
        assigned_names.add(base_name)
        used_names.add(route_name)

        if only and not any(pattern in route_name or pattern in full_path for pattern in only):
            continue
        if exclude and any(pattern in route_name or pattern in full_path for pattern in exclude):
            continue

        schema_visible = route_is_schema_visible(route_handler)
        schema_context = openapi_context
        if not schema_visible:
            schema_context = None
            with contextlib.suppress(AttributeError, TypeError, ValueError):
                if hidden_config is None:
                    hidden_config = OpenAPIConfig(title="Route parameters", version="1")
                schema_context = OpenAPIContext(openapi_config=hidden_config, plugins=app.plugins.openapi)
        params, query_params = extract_params_from_litestar(
            route_handler, route, schema_context, components_schemas=components_schemas, inline_refs=not schema_visible
        )

        if not params:
            params = extract_path_params(full_path)

        wildcard_params = tuple(
            sorted({
                match.group(1) for match in _PATH_PARAM_EXTRACT_PATTERN.finditer(full_path) if match.group(2) == "path"
            })
        )
        normalized_path = normalize_path(full_path)

        if openapi_schema and schema_visible and not is_websocket:
            _update_params_from_openapi(
                params, query_params, openapi_schema, normalized_path, methods, components_schemas=components_schemas
            )

        opt: dict[str, Any] = route_handler.opt or {}
        component = opt.get("component")
        channel_key = (
            _resolve_ws_channel_key(normalized_path, channel_allocator, asyncapi_schema) if is_websocket else None
        )

        routes_metadata.append(
            RouteMetadata(
                name=route_name,
                path=normalized_path,
                methods=methods,
                method="ws" if is_websocket else pick_primary_method(methods),
                params=params,
                query_params=query_params,
                component=cast("str | None", component),
                protocol="websocket" if is_websocket else "http",
                channel_key=channel_key,
                wildcard_params=wildcard_params,
                include_in_openapi=schema_visible,
            )
        )

    return routes_metadata


def generate_routes_json(
    app: Litestar,
    *,
    only: "Sequence[str] | None" = None,
    exclude: "Sequence[str] | None" = None,
    include_components: bool = False,
    openapi_schema: dict[str, Any] | None = None,
    asyncapi_schema: dict[str, Any] | None = None,
    routes_metadata: "list[RouteMetadata] | None" = None,
) -> dict[str, Any]:
    """Generate Ziggy-compatible routes JSON.

    The output is deterministic: routes are sorted by name to produce
    byte-identical output for the same input data.

    Returns:
        A Ziggy-compatible routes payload as a dictionary with sorted keys.
    """
    if asyncapi_schema is None:
        with contextlib.suppress(Exception):
            asyncapi_schema = resolve_asyncapi_document(app)

    routes_metadata = (
        routes_metadata
        if routes_metadata is not None
        else extract_route_metadata(
            app, only=only, exclude=exclude, openapi_schema=openapi_schema, asyncapi_schema=asyncapi_schema
        )
    )

    sorted_routes = sorted(routes_metadata, key=lambda r: r.name)

    routes_dict: dict[str, Any] = {}

    for route in sorted_routes:
        route_data: dict[str, Any] = {"uri": route.path, "methods": route.methods, "method": route.method}
        if not route.include_in_openapi:
            route_data["openapi"] = False
        if route.protocol == "websocket":
            route_data["protocol"] = "websocket"
            if route.channel_key:
                route_data["channel_key"] = route.channel_key

        if route.params:
            sorted_params = dict(sorted(route.params.items()))
            route_data["parameters"] = list(sorted_params.keys())
            route_data["parameterTypes"] = sorted_params

        if route.query_params:
            route_data["queryParameters"] = dict(sorted(route.query_params.items()))

        if include_components and route.component:
            route_data["component"] = route.component

        routes_dict[route.name] = route_data

    payload: dict[str, Any] = {"routes": routes_dict}
    if isinstance(asyncapi_schema, dict):
        servers = asyncapi_schema.get("servers")
        if isinstance(servers, dict) and servers:
            payload["servers"] = servers
    return payload


_TS_TYPE_MAP: dict[str, str] = {
    "string": "string",
    "integer": "number",
    "number": "number",
    "boolean": "boolean",
    "array": "unknown[]",
    "object": "Record<string, unknown>",
    "uuid": "string",
    "date": "string",
    "date-time": "string",
    "email": "string",
    "uri": "string",
    "url": "string",
    "int": "number",
    "float": "number",
    "str": "string",
    "bool": "boolean",
    "path": "string",
    "unknown": "unknown",
}


def ts_type_for_param(param_type: str) -> str:
    """Map a parameter type string to TypeScript type.

    Returns:
        The TypeScript type for the parameter.
    """
    is_optional = "undefined" in param_type or param_type.endswith("?")
    clean_type = param_type.replace(" | undefined", "").replace("?", "").strip()

    ts_type = _TS_TYPE_MAP.get(clean_type) or clean_type or "string"

    if is_optional and "undefined" not in ts_type:
        return f"{ts_type} | undefined"
    return ts_type


def is_type_required(param_type: str) -> bool:
    """Check if a parameter type indicates a required field.

    Returns:
        True if the parameter is required, otherwise False.
    """
    return "undefined" not in param_type and not param_type.endswith("?")


def escape_ts_string(s: str) -> str:
    """Escape a string for use in TypeScript string literals.

    Returns:
        The escaped string.
    """
    return ts_string_literal(s)[1:-1].replace("'", "\\'")


def _extract_csrf_names(app: Litestar) -> tuple[str, str]:
    """Extract CSRF cookie and header names from application configuration.

    Args:
        app: The Litestar application.

    Returns:
        A tuple of (cookie_name, header_name).
    """
    csrf_config = getattr(app, "csrf_config", None)
    cookie_name = csrf_config.cookie_name if csrf_config is not None else "csrftoken"
    header_name = csrf_config.header_name if csrf_config is not None else "x-csrftoken"
    return cookie_name, header_name


def _format_route_entry(
    route: RouteMetadata, sorted_params: dict[str, str], sorted_query_params: dict[str, str]
) -> str:
    """Format TypeScript route definition entry lines.

    Args:
        route: The route metadata.
        sorted_params: Deterministically sorted path parameters.
        sorted_query_params: Deterministically sorted query parameters.

    Returns:
        The formatted route definition string.
    """
    methods_str = ", ".join(ts_string_literal(m) for m in sorted(route.methods))
    route_entry_lines = [
        f"  {ts_string_literal(route.name)}: {{",
        f"    path: {ts_string_literal(route.path)},",
        f"    methods: [{methods_str}] as const,",
        f"    method: {ts_string_literal(route.method)},",
    ]
    if route.protocol == "websocket":
        route_entry_lines.append('    protocol: "websocket" as const,')
        if route.channel_key:
            route_entry_lines.append(f"    channelKey: {ts_string_literal(route.channel_key)},")
    param_names_str = ", ".join(ts_string_literal(p) for p in sorted_params) if sorted_params else ""
    route_entry_lines.append(f"    pathParams: [{param_names_str}] as const,")

    query_names_str = ", ".join(ts_string_literal(p) for p in sorted_query_params) if sorted_query_params else ""
    route_entry_lines.append(f"    queryParams: [{query_names_str}] as const,")
    if route.wildcard_params:
        wildcard_names_str = ", ".join(ts_string_literal(p) for p in sorted(set(route.wildcard_params)))
        route_entry_lines.append(f"    wildcardParams: [{wildcard_names_str}] as const,")
    if route.component:
        route_entry_lines.append(f"    component: {ts_string_literal(route.component)},")
    route_entry_lines.append("  },")
    return "\n".join(route_entry_lines)


def _format_route_param_interfaces(
    route_key: str, sorted_params: dict[str, str], sorted_query_params: dict[str, str], used_aliases: set[str]
) -> tuple[str, str]:
    """Format TypeScript path and query parameter interface entries for one route."""
    if sorted_params:
        param_fields: list[str] = []
        for param_name, param_type in sorted_params.items():
            ts_type_clean = ts_type_for_param(param_type).replace(" | undefined", "")
            used_aliases.update(collect_semantic_aliases(ts_type_clean))
            param_fields.append(f"    {format_ts_property_key(param_name)}: {ts_type_clean};")
        path_entry = f"  {route_key}: {{\n" + "\n".join(param_fields) + "\n  };"
    else:
        path_entry = f"  {route_key}: Record<string, never>;"

    if sorted_query_params:
        query_param_fields: list[str] = []
        for param_name, param_type in sorted_query_params.items():
            ts_type = ts_type_for_param(param_type)
            is_required = is_type_required(param_type)
            ts_type_clean = ts_type.replace(" | undefined", "")
            used_aliases.update(collect_semantic_aliases(ts_type_clean))
            prop_key = format_ts_property_key(param_name)
            opt_marker = "" if is_required else "?"
            query_param_fields.append(f"    {prop_key}{opt_marker}: {ts_type_clean};")
        query_entry = f"  {route_key}: {{\n" + "\n".join(query_param_fields) + "\n  };"
    else:
        query_entry = f"  {route_key}: Record<string, never>;"

    return path_entry, query_entry


def generate_routes_ts(
    app: Litestar,
    *,
    only: "Sequence[str] | None" = None,
    exclude: "Sequence[str] | None" = None,
    openapi_schema: dict[str, Any] | None = None,
    asyncapi_schema: dict[str, Any] | None = None,
    global_route: bool = False,
    routes_metadata: "list[RouteMetadata] | None" = None,
) -> str:
    """Generate typed routes TypeScript file (Ziggy-style).

    The output is deterministic: routes are sorted by name to produce
    byte-identical output for the same input data.

    Returns:
        The generated TypeScript source.
    """
    if asyncapi_schema is None:
        with contextlib.suppress(Exception):
            asyncapi_schema = resolve_asyncapi_document(app)

    routes_metadata = (
        routes_metadata
        if routes_metadata is not None
        else extract_route_metadata(
            app, only=only, exclude=exclude, openapi_schema=openapi_schema, asyncapi_schema=asyncapi_schema
        )
    )

    sorted_routes = sorted(routes_metadata, key=lambda r: r.name)

    route_names: list[str] = []
    ws_route_names: list[str] = []
    path_params_entries: list[str] = []
    query_params_entries: list[str] = []
    routes_entries: list[str] = []
    used_aliases: set[str] = set()

    for route in sorted_routes:
        route_name = route.name
        route_names.append(route_name)
        if route.protocol == "websocket":
            ws_route_names.append(route_name)

        sorted_params = dict(sorted(route.params.items())) if route.params else {}
        sorted_query_params = dict(sorted(route.query_params.items())) if route.query_params else {}

        route_key = ts_string_literal(route_name)
        path_entry, query_entry = _format_route_param_interfaces(
            route_key, sorted_params, sorted_query_params, used_aliases
        )
        path_params_entries.append(path_entry)
        query_params_entries.append(query_entry)

        routes_entries.append(_format_route_entry(route, sorted_params, sorted_query_params))

    route_names_union = "\n  | ".join(ts_string_literal(name) for name in route_names) if route_names else "never"
    ws_route_names_union = (
        "\n  | ".join(ts_string_literal(name) for name in ws_route_names) if ws_route_names else "never"
    )

    alias_block = render_semantic_aliases(used_aliases)
    alias_preamble = f"{alias_block}\n\n" if alias_block else ""

    csrf_cookie_name, csrf_header_name = _extract_csrf_names(app)
    ws_server_url_literal = ts_string_literal(extract_ws_server_url(asyncapi_schema))
    csrf_cookie_literal = ts_string_literal(csrf_cookie_name)
    csrf_header_literal = ts_string_literal(csrf_header_name)

    global_route_snippet = ""
    if global_route:
        global_route_snippet = (
            "\n\n// Optionally register route() on window for global access\n"
            "if (typeof window !== 'undefined') {\n"
            "  (window as any).route = route;\n"
            "}\n"
        )

    return f"""// AUTO-GENERATED by litestar-vite. Do not edit.
/* eslint-disable */

// API base URL - only needed for separate dev servers
// Set VITE_API_URL=http://localhost:8000 when running Vite separately
const API_URL = (typeof import.meta !== 'undefined' && (import.meta as any).env?.VITE_API_URL) ?? '';
export const WS_SERVER_URL = (typeof import.meta !== 'undefined' && (import.meta as any).env?.VITE_WS_URL) || API_URL || {ws_server_url_literal};

/** Configured CSRF cookie name (static fallback) */
export const CSRF_COOKIE_NAME = {csrf_cookie_literal};

/** Configured CSRF header name (static fallback) */
export const CSRF_HEADER_NAME = {csrf_header_literal};

{alias_preamble}
/** All available route names */
export type RouteName =
  | {route_names_union};

/** WebSocket route names */
export type WebSocketRouteName =
  | {ws_route_names_union};

/** Path parameter definitions per route */
export interface RoutePathParams {{
{chr(10).join(path_params_entries)}
}}

/** Query parameter definitions per route */
export interface RouteQueryParams {{
{chr(10).join(query_params_entries)}
}}

type EmptyParams = Record<string, never>
type RuntimeRouteDefinition = {{
  path: string;
  pathParams: readonly string[];
  queryParams: readonly string[];
  wildcardParams?: readonly string[];
}};

type MergeParams<A, B> =
  A extends EmptyParams ? (B extends EmptyParams ? EmptyParams : B) : B extends EmptyParams ? A : A & B

/** Combined parameters (path + query) */
export type RouteParams<T extends RouteName> = MergeParams<RoutePathParams[T], RouteQueryParams[T]>

/** Route metadata */
export const routeDefinitions = {{
{chr(10).join(routes_entries)}
}} as const

/** Check if path params are required for a route */
type HasRequiredPathParams<T extends RouteName> =
  RoutePathParams[T] extends Record<string, never> ? false : true;

/** Check if query params have any required fields */
type HasRequiredQueryParams<T extends RouteName> =
  RouteQueryParams[T] extends Record<string, never>
    ? false
    : Partial<RouteQueryParams[T]> extends RouteQueryParams[T]
      ? false
      : true;

/** Routes that require parameters (path or query) */
type RoutesWithRequiredParams = {{
  [K in RouteName]: HasRequiredPathParams<K> extends true
    ? K
    : HasRequiredQueryParams<K> extends true
      ? K
      : never;
}}[RouteName];

/** Routes without any required parameters */
type RoutesWithoutRequiredParams = Exclude<RouteName, RoutesWithRequiredParams>;

/** WebSocket routes that require parameters (path or query) */
type WebSocketRoutesWithRequiredParams = Extract<WebSocketRouteName, RoutesWithRequiredParams>;

/** WebSocket routes without any required parameters */
type WebSocketRoutesWithoutRequiredParams = Exclude<WebSocketRouteName, WebSocketRoutesWithRequiredParams>;

function encodePathParam(value: unknown, isWildcard: boolean): string {{
  const str = String(value);
  const segments = isWildcard ? str.split("/") : [str];
  const invalidSegment = segments.find((segment) => segment === "." || segment === "..");
  if (invalidSegment !== undefined) {{
    throw new Error(`Invalid path segment "${{invalidSegment}}" in route parameter`);
  }}
  return isWildcard ? segments.map((segment) => encodeURIComponent(segment)).join("/") : encodeURIComponent(str);
}}

function formatRoutePath<T extends RouteName>(name: T, params?: RouteParams<T>): string {{
  const def = (routeDefinitions as Record<T, RuntimeRouteDefinition>)[name];
  const rawPath: string = def.path;
  const pathWildcards = new Set<string>();
  for (const match of rawPath.matchAll(/\\{{([^:}}]+):path\\}}/g)) {{
    if (match[1]) {{
      pathWildcards.add(match[1]);
    }}
  }}
  let url: string = rawPath.replace(/\\{{([^:}}]+):[^}}]+\\}}/g, "{{$1}}");

  if (params) {{
    for (const param of def.pathParams) {{
      const value = (params as Record<string, unknown>)[param];
      if (value !== undefined) {{
        const isWildcard =
          pathWildcards.has(param) ||
          ("wildcardParams" in def && (def.wildcardParams as readonly string[]).includes(param));
        url = url.replaceAll("{{" + param + "}}", encodePathParam(value, isWildcard));
      }}
    }}
  }}

  if (url.startsWith("//")) {{
    url = "/" + url.replace(/^\\/+/, "");
  }}

  if (params) {{
    const queryParts: string[] = [];
    for (const param of def.queryParams) {{
      const value = (params as Record<string, unknown>)[param];
      if (value !== undefined) {{
        queryParts.push(encodeURIComponent(param) + "=" + encodeURIComponent(String(value)));
      }}
    }}
    if (queryParts.length > 0) {{
      url += "?" + queryParts.join("&");
    }}
  }}

  return url;
}}

function resolveWsUrl(path: string, serverUrl: string = WS_SERVER_URL): string {{
  if (/^wss?:\\/\\//i.test(path)) return path;
  if (/^https?:\\/\\//i.test(path)) return path.replace(/^http:/i, 'ws:').replace(/^https:/i, 'wss:');
  const normalizedPath = path.startsWith('/') ? path : '/' + path;
  if (serverUrl && serverUrl.trim()) {{
    const cleanServer = serverUrl.trim().replace(/\\/$/, '');
    if (/^wss?:\\/\\//i.test(cleanServer)) return cleanServer + normalizedPath;
    if (/^https?:\\/\\//i.test(cleanServer)) {{
      return cleanServer.replace(/^http:/i, 'ws:').replace(/^https:/i, 'wss:') + normalizedPath;
    }}
    return 'ws://' + cleanServer + normalizedPath;
  }}
  if (typeof window !== 'undefined' && window.location && window.location.host) {{
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return proto + '//' + window.location.host + normalizedPath;
  }}
  return normalizedPath;
}}

function formatWebSocketRoutePath<T extends WebSocketRouteName>(
  name: T,
  params?: RouteParams<T>,
): string {{
  const def = routeDefinitions[name] as {{ protocol?: string; methods?: readonly string[] }} | undefined;
  if (!def) {{
    throw new Error(`Route "${{String(name)}}" not found`);
  }}
  const isWsRoute =
    def.protocol === 'websocket' ||
    (!def.protocol && Array.isArray(def.methods) && def.methods.some((m) => String(m).toUpperCase() === 'WS'));
  if (!isWsRoute) {{
    throw new Error(`Route "${{String(name)}}" is not a WebSocket route`);
  }}
  return formatRoutePath(name, params);
}}

/**
 * Generate a WebSocket URL (`ws://` or `wss://`) for a named WebSocket route.
 */
export function wsRoute<T extends WebSocketRoutesWithoutRequiredParams>(name: T): string;
export function wsRoute<T extends WebSocketRoutesWithoutRequiredParams>(
  name: T,
  params?: RouteParams<T>,
): string;
export function wsRoute<T extends WebSocketRoutesWithRequiredParams>(
  name: T,
  params: RouteParams<T>,
): string;
export function wsRoute<T extends WebSocketRouteName>(
  name: T,
  params?: RouteParams<T>,
): string {{
  return resolveWsUrl(formatWebSocketRoutePath(name, params));
}}

/**
 * Generate a URL for a named route.
 *
 * @example
 * route('books')                              // '/api/books'
 * route('book_detail', {{ book_id: 123 }})      // '/api/books/123'
 * route('search', {{ q: 'test', limit: 5 }})    // '/api/search?q=test&limit=5'
 *
 * // Access HTTP method from route definition when needed:
 * routeDefinitions.login.method               // 'post'
 */
export function route<T extends RoutesWithoutRequiredParams>(name: T): string;
export function route<T extends RoutesWithoutRequiredParams>(
  name: T,
  params?: RouteParams<T>,
): string;
export function route<T extends RoutesWithRequiredParams>(
  name: T,
  params: RouteParams<T>,
): string;
export function route<T extends RouteName>(
  name: T,
  params?: RouteParams<T>,
): string {{
  const url = formatRoutePath(name, params);

  // Apply API URL if set (for separate dev servers)
  return API_URL ? API_URL.replace(/\\/$/, '') + url : url;
}}
route.ws = wsRoute;

export interface RouteClientOptions {{
  /** Absolute HTTPS origin of the API. A loopback HTTP origin can be enabled for development. */
  serverUrl: string;
  allowInsecureLoopback?: boolean;
}}

/** Bind the generated HTTP and WebSocket helpers to a single API origin. */
export function createRoutes({{ serverUrl, allowInsecureLoopback = false }}: RouteClientOptions): {{
  route: typeof route;
  wsRoute: typeof wsRoute;
}} {{
  // Validate the input form before URL normalization removes empty query or fragment delimiters.
  const isOrigin = /^https?:\\/\\/[^/\\\\\\s?#@]+\\/?$/i.test(serverUrl);
  const isHttpLoopback = /^http:\\/\\/(?:localhost|127\\.0\\.0\\.1|\\[::1\\])(?::[0-9]+)?\\/?$/i.test(serverUrl);
  if (!isOrigin || (!/^https:/i.test(serverUrl) && !(allowInsecureLoopback && isHttpLoopback))) {{
    throw new Error('Route serverUrl must be an HTTPS origin (or an explicitly allowed HTTP loopback origin)');
  }}
  const origin = new URL(serverUrl).origin;

  function absolute(path: string): string {{
    const url = new URL(path, origin);
    if (url.origin !== origin) {{
      throw new Error('Route URL must stay within the configured server origin');
    }}
    return url.href;
  }}

  const boundWsRoute: typeof wsRoute = <T extends WebSocketRouteName>(name: T, params?: RouteParams<T>) =>
    resolveWsUrl(absolute(formatWebSocketRoutePath(name, params)));
  const boundRoute: typeof route = Object.assign(
    <T extends RouteName>(name: T, params?: RouteParams<T>) => absolute(formatRoutePath(name, params)),
    {{ ws: boundWsRoute }},
  );
  return {{ route: boundRoute, wsRoute: boundWsRoute }};
}}

/** Check if a route exists */
export function hasRoute(name: string): name is RouteName {{
  return name in routeDefinitions;
}}

/** Get all route names */
export function getRouteNames(): RouteName[] {{
  return Object.keys(routeDefinitions) as RouteName[];
}}

/** Get route metadata */
export function getRoute<T extends RouteName>(name: T): (typeof routeDefinitions)[T] {{
  return routeDefinitions[name];
}}

// ============================================================================
// Route Matching Helpers
// ============================================================================

/** Cache for compiled route patterns */
const patternCache = new Map<string, RegExp>();

/**
 * Compile a route path pattern to a regex for URL matching.
 * Results are cached for performance.
 */
function compilePattern(path: string): RegExp {{
  const cached = patternCache.get(path);
  if (cached) return cached;

  // Escape special regex characters except {{ }}
  let pattern = path.replace(/[.*+?^$|()\\[\\]]/g, '\\\\$&');
  // Replace {{param}} or {{param:type}} with matchers
  pattern = pattern.replace(/\\{{([^}}]+)\\}}/g, (_match, paramSpec: string) => {{
    const paramType = paramSpec.includes(':') ? paramSpec.split(':')[1] : 'str';
    switch (paramType) {{
      case 'uuid':
        return '[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}';
      case 'path':
        return '.*';
      case 'int':
        return '\\\\d+';
      default:
        return '[^/]+';
    }}
  }});
  const regex = new RegExp(`^${{pattern}}$`, 'i');
  patternCache.set(path, regex);
  return regex;
}}

/**
 * Convert a URL to its corresponding route name.
 *
 * @param url - URL or path to match (query strings and hashes are stripped)
 * @returns The matching route name, or null if no match found
 *
 * @example
 * toRoute('/api/books')        // 'books'
 * toRoute('/api/books/123')    // 'book_detail'
 * toRoute('/unknown')          // null
 */
export function toRoute(url: string): RouteName | null {{
  // Strip query string and hash
  const suffix = url.search(/[?#]/);
  const path = suffix === -1 ? url : url.slice(0, suffix);
  // Normalize: remove trailing slash except for root
  const normalized = path === '/' ? path : path.replace(/\\/$/, '');

  for (const [name, def] of Object.entries<RuntimeRouteDefinition>(routeDefinitions)) {{
    if (compilePattern(def.path).test(normalized)) {{
      return name as RouteName;
    }}
  }}
  return null;
}}

/**
 * Get the current route name based on the browser URL.
 * Returns null in SSR/non-browser environments.
 *
 * @returns Current route name, or null if no match or not in browser
 *
 * @example
 * // On page /api/books/123
 * currentRoute()  // 'book_detail'
 */
export function currentRoute(): RouteName | null {{
  if (typeof window === 'undefined') return null;
  return toRoute(window.location.pathname);
}}

/**
 * Check if a URL matches a route name or pattern.
 * Supports wildcard patterns with `*` to match multiple routes.
 *
 * @param url - URL or path to check
 * @param pattern - Route name or pattern (e.g., 'books', 'book_*', '*_detail')
 * @returns True if the URL matches the route pattern
 *
 * @example
 * isRoute('/api/books', 'books')           // true
 * isRoute('/api/books/123', 'book_*')      // true (wildcard)
 */
export function isRoute(url: string, pattern: string): boolean {{
  const routeName = toRoute(url);
  if (!routeName) return false;
  // Escape special regex chars (except *), then convert * to .*
  const escaped = pattern.replace(/[.+?^$|()\\[\\]{{}}]/g, '\\\\$&');
  const regex = new RegExp(`^${{escaped.replace(/\\*/g, '.*')}}$`);
  return regex.test(routeName);
}}

/**
 * Check if the current browser URL matches a route name or pattern.
 * Supports wildcard patterns with `*` to match multiple routes.
 * Returns false in SSR/non-browser environments.
 *
 * @param pattern - Route name or pattern (e.g., 'books', 'book_*', '*_page')
 * @returns True if current URL matches the route pattern
 *
 * @example
 * // On page /books
 * isCurrentRoute('books_page')  // true
 * isCurrentRoute('*_page')      // true (wildcard)
 */
export function isCurrentRoute(pattern: string): boolean {{
  const current = currentRoute();
  if (!current) return false;
  // Escape special regex chars (except *), then convert * to .*
  const escaped = pattern.replace(/[.+?^$|()\\[\\]{{}}]/g, '\\\\$&');
  const regex = new RegExp(`^${{escaped.replace(/\\*/g, '.*')}}$`);
  return regex.test(current);
}}
{global_route_snippet}"""


def collect_semantic_aliases(type_expr: str) -> set[str]:
    return {token for token in _TS_IDENTIFIER_PATTERN.findall(type_expr) if token in _TS_SEMANTIC_ALIASES}


def render_semantic_aliases(aliases: set[str]) -> str:
    if not aliases:
        return ""

    lines: list[str] = ["/** Semantic string aliases derived from OpenAPI `format`. */"]
    for alias in sorted(aliases):
        if not is_valid_ts_identifier(alias):
            msg = f"Invalid TypeScript semantic alias identifier: {alias!r}"
            raise ValueError(msg)
        doc, base = _TS_SEMANTIC_ALIASES[alias]
        lines.extend((f"/** {doc} */", f"export type {alias} = {base};", ""))
    return "\n".join(lines).rstrip()
