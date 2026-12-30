"""Unit tests for litestar_vite._compat Litestar 2/3 compatibility seam."""

import importlib.util
import inspect
import sys
import warnings
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType, ModuleType, SimpleNamespace
from typing import Any, cast

import pytest
from litestar import Controller, Litestar, Response, Router, get
from litestar import di as litestar_di
from litestar.config.app import AppConfig
from litestar.dto import AbstractDTO
from litestar.handlers.base import BaseRouteHandler
from litestar.response.base import ASGIResponse
from litestar.routes import HTTPRoute
from litestar.testing import RequestFactory, TestClient
from litestar.typing import FieldDefinition

from litestar_vite import _compat
from litestar_vite._compat import (
    DTO_SCHEMA_TAKES_HANDLER,
    HAS_ENCODED_HEADERS,
    HAS_OWNERSHIP_LAYERS,
    HAS_V3_DI,
    HAS_V3_RESPONSE,
    _FallbackConsole,
    _LazyConsole,
    _TrackedOptDict,
    console,
    create_asgi_response,
    create_dto_openapi_schema,
    get_response_type_handler,
    has_inherited_route_opt,
    install_inherited_opt_tracking,
    register_typed_provider,
    resolve_include_in_schema,
    resolve_return_dto,
    resolve_to_asgi_request,
    resolve_type_encoders,
    set_handler_fn,
    set_response_type_handler,
    strip_rich_markup,
    to_asgi_response,
)

