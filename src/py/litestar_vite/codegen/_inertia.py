"""Inertia page-props metadata extraction and export."""

import re
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast, get_origin

from litestar._openapi.datastructures import _get_normalized_schema_key  # pyright: ignore[reportPrivateUsage]
from litestar.handlers import HTTPRouteHandler
from litestar.openapi.spec import Reference, Schema
from litestar.response.base import ASGIResponse
from litestar.routes import HTTPRoute
from litestar.types.builtin_types import NoneType
from litestar.typing import FieldDefinition

from litestar_vite.codegen._openapi import (
    OpenAPISupport,
    build_schema_name_map,
    inline_schema_refs,
    merge_generated_components_into_openapi,
    openapi_components_schemas,
    resolve_page_props_field_definition,
    schema_name_from_ref,
)
from litestar_vite.codegen._routes import route_codegen_enabled, route_is_schema_visible
from litestar_vite.codegen._ts import collect_ref_names, normalize_path, python_type_to_typescript, ts_type_from_openapi

if TYPE_CHECKING:
    from litestar import Litestar

    from litestar_vite.config import InertiaConfig, TypeGenConfig

_TYPE_OPERATOR_RE = re.compile(r"(\s*[|&]\s*)")


def str_list_factory() -> list[str]:
    """Return an empty ``list[str]`` (typed for pyright).

    Returns:
        An empty list.
    """
    return []


def _pick_inertia_method(http_methods: "set[Any] | frozenset[Any] | None") -> str:
    """Pick a deterministic HTTP method for Inertia page props inference.

    Inertia pages are typically loaded via GET requests, so we prefer GET.
    For determinism, we sort remaining methods alphabetically.

    Args:
        http_methods: Set of HTTP methods from the route handler.

    Returns:
        The selected HTTP method string.
    """
    if not http_methods:
        return "GET"
    if "GET" in http_methods:
        return "GET"
    return min(http_methods)


def normalize_type_name(type_name: str, openapi_schemas: set[str]) -> str:
    """Strip module prefix from mangled type names.

    Always converts 'app_lib_schema_NoProps' -> 'NoProps' because:
    1. If 'NoProps' exists in OpenAPI, it will be imported correctly
    2. If 'NoProps' doesn't exist, the error message is clearer for users
       (they can add it to OpenAPI or configure type_import_paths)

    The mangled name 'app_lib_schema_NoProps' will NEVER work - it doesn't
    exist anywhere. The short name is always preferable.

    Args:
        type_name: The potentially mangled type name.
        openapi_schemas: Set of available OpenAPI schema names.

    Returns:
        The normalized (unmangled) type name.
    """
    if type_name in openapi_schemas:
        return type_name

    if "_" not in type_name:
        return type_name

    parts = type_name.split("_")
    for i in range(len(parts)):
        short_name = "_".join(parts[i:])
        if short_name in openapi_schemas:
            return short_name

    return parts[-1] if parts else type_name


def normalize_type_string(type_string: str, openapi_schemas: set[str]) -> str:
    """Normalize all type names within a TypeScript type string.

    Handles union types like 'any | app_lib_schema_NoProps' by parsing the
    string and normalizing each type name individually.

    Args:
        type_string: A TypeScript type string (may contain unions, intersections).
        openapi_schemas: Set of available OpenAPI schema names.

    Returns:
        The type string with all type names normalized.
    """
    skip_types = {"any", "unknown", "null", "undefined", "void", "never", "string", "number", "boolean", "object"}

    tokens = _TYPE_OPERATOR_RE.split(type_string)
    result_parts: list[str] = []

    for token in tokens:
        stripped = token.strip()
        if stripped in {"|", "&", ""} or stripped in skip_types or stripped == "{}":
            result_parts.append(token)
        else:
            normalized = normalize_type_name(stripped, openapi_schemas)
            prefix = token[: len(token) - len(token.lstrip())]
            suffix = token[len(token.rstrip()) :]
            result_parts.append(prefix + normalized + suffix)

    return "".join(result_parts)


