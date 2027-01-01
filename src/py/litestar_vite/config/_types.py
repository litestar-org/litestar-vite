"""Type generation configuration."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ("TypeGenConfig",)


@dataclass
class TypeGenConfig:
    """Configuration for OpenAPI, AsyncAPI, route, and Inertia page-props TypeScript code generation."""

    output: Path = field(default_factory=lambda: Path("src/generated"))
    """Output directory for generated schemas and TypeScript files."""
    openapi_path: "Path | None" = field(default=None)
    """Path to export the deterministic `openapi.json` schema (`output / 'openapi.json'` when `None`)."""
    routes_path: "Path | None" = field(default=None)
    """Path to export route metadata JSON (`output / 'routes.json'` when `None`)."""
    routes_ts_path: "Path | None" = field(default=None)
    """Path to export the generated `routes.ts` module (`output / 'routes.ts'` when `None`)."""
    asyncapi_path: "Path | None" = field(default=None)
    """Path to export the normalized `asyncapi.json` document (`output / 'asyncapi.json'` when `None`)."""
    generate_zod: bool = False
    """Generate Zod validation schemas alongside OpenAPI TypeScript types."""
    generate_sdk: bool = True
    """Generate the `@hey-api/openapi-ts` client SDK and types from `openapi.json`."""
    generate_routes: bool = True
    """Generate the typed Ziggy-style `routes.ts` helper module."""
    generate_page_props: bool = True
    """Generate `page-props.ts` mapping Inertia component names to Python handler prop types."""
    generate_channels: bool = True
    """Generate `channels.ts` and `createTypedChannels()` from `asyncapi.json` when an AsyncAPI plugin is present."""
    channels_ts_path: "Path | None" = field(default=None)
    """Path to export the generated `channels.ts` module (`output / 'channels.ts'` when `None`)."""
    generate_schemas: bool = True
    """Generate `schemas.ts` with `FormInput`, `FormResponse`, and `SuccessResponse` type helpers."""
    schemas_ts_path: "Path | None" = field(default=None)
    """Path to export the generated `schemas.ts` helper module (`output / 'schemas.ts'` when `None`)."""
    global_route: bool = False
    """Register the generated `route()` helper globally on `window.route`."""
    fail_on_error: "bool | None" = None
    """Fail the Vite command when type generation errors occur (`None` fails in build and warns in dev)."""
    fallback_type: "Literal['unknown', 'any']" = "unknown"
    """Fallback TypeScript value type (`'unknown'` or `'any'`) for untyped containers in generated props."""
    type_import_paths: dict[str, str] = field(default_factory=dict)
    """Map of schema/type names to custom TypeScript import paths for types excluded from OpenAPI."""
    page_props_path: "Path | None" = field(default=None)
    """Path to export Inertia page metadata JSON (`output / 'inertia-pages.json'` when `None`)."""
    exclude_routes: "Sequence[str]" = ()
    """Route name or path substrings excluded from `routes.json`, `routes.ts`, and `inertia-pages.json` exports."""
    only_routes: "Sequence[str]" = ()
    """Route name or path substrings restricting `routes.json`, `routes.ts`, and `inertia-pages.json` exports."""
    extra_commands: "Sequence[Sequence[str]]" = field(default_factory=list)
    """Additional CLI commands (`[binary, *args]`) executed via the JS runtime during type generation."""

    def __post_init__(self) -> None:
        """Normalize path types and compute defaults based on output directory."""
        self.output = self._coerce_path(self.output)
        self.openapi_path = self._coerce_optional_path(self.openapi_path, self.output / "openapi.json")
        self.routes_path = self._coerce_optional_path(self.routes_path, self.output / "routes.json")
        self.routes_ts_path = self._coerce_optional_path(self.routes_ts_path, self.output / "routes.ts")
        self.page_props_path = self._coerce_optional_path(self.page_props_path, self.output / "inertia-pages.json")
        self.schemas_ts_path = self._coerce_optional_path(self.schemas_ts_path, self.output / "schemas.ts")
        self.asyncapi_path = self._coerce_optional_path(self.asyncapi_path, self.output / "asyncapi.json")
        self.channels_ts_path = self._coerce_optional_path(self.channels_ts_path, self.output / "channels.ts")

    @staticmethod
    def _coerce_path(value: Any) -> Path:
        return Path(value) if isinstance(value, str) else value

    @classmethod
    def _coerce_optional_path(cls, value: Any, default: Path) -> Path:
        if value is None:
            return default
        return cls._coerce_path(value)
