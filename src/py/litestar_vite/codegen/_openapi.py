"""OpenAPI integration helpers for code generation.

This module centralizes OpenAPI schema resolution so that the rest of
the codegen logic stays clean across Litestar 2 and 3.
"""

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

from litestar_vite._compat import create_dto_openapi_schema, get_openapi_context_types, resolve_return_dto

if TYPE_CHECKING:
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


def try_create_openapi_context(
    app: "Litestar", *, allow_default_config: bool = False
) -> "tuple[OpenAPIContext | None, SchemaCreator | None]":
    """Create OpenAPIContext and SchemaCreator if available.

    This mirrors Litestar's OpenAPI setup while tolerating missing
    configuration or internal API differences.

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
        context_kwargs: dict[str, Any] = {"openapi_config": openapi_config, "plugins": app.plugins.openapi}
        if "type_plugins" in inspect.signature(context_cls.__init__).parameters:
            context_kwargs["type_plugins"] = getattr(app.plugins, "type", ())
        openapi_context = context_cls(**context_kwargs)
        return openapi_context, creator_cls.from_openapi_context(openapi_context)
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
        return [inline_schema_refs(item, components, visited) for item in cast("list[Any]", value)]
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

    dto = resolve_return_dto(handler)
    if dto is not None:
        result = create_dto_openapi_schema(
            dto, field_definition=field_definition, route_handler=handler, schema_creator=schema_creator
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

    return resolved_field, schema_creator.for_field_definition(resolved_field)