@dataclass
class InertiaPageMetadata:
    """Metadata for a single Inertia page component and its extracted prop types."""

    component: str
    """Inertia page component name (for example, `'Dashboard'` or `'Users/Index'`)."""
    route_path: str
    """URL path pattern associated with the Inertia route handler."""
    props_type: str | None = None
    """Inferred Python return type name for the page props."""
    schema_ref: str | None = None
    """OpenAPI `$ref` reference for the page props schema when registered."""
    handler_name: str | None = None
    """Python function or method name of the route handler."""
    ts_type: str | None = None
    """Direct TypeScript type expression for inline or non-OpenAPI return types."""
    custom_types: list[str] = field(default_factory=str_list_factory)
    """Custom schema/type names referenced by the handler's return annotation."""
    wrap_with_content: bool = False
    """Whether the prop payload is wrapped inside a top-level `content` property."""


def get_return_type_name(handler: HTTPRouteHandler) -> "str | None":
    field_definition = handler.parsed_fn_signature.return_type
    excluded_types: tuple[type[Any], ...] = (NoneType, ASGIResponse)
    if field_definition.is_subclass_of(excluded_types):
        return None

    fn = handler.fn
    with suppress(AttributeError):
        return_annotation = fn.__annotations__.get("return")
        if isinstance(return_annotation, str) and return_annotation:
            return return_annotation

    raw = field_definition.raw
    if isinstance(raw, str):
        return raw
    if isinstance(raw, type):
        return raw.__name__
    origin: Any = None
    with suppress(AttributeError):
        origin = field_definition.origin
    if isinstance(origin, type):
        return origin.__name__
    return str(raw)


def _filter_page_props_response_types(field_definition: FieldDefinition) -> FieldDefinition | None:
    """Filter response wrapper types out of a handler return annotation."""
    from typing import Union

    if not field_definition.is_union:
        return field_definition

    props_types: list[type[Any]] = []
    for inner in field_definition.inner_types:
        if inner.is_subclass_of(NoneType):
            continue
        if inner.is_subclass_of(ASGIResponse):
            continue
        props_types.append(cast("type[Any]", inner.annotation))

    if not props_types:
        return None
    if len(props_types) == 1:
        return FieldDefinition.from_annotation(props_types[0])

    props_types.sort(key=lambda t: getattr(t, "__qualname__", str(t)))
    union_type = Union[tuple(props_types)]  # type: ignore[valid-type] # noqa: UP007
    return FieldDefinition.from_annotation(union_type)


def should_wrap_page_props_with_content(handler: HTTPRouteHandler) -> bool:
    """Return whether generated props should stay nested under ``content``.

    Runtime Inertia responses flatten mapping payloads into top-level props, but
    keep non-mapping objects nested under ``content``. The generated metadata has
    to preserve that distinction so ``page-props.ts`` matches actual responses.
    """
    field_definition = _filter_page_props_response_types(handler.parsed_fn_signature.return_type)
    if field_definition is None:
        return False
    if field_definition.is_subclass_of((NoneType, ASGIResponse)):
        return False
    return not field_definition.is_subclass_of(Mapping)


def get_openapi_schema_ref(
    handler: HTTPRouteHandler, openapi_schema: dict[str, Any] | None, route_path: str, method: str = "GET"
) -> "str | None":
    if not openapi_schema:
        return None

    paths = openapi_schema.get("paths", {})
    path_item = paths.get(route_path, {})
    operation = path_item.get(method.lower(), {})

    responses = operation.get("responses", {})
    success_response = responses.get("200", responses.get("2XX", {}))
    content = success_response.get("content", {})

    json_content = content.get("application/json", {})
    schema = json_content.get("schema", {})

    ref = schema.get("$ref")
    return cast("str | None", ref) if ref else None


def extract_inertia_component(handler: HTTPRouteHandler) -> str | None:
    opt = handler.opt or {}
    component = opt.get("component") or opt.get("page")
    return component if isinstance(component, str) and component else None