EXPECTED_EXPORTS = (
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


class _DummyDep:
    __slots__ = ()


class _FakeProvider:
    __slots__ = ("factory", "key", "kind", "scope", "sync_to_thread")

    def __init__(
        self,
        factory: Callable[[], Any],
        *,
        key: Any = None,
        kind: str | None = None,
        scope: str = "app",
        sync_to_thread: bool = False,
    ) -> None:
        self.factory = factory
        self.key = key
        self.kind = kind
        self.scope = scope
        self.sync_to_thread = sync_to_thread


def test_compat_exports_all_required_symbols() -> None:
    assert set(EXPECTED_EXPORTS).issubset(set(_compat.__all__))
    for name in EXPECTED_EXPORTS:
        assert hasattr(_compat, name)


def test_feature_flags_match_live_litestar_signatures() -> None:
    assert HAS_V3_DI is hasattr(litestar_di, "Provider")
    assert HAS_V3_RESPONSE is ("app" not in inspect.signature(Response.to_asgi_response).parameters)
    assert HAS_ENCODED_HEADERS is ("encoded_headers" in inspect.signature(ASGIResponse.__init__).parameters)
    assert DTO_SCHEMA_TAKES_HANDLER is (
        "route_handler" in inspect.signature(AbstractDTO.create_openapi_schema).parameters
    )
    assert HAS_OWNERSHIP_LAYERS is hasattr(BaseRouteHandler, "ownership_layers")


@pytest.mark.parametrize(
    ("app_arg", "request_arg", "expect_error"),
    [
        ("app-sentinel", "req-sentinel", False),
        (None, "req-sentinel", False),
        ("req-sentinel", None, False),
        (None, None, True),
    ],
)
def test_resolve_to_asgi_request_matrix(app_arg: Any, request_arg: Any, expect_error: bool) -> None:
    if expect_error:
        with pytest.raises(TypeError, match="to_asgi_response requires a request argument"):
            resolve_to_asgi_request(app_arg, request_arg)
    else:
        assert resolve_to_asgi_request(app_arg, request_arg) == "req-sentinel"


def test_to_asgi_response_live_no_deprecation_warning() -> None:
    request = RequestFactory().get("/")
    response = Response(content={"ok": True}, status_code=201)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        asgi_response = to_asgi_response(response, request)
    deprecation_warnings = [item for item in caught if issubclass(item.category, DeprecationWarning)]
    assert deprecation_warnings == []
    assert asgi_response.status_code == 201
    assert asgi_response.body == b'{"ok":true}'


def test_to_asgi_response_v2_path_passes_app_none(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def spy_to_asgi_response(*, app: Any, request: Any, **kwargs: Any) -> ASGIResponse:
        captured["app"] = app
        captured["request"] = request
        captured["kwargs"] = kwargs
        return ASGIResponse(body=b"ok", status_code=200)

    monkeypatch.setattr(_compat, "HAS_V3_RESPONSE", False)
    result = to_asgi_response(spy_to_asgi_response, "req", headers={"x-test": "1"})
    assert result.status_code == 200
    assert captured["app"] is None
    assert captured["request"] == "req"
    assert captured["kwargs"] == {"headers": {"x-test": "1"}}


def test_to_asgi_response_v3_path_strips_app_and_merges_encoded_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def spy_to_asgi_response(*, request: Any, **kwargs: Any) -> ASGIResponse:
        captured["request"] = request
        captured["kwargs"] = kwargs
        return ASGIResponse(body=b"ok", status_code=200)

    original_headers = {"X-Keep": "caller"}
    monkeypatch.setattr(_compat, "HAS_V3_RESPONSE", True)
    result = to_asgi_response(
        spy_to_asgi_response,
        "req",
        headers=original_headers,
        encoded_headers=[(b"x-keep", b"encoded-override"), (b"x-latin", b"latin-\xe9"), (b"x-latin", b"duplicate")],
    )
    assert result.status_code == 200
    assert "app" not in captured["kwargs"]
    assert "encoded_headers" not in captured["kwargs"]
    assert original_headers == {"X-Keep": "caller"}
    assert captured["kwargs"]["headers"] == {"X-Keep": "caller", "x-latin": "latin-\xe9"}


def test_to_asgi_response_v3_path_empty_encoded_headers_keeps_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def spy_to_asgi_response(*, request: Any, **kwargs: Any) -> ASGIResponse:
        captured["kwargs"] = kwargs
        return ASGIResponse(body=b"ok", status_code=200)

    original_headers = {"X-Keep": "1"}
    monkeypatch.setattr(_compat, "HAS_V3_RESPONSE", True)
    to_asgi_response(spy_to_asgi_response, "req", headers=original_headers, encoded_headers=[])
    assert "encoded_headers" not in captured["kwargs"]
    assert captured["kwargs"]["headers"] is original_headers


@pytest.mark.parametrize("has_encoded", [True, False])
def test_create_asgi_response_live_and_without_encoded_headers(
    monkeypatch: pytest.MonkeyPatch, has_encoded: bool
) -> None:
    real_has_encoded = _compat.HAS_ENCODED_HEADERS
    real_asgi_response = ASGIResponse
    if has_encoded and not real_has_encoded:

        def v2_compat_asgi_response(*args: Any, encoded_headers: Any = None, **kwargs: Any) -> ASGIResponse:
            merged: list[tuple[str, str]] = []
            existing = kwargs.pop("headers", None)
            if isinstance(existing, Mapping):
                merged.extend((str(k), str(v)) for k, v in existing.items())
            elif existing is not None:
                merged.extend((str(k), str(v)) for k, v in existing)
            if encoded_headers:
                merged.extend((k.decode("latin-1"), v.decode("latin-1")) for k, v in encoded_headers)
            return real_asgi_response(*args, headers=merged, **kwargs)

        monkeypatch.setattr(_compat, "ASGIResponse", v2_compat_asgi_response)
    monkeypatch.setattr(_compat, "HAS_ENCODED_HEADERS", has_encoded)
    caller_headers = {"x-other": "2"}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        response = create_asgi_response(
            body=b"hello",
            headers=caller_headers,
            encoded_headers=[(b"link", b"</a.css>; rel=preload"), (b"link", b"</b.css>; rel=preload")],
            media_type="text/plain",
            status_code=200,
        )
    if not has_encoded:
        deprecation_warnings = [item for item in caught if issubclass(item.category, DeprecationWarning)]
        assert deprecation_warnings == []
    assert caller_headers == {"x-other": "2"}
    assert response.headers.getall("link") == ["</a.css>; rel=preload", "</b.css>; rel=preload"]
    assert response.headers.get("x-other") == "2"


@pytest.mark.parametrize(
    ("headers", "expected_other"),
    [
        (None, []),
        (MappingProxyType({"x-proxy": "val"}), [("x-proxy", "val")]),
        ([("x-dup", "1"), ("x-dup", "2")], [("x-dup", "1"), ("x-dup", "2")]),
    ],
)
def test_create_asgi_response_v3_header_shapes(
    monkeypatch: pytest.MonkeyPatch, headers: Any, expected_other: list[tuple[str, str]]
) -> None:
    monkeypatch.setattr(_compat, "HAS_ENCODED_HEADERS", False)
    response = create_asgi_response(
        body=b"ok", headers=headers, encoded_headers=[(b"x-enc", b"latin-\xe9")], status_code=200
    )
    assert response.headers.get("x-enc") == "latin-\xe9"
    for name, value in expected_other:
        assert value in response.headers.getall(name)


def test_handler_fn_and_response_type_converter_helpers_v2_and_v3() -> None:
    def initial_fn() -> str:
        return "initial"

    def replacement_fn() -> str:
        return "replacement"

    async def initial_converter(data: Any) -> Any:
        return data

    async def replacement_converter(data: Any) -> Any:
        return data

    v2_stub = SimpleNamespace(_fn=initial_fn, _response_handler_mapping={"response_type_handler": initial_converter})
    v2_stub.get_response_handler = lambda *, is_response_type_data: v2_stub._response_handler_mapping[
        "response_type_handler"
    ]
    set_handler_fn(v2_stub, replacement_fn)
    assert v2_stub._fn is replacement_fn
    assert get_response_type_handler(v2_stub) is initial_converter
    set_response_type_handler(v2_stub, replacement_converter)
    assert v2_stub._response_handler_mapping["response_type_handler"] is replacement_converter

    v3_stub = SimpleNamespace(fn=initial_fn, _response_type_handler=initial_converter)
    set_handler_fn(v3_stub, replacement_fn)
    assert v3_stub.fn is replacement_fn
    assert get_response_type_handler(v3_stub) is initial_converter
    set_response_type_handler(v3_stub, replacement_converter)
    assert v3_stub._response_type_handler is replacement_converter


def test_handler_fn_and_converter_helpers_on_live_handler() -> None:
    @get("/sample", sync_to_thread=False)
    def sample() -> str:
        return "ok"

    app = Litestar(route_handlers=[sample])
    registered = next(
        handler
        for route in app.routes
        for handler in getattr(route, "route_handlers", ())
        if getattr(handler, "handler_name", None) == "sample"
    )
    original_converter = get_response_type_handler(registered)
    assert callable(original_converter)

    async def wrapped_converter(data: Any, **kwargs: Any) -> Any:
        return await cast("Awaitable[Any]", original_converter(data=data, **kwargs))

    set_response_type_handler(registered, wrapped_converter)
    assert get_response_type_handler(registered) is wrapped_converter


def test_tracked_opt_dict_preserves_dict_semantics() -> None:
    empty = _TrackedOptDict()
    assert empty == {}
    assert empty._inherited_keys == frozenset()

    tracked = _TrackedOptDict({"a": 1}, frozenset({"inherited_flag"}))
    assert tracked == {"a": 1}
    assert dict(tracked) == {"a": 1}
    assert list(tracked.keys()) == ["a"]
    copied = tracked.copy()
    assert isinstance(copied, _TrackedOptDict)
    assert copied == {"a": 1}
    assert copied._inherited_keys == frozenset({"inherited_flag"})


def test_install_inherited_opt_tracking_noop_when_ownership_layers_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_compat, "HAS_OWNERSHIP_LAYERS", True)
    original_merge = getattr(BaseRouteHandler, "merge", None)
    install_inherited_opt_tracking()
    assert getattr(BaseRouteHandler, "merge", None) is original_merge


def test_install_inherited_opt_tracking_wraps_nested_merges_idempotently(monkeypatch: pytest.MonkeyPatch) -> None:
    class _MergeLayer:
        __slots__ = ("opt",)

        def __init__(self, opt: dict[str, Any]) -> None:
            self.opt = opt

    def fake_merge(self: Any, *others: Any) -> Any:
        combined: dict[str, Any] = {}
        for other in others:
            combined.update(other.opt)
        combined.update(self.opt)
        return _MergeLayer(combined)

    monkeypatch.setattr(_compat, "HAS_OWNERSHIP_LAYERS", False)
    monkeypatch.setattr(BaseRouteHandler, "merge", fake_merge, raising=False)

    install_inherited_opt_tracking()
    first_wrapped = getattr(BaseRouteHandler, "merge")
    assert getattr(first_wrapped, "_litestar_vite_opt_tracked", False) is True
    install_inherited_opt_tracking()
    assert getattr(BaseRouteHandler, "merge") is first_wrapped

    handler = _MergeLayer({"local": 1})
    router = _MergeLayer({"from_router": True})
    app_layer = _MergeLayer({"from_app": True})
    merged_router = first_wrapped(handler, router)
    merged_app = first_wrapped(merged_router, app_layer)

    assert isinstance(merged_app.opt, _TrackedOptDict)
    assert merged_app.opt == {"from_app": True, "from_router": True, "local": 1}
    assert dict(merged_app.opt) == {"from_app": True, "from_router": True, "local": 1}
    assert has_inherited_route_opt(merged_app, "from_router") is True
    assert has_inherited_route_opt(merged_app, "from_app") is True
    assert has_inherited_route_opt(merged_app, "local") is False


def test_has_inherited_route_opt_live_layers_and_v3_app_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    class _DemoController(Controller):
        path = "/ctrl"
        opt = {"ctrl_opt": True}

        @get("/item", opt={"handler_opt": True}, sync_to_thread=False)
        def item(self) -> str:
            return "ok"

    router = Router(path="/r", opt={"router_opt": True}, route_handlers=[_DemoController])
    app = Litestar(route_handlers=[router], opt={"app_opt": True})
    with TestClient(app=app):
        handler = next(
            route.route_handlers[0]
            for route in app.routes
            if isinstance(route, HTTPRoute) and route.path == "/r/ctrl/item"
        )
        assert has_inherited_route_opt(handler, "app_opt") is True
        assert has_inherited_route_opt(handler, "router_opt") is True
        assert has_inherited_route_opt(handler, "ctrl_opt") is True
        assert has_inherited_route_opt(handler, "handler_opt") is False

    monkeypatch.setattr(_compat, "HAS_OWNERSHIP_LAYERS", False)
    v3_handler = SimpleNamespace(opt=_TrackedOptDict({"local": 1, "ancestor": 2}, frozenset({"ancestor"})))
    v3_app = SimpleNamespace(opt={"app_only": True})
    assert has_inherited_route_opt(v3_handler, "ancestor", app=v3_app) is True
    assert has_inherited_route_opt(v3_handler, "app_only", app=v3_app) is True
    assert has_inherited_route_opt(v3_handler, "local", app=v3_app) is False


def test_resolve_helpers_live_and_v3_direct_attributes(monkeypatch: pytest.MonkeyPatch) -> None:
    @get("/typed", include_in_schema=False, sync_to_thread=False)
    def typed() -> str:
        return "ok"

    app = Litestar(route_handlers=[typed])
    registered_handler = next(
        route.route_handlers[0] for route in app.routes if isinstance(route, HTTPRoute) and route.path == "/typed"
    )
    expected_encoders = (
        registered_handler.resolve_type_encoders()
        if HAS_OWNERSHIP_LAYERS
        else dict(getattr(registered_handler, "type_encoders", None) or {})
    )
    assert resolve_type_encoders(registered_handler) == expected_encoders
    assert resolve_return_dto(registered_handler) is None
    assert resolve_include_in_schema(registered_handler) is False

    monkeypatch.setattr(_compat, "HAS_OWNERSHIP_LAYERS", False)
    sentinel_dto = object()

    def encoder_fn(value: Any) -> str:
        return str(value)

    v3_stub = SimpleNamespace(type_encoders={_DummyDep: encoder_fn}, return_dto=sentinel_dto, include_in_schema=None)
    assert resolve_type_encoders(v3_stub) == {_DummyDep: encoder_fn}
    assert resolve_return_dto(v3_stub) is sentinel_dto
    assert resolve_include_in_schema(v3_stub) is True

    v3_hidden = SimpleNamespace(type_encoders=None, return_dto=None, include_in_schema=False)
    assert resolve_type_encoders(v3_hidden) == {}
    assert resolve_return_dto(v3_hidden) is None
    assert resolve_include_in_schema(v3_hidden) is False

    fallback_stub = SimpleNamespace(
        resolve_type_encoders=lambda: {_DummyDep: encoder_fn},
        resolve_return_dto=lambda: sentinel_dto,
        resolve_include_in_schema=lambda: False,
    )
    assert resolve_type_encoders(fallback_stub) == {_DummyDep: encoder_fn}
    assert resolve_return_dto(fallback_stub) is sentinel_dto
    assert resolve_include_in_schema(fallback_stub) is False


@pytest.mark.parametrize("takes_handler", [True, False])
def test_create_dto_openapi_schema_dual_dispatch(monkeypatch: pytest.MonkeyPatch, takes_handler: bool) -> None:
    captured: dict[str, Any] = {}

    class _SpyDTO:
        @classmethod
        def create_openapi_schema(cls, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {"type": "object"}

    handler = cast("BaseRouteHandler", SimpleNamespace(handler_id="pkg.handler"))
    field_def = FieldDefinition.from_annotation(dict[str, str])
    schema_creator = cast("Any", SimpleNamespace())

    monkeypatch.setattr(_compat, "DTO_SCHEMA_TAKES_HANDLER", takes_handler)
    result = create_dto_openapi_schema(
        cast("type[AbstractDTO[Any]]", _SpyDTO),
        field_definition=field_def,
        route_handler=handler,
        schema_creator=schema_creator,
    )
    assert result == {"type": "object"}
    assert captured["field_definition"] is field_def
    assert captured["schema_creator"] is schema_creator
    if takes_handler:
        assert captured["route_handler"] is handler
        assert "handler_id" not in captured
    else:
        assert captured["handler_id"] == "pkg.handler"
        assert "route_handler" not in captured


def test_register_typed_provider_noop_on_v2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_compat, "HAS_V3_DI", False)
    app_config = AppConfig(dependencies={})
    assert register_typed_provider(app_config, _DummyDep, _DummyDep) is False
    assert app_config.dependencies == {}


def test_register_typed_provider_missing_provider_class_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_compat, "HAS_V3_DI", True)
    monkeypatch.delattr(litestar_di, "Provider", raising=False)
    app_config = AppConfig(dependencies={})
    assert register_typed_provider(app_config, _DummyDep, _DummyDep) is False


