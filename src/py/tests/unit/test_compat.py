"""Unit tests for litestar_vite._compat Litestar 2/3 compatibility seam."""

import importlib
import inspect
import sys
import warnings
from collections.abc import Callable
from types import MappingProxyType, ModuleType, SimpleNamespace
from typing import Any, Self, cast

import pytest
from litestar import Controller, Litestar, Response, Router, get, websocket
from litestar import di as litestar_di
from litestar.channels import ChannelsPlugin
from litestar.channels.backends.memory import MemoryChannelsBackend
from litestar.config.app import AppConfig
from litestar.config.csrf import CSRFConfig
from litestar.connection import Request, WebSocket
from litestar.dto import AbstractDTO
from litestar.handlers.base import BaseRouteHandler
from litestar.plugins import InitPlugin
from litestar.response.base import ASGIResponse
from litestar.routes import HTTPRoute, WebSocketRoute
from litestar.testing import RequestFactory, TestClient
from litestar.typing import FieldDefinition

from litestar_vite import _compat
from litestar_vite._compat import (
    DTO_SCHEMA_TAKES_HANDLER,
    HAS_OWNERSHIP_LAYERS,
    HAS_V3_DI,
    HAS_V3_RESPONSE,
    STATIC_ROUTER_HAS_SYMLINK_OPTION,
    RouteInventory,
    _FallbackConsole,
    _LazyConsole,
    build_middleware_constraints,
    collect_route_inventory,
    console,
    create_asgi_response,
    create_dto_openapi_schema,
    create_openapi_parameters,
    create_static_files_router_compat,
    get_csrf_token,
    get_openapi_context_types,
    get_plugin,
    get_response_type_handler,
    has_inherited_route_opt,
    is_channels_plugin_ws_handler,
    iter_router_handlers,
    iter_router_http_paths,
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
from litestar_vite._typing import module_installed

EXPECTED_EXPORTS = (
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
        assert cast("Any", resolve_to_asgi_request(app_arg, request_arg)) == "req-sentinel"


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


def test_to_asgi_response_v2_path_passes_app_none_and_merges_encoded_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def spy_to_asgi_response(*, app: Any, request: Any, **kwargs: Any) -> ASGIResponse:
        captured["app"] = app
        captured["request"] = request
        captured["kwargs"] = kwargs
        return ASGIResponse(body=b"ok", status_code=200)

    original_headers = {"X-Test": "1"}
    monkeypatch.setattr(_compat, "HAS_V3_RESPONSE", False)
    result = to_asgi_response(
        spy_to_asgi_response,
        "req",
        headers=original_headers,
        encoded_headers=[(b"x-test", b"override"), (b"x-latin", b"latin-\xe9"), (b"x-latin", b"duplicate")],
    )
    assert result.status_code == 200
    assert captured["app"] is None
    assert captured["request"] == "req"
    assert "encoded_headers" not in captured["kwargs"]
    assert original_headers == {"X-Test": "1"}
    assert captured["kwargs"] == {"headers": {"X-Test": "1", "x-latin": "latin-\xe9"}}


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


def test_create_asgi_response_merges_encoded_headers_without_warning() -> None:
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
def test_create_asgi_response_header_shapes(headers: Any, expected_other: list[tuple[str, str]]) -> None:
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
        return await original_converter(data=data, **kwargs)

    set_response_type_handler(registered, wrapped_converter)
    assert get_response_type_handler(registered) is wrapped_converter


def test_has_inherited_route_opt_live_layers_and_v3_app_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    class _DemoController(Controller):
        path = "/ctrl"

        @get("/item", opt={"handler_opt": True}, sync_to_thread=False)
        def item(self) -> str:
            return "ok"

    _DemoController.opt = {"ctrl_opt": True}

    router = Router(path="/r", opt={"router_opt": True}, route_handlers=[_DemoController])
    app = Litestar(route_handlers=[router], opt={"app_opt": True})
    with TestClient(app=app):
        handler = next(
            route.route_handlers[0]
            for route in app.routes
            if isinstance(route, HTTPRoute) and route.path == "/r/ctrl/item"
        )
        assert has_inherited_route_opt(handler, "app_opt", app=app) is True
        if HAS_OWNERSHIP_LAYERS:
            assert has_inherited_route_opt(handler, "router_opt", app=app) is True
            assert has_inherited_route_opt(handler, "ctrl_opt", app=app) is True
        assert has_inherited_route_opt(handler, "handler_opt", app=app) is False

    monkeypatch.setattr(_compat, "HAS_OWNERSHIP_LAYERS", False)
    v3_handler = SimpleNamespace(opt={"local": 1})
    v3_app = SimpleNamespace(opt={"app_only": True})
    assert has_inherited_route_opt(v3_handler, "app_only", app=v3_app) is True
    assert has_inherited_route_opt(v3_handler, "local", app=v3_app) is False
    assert has_inherited_route_opt(v3_handler, "app_only", app=None) is False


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
    assert cast("Any", result) == {"type": "object"}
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
    [
        (None, "app"),
        ((), "app"),
        (("app", "request", "handler"), "app"),
        (("process", "app", "request", "handler"), "app"),
        (("request", "handler"), "request"),
    ],
)
def test_register_typed_provider_prefers_app_scope_with_fallback(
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
        (r"\[bold]literal[/]", "[bold]literal"),
        (r"litestar-vite\[cli]", "litestar-vite[cli]"),
        (r"\\[bold]hi", r"\hi"),
        (r"\\\[bold]hi", r"\[bold]hi"),
        ("[red]a[/red] [0]", "a [0]"),
    ],
)
def test_strip_rich_markup(raw: str, expected: str) -> None:
    assert strip_rich_markup(raw) == expected