def infer_inertia_props_type(
    component: str,
    handler: HTTPRouteHandler,
    schema_creator: Any,
    page_schema_keys: dict[str, tuple[str, ...]],
    page_schema_dicts: dict[str, dict[str, Any]],
    *,
    fallback_type: str,
    page_schema_refs: dict[str, Reference] | None = None,
) -> str | None:
    if schema_creator is not None:
        field_def, schema_result = resolve_page_props_field_definition(handler, schema_creator)
        if field_def is not None and isinstance(schema_result, Reference):
            page_schema_keys[component] = _get_normalized_schema_key(field_def)
            if page_schema_refs is not None:
                page_schema_refs[component] = schema_result
            return None
        if isinstance(schema_result, Schema):
            schema_dict = schema_result.to_schema()
            page_schema_dicts[component] = schema_dict
            return ts_type_from_openapi(schema_dict)
        return None

    raw_type = get_return_type_name(handler)
    if not raw_type:
        return None
    props_type, _ = python_type_to_typescript(raw_type, fallback=fallback_type)
    return props_type


def finalize_inertia_pages(
    pages: list[InertiaPageMetadata],
    *,
    openapi_support: OpenAPISupport,
    page_schema_keys: dict[str, tuple[str, ...]],
    page_schema_dicts: dict[str, dict[str, Any]],
    page_schema_refs: dict[str, Reference] | None = None,
) -> None:
    context = openapi_support.context
    if context is None:
        return

    generated_components = context.schema_registry.generate_components_schemas()
    name_map = build_schema_name_map(context.schema_registry)
    openapi_components = openapi_components_schemas(openapi_support.openapi_schema)

    openapi_schema_names: set[str] = set(openapi_components.keys())
    openapi_schema_names.update(generated_components.keys())

    if openapi_support.openapi_schema is not None:
        merge_generated_components_into_openapi(openapi_support.openapi_schema, generated_components)

    for page in pages:
        schema_key = page_schema_keys.get(page.component)
        page_ref = page_schema_refs.get(page.component) if page_schema_refs is not None else None

        schema_name: str | None = None
        if page.schema_ref:
            schema_name = schema_name_from_ref(page.schema_ref)
        elif page_ref is not None and page_ref.ref.startswith("#/components/schemas/"):
            schema_name = schema_name_from_ref(page_ref.ref)
        elif schema_key:
            schema_name = name_map.get(schema_key)

        if schema_name:
            normalized_name = normalize_type_name(schema_name, openapi_schema_names)
            page.ts_type = normalized_name
            page.props_type = normalized_name
        elif page.props_type:
            page.props_type = normalize_type_string(page.props_type, openapi_schema_names)

        custom_types: set[str] = set()
        if page.ts_type:
            custom_types.add(page.ts_type)

        if page.schema_ref:
            openapi_schema_dict = openapi_components.get(page.ts_type or "")
            if isinstance(openapi_schema_dict, dict):
                custom_types.update(collect_ref_names(openapi_schema_dict))
        else:
            page_schema_dict = page_schema_dicts.get(page.component)
            if isinstance(page_schema_dict, dict):
                custom_types.update(collect_ref_names(page_schema_dict))
            elif schema_name and schema_name in generated_components:
                custom_types.update(collect_ref_names(generated_components[schema_name].to_schema()))
            elif schema_key:
                registered = context.schema_registry._schema_key_map.get(  # pyright: ignore[reportPrivateUsage]
                    schema_key
                )
                if registered:
                    custom_types.update(collect_ref_names(registered.schema.to_schema()))

        page.custom_types = sorted(normalize_type_name(t, openapi_schema_names) for t in custom_types)