@pytest.mark.parametrize(
    ("initial_deps", "expected_container"),
    [(None, dict), ({}, dict), (MappingProxyType({}), dict), ([], list), ((), list)],
)
def test_register_typed_provider_v3_containers(
    monkeypatch: pytest.MonkeyPatch, initial_deps: Any, expected_container: type[Any]
) -> None:
    called = False

    def factory() -> _DummyDep:
        nonlocal called
        called = True
        return _DummyDep()

    monkeypatch.setattr(_compat, "HAS_V3_DI", True)
    monkeypatch.setattr(litestar_di, "Provider", _FakeProvider, raising=False)
    app_config = SimpleNamespace(dependencies=initial_deps)
    registered = register_typed_provider(cast("AppConfig", app_config), _DummyDep, factory)

    assert registered is True
    assert called is False
    assert isinstance(app_config.dependencies, expected_container)
    provider = app_config.dependencies[_DummyDep] if expected_container is dict else app_config.dependencies[0]
    assert isinstance(provider, _FakeProvider)
    assert provider.key is _DummyDep
    assert provider.scope == "app"
    assert provider.sync_to_thread is False


@pytest.mark.parametrize(
    ("dependency_scopes", "expected_scope"),
    [(None, "app"), ((), "app"), (("app", "request", "handler"), "app"), (("request", "handler"), "request")],
)
def test_register_typed_provider_uses_outermost_scope(
    monkeypatch: pytest.MonkeyPatch, dependency_scopes: tuple[str, ...] | None, expected_scope: str
) -> None:
    monkeypatch.setattr(_compat, "HAS_V3_DI", True)
    monkeypatch.setattr(litestar_di, "Provider", _FakeProvider, raising=False)
    app_config = SimpleNamespace(dependencies={}, dependency_scopes=dependency_scopes)

    assert register_typed_provider(cast("AppConfig", app_config), _DummyDep, _DummyDep) is True
    provider = app_config.dependencies[_DummyDep]
    assert provider.scope == expected_scope