@pytest.mark.parametrize("error_type", [ImportError, ValueError])
def test_module_installed_handles_find_spec_errors(
    monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
) -> None:
    def _boom(name: str) -> Any:
        raise error_type(name)

    monkeypatch.setattr("litestar_vite._typing.find_spec", _boom)
    assert module_installed("rich") is False


def test_get_plugin_returns_instance_or_none() -> None:
    class _RegisteredPlugin(InitPlugin):
        pass

    class _SubclassPlugin(_RegisteredPlugin):
        pass

    class _MissingPlugin(InitPlugin):
        pass

    plugin = _RegisteredPlugin()
    app = Litestar(plugins=[plugin])
    assert get_plugin(app, _RegisteredPlugin) is plugin
    assert get_plugin(app, _MissingPlugin) is None
    assert get_plugin(None, _RegisteredPlugin) is None

    sub_plugin = _SubclassPlugin()
    sub_app = Litestar(plugins=[sub_plugin])
    assert get_plugin(sub_app, _RegisteredPlugin) is sub_plugin


def test_get_csrf_token_live_and_absent() -> None:
    @get("/token", sync_to_thread=False)
    def read_token(request: Request[Any, Any, Any]) -> dict[str, str]:
        return {"token": get_csrf_token(request)}

    app_with_csrf = Litestar(route_handlers=[read_token], csrf_config=CSRFConfig(secret="test-secret-value"))
    with TestClient(app=app_with_csrf) as client:
        response = client.get("/token")
        assert response.status_code == 200
        assert isinstance(response.json()["token"], str)
        assert response.json()["token"] != ""

    app_without_csrf = Litestar(route_handlers=[read_token])
    with TestClient(app=app_without_csrf) as client:
        response = client.get("/token")
        assert response.status_code == 200
        assert response.json()["token"] == ""


def test_build_middleware_constraints_when_unavailable_and_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib, "import_module", lambda _name: (_ for _ in ()).throw(ModuleNotFoundError("missing")))
    assert build_middleware_constraints(before=(object,)) is None

    class _FakeConstraints:
        def __init__(self, before: tuple[Any, ...] = ()) -> None:
            self.before = before

        def apply_before(self, target: Any) -> Self:
            return type(self)((*self.before, target))

    fake_mod = ModuleType("litestar.middleware.constraints")
    setattr(fake_mod, "MiddlewareConstraints", _FakeConstraints)
    monkeypatch.setattr(importlib, "import_module", lambda _name: fake_mod)

    target_before = object()
    built = build_middleware_constraints(before=(target_before,))
    assert built.before == (target_before,)


def test_iter_router_handlers_and_http_paths_v2_and_v3() -> None:
    class _NestedCtrl(Controller):
        path = "/ctrl"

        @get("/nested", sync_to_thread=False)
        def nested(self) -> str:
            return "ok"

    @get("/", sync_to_thread=False)
    def root() -> str:
        return "ok"

    router = Router(path="/api", route_handlers=[root, _NestedCtrl])
    handlers = list(iter_router_handlers(router))
    assert len(handlers) >= 2
    paths = list(iter_router_http_paths(router))
    assert "/api" in paths or "/api/" in paths
    assert "/api/ctrl/nested" in paths
    assert list(iter_router_http_paths(root)) == ["/"]
    assert list(iter_router_http_paths(_NestedCtrl)) == ["/ctrl/nested"]

    v3_nested = SimpleNamespace(path="/inner", route_handlers=[root])
    v3_router = SimpleNamespace(path="/v3", route_handlers=[root, _NestedCtrl, v3_nested])
    assert root in list(iter_router_handlers(v3_router))
    v3_paths = list(iter_router_http_paths(v3_router))
    assert "/v3/" in v3_paths
    assert "/v3/ctrl/nested" in v3_paths