def extract_inertia_pages(
    app: "Litestar",
    *,
    openapi_schema: dict[str, Any] | None = None,
    fallback_type: "str" = "unknown",
    openapi_support: OpenAPISupport | None = None,
    only: "Sequence[str] | None" = None,
    exclude: "Sequence[str] | None" = None,
) -> list[InertiaPageMetadata]:
    """Extract Inertia page metadata from an application.

    When multiple handlers map to the same component, GET handlers are preferred
    since Inertia pages are typically loaded via GET requests.

    Args:
        app: Litestar application instance.
        openapi_schema: Optional OpenAPI schema dict.
        fallback_type: TypeScript fallback type for unknown types.
        openapi_support: Optional shared OpenAPISupport instance. If not provided,
            a new one will be created. Sharing improves determinism and performance.
        only: Optional sequence of route name or path substrings to include.
        exclude: Optional sequence of route name or path substrings to exclude.

    Returns:
        List of InertiaPageMetadata for each discovered page.
    """
    selected: dict[str, tuple[HTTPRouteHandler, str, tuple[bool, bool]]] = {}

    if openapi_support is None:
        openapi_support = OpenAPISupport.from_app(app, openapi_schema)

    page_schema_keys: dict[str, tuple[str, ...]] = {}
    page_schema_refs: dict[str, Reference] = {}
    page_schema_dicts: dict[str, dict[str, Any]] = {}

    for http_route, route_handler in iter_route_handlers(app):
        component = extract_inertia_component(route_handler)
        if not component:
            continue

        route_name = route_handler.name or route_handler.handler_name or ""
        full_path = str(http_route.path)
        if only and not any(pattern in route_name or pattern in full_path for pattern in only):
            continue
        if exclude and any(pattern in route_name or pattern in full_path for pattern in exclude):
            continue

        priority = ("GET" in route_handler.http_methods, route_is_schema_visible(route_handler))
        existing = selected.get(component)
        if existing is None or priority > existing[2]:
            selected[component] = (route_handler, normalize_path(full_path), priority)

    pages: list[InertiaPageMetadata] = []
    visible_pages: list[InertiaPageMetadata] = []
    hidden_schemas: list[tuple[InertiaPageMetadata, Schema | Reference]] = []
    hidden_support: OpenAPISupport | None = None
    for component, (route_handler, normalized_path, (_, schema_visible)) in selected.items():
        handler_name = route_handler.handler_name or route_handler.name

        page = InertiaPageMetadata(
            component=component,
            route_path=normalized_path,
            handler_name=handler_name,
            wrap_with_content=should_wrap_page_props_with_content(route_handler),
        )
        pages.append(page)
        if schema_visible:
            page.props_type = infer_inertia_props_type(
                component,
                route_handler,
                openapi_support.schema_creator,
                page_schema_keys,
                page_schema_dicts,
                fallback_type=fallback_type,
                page_schema_refs=page_schema_refs,
            )
            method = _pick_inertia_method(route_handler.http_methods)
            page.schema_ref = get_openapi_schema_ref(route_handler, openapi_schema, normalized_path, method=str(method))
            visible_pages.append(page)
        else:
            if hidden_support is None:
                hidden_support = OpenAPISupport.from_app(app, None, allow_default_config=True)
            if hidden_support.schema_creator is not None:
                _, result = resolve_page_props_field_definition(route_handler, hidden_support.schema_creator)
                if isinstance(result, (Schema, Reference)):
                    page.props_type = fallback_type
                    hidden_schemas.append((page, result))
            elif raw_type := get_return_type_name(route_handler):
                page.props_type, _ = python_type_to_typescript(raw_type, fallback=fallback_type)

    if hidden_schemas and hidden_support is not None and hidden_support.context is not None:
        registry = hidden_support.context.schema_registry
        components = {name: schema.to_schema() for name, schema in registry.generate_components_schemas().items()}
        for page, result in hidden_schemas:
            with suppress(LookupError):
                inline = cast("dict[str, Any]", inline_schema_refs(result.to_schema(), components))
                page.props_type = ts_type_from_openapi(inline)

    if openapi_support.enabled:
        finalize_inertia_pages(
            visible_pages,
            openapi_support=openapi_support,
            page_schema_keys=page_schema_keys,
            page_schema_dicts=page_schema_dicts,
            page_schema_refs=page_schema_refs,
        )

    return pages