def test_register_typed_provider_skips_existing_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    existing_provider = _FakeProvider(_DummyDep, key=_DummyDep, kind="type")
    monkeypatch.setattr(_compat, "HAS_V3_DI", True)
    monkeypatch.setattr(litestar_di, "Provider", _FakeProvider, raising=False)

    by_key = SimpleNamespace(dependencies={_DummyDep: existing_provider})
    assert register_typed_provider(cast("AppConfig", by_key), _DummyDep, _DummyDep) is False
    assert by_key.dependencies[_DummyDep] is existing_provider

    by_value = SimpleNamespace(dependencies={"custom": existing_provider})
    assert register_typed_provider(cast("AppConfig", by_value), _DummyDep, _DummyDep) is False
    assert by_value.dependencies == {"custom": existing_provider}

    by_list = SimpleNamespace(dependencies=[existing_provider])
    assert register_typed_provider(cast("AppConfig", by_list), _DummyDep, _DummyDep) is False
    assert by_list.dependencies == [existing_provider]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("[bold cyan]Hello[/]", "Hello"),
        ("[#ff0000]Red[/#ff0000] [dim]note[/]", "Red note"),
        ("plain text 123", "plain text 123"),
        ("[/]", ""),
    ],
)
def test_strip_rich_markup(raw: str, expected: str) -> None:
    assert strip_rich_markup(raw) == expected


