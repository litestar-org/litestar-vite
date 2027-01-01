"""TypeScript conversion helpers for code generation."""

import json
import re
from pathlib import PurePosixPath
from typing import Any, cast

from litestar_vite.codegen._refs import extract_schema_ref_name as _extract_schema_ref_name
from litestar_vite.codegen._refs import resolve_component_schema_name as _resolve_component_schema_name

_PATH_PARAM_TYPE_PATTERN = re.compile(r"\{([^:}]+):[^}]+\}")
_VALID_TS_IDENTIFIER_RE = re.compile(r"\A[A-Za-z_$][A-Za-z0-9_$]*\Z")
_VALID_OPENAPI_SCHEMA_NAME_RE = re.compile(r"\A[A-Za-z_$][A-Za-z0-9_$]*(?:[.-][A-Za-z0-9_$]+)*\Z")
_SCHEMA_NAME_SEPARATOR_RE = re.compile(r"[.-]+")


def ts_string_literal(value: str) -> str:
    """Serialize a Python string as a double-quoted JSON literal safe for TypeScript source."""
    return json.dumps(value).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def is_valid_ts_identifier(name: str) -> bool:
    """Return True when ``name`` is a valid unquoted TypeScript identifier."""
    return _VALID_TS_IDENTIFIER_RE.fullmatch(name) is not None


def is_valid_openapi_schema_name(name: str) -> bool:
    """Return True when ``name`` is a safe OpenAPI component schema name (allowing ``-`` and ``.`` separators)."""
    return _VALID_OPENAPI_SCHEMA_NAME_RE.fullmatch(name) is not None


def sanitize_ts_identifier(name: str) -> str:
    """Convert a validated OpenAPI component schema name into a TypeScript identifier.

    Matches ``@hey-api/openapi-ts`` identifier folding for hyphenated Litestar 3
    input/output schema names (for example, ``User-Output`` becomes ``UserOutput``
    and ``User-Input`` becomes ``UserInput``) while rejecting injection characters,
    whitespace, trailing separators, leading digits, and path traversal tokens.

    Args:
        name: Raw OpenAPI component schema name.

    Raises:
        ValueError: When ``name`` is not a valid OpenAPI component schema name.

    Returns:
        A valid TypeScript identifier.
    """
    if not is_valid_openapi_schema_name(name):
        msg = f"Invalid TypeScript identifier: {name!r}"
        raise ValueError(msg)
    if is_valid_ts_identifier(name):
        return name
    parts = _SCHEMA_NAME_SEPARATOR_RE.split(name)
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def format_ts_property_key(name: str) -> str:
    """Format an object property key as an identifier or a quoted TypeScript string literal."""
    return name if is_valid_ts_identifier(name) else ts_string_literal(name)


_OPENAPI_STRING_FORMAT_TO_TS_ALIAS: dict[str, str] = {
    "uuid": "UUID",
    "date-time": "DateTime",
    "date": "DateOnly",
    "time": "TimeOnly",
    "duration": "Duration",
    "email": "Email",
    "idn-email": "Email",
    "uri": "URI",
    "url": "URI",
    "iri": "URI",
    "iri-reference": "URI",
    "uri-reference": "URI",
    "uri-template": "URI",
    "ipv4": "IPv4",
    "ipv6": "IPv6",
}


def normalize_path(path: str) -> str:
    """Normalize route path to use {param} syntax.

    Returns:
        Normalized path string.
    """
    if not path or path == "/":
        return path
    return _PATH_PARAM_TYPE_PATTERN.sub(r"{\1}", str(PurePosixPath(path)))