@pytest.mark.parametrize("arbitrary", [True, False])
def test_is_channels_plugin_ws_handler_detects_channels_and_ignores_user_ws(arbitrary: bool) -> None:
    @websocket("/custom")
    async def ws_handler_func(socket: WebSocket[Any, Any, Any]) -> None:
        await socket.accept()

    plugin = ChannelsPlugin(
        backend=MemoryChannelsBackend(),
        channels=None if arbitrary else ["updates"],
        arbitrary_channels_allowed=arbitrary,
        create_ws_route_handlers=True,
        ws_handler_base_path="/ws",
    )
    app = Litestar(route_handlers=[ws_handler_func], plugins=[plugin])
    ws_routes = {route.path: route.route_handler for route in app.routes if isinstance(route, WebSocketRoute)}

    assert is_channels_plugin_ws_handler(ws_routes["/custom"], app) is False
    generated_path = "/ws/{channel_name:str}" if arbitrary else "/ws/updates"
    assert is_channels_plugin_ws_handler(ws_routes[generated_path], app) is True

    app_without_channels = Litestar(route_handlers=[ws_handler_func])
    plain_ws = next(route.route_handler for route in app_without_channels.routes if isinstance(route, WebSocketRoute))
    assert is_channels_plugin_ws_handler(plain_ws, app_without_channels) is False


def test_openapi_compat_helpers_prefer_public_exports_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    context_cls, creator_cls = get_openapi_context_types()
    assert context_cls.__name__ == "OpenAPIContext"
    assert creator_cls.__name__ == "SchemaCreator"

    public_context = type("PublicOpenAPIContext", (), {})
    public_creator = type("PublicSchemaCreator", (), {})
    sentinel_params = [object()]

    def public_create_params(ctx: Any, handler: Any, path_params: Any) -> Any:
        del ctx, handler, path_params
        return sentinel_params

    public_mod = ModuleType("litestar.openapi")
    setattr(public_mod, "OpenAPIContext", public_context)
    setattr(public_mod, "SchemaCreator", public_creator)
    setattr(public_mod, "create_parameters_for_handler", public_create_params)

    monkeypatch.setattr(importlib, "import_module", lambda name: public_mod if name == "litestar.openapi" else None)
    assert get_openapi_context_types() == (public_context, public_creator)
    assert create_openapi_parameters(None, None, ()) is sentinel_params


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
    loads = [0]

    def _load() -> Any:
        loads[0] += 1
        return fake

    lazy = _LazyConsole()
    monkeypatch.setattr(_LazyConsole, "_load_console", staticmethod(_load))

    assert loads[0] == 0
    assert lazy.is_terminal is True
    assert loads[0] == 1
    lazy.print("hello", style="bold")
    lazy.rule("Header", align="left")
    assert lazy.custom_attr == "sentinel"
    assert loads[0] == 1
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