@pytest.mark.parametrize("error_type", [ImportError, ValueError])
def test_module_available_handles_find_spec_errors(
    monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
) -> None:
    def _boom(name: str) -> Any:
        raise error_type(name)

    monkeypatch.setattr(importlib.util, "find_spec", _boom)
    assert _compat._module_available("rich") is False


def test_fallback_console_strips_markup_and_ignores_kwargs(capsys: pytest.CaptureFixture[str]) -> None:
    fallback = _FallbackConsole()
    assert fallback.is_terminal is False
    fallback.print("[yellow]warn[/]", soft_wrap=True, style="bold")
    fallback.print("[bold red]Err[/bold red]", 42, sep=": ", end="!")
    fallback.rule("Init [blue]Vite[/]")
    fallback.rule("")
    fallback.rule("[/]")
    captured = capsys.readouterr()
    assert captured.out == "warn\nErr: 42!Init Vite\n"
    assert callable(console.print)
    assert callable(console.rule)
    assert isinstance(console.is_terminal, bool)


def test_lazy_console_defers_resolution_and_forwards_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, Any]] = []

    class _FakeConsole:
        is_terminal = True
        custom_attr = "sentinel"

        def print(self, *objects: Any, **kwargs: Any) -> None:
            calls.append(("print", (objects, kwargs)))

        def rule(self, title: str = "", **kwargs: Any) -> None:
            calls.append(("rule", (title, kwargs)))

    fake = _FakeConsole()
    loads = 0

    def _load() -> Any:
        nonlocal loads
        loads += 1
        return fake

    lazy = _LazyConsole()
    monkeypatch.setattr(_LazyConsole, "_load_console", staticmethod(_load))

    assert loads == 0
    assert lazy.is_terminal is True
    assert loads == 1
    lazy.print("hello", style="bold")
    lazy.rule("Header", align="left")
    assert lazy.custom_attr == "sentinel"
    assert loads == 1
    assert calls == [("print", (("hello",), {"style": "bold"})), ("rule", ("Header", {"align": "left"}))]


def test_lazy_console_prefers_public_litestar_cli_console(monkeypatch: pytest.MonkeyPatch) -> None:
    public_sentinel = object()
    private_sentinel = object()
    public_mod = ModuleType("litestar.cli")
    setattr(public_mod, "console", public_sentinel)
    private_mod = ModuleType("litestar.cli._utils")
    setattr(private_mod, "console", private_sentinel)

    monkeypatch.setitem(sys.modules, "litestar.cli", public_mod)
    monkeypatch.setitem(sys.modules, "litestar.cli._utils", private_mod)
    assert _LazyConsole._load_console() is public_sentinel

    delattr(public_mod, "console")
    assert _LazyConsole._load_console() is private_sentinel


def test_lazy_console_falls_back_to_fallback_console_when_rich_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "litestar.cli", None)
    monkeypatch.setitem(sys.modules, "litestar.cli._utils", None)
    monkeypatch.setitem(sys.modules, "rich", None)

    resolved = _LazyConsole._load_console()
    assert isinstance(resolved, _FallbackConsole)