def iter_route_handlers(app: "Litestar") -> "list[tuple[HTTPRoute, HTTPRouteHandler]]":
    """Iterate over HTTP route handlers in an app.

    Returns a deterministically sorted list to ensure consistent output
    across multiple runs. Handlers are sorted by (route_path, handler_name).

    Returns:
        A list of (http_route, route_handler) tuples, sorted for determinism.
    """
    handlers: list[tuple[HTTPRoute, HTTPRouteHandler]] = []
    for route in app.routes:
        if isinstance(route, HTTPRoute):
            handlers.extend(
                (route, handler) for handler in route.route_handlers if route_codegen_enabled(handler, app=app)
            )
    return sorted(handlers, key=lambda x: (str(x[0].path), x[1].handler_name or x[1].name or ""))


def get_fallback_ts_type(types_config: "TypeGenConfig | None") -> str:
    fallback_type = types_config.fallback_type if types_config is not None else "unknown"
    return "any" if fallback_type == "any" else "unknown"


def ts_type_from_value(value: Any, *, fallback_ts_type: str) -> str:
    ts_type = fallback_ts_type
    if value is None:
        ts_type = "null"
    elif isinstance(value, bool):
        ts_type = "boolean"
    elif isinstance(value, str):
        ts_type = "string"
    elif isinstance(value, (int, float)):
        ts_type = "number"
    elif isinstance(value, (bytes, bytearray, Path)):
        ts_type = "string"
    elif isinstance(value, (list, tuple, set, frozenset)):
        ts_type = f"{fallback_ts_type}[]"
    elif isinstance(value, dict):
        ts_type = f"Record<string, {fallback_ts_type}>"
    return ts_type


def should_register_value_schema(value: Any) -> bool:
    if value is None:
        return False
    return not isinstance(value, (bool, str, int, float, bytes, bytearray, Path, list, tuple, set, frozenset, dict))


def process_session_props(
    session_props: "set[str] | dict[str, Any]",
    shared_props: dict[str, dict[str, Any]],
    shared_schema_keys: dict[str, tuple[str, ...]],
    openapi_support: OpenAPISupport,
    fallback_ts_type: str,
    shared_schema_dicts: dict[str, dict[str, Any]] | None = None,
    shared_schema_refs: dict[str, Reference] | None = None,
) -> None:
    """Process session props and add them to shared_props.

    Handles both set[str] (legacy) and dict[str, type] (new typed) formats.
    """
    if isinstance(session_props, dict):
        for key, prop_type_class in session_props.items():
            if not key:
                continue
            raw_name = getattr(prop_type_class, "__name__", "")
            default_type_name = (
                python_type_to_typescript(raw_name, fallback=fallback_ts_type)[0] if raw_name else fallback_ts_type
            )
            if openapi_support.enabled and openapi_support.schema_creator:
                try:
                    field_def = FieldDefinition.from_annotation(prop_type_class)
                    schema_result = openapi_support.schema_creator.for_field_definition(field_def)
                    if isinstance(schema_result, Reference):
                        shared_schema_keys[key] = _get_normalized_schema_key(field_def)
                        if shared_schema_refs is not None:
                            shared_schema_refs[key] = schema_result
                        type_name = default_type_name
                    elif isinstance(prop_type_class, type) and get_origin(prop_type_class) is None:
                        type_name = default_type_name
                    else:
                        schema_dict = schema_result.to_schema()
                        if shared_schema_dicts is not None:
                            shared_schema_dicts[key] = schema_dict
                        type_name = ts_type_from_openapi(schema_dict)
                    shared_props.setdefault(key, {"type": type_name, "optional": True})
                except (AttributeError, TypeError, ValueError):  # pragma: no cover - defensive
                    shared_props.setdefault(key, {"type": fallback_ts_type, "optional": True})
            else:
                shared_props.setdefault(key, {"type": default_type_name, "optional": True})
    else:
        for key in session_props:
            if not key:
                continue
            shared_props.setdefault(key, {"type": fallback_ts_type, "optional": True})