def _resolve_ref_ts_type(ref: str, components_schemas: dict[str, Any] | None) -> str:
    """Resolve an OpenAPI ``$ref`` string to a validated TypeScript type or enum literal union."""
    ref_name = _extract_schema_ref_name(ref)
    if ref_name is None:
        fallback_name = ref.rsplit("/", maxsplit=1)[-1]
        if not is_valid_openapi_schema_name(fallback_name):
            msg = f"Invalid TypeScript identifier in $ref: {ref!r}"
            raise ValueError(msg)
        return sanitize_ts_identifier(fallback_name)

    resolved_type = ref_name
    is_enum_literal_union = False
    if components_schemas:
        resolved_name = _resolve_component_schema_name(ref_name, components_schemas) or ref_name
        resolved_schema = components_schemas.get(resolved_name)
        if isinstance(resolved_schema, dict):
            resolved_schema_t = cast("dict[str, Any]", resolved_schema)
            enum_values = resolved_schema_t.get("enum")
            if isinstance(enum_values, list) and enum_values:
                resolved_type = " | ".join(ts_literal(v) for v in enum_values)
                is_enum_literal_union = True
            else:
                resolved_type = resolved_name
        else:
            resolved_type = resolved_name
    if not is_enum_literal_union:
        if not is_valid_openapi_schema_name(resolved_type):
            msg = f"Invalid TypeScript identifier in $ref: {ref!r}"
            raise ValueError(msg)
        return sanitize_ts_identifier(resolved_type)
    return resolved_type


def ts_type_from_openapi(schema_dict: dict[str, Any], components_schemas: dict[str, Any] | None = None) -> str:
    """Convert an OpenAPI schema dict to a TypeScript type string.

    This function is intentionally lightweight and mirrors the historical
    behavior used in this project's unit tests (OpenAPI 3.1 union types,
    oneOf nullable patterns, etc.). It is not a full OpenAPI-to-TypeScript
    compiler.

    Args:
        schema_dict: The OpenAPI schema fragment to convert.
        components_schemas: Optional ``components.schemas`` map used to resolve
            ``$ref`` targets, including Litestar's name-mangled refs. When a
            ref resolves to a schema with ``enum``, the value expands to a TS
            literal union so the type is self-contained.

    Returns:
        A TypeScript type expression string.
    """
    if not schema_dict:
        return "any"

    ref = schema_dict.get("$ref")
    if isinstance(ref, str) and ref:
        return _resolve_ref_ts_type(ref, components_schemas)

    if "anyOf" in schema_dict and isinstance(schema_dict["anyOf"], list) and schema_dict["anyOf"]:
        schemas = schema_dict["anyOf"]
        union = {ts_type_from_subschema(s, components_schemas=components_schemas) for s in schemas}
        return join_union(union)

    result = "any"
    match schema_dict:
        case {"const": const}:
            result = ts_literal(const)
        case {"enum": enum} if isinstance(enum, list) and enum:
            result = " | ".join(ts_literal(v) for v in enum)
        case {"oneOf": one_of} if isinstance(one_of, list) and one_of:
            union = {ts_type_from_subschema(s, components_schemas=components_schemas) for s in one_of}
            result = join_union(union)
        case {"allOf": all_of} if isinstance(all_of, list) and all_of:
            parts = [
                part
                for s in all_of
                if (part := ts_type_from_subschema(s, components_schemas=components_schemas)) and part != "any"
            ]
            if not parts:
                result = "any"
            elif len(parts) == 1:
                result = parts[0]
            else:
                result = " & ".join(wrap_union_for_intersection(p) for p in parts)
        case {"type": list()}:
            type_entries_list: list[Any] = schema_dict["type"]
            parts = [
                ts_type_from_openapi_type_entry(t, schema_dict, components_schemas=components_schemas)
                for t in type_entries_list
                if isinstance(t, str)
            ]
            result = join_union(set(parts)) if parts else "any"
        case {"type": str() as schema_type}:
            result = ts_type_from_openapi_type_entry(schema_type, schema_dict, components_schemas=components_schemas)
        case _:
            pass

    return result


