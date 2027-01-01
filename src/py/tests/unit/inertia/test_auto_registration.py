"""Regression tests for InertiaPlugin auto-registration via VitePlugin.

These tests guard against the 0.22.2 regression in which
``VitePlugin._configure_inertia`` constructed an ``InertiaPlugin`` and
appended it to ``app_config.plugins``, then relied on Litestar's plugin
iterator to call its ``on_app_init`` later. That hand-off silently broke
when other plugins rebound ``app_config.plugins`` to a fresh list, leaving
the iterator stuck on the original list and the InertiaPlugin un-initialized.

The fix is two-part:

1. ``VitePlugin._configure_inertia`` invokes ``inertia_plugin.on_app_init``
   eagerly instead of waiting for Litestar's iterator.
2. ``InertiaPlugin.on_app_init`` is idempotent so the eager call plus a
   subsequent iterator-driven call is safe (no double middleware/lifespan).
"""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from litestar import Request, Response, get, post
from litestar import di as litestar_di
from litestar.config.app import AppConfig
from litestar.exceptions import HTTPException, ValidationException
from litestar.middleware.session.server_side import ServerSideSessionConfig
from litestar.plugins import InitPlugin
from litestar.stores.memory import MemoryStore
from litestar.template.config import TemplateConfig
from litestar.testing import create_test_client  # pyright: ignore[reportUnknownVariableType]

from litestar_vite import _compat
from litestar_vite._compat import HAS_V3_DI
from litestar_vite.config import InertiaConfig, PathConfig, RuntimeConfig, ViteConfig
from litestar_vite.inertia import InertiaHeaders, InertiaPlugin
from litestar_vite.inertia.middleware import InertiaMiddleware
from litestar_vite.inertia.plugin import _wrap_app_handlers
from litestar_vite.inertia.response import InertiaResponse
from litestar_vite.plugin import VitePlugin


@pytest.fixture
def inertia_vite_config(test_app_path: Path) -> ViteConfig:
    """ViteConfig with inertia configured -- exercises ``_configure_inertia``."""
    return ViteConfig(
        mode="template",
        paths=PathConfig(bundle_dir=test_app_path / "public", resource_dir=test_app_path / "resources"),
        runtime=RuntimeConfig(dev_mode=True),
        inertia=InertiaConfig(root_template="index.html.j2"),
    )


@pytest.fixture
def template_config_inertia(test_app_path: Path) -> TemplateConfig[Any]:
    """Template config that points at the Inertia test templates folder."""
    from litestar.plugins.jinja import JinjaTemplateEngine

    return TemplateConfig(engine=JinjaTemplateEngine(directory=Path(__file__).parent / "templates"))


def _handler_kwargs(template_config: TemplateConfig[Any]) -> dict[str, Any]:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    return {
        "route_handlers": [handler],
        "template_config": template_config,
        "middleware": [ServerSideSessionConfig().middleware],
        "stores": {"sessions": MemoryStore()},
    }