@pytest.mark.parametrize(
    ("has_symlink_option", "input_kwargs", "expected_kwargs"),
    [
        (
            True,
            {"path": "/static", "directories": ["."]},
            {"path": "/static", "directories": ["."], "allow_symlinks_outside_directory": False},
        ),
        (
            True,
            {"path": "/static", "directories": ["."], "allow_symlinks_outside_directory": True},
            {"path": "/static", "directories": ["."], "allow_symlinks_outside_directory": True},
        ),
        (
            False,
            {"path": "/static", "directories": ["."], "allow_symlinks_outside_directory": True},
            {"path": "/static", "directories": ["."]},
        ),
        (False, {"path": "/static", "directories": ["."]}, {"path": "/static", "directories": ["."]}),
    ],
)
def test_create_static_files_router_compat(
    monkeypatch: pytest.MonkeyPatch,
    has_symlink_option: bool,
    input_kwargs: dict[str, Any],
    expected_kwargs: dict[str, Any],
) -> None:
    captured: dict[str, Any] = {}
    sentinel = object()

    def spy_factory(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(_compat, "STATIC_ROUTER_HAS_SYMLINK_OPTION", has_symlink_option)
    monkeypatch.setattr(_compat, "create_static_files_router", spy_factory)

    result = create_static_files_router_compat(**input_kwargs)
    assert result is sentinel
    assert captured == expected_kwargs
    assert isinstance(STATIC_ROUTER_HAS_SYMLINK_OPTION, bool)


def test_collect_route_inventory_v2_and_v3_shapes() -> None:
    class _BaseController(Controller):
        path = "/ctrl"

        @get("/inherited", sync_to_thread=False)
        def inherited(self) -> str:
            return "base"

        @get("/items", sync_to_thread=False)
        def items(self) -> str:
            return "base"

    class _ChildController(_BaseController):
        @get("/items", sync_to_thread=False)
        def items(self) -> str:
            return "child"

        @websocket("/stream")
        async def stream(self, socket: WebSocket[Any, Any, Any]) -> None:
            await socket.accept()

    @get("/health", sync_to_thread=False)
    def health() -> str:
        return "ok"

    @get("/{slug:str}", sync_to_thread=False)
    def catch_slug(slug: str) -> str:
        return slug

    @websocket("/ws/live")
    async def live_ws(socket: WebSocket[Any, Any, Any]) -> None:
        await socket.accept()

    v2_router = Router(path="/api", route_handlers=[health, _ChildController])
    v2_inventory = collect_route_inventory([v2_router, catch_slug, live_ws])
    assert isinstance(v2_inventory, RouteInventory)
    assert v2_inventory.has_http_path("/api/health") is True
    assert v2_inventory.has_http_path("/api/health/", methods=["get"]) is True
    assert v2_inventory.has_http_path("/api/health", methods=["DELETE"]) is False
    assert v2_inventory.has_http_path("/api/ctrl/inherited") is True
    assert v2_inventory.has_http_path("/api/ctrl/items") is True
    assert v2_inventory.has_http_path("/missing") is False
    assert v2_inventory.has_websocket_path("/api/ctrl/stream") is True
    assert v2_inventory.has_websocket_path("/ws/live/") is True
    assert v2_inventory.has_websocket_path("/ws/other") is False
    assert v2_inventory.has_path_param_at_prefix("/") is True
    assert v2_inventory.has_path_param_at_prefix("/api") is False

    @get("/v1/users/{user_id:int}", sync_to_thread=False)
    def full_path_handler(user_id: int) -> str:
        return str(user_id)

    @get("/relative", sync_to_thread=False)
    def relative_handler() -> str:
        return "rel"

    @websocket("/v1/ws/{room:str}")
    async def full_ws(socket: WebSocket[Any, Any, Any], room: str) -> None:
        await socket.accept()

    v3_inner = SimpleNamespace(path="/v1", route_handlers=[full_path_handler, relative_handler, full_ws])
    v3_outer = SimpleNamespace(path="/v1", route_handlers=[v3_inner])
    v3_inventory = collect_route_inventory([v3_outer])
    assert v3_inventory.has_http_path("/v1/users/{user_id:int}", methods=["GET"]) is True
    assert v3_inventory.has_http_path("/v1/relative", methods=["GET"]) is True
    assert v3_inventory.has_websocket_path("/v1/ws/{room:str}") is True
    assert v3_inventory.has_path_param_at_prefix("/v1/users") is True
    assert v3_inventory.has_path_param_at_prefix("/v1/ws") is True
    assert v3_inventory.has_path_param_at_prefix("/v1") is False
    assert v3_inventory.has_path_param_at_prefix("/") is False


@pytest.mark.parametrize(
    ("http_paths", "ws_paths", "prefix", "expected"),
    [
        (["/{slug:str}"], [], "/", True),
        (["/{path:path}"], [], "/", True),
        ([], ["/{channel:str}"], "/", True),
        (["/users/{id:int}"], [], "/", False),
        (["/users/{id:int}"], [], "/users", True),
        (["/users/profile/{id:int}"], [], "/users", False),
        (["/users2/{id:int}"], [], "/users", False),
        (["/{}"], [], "/", False),
    ],
)
def test_route_inventory_has_path_param_at_prefix(
    http_paths: list[str], ws_paths: list[str], prefix: str, expected: bool
) -> None:
    inventory = RouteInventory(
        http_methods_by_path={path: {"GET"} for path in http_paths}, websocket_paths=set(ws_paths)
    )
    assert inventory.has_path_param_at_prefix(prefix) is expected