def process_shared_prop_types(
    shared_prop_types: "dict[str, Any]",
    shared_props: dict[str, dict[str, Any]],
    shared_schema_keys: dict[str, tuple[str, ...]],
    shared_schema_dicts: dict[str, dict[str, Any]],
    openapi_support: OpenAPISupport,
    fallback_ts_type: str,
    shared_schema_refs: dict[str, Reference] | None = None,
) -> None:
    """Register declared ``share()`` prop annotations.

    Named models register as references and resolve to their generated name later.
    Containers and unions have no component of their own, so their inline schema is
    kept and rendered once nested references can be resolved.

    Unlike session props these overwrite any generated default, because an explicit
    Python annotation is more accurate than the synthesized convention it replaces.
    """
    for key, annotation in shared_prop_types.items():
        if not key:
            continue

        raw_name = getattr(annotation, "__name__", "")
        default_type_name = (
            python_type_to_typescript(raw_name, fallback=fallback_ts_type)[0] if raw_name else fallback_ts_type
        )
        type_name = default_type_name
        if openapi_support.enabled and openapi_support.schema_creator:
            try:
                field_def = FieldDefinition.from_annotation(annotation)
                schema_result = openapi_support.schema_creator.for_field_definition(field_def)
                if isinstance(schema_result, Reference):
                    shared_schema_keys[key] = _get_normalized_schema_key(field_def)
                    if shared_schema_refs is not None:
                        shared_schema_refs[key] = schema_result
                elif not (isinstance(annotation, type) and get_origin(annotation) is None):
                    schema_dict = schema_result.to_schema()
                    shared_schema_dicts[key] = schema_dict
                    type_name = ts_type_from_openapi(schema_dict)
            except (AttributeError, TypeError, ValueError):  # pragma: no cover - defensive
                type_name = fallback_ts_type

        shared_props[key] = {"type": type_name, "optional": True}


def build_inertia_shared_props(
    app: "Litestar",
    *,
    openapi_schema: dict[str, Any] | None,
    include_default_auth: bool,
    inertia_config: "InertiaConfig | None",
    types_config: "TypeGenConfig | None",
    openapi_support: OpenAPISupport | None = None,
) -> dict[str, dict[str, Any]]:
    """Build shared props metadata (built-ins + configured props).

    Args:
        app: Litestar application instance.
        openapi_schema: Optional OpenAPI schema dict.
        include_default_auth: Include default auth shared prop.
        inertia_config: Optional Inertia configuration.
        types_config: Optional type generation configuration.
        openapi_support: Optional shared OpenAPISupport instance. If not provided,
            a new one will be created. Sharing improves determinism and performance.

    Returns:
        Mapping of shared prop name to metadata payload.
    """
    fallback_ts_type = get_fallback_ts_type(types_config)

    shared_props: dict[str, dict[str, Any]] = {"csrf_token": {"type": "string", "optional": True}}

    if include_default_auth:
        shared_props["auth"] = {"type": "AuthData", "optional": True}

    if inertia_config is None:
        return shared_props

    if openapi_support is None:
        openapi_support = OpenAPISupport.from_app(app, openapi_schema)
    shared_schema_keys: dict[str, tuple[str, ...]] = {}
    shared_schema_refs: dict[str, Reference] = {}

    for key, value in inertia_config.extra_static_page_props.items():
        if not key:
            continue

        shared_props[key] = {"type": ts_type_from_value(value, fallback_ts_type=fallback_ts_type), "optional": True}

        if openapi_support.enabled and isinstance(openapi_schema, dict) and should_register_value_schema(value):
            try:
                field_def = FieldDefinition.from_annotation(value.__class__)
                schema_result = openapi_support.schema_creator.for_field_definition(field_def)  # type: ignore[union-attr]
                if isinstance(schema_result, Reference):
                    shared_schema_keys[key] = _get_normalized_schema_key(field_def)
                    shared_schema_refs[key] = schema_result
            except (AttributeError, TypeError, ValueError):  # pragma: no cover - defensive
                pass

    shared_schema_dicts: dict[str, dict[str, Any]] = {}
    process_session_props(
        inertia_config.extra_session_page_props,
        shared_props,
        shared_schema_keys,
        openapi_support,
        fallback_ts_type,
        shared_schema_dicts,
        shared_schema_refs,
    )

    if inertia_config.shared_page_prop_types:
        process_shared_prop_types(
            inertia_config.shared_page_prop_types,
            shared_props,
            shared_schema_keys,
            shared_schema_dicts,
            openapi_support,
            fallback_ts_type,
            shared_schema_refs,
        )

    if not (
        openapi_support.context
        and openapi_support.schema_creator
        and isinstance(openapi_schema, dict)
        and (shared_schema_keys or shared_schema_dicts)
    ):
        return shared_props

    generated_components = openapi_support.context.schema_registry.generate_components_schemas()
    name_map = build_schema_name_map(openapi_support.context.schema_registry)
    merge_generated_components_into_openapi(openapi_schema, generated_components)

    for prop_name, schema_key in shared_schema_keys.items():
        shared_ref = shared_schema_refs.get(prop_name)
        type_name: str | None = None
        if shared_ref is not None and shared_ref.ref.startswith("#/components/schemas/"):
            type_name = schema_name_from_ref(shared_ref.ref)
        else:
            type_name = name_map.get(schema_key)
        if type_name:
            shared_props[prop_name]["type"] = type_name

    openapi_schema_names = set(openapi_components_schemas(openapi_schema)) | set(generated_components)
    for prop_name, schema_dict in shared_schema_dicts.items():
        shared_props[prop_name]["type"] = normalize_type_string(ts_type_from_openapi(schema_dict), openapi_schema_names)

    return shared_props


