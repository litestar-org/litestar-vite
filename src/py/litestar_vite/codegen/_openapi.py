"""OpenAPI integration helpers for code generation.

This module centralizes OpenAPI schema resolution so that the rest of
the codegen logic stays clean across Litestar 2 and 3.
"""

import importlib
import inspect
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Union, cast

from litestar.handlers import HTTPRouteHandler
from litestar.openapi.config import OpenAPIConfig
from litestar.openapi.spec import Reference, Schema
from litestar.response import Response as LitestarResponse
from litestar.response import Template
from litestar.response.base import ASGIResponse
from litestar.types.builtin_types import NoneType
from litestar.typing import FieldDefinition

from litestar_vite._compat import (
    create_dto_openapi_schema,
    get_openapi_context_types,
    resolve_return_dto,
    resolve_type_encoders,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from litestar import Litestar
    from litestar._openapi.datastructures import OpenAPIContext
    from litestar._openapi.schema_generation import SchemaCreator

logger = logging.getLogger("litestar_vite")


@dataclass(slots=True)
class OpenAPISupport:
    """Best-effort access to Litestar OpenAPI context and schema creator.

    Attributes:
        openapi_schema: Exported OpenAPI schema dict (optional).
        context: Litestar OpenAPIContext (optional).
        schema_creator: Litestar SchemaCreator (optional).
    """

    openapi_schema: dict[str, Any] | None
    context: "OpenAPIContext | None"
    schema_creator: "SchemaCreator | None"

    @classmethod
    def from_app(
        cls, app: "Litestar", openapi_schema: dict[str, Any] | None, *, allow_default_config: bool = False
    ) -> "OpenAPISupport":
        """Create OpenAPISupport from a Litestar application.

        Args:
            app: Litestar application instance.
            openapi_schema: Optional OpenAPI schema dict exported by Litestar.
            allow_default_config: Use an ephemeral OpenAPIConfig when the app disables OpenAPI.

        Returns:
            OpenAPISupport instance.
        """
        context, creator = try_create_openapi_context(app, allow_default_config=allow_default_config)
        return cls(openapi_schema=openapi_schema, context=context, schema_creator=creator)

    @property
    def enabled(self) -> bool:
        """Whether OpenAPI support is available.

        Returns:
            True if OpenAPI support is available, otherwise False.
        """
        return self.context is not None and self.schema_creator is not None


def _extract_type_plugins(app: "Litestar") -> tuple[Any, ...]:
    """Return Litestar 3 ``TypePlugin`` instances registered on ``app.plugins``."""
    plugins = getattr(app, "plugins", None)
    if plugins is None:
        return ()
    get_configurable = getattr(plugins, "get_configurable", None)
    if callable(get_configurable):
        type_plugin_cls = getattr(importlib.import_module("litestar.plugins"), "TypePlugin", None)
        if type_plugin_cls is not None:
            return tuple(cast("Iterable[Any]", get_configurable(type_plugin_cls)))
    return ()


def _compute_plugin_configs_number(schema_creator: "SchemaCreator", plugin_configs: "Iterable[Any]") -> int | None:
    """Compute Litestar 3 ``plugin_configs_number`` for ``plugin_configs`` on ``schema_creator``."""
    schema_registry = getattr(schema_creator, "schema_registry", None)
    get_number = getattr(schema_registry, "get_plugin_configs_number", None)
    if not callable(get_number):
        return None
    type_plugins = getattr(schema_creator, "type_plugins", ())
    mode = getattr(schema_creator, "schema_mode", "encode")
    mapping = {
        plugin: config
        for config in plugin_configs
        for plugin in type_plugins
        if isinstance(plugin, config.plugin_class) and config.alters_schema(mode)
    }
    return int(cast("int", get_number(mapping)))


def _derive_handler_schema_creator(handler: HTTPRouteHandler, schema_creator: "SchemaCreator") -> "SchemaCreator":
    """Derive a handler-scoped ``SchemaCreator`` via ``.replace(...)`` when supported on Litestar 3.

    On Litestar 3, ``SchemaCreator.replace(self, **changes)`` forwards keys to
    ``SchemaCreator.__init__`` (which stores ``plugin_configs_number``,
    ``handler_type_encoders``, and ``signature_namespace``) rather than declaring
    explicit parameters on ``replace``. Inspecting ``__init__`` ensures real
    Litestar 3 creators apply per-handler overrides accurately.
    """
    replace_fn = getattr(schema_creator, "replace", None)
    if not callable(replace_fn):
        return schema_creator
    try:
        creator_init_params = inspect.signature(type(schema_creator).__init__).parameters
    except (TypeError, ValueError):
        return schema_creator

    changes: dict[str, Any] = {}
    type_encoders = resolve_type_encoders(handler)
    if type_encoders and "handler_type_encoders" in creator_init_params:
        changes["handler_type_encoders"] = type_encoders

    handler_sig_ns = getattr(handler, "signature_namespace", None)
    if handler_sig_ns and "signature_namespace" in creator_init_params:
        changes["signature_namespace"] = handler_sig_ns

    handler_plugin_configs = getattr(handler, "plugin_configs", None)
    if handler_plugin_configs is not None and "plugin_configs_number" in creator_init_params:
        computed = _compute_plugin_configs_number(schema_creator, handler_plugin_configs)
        if computed is not None and computed != getattr(schema_creator, "plugin_configs_number", 0):
            changes["plugin_configs_number"] = computed

    if not changes:
        return schema_creator
    return cast("SchemaCreator", replace_fn(**changes))


def try_create_openapi_context(
    app: "Litestar", *, allow_default_config: bool = False
) -> "tuple[OpenAPIContext | None, SchemaCreator | None]":
    """Create OpenAPIContext and SchemaCreator if available.

    Mirrors Litestar's OpenAPI setup while tolerating missing configuration or
    internal API differences. On Litestar 3, selects ``schema_mode="encode"`` so
    Inertia page props emit Output schemas, resolves ``TypePlugin`` instances via
    ``app.plugins.get_configurable(TypePlugin)``, and forwards app-level
    ``plugin_configs``, ``handler_type_encoders``, and ``signature_namespace``.

    Args:
        app: Litestar application instance.
        allow_default_config: Use an ephemeral OpenAPIConfig when the app disables OpenAPI.

    Returns:
        Tuple of (OpenAPIContext or None, SchemaCreator or None).
    """
    openapi_config = app.openapi_config
    if openapi_config is None:
        if not allow_default_config:
            return None, None
        openapi_config = OpenAPIConfig(title="Page props", version="1")

    try:
        context_cls, creator_cls = get_openapi_context_types()
        context_params = inspect.signature(context_cls.__init__).parameters
        from_context_params = inspect.signature(creator_cls.from_openapi_context).parameters
        creator_init_params = inspect.signature(creator_cls.__init__).parameters

        type_plugins = _extract_type_plugins(app)
        app_plugin_configs = getattr(app, "plugin_configs", None)
        app_type_encoders = getattr(app, "type_encoders", None)
        app_signature_namespace = getattr(app, "signature_namespace", None)

        context_kwargs: dict[str, Any] = {"openapi_config": openapi_config, "plugins": app.plugins.openapi}
        if "type_plugins" in context_params:
            context_kwargs["type_plugins"] = type_plugins
        openapi_context = context_cls(**context_kwargs)

        creator_kwargs: dict[str, Any] = {}
        if "schema_mode" in creator_init_params or "schema_mode" in from_context_params:
            creator_kwargs["schema_mode"] = "encode"
        if app_plugin_configs and "plugin_configs" in from_context_params:
            creator_kwargs["plugin_configs"] = app_plugin_configs
        if app_type_encoders is not None and (
            "handler_type_encoders" in creator_init_params or "handler_type_encoders" in from_context_params
        ):
            creator_kwargs["handler_type_encoders"] = app_type_encoders
        if app_signature_namespace is not None and (
            "signature_namespace" in creator_init_params or "signature_namespace" in from_context_params
        ):
            creator_kwargs["signature_namespace"] = app_signature_namespace
        if "type_plugins" not in context_params and (
            "type_plugins" in creator_init_params or "type_plugins" in from_context_params
        ):
            creator_kwargs["type_plugins"] = type_plugins

        return openapi_context, creator_cls.from_openapi_context(openapi_context, **creator_kwargs)
    except (AttributeError, ImportError, TypeError, ValueError) as exc:
        logger.debug("Could not initialize OpenAPI context for codegen: %s", exc)
        return None, None


def openapi_components_schemas(openapi_schema: dict[str, Any] | None) -> dict[str, Any]:
    """Extract OpenAPI components.schemas dict as a concrete mapping.

    Returns:
        The components.schemas mapping, or an empty dict if unavailable.
    """
    if not isinstance(openapi_schema, dict):
        return {}
    components = openapi_schema.get("components")
    if not isinstance(components, dict):
        return {}
    schemas = cast("dict[str, Any]", components).get("schemas")
    if not isinstance(schemas, dict):
        return {}
    return cast("dict[str, Any]", schemas)


def merge_generated_components_into_openapi(
    openapi_schema: dict[str, Any], generated_components: dict[str, Schema]
) -> None:
    """Merge generated component schemas into an OpenAPI document."""
    components_any = openapi_schema.get("components")
    if not isinstance(components_any, dict):
        openapi_schema["components"] = {}
        components_any = openapi_schema["components"]

    components_dict = cast("dict[str, Any]", components_any)
    schemas_any = components_dict.get("schemas")
    if not isinstance(schemas_any, dict):
        components_dict["schemas"] = {}
        schemas_any = components_dict["schemas"]

    schemas_dict = cast("dict[str, Any]", schemas_any)
    for component_name, schema in generated_components.items():
        if component_name not in schemas_dict:
            schemas_dict[component_name] = schema.to_schema()


def schema_name_from_ref(ref: str) -> str:
    """Return the OpenAPI component name from a schema $ref string.

    Returns:
        The schema name part of the reference.
    """
    return ref.rsplit("/", maxsplit=1)[-1]


def inline_schema_refs(value: Any, components: dict[str, Any], visited: frozenset[str] = frozenset()) -> Any:
    """Expand local component references for types exported without a schema document."""
    if isinstance(value, list):
        return [inline_schema_refs(item, components, visited) for item in value]
    if not isinstance(value, dict):
        return value
    schema = cast("dict[str, Any]", value)
    ref = schema.get("$ref")
    if isinstance(ref, str):
        name = schema_name_from_ref(ref)
        if ref.startswith("#/components/schemas/") and name in components and name not in visited:
            return inline_schema_refs(components[name], components, visited | {name})
        msg = f"Cannot inline schema reference {ref!r}"
        raise LookupError(msg)
    return {key: inline_schema_refs(item, components, visited) for key, item in schema.items()}


def filter_response_types_from_union(
    field_definition: FieldDefinition, *, unwrap_response: bool = True
) -> FieldDefinition | None:
    """Filter out ``NoneType`` and ``ASGIResponse`` subtypes from a union type.

    For union types like ``InertiaRedirect | NoProps``, removes response wrapper
    members and returns the remaining props type. When ``unwrap_response`` is
    ``True``, generic ``Response[T]`` members are unwrapped to their payload
    type ``T``.

    Args:
        field_definition: The field definition to filter.
        unwrap_response: Whether to unwrap ``Response[T]`` members to ``T``.

    Returns:
        Filtered FieldDefinition with response types removed, or None if all types are responses.
    """
    if not field_definition.is_union:
        return field_definition

    props_types: list[type[Any]] = []
    for inner in field_definition.inner_types:
        if inner.is_subclass_of(NoneType):
            continue
        if unwrap_response and inner.is_subclass_of(LitestarResponse):
            if inner.inner_types:
                props_types.append(cast("type[Any]", inner.inner_types[0].annotation))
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


def resolve_page_props_field_definition(
    handler: HTTPRouteHandler, schema_creator: "SchemaCreator"
) -> tuple[FieldDefinition | None, Schema | Reference | None]:
    """Resolve FieldDefinition and schema result for a handler's response.

    Mirrors Litestar's response schema generation to ensure consistent schema registration.
    Filters out ASGIResponse subtypes from union types.

    Args:
        handler: HTTP route handler.
        schema_creator: Litestar SchemaCreator.

    Returns:
        Tuple of (FieldDefinition or None, Schema/Reference or None).
    """
    original_field = handler.parsed_fn_signature.return_type

    field_definition = filter_response_types_from_union(original_field)
    if field_definition is None:
        return None, None

    if field_definition.is_subclass_of((NoneType, ASGIResponse)):
        return None, None

    effective_creator = _derive_handler_schema_creator(handler, schema_creator)
    dto = resolve_return_dto(handler)
    if dto is not None:
        result = create_dto_openapi_schema(
            dto, field_definition=field_definition, route_handler=handler, schema_creator=effective_creator
        )
        return field_definition, result

    if field_definition.is_subclass_of(Template):
        resolved_field = FieldDefinition.from_annotation(str)
    elif field_definition.is_subclass_of(LitestarResponse):
        resolved_field = (
            field_definition.inner_types[0] if field_definition.inner_types else FieldDefinition.from_annotation(Any)
        )
    else:
        resolved_field = field_definition

    return resolved_field, effective_creator.for_field_definition(resolved_field)