def python_type_to_typescript(py_type: str, *, fallback: str = "unknown") -> tuple[str, bool]:
    """Convert a Python typing string representation into a TS type and optionality flag.

    Returns:
        A tuple of the TypeScript type string and a boolean indicating if the type is optional.
    """
    if not py_type:
        return fallback, False

    normalized = py_type.replace("typing.", "").replace("types.", "")
    optional = bool(re.search(r"\b(None|NoneType)\b", normalized)) or "Optional[" in normalized

    normalized = re.sub(r"\bNoneType\b", "null", normalized)
    normalized = re.sub(r"\bNone\b", "null", normalized)

    mapping: dict[str, str] = {
        "str": "string",
        "int": "number",
        "float": "number",
        "bool": "boolean",
        "bytes": "string",
        "bytearray": "string",
        "Path": "string",
        "dict": f"Record<string, {fallback}>",
        "Dict": f"Record<string, {fallback}>",
        "list": f"{fallback}[]",
        "List": f"{fallback}[]",
        "tuple": f"{fallback}[]",
        "Tuple": f"{fallback}[]",
        "set": f"{fallback}[]",
        "Set": f"{fallback}[]",
        "frozenset": f"{fallback}[]",
        "FrozenSet": f"{fallback}[]",
        "Any": fallback,
        "unknown": "unknown",
        "null": "null",
    }

    for k, v in mapping.items():
        if normalized == k:
            return v, optional

    return normalized, optional


def collect_ref_names(schema_dict: Any) -> set[str]:
    """Collect referenced component names from an OpenAPI schema dict.

    Returns:
        A set of referenced component names.
    """
    refs: set[str] = set()
    if isinstance(schema_dict, dict):
        schema_dict_t = cast("dict[str, Any]", schema_dict)
        ref_any = schema_dict_t.get("$ref")
        if isinstance(ref_any, str) and ref_any.startswith("#/components/schemas/"):
            refs.add(ref_any.split("/")[-1])
        for v in schema_dict_t.values():
            refs.update(collect_ref_names(v))
    elif isinstance(schema_dict, list):
        for item in schema_dict:
            refs.update(collect_ref_names(item))
    return refs


def ts_type_from_subschema(schema: Any, components_schemas: dict[str, Any] | None = None) -> str:
    if isinstance(schema, dict):
        return ts_type_from_openapi(cast("dict[str, Any]", schema), components_schemas=components_schemas)
    return "any"


def ts_type_from_openapi_type_entry(
    type_name: str, schema_dict: dict[str, Any], components_schemas: dict[str, Any] | None = None
) -> str:
    primitive_types: dict[str, str] = {
        "string": "string",
        "integer": "number",
        "number": "number",
        "boolean": "boolean",
        "null": "null",
    }

    result = primitive_types.get(type_name, "any")
    if type_name == "string":
        fmt = schema_dict.get("format")
        if isinstance(fmt, str) and fmt:
            result = _OPENAPI_STRING_FORMAT_TO_TS_ALIAS.get(fmt, result)
    if type_name == "array":
        items = schema_dict.get("items")
        item_type = (
            ts_type_from_subschema(items, components_schemas=components_schemas)
            if isinstance(items, dict)
            else "unknown"
        )
        result = f"{wrap_for_array(item_type)}[]"
    elif type_name == "object":
        properties = schema_dict.get("properties")
        if not isinstance(properties, dict) or not properties:
            result = "{}"
        else:
            required_list = schema_dict.get("required")
            required: set[str] = set()
            if isinstance(required_list, list):
                required = {v for v in required_list if isinstance(v, str)}

            lines: list[str] = ["{"]
            for name, prop_schema in cast("dict[str, Any]", properties).items():
                ts_type = ts_type_from_subschema(prop_schema, components_schemas=components_schemas)
                optional = "" if name in required else "?"
                lines.append(f"  {format_ts_property_key(name)}{optional}: {ts_type};")
            lines.append("}")
            result = "\n".join(lines)

    return result


def wrap_for_array(type_expr: str) -> str:
    expr = type_expr.strip()
    if not expr:
        return "unknown"
    if expr.startswith("(") and expr.endswith(")"):
        return expr
    if " | " in expr or (" & " in expr and not expr.startswith("{")):
        return f"({expr})"
    return expr


def wrap_union_for_intersection(type_expr: str) -> str:
    expr = type_expr.strip()
    if not expr:
        return "any"
    if expr.startswith("(") and expr.endswith(")"):
        return expr
    if " | " in expr:
        return f"({expr})"
    return expr


def join_union(types: set[str]) -> str:
    if not types:
        return "any"
    if len(types) == 1:
        return next(iter(types))
    return " | ".join(sorted(types))


def ts_literal(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return ts_string_literal(value)
    return "any"