def test_inertia_plugin_registered_via_vite_config(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """``app.plugins.get(InertiaPlugin)`` must work when configured via ViteConfig.inertia."""
    with create_test_client(
        plugins=[VitePlugin(config=inertia_vite_config)], **_handler_kwargs(template_config_inertia)
    ) as client:
        plugin = client.app.plugins.get(InertiaPlugin)
        assert isinstance(plugin, InertiaPlugin)


def test_inertia_envelope_returned_when_auto_registered(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """A request with X-Inertia must return an Inertia-shaped JSON body.

    This is the smoking-gun symptom from the bug report: when the iterator
    hand-off broke, InertiaResponse was never installed and JSON requests
    returned the raw handler dict instead of the Inertia envelope.
    """
    with create_test_client(
        plugins=[VitePlugin(config=inertia_vite_config)], **_handler_kwargs(template_config_inertia)
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Envelope keys -- if InertiaPlugin.on_app_init never ran, response_class
        # is still the default Response and these keys would be absent.
        assert data["component"] == "Home"
        assert data["url"] == "/"
        assert "version" in data
        assert data["props"]["thing"] == "value"


def test_inertia_envelope_returned_without_session_middleware(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """Core Inertia wiring should omit unavailable configured session props."""
    assert isinstance(inertia_vite_config.inertia, InertiaConfig)
    inertia_vite_config.inertia.extra_session_page_props = {"locale"}

    @get("/", component="Home")
    async def handler() -> dict[str, str]:
        return {"thing": "value"}

    with create_test_client(
        plugins=[VitePlugin(config=inertia_vite_config)],
        route_handlers=[handler],
        template_config=template_config_inertia,
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})

    data = response.json()
    assert data["component"] == "Home"
    assert data["props"]["thing"] == "value"
    assert "locale" not in data["props"]
    assert data["flash"] == {}


def test_inertia_envelope_uses_custom_component_opt_keys(
    test_app_path: Path, template_config_inertia: TemplateConfig[Any]
) -> None:
    config = ViteConfig(
        mode="template",
        paths=PathConfig(bundle_dir=test_app_path / "public", resource_dir=test_app_path / "resources"),
        runtime=RuntimeConfig(dev_mode=True),
        inertia=InertiaConfig(root_template="index.html.j2", component_opt_keys=("view", "component", "page")),
    )

    @get("/", opt={"view": "Dashboard"})
    async def handler() -> dict[str, str]:
        return {"thing": "value"}

    with create_test_client(
        plugins=[VitePlugin(config=config)],
        route_handlers=[handler],
        template_config=template_config_inertia,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()

        assert data["component"] == "Dashboard"
        assert data["props"]["thing"] == "value"


def test_inertia_html_shell_uses_template_render(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """A non-Inertia GET must render through the Jinja template shell.

    Pre-fix, with InertiaPlugin un-initialized, the response would NOT go
    through InertiaResponse and the shell would not be rendered -- instead
    the raw handler dict would be JSON-serialized.
    """
    with create_test_client(
        plugins=[VitePlugin(config=inertia_vite_config)], **_handler_kwargs(template_config_inertia)
    ) as client:
        response = client.get("/")
        assert response.text.startswith("<!DOCTYPE html>")
        # The shell template carries the data-page hook on the root element.
        assert 'data-page="' in response.text


def test_inertia_middleware_installed_only_once(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """Eager + iterator double-call must not stack InertiaMiddleware twice.

    InertiaPlugin.on_app_init is idempotent; this test guards that property.
    """
    with create_test_client(
        plugins=[VitePlugin(config=inertia_vite_config)], **_handler_kwargs(template_config_inertia)
    ) as client:
        count = sum(1 for mw in client.app.middleware if isinstance(mw, InertiaMiddleware))
        assert count == 1, f"InertiaMiddleware registered {count} times, expected 1"


def test_wrap_app_handlers_skips_non_inertia_handlers() -> None:
    @get("/api")
    async def api_handler() -> dict[str, bool]:
        return {"ok": True}

    @get("/page", component="Home")
    async def page_handler() -> dict[str, str]:
        return {"thing": "value"}

    with create_test_client(route_handlers=[api_handler, page_handler]) as client:
        _wrap_app_handlers(client.app)

        handlers = {
            path: handler
            for route in client.app.routes
            for handler in getattr(route, "route_handlers", ())
            if "GET" in getattr(handler, "http_methods", ())
            for path in getattr(handler, "paths", ())
        }

        assert getattr(handlers["/api"].fn, "_inertia_wrapped", False) is False
        assert getattr(handlers["/page"].fn, "_inertia_wrapped", False) is True


def test_wrap_app_handlers_honors_custom_component_opt_keys() -> None:
    @get("/page", opt={"view": "Dashboard"})
    async def page_handler() -> dict[str, str]:
        return {"thing": "value"}

    with create_test_client(route_handlers=[page_handler]) as client:
        _wrap_app_handlers(client.app, component_opt_keys=("view", "component", "page"))

        handlers = {
            path: handler
            for route in client.app.routes
            for handler in getattr(route, "route_handlers", ())
            if "GET" in getattr(handler, "http_methods", ())
            for path in getattr(handler, "paths", ())
        }

        assert getattr(handlers["/page"].fn, "_inertia_wrapped", False) is True


class _ReboundPlugin(InitPlugin):
    """Test double for plugins (e.g. older SQLSpecPlugin) that rebind plugins.

    This reproduces the exact failure mode from the bug report: a plugin that
    runs before VitePlugin and rebinds ``app_config.plugins`` to a fresh list.
    Litestar's plugin iterator captures the original list reference, so any
    plugins VitePlugin appends to the new list are skipped by the iterator.
    """

    def on_app_init(self, app_config: AppConfig) -> AppConfig:
        app_config.plugins = list(app_config.plugins)  # rebind to fresh list
        return app_config


@pytest.mark.parametrize(
    "ordering",
    [
        pytest.param("vite_alone", id="vite-alone"),
        pytest.param("vite_then_other", id="vite-then-rebinder"),
        pytest.param("other_then_vite", id="rebinder-then-vite"),
    ],
)
def test_inertia_works_under_plugin_orderings(
    ordering: str, inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """The fix must hold regardless of ordering relative to a list-rebinding plugin.

    Pre-fix, the ``rebinder-then-vite`` ordering broke silently because the
    InertiaPlugin appended by VitePlugin landed in a list the iterator no
    longer saw.
    """
    vite_plugin = VitePlugin(config=inertia_vite_config)
    if ordering == "vite_alone":
        plugins: list[Any] = [vite_plugin]
    elif ordering == "vite_then_other":
        plugins = [vite_plugin, _ReboundPlugin()]
    else:  # other_then_vite
        plugins = [_ReboundPlugin(), vite_plugin]

    with create_test_client(plugins=plugins, **_handler_kwargs(template_config_inertia)) as client:
        # Registry lookup
        assert isinstance(client.app.plugins.get(InertiaPlugin), InertiaPlugin)
        # Inertia envelope
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        assert data["component"] == "Home"
        assert data["props"]["thing"] == "value"


def test_inertia_plugin_on_app_init_is_idempotent(inertia_vite_config: ViteConfig) -> None:
    """Calling on_app_init twice on the same instance must be a no-op the second time.

    This is the contract VitePlugin._configure_inertia relies on for safety
    when both the eager call and Litestar's iterator end up invoking it.
    """
    plugin = InertiaPlugin(config=inertia_vite_config.inertia)  # type: ignore[arg-type]

    config = AppConfig(middleware=[ServerSideSessionConfig().middleware], stores={"sessions": MemoryStore()})
    config = plugin.on_app_init(config)
    middleware_count_after_first = len(config.middleware)
    lifespan_count_after_first = len(config.lifespan)
    on_startup_count_after_first = len(config.on_startup)

    config = plugin.on_app_init(config)

    assert len(config.middleware) == middleware_count_after_first
    assert len(config.lifespan) == lifespan_count_after_first
    assert len(config.on_startup) == on_startup_count_after_first


def test_inertia_plugin_on_app_init_is_session_optional_and_idempotent(inertia_vite_config: ViteConfig) -> None:
    """Direct plugin setup should succeed without any session middleware."""
    plugin = InertiaPlugin(config=inertia_vite_config.inertia)  # type: ignore[arg-type]

    config = plugin.on_app_init(AppConfig())
    middleware_count_after_first = len(config.middleware)
    lifespan_count_after_first = len(config.lifespan)
    on_startup_count_after_first = len(config.on_startup)

    config = plugin.on_app_init(config)

    assert len(config.middleware) == middleware_count_after_first
    assert len(config.lifespan) == lifespan_count_after_first
    assert len(config.on_startup) == on_startup_count_after_first


@pytest.mark.parametrize("preconfigured_response", [False, True], ids=["default-response", "inertia-response"])
def test_extra_session_page_props_allow_sessionless_startup(preconfigured_response: bool) -> None:
    """Configured session props should not make a sessionless app fail startup."""
    plugin = InertiaPlugin(config=InertiaConfig(extra_session_page_props={"locale"}))
    app_config = AppConfig(response_class=InertiaResponse) if preconfigured_response else AppConfig()

    config = plugin.on_app_init(app_config)

    assert config.response_class is InertiaResponse


class _FakeProvider:
    """Minimal Litestar 3 ``Provider`` stub recording registration metadata."""

    def __init__(
        self, dependency: Callable[..., Any], *, key: Any = None, scope: Any = None, sync_to_thread: Any = None
    ) -> None:
        self.dependency = dependency
        self.key = key
        self.scope = scope
        self.sync_to_thread = sync_to_thread


def test_inertia_plugin_di_provider_noop_on_v2(
    inertia_vite_config: ViteConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Litestar 2 leaves app_config.dependencies unchanged for both dict and list forms."""
    monkeypatch.setattr(_compat, "HAS_V3_DI", False)
    assert isinstance(inertia_vite_config.inertia, InertiaConfig)
    plugin = InertiaPlugin(config=inertia_vite_config.inertia)
    sentinel_dep = object()

    dict_config = AppConfig(dependencies={"existing": sentinel_dep})  # type: ignore[dict-item]
    plugin.on_app_init(dict_config)
    assert dict_config.dependencies == {"existing": sentinel_dep}

    list_config = AppConfig()
    list_deps: list[Any] = [sentinel_dep]
    cast("Any", list_config).dependencies = list_deps
    plugin.on_app_init(list_config)
    assert cast("Any", list_config.dependencies) == [sentinel_dep]


@pytest.mark.parametrize(
    "registration",
    [
        pytest.param("standalone", id="standalone"),
        pytest.param("via_vite_plugin", id="via-vite-plugin"),
        pytest.param("preconfigured_response", id="preconfigured-response"),
    ],
)
def test_inertia_plugin_di_provider_registers_on_v3(
    registration: str, inertia_vite_config: ViteConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Litestar 3, InertiaPlugin registers an app-scoped InertiaConfig Provider idempotently."""
    monkeypatch.setattr(_compat, "HAS_V3_DI", True)
    monkeypatch.setattr(litestar_di, "Provider", _FakeProvider, raising=False)
    assert isinstance(inertia_vite_config.inertia, InertiaConfig)

    if registration == "via_vite_plugin":
        app_config = AppConfig()
        VitePlugin(config=inertia_vite_config).on_app_init(app_config)
    elif registration == "preconfigured_response":
        plugin = InertiaPlugin(config=inertia_vite_config.inertia)
        app_config = AppConfig(response_class=InertiaResponse)
        plugin.on_app_init(app_config)
        plugin.on_app_init(app_config)
    else:
        plugin = InertiaPlugin(config=inertia_vite_config.inertia)
        app_config = AppConfig()
        plugin.on_app_init(app_config)
        plugin.on_app_init(app_config)

    deps = cast("dict[Any, _FakeProvider]", app_config.dependencies)
    assert InertiaConfig in deps
    provider = deps[InertiaConfig]
    assert provider.key is InertiaConfig
    assert provider.scope == "app"
    assert provider.sync_to_thread is False
    assert provider.dependency.__annotations__["return"] is InertiaConfig
    assert provider.dependency() is inertia_vite_config.inertia
    assert app_config.signature_namespace["InertiaConfig"] is InertiaConfig


def test_inertia_plugin_di_provider_preserves_user_overrides(
    inertia_vite_config: ViteConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-existing InertiaConfig providers in dict or list dependencies are never overwritten."""
    monkeypatch.setattr(_compat, "HAS_V3_DI", True)
    monkeypatch.setattr(litestar_di, "Provider", _FakeProvider, raising=False)
    assert isinstance(inertia_vite_config.inertia, InertiaConfig)

    plugin = InertiaPlugin(config=inertia_vite_config.inertia)
    custom_cfg = InertiaConfig(root_template="custom.html.j2")
    custom_provider = _FakeProvider(lambda: custom_cfg, key=InertiaConfig, scope="app", sync_to_thread=False)

    dict_config = AppConfig()
    cast("Any", dict_config).dependencies = {InertiaConfig: custom_provider}
    plugin.on_app_init(dict_config)
    assert cast("dict[Any, _FakeProvider]", dict_config.dependencies)[InertiaConfig] is custom_provider

    list_config = AppConfig()
    list_deps: list[Any] = [custom_provider]
    cast("Any", list_config).dependencies = list_deps
    plugin.on_app_init(list_config)
    assert list_deps == [custom_provider]


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 typed DI")
def test_inertia_config_typed_di_resolution_on_litestar_v3(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """On Litestar 3, TypeDependency[InertiaConfig] resolves plugin singletons and honors overrides."""
    from litestar.di import Provider, TypeDependency

    assert isinstance(inertia_vite_config.inertia, InertiaConfig)

    @get("/di", sync_to_thread=False)
    def inspect_di(cfg: TypeDependency[InertiaConfig]) -> dict[str, str]:
        return {"root_template": cfg.root_template}

    with create_test_client(
        route_handlers=[inspect_di],
        plugins=[InertiaPlugin(config=inertia_vite_config.inertia)],
        template_config=template_config_inertia,
    ) as client:
        response = client.get("/di")
    assert response.status_code == 200
    assert response.json() == {"root_template": "index.html.j2"}

    with create_test_client(
        route_handlers=[inspect_di],
        plugins=[VitePlugin(config=inertia_vite_config)],
        template_config=template_config_inertia,
    ) as client:
        response = client.get("/di")
    assert response.status_code == 200
    assert response.json() == {"root_template": "index.html.j2"}

    override_cfg = InertiaConfig(root_template="override.html.j2")

    def provide_override() -> InertiaConfig:
        return override_cfg

    with create_test_client(
        route_handlers=[inspect_di],
        plugins=[InertiaPlugin(config=inertia_vite_config.inertia)],
        dependencies=cast(
            "Any", {InertiaConfig: Provider(provide_override, key=InertiaConfig, scope="app", sync_to_thread=False)}
        ),
        template_config=template_config_inertia,
    ) as client:
        response = client.get("/di")
    assert response.status_code == 200
    assert response.json() == {"root_template": "override.html.j2"}


def test_inertia_plugin_preserves_user_request_response_and_exception_handlers(inertia_vite_config: ViteConfig) -> None:
    """InertiaPlugin preserves pre-configured request_class, response_class, exception_handlers, and namespace."""

    class CustomRequest(Request[Any, Any, Any]):
        pass

    class CustomResponse(Response[Any]):
        pass

    def custom_http_handler(request: Request[Any, Any, Any], exc: HTTPException) -> Response[Any]:
        del request
        return Response(content={"custom": exc.detail}, status_code=exc.status_code)

    custom_cfg = object()
    assert isinstance(inertia_vite_config.inertia, InertiaConfig)
    plugin = InertiaPlugin(config=inertia_vite_config.inertia)
    app_config = AppConfig(
        request_class=CustomRequest,
        response_class=CustomResponse,
        exception_handlers={HTTPException: custom_http_handler},
        signature_namespace={"InertiaConfig": custom_cfg},
    )

    plugin.on_app_init(app_config)
    middleware_count = len(app_config.middleware)
    plugin.on_app_init(app_config)

    assert app_config.request_class is CustomRequest
    assert app_config.response_class is CustomResponse
    assert app_config.exception_handlers[HTTPException] is custom_http_handler
    assert Exception in app_config.exception_handlers
    assert app_config.signature_namespace["InertiaConfig"] is custom_cfg
    assert len(app_config.middleware) == middleware_count


def test_inertia_renders_with_custom_non_inertia_request_class(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """Custom non-InertiaRequest subclasses render Inertia responses without AttributeError."""

    class PlainCustomRequest(Request[Any, Any, Any]):
        pass

    @get("/", component="Home")
    async def handler(request: PlainCustomRequest) -> dict[str, Any]:
        assert isinstance(request, PlainCustomRequest)
        return {"greeting": "hello"}

    with create_test_client(
        route_handlers=[handler],
        request_class=PlainCustomRequest,
        plugins=[VitePlugin(config=inertia_vite_config)],
        template_config=template_config_inertia,
    ) as client:
        xhr = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        html_resp = client.get("/")

    assert xhr.status_code == 200
    assert xhr.json()["component"] == "Home"
    assert xhr.json()["props"]["greeting"] == "hello"
    assert html_resp.status_code == 200
    assert html_resp.text.startswith("<!DOCTYPE html>")


def test_user_supplied_inertia_middleware_still_initializes_plugin(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """Passing InertiaMiddleware() explicitly does not short-circuit InertiaPlugin.on_app_init()."""

    @get("/", component="Home")
    async def handler() -> dict[str, Any]:
        return {"greeting": "hello"}

    with create_test_client(
        route_handlers=[handler],
        middleware=[InertiaMiddleware()],
        plugins=[VitePlugin(config=inertia_vite_config)],
        template_config=template_config_inertia,
    ) as client:
        xhr = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        mw_count = sum(1 for mw in client.app.middleware if isinstance(mw, InertiaMiddleware))

    assert xhr.status_code == 200
    assert xhr.json()["component"] == "Home"
    assert xhr.json()["props"]["greeting"] == "hello"
    assert mw_count == 1


def test_custom_response_class_keeps_inertia_envelope_for_list_returns(
    inertia_vite_config: ViteConfig, template_config_inertia: TemplateConfig[Any]
) -> None:
    """Non-mapping component handler returns stay wrapped in InertiaResponse when custom response_class is kept."""

    class CustomResponse(Response[Any]):
        pass

    @get("/items", component="Items")
    async def handler() -> list[str]:
        return ["alpha", "beta"]

    with create_test_client(
        route_handlers=[handler],
        response_class=CustomResponse,
        plugins=[VitePlugin(config=inertia_vite_config)],
        template_config=template_config_inertia,
    ) as client:
        xhr = client.get("/items", headers={InertiaHeaders.ENABLED.value: "true"})

    assert xhr.status_code == 200
    assert xhr.json()["component"] == "Items"
    assert xhr.json()["props"]["content"] == ["alpha", "beta"]


def test_user_exception_handlers_take_precedence_and_precognition_wraps_validation_handler(
    test_app_path: Path, template_config_inertia: TemplateConfig[Any]
) -> None:
    """User exception handlers win at request time while Precognition wraps a user ValidationException handler."""

    def custom_http_handler(request: Request[Any, Any, Any], exc: HTTPException) -> Response[Any]:
        del request
        return Response(content={"handled_by": "custom-http", "detail": exc.detail}, status_code=exc.status_code)

    def custom_validation_handler(request: Request[Any, Any, Any], exc: ValidationException) -> Response[Any]:
        del request, exc
        return Response(content={"handled_by": "custom-validation"}, status_code=422)

    @get("/boom", component="Home")
    async def boom() -> dict[str, Any]:
        raise HTTPException(status_code=418, detail="teapot")

    @post("/validate", component="Home")
    async def validate_endpoint() -> dict[str, Any]:
        raise ValidationException(extra=[{"key": "email", "message": "Invalid email"}])

    vite_config = ViteConfig(
        paths=PathConfig(bundle_dir=test_app_path / "public", resource_dir=test_app_path / "resources"),
        runtime=RuntimeConfig(dev_mode=True),
        inertia=InertiaConfig(root_template="index.html.j2", precognition=True),
    )

    with create_test_client(
        route_handlers=[boom, validate_endpoint],
        exception_handlers={HTTPException: custom_http_handler, ValidationException: custom_validation_handler},
        plugins=[VitePlugin(config=vite_config)],
        template_config=template_config_inertia,
        raise_server_exceptions=False,
    ) as client:
        http_resp = client.get("/boom", headers={InertiaHeaders.ENABLED.value: "true"})
        normal_val_resp = client.post("/validate")
        precog_resp = client.post("/validate", headers={"Precognition": "true"})

    assert http_resp.status_code == 418
    assert http_resp.json() == {"handled_by": "custom-http", "detail": "teapot"}
    assert normal_val_resp.status_code == 422
    assert normal_val_resp.json() == {"handled_by": "custom-validation"}
    assert precog_resp.status_code == 422
    assert precog_resp.headers.get("precognition") == "true"
    assert precog_resp.json()["errors"]["email"] == ["Invalid email"]


# Quiet pyright about an unused import -- Iterator is reserved for future params.
_ = Iterator
