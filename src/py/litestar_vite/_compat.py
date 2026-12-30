"""Feature-detected compatibility helpers for Litestar 2.25+ and Litestar 3.0."""

import functools
import importlib.util
import inspect
import re
import sys
from collections.abc import Awaitable, Callable, Iterable, Mapping, MutableMapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, cast

from litestar import di as litestar_di
from litestar.dto import AbstractDTO
from litestar.handlers.base import BaseRouteHandler
from litestar.response import Response
from litestar.response.base import ASGIResponse

if TYPE_CHECKING:
    from litestar._openapi.schema_generation import SchemaCreator
    from litestar.config.app import AppConfig
    from litestar.connection import Request
    from litestar.openapi.spec import Reference, Schema
    from litestar.types import TypeEncodersMap
    from litestar.typing import FieldDefinition

__all__ = (
    "DTO_SCHEMA_TAKES_HANDLER",
    "HAS_ENCODED_HEADERS",
    "HAS_OWNERSHIP_LAYERS",
    "HAS_V3_DI",
    "HAS_V3_RESPONSE",
    "_FallbackConsole",
    "_LazyConsole",
    "_TrackedOptDict",
    "console",
    "create_asgi_response",
    "create_dto_openapi_schema",
    "get_response_type_handler",
    "has_inherited_route_opt",
    "install_inherited_opt_tracking",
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

HAS_V3_DI: bool = hasattr(litestar_di, "Provider")
HAS_V3_RESPONSE: bool = (
    "app" not in inspect.signature(cast("Callable[..., Any]", cast("Any", Response).to_asgi_response)).parameters
)
HAS_ENCODED_HEADERS: bool = "encoded_headers" in inspect.signature(ASGIResponse.__init__).parameters
DTO_SCHEMA_TAKES_HANDLER: bool = "route_handler" in inspect.signature(AbstractDTO.create_openapi_schema).parameters
HAS_OWNERSHIP_LAYERS: bool = hasattr(BaseRouteHandler, "ownership_layers")

_EMPTY_KEYS: frozenset[str] = frozenset()
_RICH_MARKUP_RE: re.Pattern[str] = re.compile(r"\[(?:/[^\]]*|[a-zA-Z#@][^\]]*)\]")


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

    Litestar 2.25 emits a deprecation warning when ``app`` is omitted or non-``None``,
    so the v2 branch always passes ``app=None``. Litestar 3 drops both ``app`` and
    ``encoded_headers``; any non-empty ``encoded_headers`` are decoded as Latin-1 and
    merged into a copy of ``headers`` without overwriting case-insensitive matches.

    Args:
        target: A ``Response`` instance or a bound ``to_asgi_response`` callable.
        request: The active request object.
        **kwargs: Additional keyword arguments forwarded to ``to_asgi_response``.

    Returns:
        The resulting ``ASGIResponse`` instance.
    """
    fn: Callable[..., Any] = cast("Any", target).to_asgi_response if isinstance(target, Response) else target
    if HAS_V3_RESPONSE:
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
    """Construct an ``ASGIResponse`` while preserving raw Latin-1 headers on Litestar 3.

    When ``encoded_headers`` is unsupported, decoded Latin-1 pairs are placed before
    caller-supplied ``headers`` in a ``list[tuple[str, str]]`` so repeated header
    names (such as ``Set-Cookie`` or ``Link``) are preserved without mutating the
    caller's mapping.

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
    if HAS_ENCODED_HEADERS:
        return ASGIResponse(
            background=background,
            body=body,
            content_length=content_length,
            cookies=cookies,
            encoded_headers=encoded_headers,
            encoding=encoding,
            headers=headers,
            is_head_response=is_head_response,
            media_type=media_type,
            status_code=status_code,
        )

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


class _TrackedOptDict(dict[str, Any]):
    """Dictionary subclass recording ancestor-layer ``opt`` keys in a slot.

    Litestar 3 removes ``ownership_layers`` and uses slotted route handlers without
    ``__weakref__``. Storing inherited key names in ``_inherited_keys`` keeps dict
    equality, iteration, and serialized keys identical to a plain ``dict`` while
    avoiding memory leaks or ``id()`` reuse bugs.
    """

    __slots__ = ("_inherited_keys",)

    def __init__(self, data: Mapping[str, Any] | None = None, inherited_keys: frozenset[str] = frozenset()) -> None:
        if data is None:
            super().__init__()
        else:
            super().__init__(data)
        self._inherited_keys: frozenset[str] = inherited_keys

    def copy(self) -> "_TrackedOptDict":
        """Return a shallow copy preserving inherited key tracking."""
        return _TrackedOptDict(self, self._inherited_keys)


def install_inherited_opt_tracking() -> None:
    """Wrap ``BaseRouteHandler.merge`` on Litestar 3 to track inherited ``opt`` keys.

    No-op when ``HAS_OWNERSHIP_LAYERS`` is true, when ``BaseRouteHandler`` has no
    ``merge`` method, or when the wrapper has already been installed.
    """
    if HAS_OWNERSHIP_LAYERS:
        return
    original_merge = getattr(BaseRouteHandler, "merge", None)
    if original_merge is None or getattr(original_merge, "_litestar_vite_opt_tracked", False):
        return

    @functools.wraps(original_merge)
    def tracked_merge(self: Any, *others: Any) -> Any:
        merged = original_merge(self, *others)
        inherited: set[str] = set()
        self_opt = getattr(self, "opt", None)
        if isinstance(self_opt, _TrackedOptDict):
            inherited.update(cast("frozenset[str]", getattr(self_opt, "_inherited_keys", _EMPTY_KEYS)))
        for other in others:
            other_opt = getattr(other, "opt", None)
            if isinstance(other_opt, _TrackedOptDict):
                inherited.update(cast("frozenset[str]", getattr(other_opt, "_inherited_keys", _EMPTY_KEYS)))
            if isinstance(other_opt, Mapping):
                inherited.update(str(key) for key in cast("Mapping[Any, Any]", other_opt))
        merged_opt = getattr(merged, "opt", None)
        if inherited and isinstance(merged_opt, Mapping):
            merged.opt = _TrackedOptDict(cast("Mapping[str, Any]", merged_opt), frozenset(inherited))
        return merged

    setattr(tracked_merge, "_litestar_vite_opt_tracked", True)
    setattr(BaseRouteHandler, "merge", tracked_merge)


def has_inherited_route_opt(handler: Any, key: str, *, app: Any = None) -> bool:
    """Return whether ``key`` was set on an ancestor layer rather than only on ``handler``.

    Args:
        handler: Route handler instance.
        key: Route ``opt`` dictionary key to inspect.
        app: Optional ``Litestar`` application instance used on Litestar 3.

    Returns:
        ``True`` if an ancestor layer (or ``app.opt`` on Litestar 3) defines ``key``.
    """
    if HAS_OWNERSHIP_LAYERS and hasattr(handler, "ownership_layers"):
        return any(key in (layer.opt or {}) for layer in handler.ownership_layers[:-1])
    handler_opt = getattr(handler, "opt", None)
    if isinstance(handler_opt, _TrackedOptDict) and key in cast(
        "frozenset[str]", getattr(handler_opt, "_inherited_keys", _EMPTY_KEYS)
    ):
        return True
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
    """Register a typed ``litestar.di.Provider`` in the outermost configured scope on Litestar 3.

    Handles ``None``, mapping (mutable or immutable), and sequence (list or tuple)
    forms of ``app_config.dependencies`` without overwriting pre-existing keys or
    providers targeting ``dep_type``. Uses ``app_config.dependency_scopes[0]`` when
    non-empty, falling back to ``"app"``.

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
    scope: Any = dependency_scopes[0] if dependency_scopes else "app"
    deps: Any = app_config.dependencies
    registered = False
    if deps is None:
        cast("Any", app_config).dependencies = {
            dep_type: provider_cls(factory, key=dep_type, scope=scope, sync_to_thread=False)
        }
        registered = True
    elif isinstance(deps, Mapping):
        deps_map = cast("Mapping[Any, Any]", deps)
        if dep_type not in deps_map and not any(getattr(val, "key", None) == dep_type for val in deps_map.values()):
            provider = provider_cls(factory, key=dep_type, scope=scope, sync_to_thread=False)
            if isinstance(deps, MutableMapping):
                cast("MutableMapping[Any, Any]", deps)[dep_type] = provider
            else:
                cast("Any", app_config).dependencies = {**deps_map, dep_type: provider}
            registered = True
    elif isinstance(deps, Sequence) and not isinstance(deps, (str, bytes)):
        deps_seq = cast("Sequence[Any]", deps)
        if not any(getattr(val, "key", None) == dep_type for val in deps_seq):
            provider = provider_cls(factory, key=dep_type, scope=scope, sync_to_thread=False)
            if isinstance(deps, list):
                cast("list[Any]", deps).append(provider)
            else:
                cast("Any", app_config).dependencies = [*deps_seq, provider]
            registered = True

    return registered


def strip_rich_markup(text: str) -> str:
    """Strip Rich inline markup tags from ``text``.

    Args:
        text: String that may contain Rich markup tags such as ``[bold]`` or ``[/]``.

    Returns:
        Plain text with Rich markup tags removed.
    """
    return _RICH_MARKUP_RE.sub("", text)


def _module_available(name: str) -> bool:
    """Return whether ``name`` can be imported without loading it."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


class _FallbackConsole:
    """Plain stdout console fallback used when ``litestar[cli]`` / ``rich`` is absent."""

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
        rendered = [strip_rich_markup(obj) if isinstance(obj, str) else str(obj) for obj in objects]
        sys.stdout.write(f"{sep.join(rendered)}{end}")

    def rule(self, title: str = "", **kwargs: Any) -> None:
        """Write a non-empty section title to stdout after stripping Rich markup.

        Args:
            title: Optional rule heading text.
            **kwargs: Extra Rich keyword arguments ignored in plain mode.
        """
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


console: Any = _LazyConsole() if _module_available("rich") else _FallbackConsole()

install_inherited_opt_tracking()