def generate_inertia_pages_json(
    app: "Litestar",
    *,
    openapi_schema: dict[str, Any] | None = None,
    include_default_auth: bool = True,
    include_default_flash: bool = True,
    inertia_config: "InertiaConfig | None" = None,
    types_config: "TypeGenConfig | None" = None,
    only: "Sequence[str] | None" = None,
    exclude: "Sequence[str] | None" = None,
) -> dict[str, Any]:
    """Generate Inertia pages metadata JSON.

    The output is deterministic: all dict keys are sorted alphabetically
    to produce byte-identical output for the same input data.

    A single OpenAPISupport instance is shared across both page extraction and
    shared props building to ensure consistent schema registration and naming.
    This eliminates non-determinism from split schema registries.

    Returns:
        An Inertia pages metadata payload as a dictionary with sorted keys.
    """
    openapi_support = OpenAPISupport.from_app(app, openapi_schema)
    effective_only = (
        only if only is not None else (types_config.only_routes or None if types_config is not None else None)
    )
    effective_exclude = (
        exclude if exclude is not None else (types_config.exclude_routes or None if types_config is not None else None)
    )

    pages_metadata = extract_inertia_pages(
        app,
        openapi_schema=openapi_schema,
        fallback_type=types_config.fallback_type if types_config is not None else "unknown",
        openapi_support=openapi_support,
        only=effective_only,
        exclude=effective_exclude,
    )

    pages_dict: dict[str, dict[str, Any]] = {}
    for page in pages_metadata:
        page_data: dict[str, Any] = {"route": page.route_path}
        if page.props_type:
            page_data["propsType"] = page.props_type
        if page.ts_type:
            page_data["tsType"] = page.ts_type
        if page.custom_types:
            page_data["customTypes"] = page.custom_types
        if page.wrap_with_content:
            page_data["wrapWithContent"] = True
        if page.schema_ref:
            page_data["schemaRef"] = page.schema_ref
        if page.handler_name:
            page_data["handler"] = page.handler_name
        pages_dict[page.component] = page_data

    shared_props = build_inertia_shared_props(
        app,
        openapi_schema=openapi_schema,
        include_default_auth=include_default_auth,
        inertia_config=inertia_config,
        types_config=types_config,
        openapi_support=openapi_support,
    )

    sorted_pages = dict(sorted(pages_dict.items()))
    sorted_shared_props = dict(sorted(shared_props.items()))

    root: dict[str, Any] = {
        "fallbackType": types_config.fallback_type if types_config is not None else None,
        "pages": sorted_pages,
        "sharedProps": sorted_shared_props,
        "typeGenConfig": {"includeDefaultAuth": include_default_auth, "includeDefaultFlash": include_default_flash},
        "typeImportPaths": types_config.type_import_paths if types_config is not None else None,
    }

    return {k: v for k, v in root.items() if v is not None}
