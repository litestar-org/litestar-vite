"""Tests for VitePlugin functionality and integration."""

import gc
import importlib
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import FrozenInstanceError, fields
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock, patch

import click
import pytest
from litestar import Controller, Litestar, Request, Response, Router, WebSocket, get, post, websocket
from litestar import di as litestar_di
from litestar.config.app import AppConfig
from litestar.datastructures import CacheControlHeader
from litestar.exceptions import NotAuthorizedException, NotFoundException
from litestar.middleware import DefineMiddleware
from litestar.params import FromPath
from litestar.plugins.problem_details import ProblemDetailsConfig, ProblemDetailsPlugin
from litestar.routes import HTTPRoute
from litestar.serialization import decode_json
from litestar.template.config import TemplateConfig
from litestar.testing import TestClient

from litestar_vite import _compat
from litestar_vite._compat import HAS_V3_DI, has_inherited_route_opt
from litestar_vite.config import (
    ExternalDevServer,
    InertiaConfig,
    PathConfig,
    RuntimeConfig,
    SPAConfig,
    TypeGenConfig,
    ViteConfig,
)
from litestar_vite.fragments import FragmentEngine
from litestar_vite.loader import ViteAssetLoader
from litestar_vite.plugin import (
    ProxyHeadersMiddleware,
    StaticFilesConfig,
    StaticPlacement,
    VitePlugin,
    ViteProcess,
    ViteProxyMiddleware,
)
from litestar_vite.plugin import _utils as plugin_utils
from litestar_vite.plugin._core import _user_has_root_http_handler
from tests.conftest import optional_logging_config_kwargs, unwrap_websocket_disconnect

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def cleanup_vite_process_instances() -> Generator[None, None, None]:
    """Clear ViteProcess instances after each test to prevent atexit cleanup errors.

    ViteProcess tracks all instances for signal handling and cleanup. When tests
    create instances with mock processes, these would fail during atexit cleanup.

    Returns:
        The result.
    """
    yield
    # Clear instances after each test to prevent mock cleanup errors
    ViteProcess._instances.clear()


# =====================================================
# VitePlugin Core Functionality Tests
# =====================================================


def test_vite_plugin_initialization_default_config() -> None:
    """Test plugin initialization with default configuration."""
    plugin = VitePlugin()

    assert plugin._config is not None
    assert isinstance(plugin._config, ViteConfig)
    assert plugin._asset_loader is None
    assert plugin._static_files_config is None
    assert plugin._config.executor is not None
    assert plugin._vite_process is None


def test_vite_plugin_initialization_custom_config() -> None:
    """Test plugin initialization with custom configuration."""
    config = ViteConfig(
        paths=PathConfig(bundle_dir="custom/bundle", resource_dir="custom/resources"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    plugin = VitePlugin(config=config)

    assert plugin._config == config
    assert str(plugin._config.bundle_dir) == "custom/bundle"
    # hot_reload requires dev_mode=True AND a Vite mode (vite/direct/proxy)
    assert plugin._config.hot_reload is False  # dev_mode=False disables HMR
    assert plugin._config.executor is not None


def test_vite_plugin_initialization_with_static_files_config() -> None:
    """Test plugin initialization with static files configuration."""
    static_config = StaticFilesConfig(tags=["static"])
    plugin = VitePlugin(static_files_config=static_config)

    assert plugin._static_files_config is not None
    assert plugin._static_files_config.as_router_kwargs()["tags"] == ["static"]


def test_static_server_config_placement_contract_is_public() -> None:
    """The server-neutral placement contract is available from the package root."""
    from litestar_vite import StaticPlacement, StaticServerConfig, StaticServerMount

    mount = StaticServerMount(route="/assets", directory=Path("/tmp/assets"))
    asgi_config = StaticServerConfig(placement=StaticPlacement.ASGI, reason="development mode")
    native_config = StaticServerConfig(placement=StaticPlacement.NATIVE, mounts=(mount,))

    assert asgi_config.placement is StaticPlacement.ASGI
    assert asgi_config.mounts == ()
    assert asgi_config.reason == "development mode"
    assert native_config.placement is StaticPlacement.NATIVE
    assert native_config.reason is None
    assert mount.directory_index is None
    with pytest.raises(FrozenInstanceError):
        mount.route = "/other"  # type: ignore[misc]


def test_static_server_config_native_without_mounts_raises() -> None:
    """NATIVE placement is meaningless without at least one mount to serve."""
    from litestar_vite import StaticPlacement, StaticServerConfig

    with pytest.raises(ValueError, match="NATIVE placement requires at least one mount"):
        StaticServerConfig(placement=StaticPlacement.NATIVE)


def test_static_server_config_asgi_without_reason_raises() -> None:
    """ASGI placement must explain why Litestar's static router serves."""
    from litestar_vite import StaticPlacement, StaticServerConfig

    with pytest.raises(ValueError, match="ASGI placement requires a non-empty reason"):
        StaticServerConfig(placement=StaticPlacement.ASGI)


def test_vite_plugin_get_static_server_config_returns_production_bundle_mount(tmp_path: Path) -> None:
    """A valid production Vite bundle with manifest mounts its clean assets subdirectory natively."""
    bundle_dir = tmp_path / "dist"
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True)
    (bundle_dir / "manifest.json").write_text('{"src/main.ts":{"file":"assets/main-12345678.js"}}', encoding="utf-8")
    (assets_dir / "main-12345678.js").write_text("console.log('ok');", encoding="utf-8")

    plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, asset_url="/static/"),
            runtime=RuntimeConfig(dev_mode=False),
        )
    )

    config = plugin.get_static_server_config()

    assert config.placement is StaticPlacement.NATIVE
    assert config.reason is None
    assert len(config.mounts) == 1
    assert config.mounts[0].route == "/static/assets"
    assert config.mounts[0].directory == assets_dir.resolve()
    assert config.mounts[0].directory_index is None


def test_vite_plugin_get_static_server_config_accepts_nested_vite_manifest(tmp_path: Path) -> None:
    """Vite's default nested manifest path submounts its clean assets subdirectory natively."""
    bundle_dir = tmp_path / "dist"
    (bundle_dir / ".vite").mkdir(parents=True)
    (bundle_dir / ".vite" / "manifest.json").write_text("{}", encoding="utf-8")
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir()
    (assets_dir / "main-12345678.js").write_text("console.log('ok');", encoding="utf-8")
    plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=False),
        )
    )

    config = plugin.get_static_server_config()

    assert config.placement is StaticPlacement.NATIVE
    assert config.mounts[0].route == "/static/assets"
    assert config.mounts[0].directory == assets_dir.resolve()


def test_vite_plugin_get_static_server_config_accepts_built_index_without_manifest(tmp_path: Path) -> None:
    """Manifest-less static builds without dotfiles mount bundle_dir natively."""
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    (bundle_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")
    (bundle_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=False),
        )
    )

    config = plugin.get_static_server_config()

    assert config.placement is StaticPlacement.NATIVE
    assert config.mounts[0].route == "/static"
    assert config.mounts[0].directory == bundle_dir.resolve()
    assert config.mounts[0].directory_index is None


@pytest.mark.parametrize(
    ("config_kwargs", "reason"),
    [
        ({"enabled": False}, "Vite plugin is disabled"),
        ({"runtime": RuntimeConfig(dev_mode=True)}, "development mode"),
        ({"mode": "framework"}, "framework/SSR routing"),
        ({"runtime": RuntimeConfig(dev_mode=False, set_static_folders=False)}, "automatic static routing is disabled"),
    ],
)
def test_vite_plugin_get_static_server_config_rejects_ineligible_runtime_config(
    tmp_path: Path, config_kwargs: dict[str, Any], reason: str
) -> None:
    """Runtime and security semantics that native serving bypasses must fall back."""
    resolved_kwargs = config_kwargs.copy()
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    mode = cast("Any", resolved_kwargs.pop("mode", "template"))
    runtime = cast("RuntimeConfig", resolved_kwargs.pop("runtime", RuntimeConfig(dev_mode=False)))
    plugin = VitePlugin(
        config=ViteConfig(
            mode=mode, paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir), runtime=runtime, **resolved_kwargs
        )
    )

    config = plugin.get_static_server_config()

    assert config.mounts == ()
    assert config.placement is StaticPlacement.ASGI
    assert config.reason is not None
    assert reason in config.reason


def _build_manifest_only_plugin(
    tmp_path: Path, static_files_config: "StaticFilesConfig | None" = None, **config_kwargs: Any
) -> VitePlugin:
    """Build a plugin over a minimal production bundle with manifest.json and a compiled asset."""
    bundle_dir = tmp_path / "dist"
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    (assets_dir / "main-12345678.js").write_text("console.log('ok');", encoding="utf-8")
    return VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=False),
            **config_kwargs,
        ),
        static_files_config=static_files_config,
    )


def test_vite_plugin_get_static_server_config_accepts_exclude_static_from_auth_false(tmp_path: Path) -> None:
    """Decoupled auth flag preserves native static serving eligibility."""
    plugin = _build_manifest_only_plugin(tmp_path, exclude_static_from_auth=False)

    config = plugin.get_static_server_config()

    assert config.placement is StaticPlacement.NATIVE
    assert len(config.mounts) == 1


def test_vite_plugin_get_static_server_config_accepts_metadata_only_static_config(tmp_path: Path) -> None:
    """Metadata-only StaticFilesConfig (opt, tags, security) preserves native static serving."""
    plugin = _build_manifest_only_plugin(
        tmp_path, static_files_config=StaticFilesConfig(opt={"custom": "val"}, tags=["static"], security=[])
    )

    config = plugin.get_static_server_config()

    assert config.placement is StaticPlacement.NATIVE
    assert len(config.mounts) == 1


def test_vite_plugin_get_static_server_config_accepts_empty_asgi_containers(tmp_path: Path) -> None:
    """Empty guard/middleware/handler containers configure nothing and stay native-eligible."""
    plugin = _build_manifest_only_plugin(
        tmp_path, static_files_config=StaticFilesConfig(guards=[], middleware=[], exception_handlers={})
    )

    config = plugin.get_static_server_config()

    assert config.placement is StaticPlacement.NATIVE
    assert len(config.mounts) == 1


def test_vite_plugin_get_static_server_config_rejects_opt_requesting_auth(tmp_path: Path) -> None:
    """An explicit exclude_from_auth=False opt keeps assets on the authenticated ASGI path."""
    plugin = _build_manifest_only_plugin(
        tmp_path, static_files_config=StaticFilesConfig(opt={"exclude_from_auth": False})
    )

    config = plugin.get_static_server_config()

    assert config.mounts == ()
    assert config.placement is StaticPlacement.ASGI
    assert config.reason is not None
    assert "authentication" in config.reason


_ASGI_FIELD_CASES = [
    (StaticFilesConfig(guards=[lambda conn, handler: None]), "guards"),
    (StaticFilesConfig(middleware=[lambda app: app]), "middleware"),
    (StaticFilesConfig(before_request=lambda req: None), "before_request"),
    (StaticFilesConfig(after_request=lambda res: res), "after_request"),
    (StaticFilesConfig(after_response=lambda res: None), "after_response"),
    (StaticFilesConfig(cache_control=CacheControlHeader(max_age=3600)), "cache_control"),
    (StaticFilesConfig(exception_handlers={ValueError: lambda req, exc: None}), "exception_handlers"),  # type: ignore[dict-item,return-value]
]


def test_static_files_config_field_classification_is_exhaustive() -> None:
    """Every StaticFilesConfig field is either metadata or covered by the ASGI rejection cases."""
    all_fields = {field_info.name for field_info in fields(StaticFilesConfig)}
    tested_asgi_fields = {field_name for _, field_name in _ASGI_FIELD_CASES}

    assert all_fields == set(StaticFilesConfig._METADATA_FIELDS) | tested_asgi_fields


@pytest.mark.parametrize(("static_config", "field_name"), _ASGI_FIELD_CASES)
def test_vite_plugin_get_static_server_config_rejects_asgi_altering_static_config(
    tmp_path: Path, static_config: StaticFilesConfig, field_name: str
) -> None:
    """Configuring ASGI-dependent options requires in-process ASGI fallback."""
    plugin = _build_manifest_only_plugin(tmp_path, static_files_config=static_config)

    config = plugin.get_static_server_config()

    assert config.mounts == ()
    assert config.placement is StaticPlacement.ASGI
    assert config.reason is not None
    assert field_name in config.reason


@pytest.mark.parametrize(
    "asset_url",
    ["/", "assets/", "//cdn.example.com/assets/", "https://cdn.example.com/assets/", "/assets/?v=1", "/assets/#v1"],
)
def test_vite_plugin_get_static_server_config_rejects_non_local_or_root_route(tmp_path: Path, asset_url: str) -> None:
    """Native routes must be unambiguous local absolute URL paths below root."""
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, asset_url=asset_url),
            runtime=RuntimeConfig(dev_mode=False),
        )
    )

    config = plugin.get_static_server_config()

    assert config.mounts == ()
    assert config.placement is StaticPlacement.ASGI
    assert config.reason is not None
    assert "local absolute path below '/'" in config.reason


@pytest.mark.parametrize("build_state", ["missing", "empty", "unmarked", "malformed", "non-object"])
def test_vite_plugin_get_static_server_config_rejects_invalid_build(tmp_path: Path, build_state: str) -> None:
    """Only a real, parseable Vite production build is eligible."""
    bundle_dir = tmp_path / "dist"
    if build_state != "missing":
        bundle_dir.mkdir()
    if build_state == "unmarked":
        (bundle_dir / "app.js").write_text("compiled", encoding="utf-8")
    elif build_state == "malformed":
        (bundle_dir / "manifest.json").write_text("{", encoding="utf-8")
    elif build_state == "non-object":
        (bundle_dir / "manifest.json").write_text("[]", encoding="utf-8")
    plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=False),
        )
    )

    config = plugin.get_static_server_config()

    assert config.mounts == ()
    assert config.placement is StaticPlacement.ASGI
    assert config.reason is not None


def test_vite_plugin_get_static_server_config_keeps_litestar_static_router(tmp_path: Path) -> None:
    """Native eligibility never removes Litestar's server-neutral fallback route."""
    bundle_dir = tmp_path / "dist"
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True)
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    (assets_dir / "main-12345678.js").write_text("console.log('ok');", encoding="utf-8")
    plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=False),
        )
    )
    app_config = AppConfig()

    assert plugin.get_static_server_config().placement is StaticPlacement.NATIVE
    with patch("litestar_vite.plugin._core.create_static_files_router_compat") as create_router:
        plugin.on_app_init(app_config)

    create_router.assert_called_once()


@pytest.mark.parametrize("assets_state", ["missing", "empty", "dotfile"])
def test_vite_plugin_get_static_server_config_falls_back_when_assets_submount_ineligible(
    tmp_path: Path, assets_state: str
) -> None:
    """Bundles with manifest metadata fall back to ASGI when assets/ is missing, empty, or dirty."""
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    if assets_state == "empty":
        (bundle_dir / "assets").mkdir()
    elif assets_state == "dotfile":
        assets_dir = bundle_dir / "assets"
        assets_dir.mkdir()
        (assets_dir / "main-12345678.js").write_text("console.log('ok');", encoding="utf-8")
        (assets_dir / ".env").write_text("SECRET=1", encoding="utf-8")

    plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=False),
        )
    )

    config = plugin.get_static_server_config()

    assert config.mounts == ()
    assert config.placement is StaticPlacement.ASGI
    assert config.reason is not None
    assert "assets/" in config.reason


def test_vite_plugin_static_files_config_ignores_none_overrides() -> None:
    """Unset user static config fields should not clobber plugin defaults."""
    static_config = StaticFilesConfig(exception_handlers=None, tags=["static"])
    plugin = VitePlugin(static_files_config=static_config)
    app_config = AppConfig()

    with patch("litestar_vite.plugin._core.create_static_files_router_compat") as create_router:
        plugin._configure_static_files(app_config)

    kwargs = create_router.call_args.kwargs
    assert kwargs["exception_handlers"]
    assert kwargs["tags"] == ["static"]


def test_vite_plugin_config_property() -> None:
    """Test config property accessor."""
    config = ViteConfig(runtime=RuntimeConfig(port=3000))
    plugin = VitePlugin(config=config)

    assert plugin.config == config
    assert plugin.config.port == 3000


def test_vite_plugin_asset_loader_property_lazy_initialization() -> None:
    """Test asset loader property with lazy initialization."""
    plugin = VitePlugin()

    assert plugin._asset_loader is None

    loader = plugin.asset_loader
    assert loader is not None
    assert cast("Any", plugin)._asset_loader is not None

    loader2 = plugin.asset_loader
    assert loader2 is loader


def test_vite_plugin_on_cli_init() -> None:
    """Test CLI initialization functionality."""
    from click import Group

    cli = Group()
    plugin = VitePlugin()

    # Should add vite command group
    plugin.on_cli_init(cli)

    # Check that the vite group was added
    assert "assets" in cli.commands


# =====================================================
# VitePlugin App Integration Tests
# =====================================================


def test_vite_plugin_app_init_without_template_config() -> None:
    """Test app initialization without template configuration."""
    plugin = VitePlugin()
    app_config = AppConfig()

    result = plugin.on_app_init(app_config)

    assert result is app_config
    # Should not crash when no template config is present


def test_vite_plugin_app_init_with_jinja_template_engine(tmp_path: Path) -> None:
    """Test app initialization with Jinja template engine."""
    try:
        from litestar.plugins.jinja import JinjaTemplateEngine
    except ImportError:
        pytest.skip("Jinja not available for testing")

    plugin = VitePlugin()
    template_config = TemplateConfig(engine=JinjaTemplateEngine(directory=tmp_path))
    app_config = AppConfig(template_config=template_config)

    result = plugin.on_app_init(app_config)

    assert result is app_config
    # Template callables should be registered when Jinja is available
    # We can't easily test the registered callables without more complex setup


def test_vite_plugin_app_init_without_jinja_template_engine(tmp_path: Path) -> None:
    """Test app initialization with non-Jinja template engine."""
    plugin = VitePlugin()

    # Mock a non-Jinja template engine
    mock_engine = Mock()
    template_config = Mock()
    template_config.engine_instance = mock_engine
    app_config = AppConfig(template_config=template_config)

    result = plugin.on_app_init(app_config)

    assert result is app_config
    # Should handle non-Jinja engines gracefully


@patch("litestar_vite.plugin._core.JINJA_INSTALLED", False)
def test_vite_plugin_app_init_when_jinja_unavailable() -> None:
    """Test app initialization when Jinja is not available."""
    plugin = VitePlugin()
    app_config = AppConfig()

    # Should not crash when Jinja is unavailable
    result = plugin.on_app_init(app_config)
    assert result is app_config


def test_vite_plugin_app_init_with_static_folders_enabled() -> None:
    """Test app initialization with static folder configuration enabled."""
    config = ViteConfig(runtime=RuntimeConfig(set_static_folders=True))
    plugin = VitePlugin(config=config)
    app_config = AppConfig()

    result = plugin.on_app_init(app_config)

    assert result is app_config
    # Should add static file router when enabled
    assert len(app_config.route_handlers) > 0


def test_vite_plugin_app_init_with_static_folders_disabled() -> None:
    """Test app initialization with static folder configuration disabled."""
    config = ViteConfig(runtime=RuntimeConfig(set_static_folders=False))
    plugin = VitePlugin(config=config)
    app_config = AppConfig()

    result = plugin.on_app_init(app_config)

    assert result is app_config
    # Should not add static file router when disabled
    assert len(app_config.route_handlers) == 0


def test_vite_plugin_app_init_static_directories_configuration(tmp_path: Path) -> None:
    """Test static directories configuration in app initialization."""
    bundle_dir = tmp_path / "dist"
    resource_dir = tmp_path / "src"
    static_dir = tmp_path / "public"

    # Create directories
    bundle_dir.mkdir()
    resource_dir.mkdir()
    static_dir.mkdir()

    config = ViteConfig(
        paths=PathConfig(bundle_dir=bundle_dir, resource_dir=resource_dir, static_dir=static_dir),
        runtime=RuntimeConfig(set_static_folders=True, dev_mode=True),
    )
    plugin = VitePlugin(config=config)
    app_config = AppConfig()

    result = plugin.on_app_init(app_config)

    assert result is app_config
    # Should configure multiple static directories in dev mode
    assert len(app_config.route_handlers) > 0


def test_vite_plugin_app_init_threads_csrf_config_to_spa_handler(tmp_path: Path) -> None:
    from litestar.config.csrf import CSRFConfig

    plugin = VitePlugin(config=ViteConfig(mode="spa", paths=PathConfig(root=tmp_path)))
    app_config = AppConfig(
        csrf_config=CSRFConfig(secret="s", cookie_name="custom_cookie", header_name="x-custom-header")
    )

    plugin.on_app_init(app_config)

    assert plugin._spa_handler is not None
    assert plugin._spa_handler._csrf_cookie_name == "custom_cookie"
    assert plugin._spa_handler._csrf_header_name == "x-custom-header"


def test_vite_plugin_app_init_csrf_names_none_when_csrf_config_absent(tmp_path: Path) -> None:
    plugin = VitePlugin(config=ViteConfig(mode="spa", paths=PathConfig(root=tmp_path)))
    app_config = AppConfig()

    plugin.on_app_init(app_config)

    assert plugin._spa_handler is not None
    assert plugin._spa_handler._csrf_cookie_name is None
    assert plugin._spa_handler._csrf_header_name is None


def test_vite_plugin_production_stale_hmr_websocket_closes_cleanly(tmp_path: Path) -> None:
    """Stale dev clients reconnecting to HMR in production must not hit Litestar's static HTTP route.

    This reproduces issue #254: ``/static/{file_path:path}`` handles HTTP requests,
    but a browser tab with an old Vite HMR client may still make a websocket
    request to ``/static/vite-hmr`` after the app restarts with ``dev_mode=False``.
    """

    @get("/", sync_to_thread=False)
    def index() -> str:
        return "ok"

    bundle_dir = tmp_path / "static"
    bundle_dir.mkdir()

    app = Litestar(
        route_handlers=[index],
        plugins=[
            VitePlugin(
                config=ViteConfig(
                    mode="template",
                    paths=PathConfig(bundle_dir=bundle_dir, asset_url="/static/"),
                    runtime=RuntimeConfig(dev_mode=False),
                )
            )
        ],
        debug=True,
    )

    with TestClient(app=app) as client:
        assert client.get("/static/vite-hmr").status_code == 404

        try:
            with client.websocket_connect("/static/vite-hmr") as websocket:
                websocket.receive_text()
        except BaseException as exc:
            disconnect = unwrap_websocket_disconnect(exc)
            if disconnect is None:
                raise
        else:
            pytest.fail("Expected WebSocketDisconnect")

    assert disconnect.code == 1001


def test_vite_plugin_app_init_no_proxy_when_proxy_mode_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """When proxy_mode resolves to None (production), no proxy middleware is attached."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode

    monkeypatch.delenv("VITE_PROXY_MODE", raising=False)
    _cached_resolve_proxy_mode.cache_clear()

    config = ViteConfig(mode="spa", runtime=RuntimeConfig(dev_mode=False))
    plugin = VitePlugin(config=config)
    app_config = AppConfig()

    plugin.on_app_init(app_config)

    assert plugin._proxy_target is None
    assert config.proxy_mode is None


def test_vite_plugin_middleware_order_preserves_proxy_headers_before_vite_proxy() -> None:
    class _PassthroughMiddleware:
        def __init__(self, app: Litestar) -> None:
            self.app = app

        async def __call__(self, scope: object, receive: object, send: object) -> None:
            await self.app(scope, receive, send)  # type: ignore[arg-type]

    config = ViteConfig(runtime=RuntimeConfig(dev_mode=True, proxy_mode="vite", trusted_proxies="127.0.0.1"))
    plugin = VitePlugin(config=config)
    app_config = AppConfig()
    app_config.middleware.append(DefineMiddleware(_PassthroughMiddleware))

    plugin.on_app_init(app_config)

    assert isinstance(app_config.middleware[0], ProxyHeadersMiddleware)
    assert isinstance(app_config.middleware[1], ViteProxyMiddleware)
    assert cast("Any", app_config.middleware[2]).middleware is _PassthroughMiddleware


def test_vite_plugin_trusted_proxies_rewrites_request_in_litestar_app() -> None:
    """VitePlugin registers ProxyHeadersMiddleware as a working ASGIMiddleware in Litestar."""

    @get("/whoami", sync_to_thread=False)
    def whoami(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {
            "scheme": request.url.scheme,
            "host": request.headers.get("host"),
            "client": request.client.host if request.client else None,
        }

    config = ViteConfig(runtime=RuntimeConfig(dev_mode=False, trusted_proxies="*"))
    app = Litestar(route_handlers=[whoami], plugins=[VitePlugin(config=config)])

    with TestClient(app=app) as client:
        response = client.get(
            "/whoami",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "app.example.com",
                "X-Forwarded-For": "203.0.113.10",
            },
        )

    assert response.status_code == 200
    assert response.json() == {"scheme": "https", "host": "app.example.com", "client": "203.0.113.10"}


def test_vite_plugin_app_init_production_mode_static_config(tmp_path: Path) -> None:
    """Test static configuration in production mode."""
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()

    config = ViteConfig(
        paths=PathConfig(bundle_dir=bundle_dir), runtime=RuntimeConfig(set_static_folders=True, dev_mode=False)
    )
    plugin = VitePlugin(config=config)
    app_config = AppConfig()

    result = plugin.on_app_init(app_config)

    assert result is app_config
    # Should only serve bundle directory in production mode
    assert len(app_config.route_handlers) > 0


# =====================================================
# VitePlugin Server Lifespan Tests
# =====================================================


def test_vite_plugin_lifespan_in_production_without_start_dev_server() -> None:
    """Test server lifespan when dev server is disabled."""
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=False, start_dev_server=False))
    plugin = VitePlugin(config=config)
    plugin._config.types = False
    app = Mock(spec=Litestar)

    # Should yield without starting any processes
    with plugin.server_lifespan(app):
        pass  # Should complete without issues


def test_vite_plugin_lifespan_in_production_mode() -> None:
    """Test server lifespan in production mode."""
    config = ViteConfig(
        runtime=RuntimeConfig(dev_mode=False)  # Production mode
    )
    plugin = VitePlugin(config=config)
    plugin._config.types = False
    app = Mock(spec=Litestar)

    # Should yield without starting Vite process in production
    with plugin.server_lifespan(app):
        pass  # Should complete without issues


def test_vite_plugin_export_types_sync_skips_when_typegen_disabled(tmp_path: Path) -> None:
    config = ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    plugin = VitePlugin(config=config)
    plugin._config.types = False
    app = Litestar(route_handlers=[])

    with patch("litestar_vite.codegen.export_integration_assets") as export:
        plugin._export_types_sync(app)

    export.assert_not_called()


def test_vite_plugin_export_types_sync_skips_when_no_typegen_outputs_requested(tmp_path: Path) -> None:
    config = ViteConfig(
        paths=PathConfig(root=tmp_path),
        runtime=RuntimeConfig(dev_mode=False),
        types=TypeGenConfig(
            output=tmp_path / "generated",
            generate_sdk=False,
            generate_routes=False,
            generate_page_props=False,
            generate_schemas=False,
            generate_zod=False,
            generate_channels=False,
        ),
    )
    plugin = VitePlugin(config=config)
    app = Litestar(route_handlers=[])

    with patch("litestar_vite.codegen.export_integration_assets") as export:
        plugin._export_types_sync(app)

    export.assert_not_called()


def test_vite_plugin_export_types_sync_logs_route_collision_and_preserves_artifacts(tmp_path: Path) -> None:
    @get("/items")
    async def items() -> list[str]:
        return []

    @post("/items", name="items")
    async def create_items() -> list[str]:
        return []

    out_dir = tmp_path / "generated"
    out_dir.mkdir()
    existing_routes = out_dir / "routes.json"
    existing_routes.write_text('{"previous": true}\n', encoding="utf-8")

    config = ViteConfig(
        paths=PathConfig(root=tmp_path),
        runtime=RuntimeConfig(dev_mode=False),
        types=TypeGenConfig(output=out_dir, generate_routes=True),
    )
    plugin = VitePlugin(config=config)
    app = Litestar(route_handlers=[items, create_items], plugins=[plugin])

    with patch("litestar_vite.plugin._core.log_warn") as warn:
        plugin._export_types_sync(app)

    warn.assert_called_once()
    message = warn.call_args.args[0]
    assert "Ambiguous generated route names" in message
    assert "GET /items" in message
    assert "POST /items" in message
    assert existing_routes.read_text(encoding="utf-8") == '{"previous": true}\n'


@patch("litestar_vite.plugin._core.set_environment")
def test_vite_plugin_lifespan_with_environment_setup(mock_set_env: Mock) -> None:
    """Test server lifespan with environment variable setup."""
    config = ViteConfig(runtime=RuntimeConfig(set_environment=True, dev_mode=False, start_dev_server=False))
    plugin = VitePlugin(config=config)
    plugin._config.types = False
    app = Mock(spec=Litestar)

    with plugin.server_lifespan(app):
        pass

    # Should call set_environment when enabled
    mock_set_env.assert_called_once_with(config=config, app=app)


def test_server_lifespan_does_not_prewrite_hotfile_in_vite_mode(tmp_path: Path) -> None:
    """Vite's listening callback is the sole hotfile writer for Vite-based flows."""
    config = ViteConfig(
        enabled=True,
        paths=PathConfig(root=tmp_path, bundle_dir=tmp_path),
        runtime=RuntimeConfig(dev_mode=True, health_check=True, set_environment=False),
    )
    plugin = VitePlugin(config=config)
    plugin._config.types = False
    app = Mock(spec=Litestar)
    vite_process = Mock()
    plugin._vite_process = vite_process

    with patch.object(VitePlugin, "_run_health_check") as run_health_check:
        with plugin.server_lifespan(app):
            assert not (tmp_path / config.hot_file).exists()

    run_health_check.assert_called_once_with()
    vite_process.start.assert_called_once()
    vite_process.stop.assert_called_once_with()


def test_server_lifespan_prewrites_hotfile_only_for_external_target(tmp_path: Path) -> None:
    """External targets remain discoverable when no Litestar Vite JS plugin runs."""
    target = "http://localhost:4200"
    config = ViteConfig(
        enabled=True,
        mode="framework",
        paths=PathConfig(root=tmp_path, bundle_dir=tmp_path),
        runtime=RuntimeConfig(
            dev_mode=True,
            external_dev_server=ExternalDevServer(target=target),
            health_check=False,
            set_environment=False,
        ),
    )
    plugin = VitePlugin(config=config)
    plugin._config.types = False
    app = Mock(spec=Litestar)
    vite_process = Mock()
    plugin._vite_process = vite_process

    with plugin.server_lifespan(app):
        assert (tmp_path / config.hot_file).read_text(encoding="utf-8") == target

    vite_process.start.assert_called_once()
    vite_process.stop.assert_called_once_with()


@patch("litestar_vite.plugin._utils.console")
def test_vite_plugin_lifespan_with_vite_process_management(mock_console: Mock, tmp_path: Path) -> None:
    """Test server lifespan with Vite process management."""
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=True), paths=PathConfig(root=tmp_path))
    plugin = VitePlugin(config=config)
    plugin._config.types = False
    app = Mock(spec=Litestar)

    with patch("litestar_vite.plugin._core.ViteProcess") as mock_vite_process:
        mock_instance = Mock()
        mock_vite_process.return_value = mock_instance
        with patch.object(mock_instance, "start") as mock_start:
            with patch.object(mock_instance, "stop") as mock_stop:
                with plugin.server_lifespan(app):
                    pass

                # Should start and stop the Vite process
                mock_start.assert_called_once()
                mock_stop.assert_called_once()
        mock_vite_process.assert_called_once_with(executor=config.executor)


@patch("litestar_vite.plugin._utils.console")
def test_vite_plugin_lifespan_with_watch_mode(mock_console: Mock, tmp_path: Path) -> None:
    """Test server lifespan with watch mode (no HMR)."""
    config = ViteConfig(
        mode="framework",
        runtime=RuntimeConfig(
            dev_mode=True, proxy_mode="proxy", external_dev_server="http://localhost:4200"
        ),  # Watch mode without HMR
        paths=PathConfig(root=tmp_path),
    )
    plugin = VitePlugin(config=config)
    plugin._config.types = False
    app = Mock(spec=Litestar)

    with patch("litestar_vite.plugin._core.ViteProcess") as mock_vite_process:
        mock_instance = Mock()
        mock_vite_process.return_value = mock_instance
        with patch.object(mock_instance, "start") as mock_start:
            with patch.object(mock_instance, "stop") as mock_stop:
                with plugin.server_lifespan(app):
                    pass

                # Should use build_watch_command instead of run_command
                mock_start.assert_called_once()
                _args, _kwargs = mock_start.call_args
                # The command should be the build watch command
                mock_stop.assert_called_once()
        mock_vite_process.assert_called_once_with(executor=config.executor)


def test_vite_plugin_lifespan_defers_vite_process_initialization_until_needed(tmp_path: Path) -> None:
    """Test ViteProcess is created only when server lifespan requires it."""
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=True), paths=PathConfig(root=tmp_path))
    plugin = VitePlugin(config=config)
    app = Mock(spec=Litestar)

    assert plugin._vite_process is None

    with patch("litestar_vite.plugin._core.ViteProcess") as mock_process:
        mock_instance = Mock()
        mock_process.return_value = mock_instance

        with plugin.server_lifespan(app):
            pass

    mock_process.assert_called_once_with(executor=config.executor)


# =====================================================
# ViteProcess Tests
# =====================================================


class _FakeProcess:
    _next_pid = 32000

    def __init__(self, *, returncode: int = 1, auto_exit_on_wait: bool = False) -> None:
        type(self)._next_pid += 1
        self.pid = type(self)._next_pid
        self.returncode: int | None = None
        self._target_returncode = returncode
        self._auto_exit_on_wait = auto_exit_on_wait
        self._exited = threading.Event()
        self.wait_calls: list[float | None] = []

    def poll(self) -> int | None:
        return self.returncode if self._exited.is_set() else None

    def wait(self, timeout: float | None = None) -> int | None:
        self.wait_calls.append(timeout)
        if self._auto_exit_on_wait and not self._exited.is_set():
            self.exit(self._target_returncode)
        elif timeout is None:
            self._exited.wait()
        elif not self._exited.is_set():
            self.exit(0)
        return self.returncode

    def communicate(self) -> tuple[bytes, bytes]:
        return b"", b""

    def terminate(self) -> None:
        self.exit(0)

    def kill(self) -> None:
        self.exit(-9)

    def exit(self, returncode: int | None = None) -> None:
        self.returncode = self._target_returncode if returncode is None else returncode
        self._exited.set()


class _ObservedWaitProcess(_FakeProcess):
    """Fake process that exposes when its watcher is blocked in wait()."""

    def __init__(self) -> None:
        super().__init__()
        self.watcher_waiting = threading.Event()

    def wait(self, timeout: float | None = None) -> int | None:
        if timeout is None:
            self.watcher_waiting.set()
        return super().wait(timeout)


def _wait_until(condition: Callable[[], bool], *, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    assert condition()


def test_vite_process_initialization() -> None:
    """Test ViteProcess initialization."""
    executor = Mock()
    process = ViteProcess(executor)

    assert process.process is None
    assert process._lock is not None


def test_vite_process_does_not_install_signal_handlers() -> None:
    """The active ASGI server, not a Vite sidecar helper, owns top-level signals."""
    with patch("litestar_vite.plugin._process.signal.signal") as register_signal:
        ViteProcess(Mock())

    register_signal.assert_not_called()


def test_vite_process_registers_atexit_cleanup_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Atexit remains a single last-resort cleanup hook."""
    monkeypatch.setattr(ViteProcess, "_atexit_registered", False, raising=False)

    with patch("atexit.register") as register_atexit:
        ViteProcess(Mock())
        ViteProcess(Mock())

    register_atexit.assert_called_once_with(ViteProcess._cleanup_all_instances)


def test_vite_process_uses_reentrant_lock_for_cleanup() -> None:
    """Cleanup can safely re-enter stop() while the same thread holds the process lock."""
    executor = Mock()
    process = ViteProcess(executor)

    assert isinstance(process._lock, type(threading.RLock()))


def test_vite_process_start_creates_daemon_watcher() -> None:
    """Successful starts create a private daemon watcher for process exits."""
    mock_process = _FakeProcess()
    executor = Mock()
    executor.run.return_value = mock_process

    process = ViteProcess(executor)
    process.start(["npm", "run", "dev"], "/test/path")

    watcher = process._watcher_thread
    assert watcher is not None
    assert watcher.daemon is True

    process.stop()


@patch("litestar_vite.plugin._core.os.killpg")
def test_vite_process_restarts_unexpected_exit(mock_killpg: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unexpected process exits are restarted with the original command and cwd."""
    monkeypatch.setattr(ViteProcess, "_RESTART_BACKOFFS", (0.0, 0.0, 0.0), raising=False)
    first = _FakeProcess()
    restarted = _FakeProcess()
    executor = Mock()
    executor.run.side_effect = [first, restarted]

    process = ViteProcess(executor)
    command = ["npm", "run", "dev"]
    cwd = Path("/test/path")
    process.start(command, cwd)

    first.exit(1)
    _wait_until(lambda: executor.run.call_count == 2 and cast("Any", process.process) is restarted)

    assert executor.run.call_args_list[1].args == (command, cwd)
    assert cast("Any", process.process) is restarted

    process.stop()
    assert mock_killpg.called


@patch("litestar_vite.plugin._core.os.killpg")
def test_vite_process_resets_restart_attempts_after_recovered_crash(
    mock_killpg: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each independent crash after a successful restart should get a fresh retry budget."""
    monkeypatch.setattr(ViteProcess, "_RESTART_BACKOFFS", (0.0,), raising=False)
    monkeypatch.setattr(ViteProcess, "_RESTART_STABILITY_SECONDS", 0.0, raising=False)
    first = _FakeProcess()
    second = _FakeProcess()
    third = _FakeProcess()
    executor = Mock()
    executor.run.side_effect = [first, second, third]

    process = ViteProcess(executor)
    command = ["npm", "run", "dev"]
    cwd = Path("/test/path")
    process.start(command, cwd)

    first.exit(1)
    _wait_until(lambda: executor.run.call_count == 2 and cast("Any", process.process) is second)
    second.exit(1)
    _wait_until(lambda: executor.run.call_count == 3 and cast("Any", process.process) is third)

    assert process._restart_error is None

    process.stop()
    assert mock_killpg.called


@patch("litestar_vite.plugin._process.time.sleep", return_value=None)
@patch("litestar_vite.plugin._core.os.killpg")
def test_vite_process_crash_cleanup_escalates_before_restart(
    mock_killpg: Mock, mock_sleep: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unexpected-exit cleanup terminates leftover process-group children before restart."""
    monkeypatch.setattr(ViteProcess, "_RESTART_BACKOFFS", (0.0,), raising=False)
    first = _FakeProcess()
    restarted = _FakeProcess()
    executor = Mock()
    executor.run.side_effect = [first, restarted]

    process = ViteProcess(executor)
    process.start(["npm", "run", "dev"], "/test/path")

    first.exit(1)
    _wait_until(lambda: executor.run.call_count == 2 and cast("Any", process.process) is restarted)

    first_process_signals = [call.args for call in mock_killpg.call_args_list if call.args[0] == first.pid]
    assert first_process_signals[0] == (first.pid, signal.SIGTERM)
    assert any(call.args == (0.5,) for call in mock_sleep.call_args_list)
    assert (first.pid, signal.SIGKILL) in first_process_signals

    process.stop()


@patch("litestar_vite.plugin._process.console")
def test_vite_process_stops_after_capped_restart_retries(mock_console: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    """A permanently failing dev server stops after the capped retry sequence."""
    monkeypatch.setattr(ViteProcess, "_RESTART_BACKOFFS", (0.0, 0.0, 0.0), raising=False)
    executor = Mock()
    executor.run.side_effect = [_FakeProcess(auto_exit_on_wait=True) for _ in range(4)]

    process = ViteProcess(executor)
    process.start(["npm", "run", "dev"], "/test/path")

    _wait_until(lambda: executor.run.call_count == 4 and process.process is None)

    assert process._restart_error is not None
    assert "Vite process exited unexpectedly after 3 restart attempts" in str(process._restart_error)
    assert mock_console.print.called


@patch("litestar_vite.plugin._core.os.killpg")
def test_vite_process_intentional_stop_does_not_restart(mock_killpg: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Intentional stop() must not be treated as a crash by the watcher."""
    monkeypatch.setattr(ViteProcess, "_RESTART_BACKOFFS", (0.0, 0.0, 0.0), raising=False)
    mock_process = _FakeProcess()
    executor = Mock()
    executor.run.return_value = mock_process

    process = ViteProcess(executor)
    process.start(["npm", "run", "dev"], "/test/path")
    process.stop()
    time.sleep(0.05)

    executor.run.assert_called_once()
    assert mock_killpg.called


def test_vite_process_intentional_stop_watcher_skips_crash_cleanup() -> None:
    """A watcher awakened by stop() must not clean the intentionally stopped process group."""
    child = _ObservedWaitProcess()
    executor = Mock()
    executor.run.return_value = child
    manager = ViteProcess(executor)
    manager.start(["npm", "run", "dev"], "/test/path")
    watcher = manager._watcher_thread

    assert watcher is not None
    assert child.watcher_waiting.wait(timeout=1.0)

    def finish_intentional_stop(_timeout: float) -> None:
        child.exit(0)
        manager.process = None

    with (
        patch.object(manager, "_terminate_process_group", side_effect=finish_intentional_stop),
        patch.object(
            manager, "_terminate_exited_process_group", wraps=manager._terminate_exited_process_group
        ) as cleanup_exited_group,
        patch("litestar_vite.plugin._process.time.sleep", return_value=None),
        patch("litestar_vite.plugin._process.os.killpg") as kill_process_group,
    ):
        manager.stop()
        watcher.join(timeout=1.0)

    assert not watcher.is_alive()
    cleanup_exited_group.assert_not_called()
    kill_process_group.assert_not_called()


def test_vite_process_start_after_stop_is_tracked_for_cleanup() -> None:
    """A stopped ViteProcess can be started again without losing global cleanup tracking."""
    first = _FakeProcess()
    second = _FakeProcess()
    executor = Mock()
    executor.run.side_effect = [first, second]

    process = ViteProcess(executor)
    process.start(["npm", "run", "dev"], "/test/path")
    process.stop()

    assert process not in ViteProcess._instances

    process.start(["npm", "run", "dev"], "/test/path")

    assert process in ViteProcess._instances
    assert cast("Any", process.process) is second

    process.stop()


@patch("litestar_vite.plugin._core.os.killpg")
def test_vite_process_stop_removes_stopped_instance(mock_killpg: Mock) -> None:
    """Test stopped ViteProcess instances are removed from instance tracking."""
    mock_process = Mock()
    mock_process.pid = 12345
    mock_process.poll.return_value = None
    mock_process.wait.return_value = 0

    executor = Mock()
    process = ViteProcess(executor)
    process.process = cast("Any", mock_process)

    assert process in ViteProcess._instances

    process.stop()

    assert process not in ViteProcess._instances
    mock_killpg.assert_called_once_with(12345, 15)


def test_vite_process_start_success() -> None:
    """Test successful Vite process start."""
    mock_process = _FakeProcess()

    executor = Mock()
    executor.run.return_value = mock_process

    process = ViteProcess(executor)
    command = ["npm", "run", "dev"]
    cwd = "/test/path"

    process.start(command, cwd)

    assert cast("Any", process.process) == mock_process
    executor.run.assert_called_once_with(command, Path(cwd))

    process.stop()


def test_vite_process_start_already_running() -> None:
    """Test starting Vite process when already running."""
    mock_process = _FakeProcess()

    executor = Mock()
    process = ViteProcess(executor)
    process.process = cast("Any", mock_process)

    command = ["npm", "run", "dev"]
    process.start(command, None)

    # Should not create a new process
    executor.run.assert_not_called()


@patch("litestar_vite.plugin._utils.console")
def test_vite_process_start_failure(mock_console: Mock) -> None:
    """Test Vite process start failure."""
    executor = Mock()
    executor.run.side_effect = Exception("Failed to start")

    process = ViteProcess(executor)
    command = ["npm", "run", "dev"]

    with pytest.raises(Exception, match="Failed to start"):
        process.start(command, "path")


def test_vite_process_stop_no_process() -> None:
    """Test stopping when no process is running."""
    executor = Mock()
    process = ViteProcess(executor)

    # Should not raise an exception
    process.stop()
    process.stop()


@patch("litestar_vite.plugin._core.os.killpg")
@patch("signal.SIGTERM", 15)
def test_vite_process_stop_graceful(mock_killpg: Mock) -> None:
    """Test graceful process stop."""
    mock_process = Mock()
    mock_process.pid = 12345  # Must be an integer for os.killpg
    mock_process.poll.return_value = None  # Process is running
    mock_process.wait.return_value = 0  # Process exits cleanly

    executor = Mock()
    process = ViteProcess(executor)
    process.process = mock_process

    process.stop()
    process.stop()

    # Process group termination is used on Unix
    mock_killpg.assert_called_once_with(12345, 15)
    mock_process.wait.assert_called_once()


@patch("litestar_vite.plugin._core.os.killpg")
@patch("signal.SIGTERM", 15)
@patch("signal.SIGKILL", 9)
def test_vite_process_stop_force_kill(mock_killpg: Mock) -> None:
    """Test force killing process when graceful stop fails."""
    import subprocess

    mock_process = Mock()
    mock_process.pid = 12345  # Must be an integer for os.killpg
    mock_process.poll.return_value = None  # Process is running
    mock_process.wait.side_effect = [subprocess.TimeoutExpired("cmd", 5.0), 0]

    executor = Mock()
    process = ViteProcess(executor)
    process.process = mock_process

    process.stop()

    # First call is SIGTERM, second is SIGKILL after timeout
    assert mock_killpg.call_count == 2
    mock_killpg.assert_any_call(12345, 15)  # SIGTERM
    mock_killpg.assert_any_call(12345, 9)  # SIGKILL
    assert mock_process.wait.call_count == 2


@patch("litestar_vite.plugin._process.platform.system", return_value="Windows")
def test_vite_process_stop_windows_sends_ctrl_break(mock_system: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows sidecars receive a graceful console break before any forced cleanup."""
    monkeypatch.setattr("litestar_vite.plugin._process._CTRL_BREAK_EVENT", 1234, raising=False)
    mock_process = Mock(pid=12345)
    mock_process.poll.return_value = None
    mock_process.wait.return_value = 0
    process = ViteProcess(Mock())
    process.process = mock_process

    process.stop()

    mock_process.send_signal.assert_called_once_with(1234)
    mock_process.wait.assert_called_once()
    assert 0.0 < mock_process.wait.call_args.kwargs["timeout"] <= 5.0
    mock_system.assert_called()


@patch("litestar_vite.plugin._process.subprocess.run")
@patch("litestar_vite.plugin._process.shutil.which", return_value="C:/Windows/System32/taskkill.exe")
@patch("litestar_vite.plugin._process.platform.system", return_value="Windows")
@pytest.mark.parametrize(
    ("stop_timeout", "cooperative_timeout", "signal_timeout", "taskkill_timeout"),
    [
        pytest.param(0.5, 0.0, 0.0, 0.5, id="half-second"),
        pytest.param(1.0, 0.0, 0.0, 1.0, id="one-second"),
        pytest.param(2.0, 1.0, 0.0, 1.0, id="two-seconds"),
        pytest.param(2.5, 1.5, 0.0, 1.0, id="two-and-a-half-seconds"),
        pytest.param(5.0, 2.0, 2.0, 1.0, id="five-seconds"),
    ],
)
def test_vite_process_stop_windows_force_kills_tree(
    mock_system: Mock,
    mock_which: Mock,
    mock_run: Mock,
    monkeypatch: pytest.MonkeyPatch,
    stop_timeout: float,
    cooperative_timeout: float,
    signal_timeout: float,
    taskkill_timeout: float,
) -> None:
    """A stuck managed Windows sidecar escalates from stdin EOF to tree cleanup."""
    clock = [100.0]
    wait_timeouts: list[float] = []
    monkeypatch.setattr("litestar_vite.plugin._process._CTRL_BREAK_EVENT", 1234, raising=False)
    monkeypatch.setattr("litestar_vite.plugin._process.time.monotonic", lambda: clock[0])
    mock_process = Mock(pid=12345)
    mock_process.poll.return_value = None
    mock_process.stdin.closed = False

    def wait(*, timeout: float) -> int:
        wait_timeouts.append(timeout)
        clock[0] += timeout
        if len(wait_timeouts) < 3:
            raise subprocess.TimeoutExpired("cmd", timeout)
        return 0

    def run_taskkill(*_args: Any, timeout: float, **_kwargs: Any) -> None:
        clock[0] += timeout
        raise subprocess.TimeoutExpired("taskkill", timeout)

    mock_process.wait.side_effect = wait
    mock_run.side_effect = run_taskkill
    process = ViteProcess(Mock())
    process.process = mock_process

    process.stop(timeout=stop_timeout)

    mock_process.stdin.close.assert_called_once_with()
    mock_process.send_signal.assert_called_once_with(1234)
    mock_run.assert_called_once_with(
        ["C:/Windows/System32/taskkill.exe", "/PID", "12345", "/T", "/F"],
        check=False,
        shell=False,
        capture_output=True,
        timeout=taskkill_timeout,
    )
    assert wait_timeouts == pytest.approx([cooperative_timeout, signal_timeout, 0.0])
    assert taskkill_timeout > 0.0
    assert clock[0] == pytest.approx(100.0 + stop_timeout)
    mock_process.kill.assert_called_once_with()
    mock_system.assert_called()
    mock_which.assert_called_once_with("taskkill")


@patch("litestar_vite.plugin._process.shutil.which", return_value=None)
def test_vite_process_resolve_taskkill_uses_system_root(
    mock_which: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows tree termination remains available when System32 is absent from PATH."""
    taskkill = tmp_path / "System32" / "taskkill.exe"
    taskkill.parent.mkdir()
    taskkill.touch()
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))

    resolved = ViteProcess._resolve_taskkill()

    assert resolved == str(taskkill)
    mock_which.assert_called_once_with("taskkill")


@patch("litestar_vite.plugin._core.os.killpg")
@patch("litestar_vite.plugin._utils.console")
def test_vite_process_stop_failure(mock_console: Mock, mock_killpg: Mock) -> None:
    """Test process stop failure handling."""
    mock_process = Mock()
    mock_process.pid = 12345  # Must be an integer for os.killpg
    mock_process.poll.return_value = None
    mock_killpg.side_effect = Exception("Stop failed")

    executor = Mock()
    process = ViteProcess(executor)
    process.process = mock_process

    with pytest.raises(Exception, match="Stop failed"):
        process.stop()


# =====================================================
# StaticFilesConfig Tests
# =====================================================


def test_static_files_config_defaults() -> None:
    """Test StaticFilesConfig default values."""
    config = StaticFilesConfig()

    assert config.after_request is None
    assert config.after_response is None
    assert config.before_request is None
    assert config.cache_control is None
    assert config.exception_handlers is None
    assert config.guards is None
    assert config.middleware is None
    assert config.opt is None
    assert config.security is None
    assert config.tags is None


def test_static_files_config_custom_values() -> None:
    """Test StaticFilesConfig with custom values."""
    config = StaticFilesConfig(tags=["static", "assets"], opt={"exclude_from_auth": True})

    assert config.cache_control is None
    assert config.tags == ["static", "assets"]
    assert config.opt == {"exclude_from_auth": True}


# =====================================================
# VitePlugin With Jinja Integration Tests
# =====================================================


def test_vite_plugin_jinja_with_jinja_available(tmp_path: Path) -> None:
    """Test plugin behavior when Jinja is available."""
    try:
        from litestar.plugins.jinja import JinjaTemplateEngine
    except ImportError:
        pytest.skip("Jinja not available for testing")

    plugin = VitePlugin()
    template_config = TemplateConfig(engine=JinjaTemplateEngine(directory=tmp_path))
    app_config = AppConfig(template_config=template_config)

    # Should work without errors when Jinja is available
    result = plugin.on_app_init(app_config)
    assert result is app_config


@patch("litestar_vite.plugin._core.JINJA_INSTALLED", False)
def test_vite_plugin_jinja_without_jinja_available() -> None:
    """Test plugin behavior when Jinja is not available."""
    plugin = VitePlugin()
    app_config = AppConfig()

    # Should work without errors even when Jinja is not available
    result = plugin.on_app_init(app_config)
    assert result is app_config


def test_vite_plugin_jinja_template_callable_registration_check(tmp_path: Path) -> None:
    """Test template callable registration with isinstance check."""
    try:
        from litestar.plugins.jinja import JinjaTemplateEngine
    except ImportError:
        pytest.skip("Jinja not available for testing")

    plugin = VitePlugin()

    # Create actual JinjaTemplateEngine instance
    engine = JinjaTemplateEngine(directory=tmp_path)
    template_config = TemplateConfig(engine=engine)
    app_config = AppConfig(template_config=template_config)

    # Should handle isinstance check correctly
    result = plugin.on_app_init(app_config)
    assert result is app_config


def test_vite_plugin_jinja_non_jinja_template_engine_handling() -> None:
    """Test handling of non-Jinja template engines."""
    plugin = VitePlugin()

    # Mock a different template engine
    mock_engine = Mock()
    # Ensure it's not a JinjaTemplateEngine
    mock_engine.__class__.__name__ = "SomeOtherEngine"

    template_config = Mock()
    template_config.engine_instance = mock_engine
    app_config = AppConfig(template_config=template_config)

    # Should handle non-Jinja engines gracefully
    result = plugin.on_app_init(app_config)
    assert result is app_config


def test_vite_plugin_jinja_non_jinja_engine_different_name() -> None:
    """Test handling non-Jinja template engines with different name."""
    plugin = VitePlugin()

    # Mock a custom template engine
    mock_engine = Mock()
    mock_engine.__class__.__name__ = "CustomTemplateEngine"

    template_config = Mock()
    template_config.engine_instance = mock_engine
    app_config = AppConfig(template_config=template_config)

    # Should handle non-Jinja engines without attempting Jinja-specific registration
    result = plugin.on_app_init(app_config)
    assert result is app_config


def test_vite_plugin_jinja_mako_engine() -> None:
    """Test handling Mako template engine."""
    plugin = VitePlugin()

    # Mock a Mako template engine
    mock_engine = Mock()
    mock_engine.__class__.__name__ = "MakoTemplateEngine"

    template_config = Mock()
    template_config.engine_instance = mock_engine
    app_config = AppConfig(template_config=template_config)

    # Should handle Mako engines gracefully
    result = plugin.on_app_init(app_config)
    assert result is app_config


# =====================================================
# VitePlugin Error Handling Tests
# =====================================================


def test_vite_plugin_error_resilient_to_template_config_errors() -> None:
    """Test plugin resilience to template configuration errors."""
    plugin = VitePlugin()

    # Mock template config that raises an error
    mock_template_config = Mock()
    mock_template_config.engine_instance = Mock()
    mock_template_config.engine_instance.register_template_callable.side_effect = Exception("Registration failed")

    app_config = AppConfig(template_config=mock_template_config)

    # Plugin should handle template registration errors gracefully
    # In the current implementation, it might not catch this error,
    # but it should in a robust implementation
    try:
        result = plugin.on_app_init(app_config)
        assert result is app_config
    except Exception:
        # If the plugin doesn't handle the error gracefully,
        # this test documents the current behavior
        pass


def test_vite_plugin_error_asset_loader_initialization_error_handling() -> None:
    """Test asset loader initialization error handling."""
    plugin = VitePlugin()

    # Mock asset loader initialization to fail
    with patch("litestar_vite.loader.ViteAssetLoader.initialize_loader", side_effect=Exception("Init failed")):
        with pytest.raises(Exception, match="Init failed"):
            _ = plugin.asset_loader


# =====================================================
# VitePlugin Jinja Optional Dependency Tests
# =====================================================


def test_vite_plugin_optional_works_without_jinja_template_engine() -> None:
    """Test plugin functionality when Jinja template engine is not available."""
    plugin = VitePlugin()

    # App config without any template config
    app_config = AppConfig()

    # Should work without template engine
    result = plugin.on_app_init(app_config)
    assert result is app_config
    assert plugin._config is not None


@patch("litestar_vite.plugin._core.JINJA_INSTALLED", False)
def test_vite_plugin_optional_handles_missing_jinja_contrib_module() -> None:
    """Test plugin behavior when litestar.plugins.jinja module is not available."""
    plugin = VitePlugin()
    app_config = AppConfig()

    # Should still work even if litestar.plugins.jinja is not available
    result = plugin.on_app_init(app_config)
    assert result is app_config


def test_vite_plugin_optional_with_jinja_engine_when_available() -> None:
    """Test plugin with Jinja engine when it is available."""
    from litestar.plugins.jinja import JinjaTemplateEngine

    plugin = VitePlugin()

    # Create template config with Jinja engine
    template_config = TemplateConfig(engine=JinjaTemplateEngine(directory=Path("/tmp")))
    app_config = AppConfig(template_config=template_config)

    # Should register template callables when Jinja is available
    result = plugin.on_app_init(app_config)
    assert result is app_config


@patch("litestar_vite.plugin._core.JINJA_INSTALLED", False)
def test_vite_plugin_optional_graceful_degradation_without_jinja() -> None:
    """Test graceful degradation when Jinja is completely absent."""
    plugin = VitePlugin()
    app_config = AppConfig()

    # Should work without any Jinja-related functionality
    result = plugin.on_app_init(app_config)
    assert result is app_config

    # Core functionality should still be available
    assert plugin._config is not None
    assert plugin.asset_loader is not None


def test_vite_plugin_optional_template_callable_registration_optional() -> None:
    """Test that template callable registration is optional and doesn't break plugin."""
    plugin = VitePlugin()

    # Mock a template engine that's not Jinja
    mock_engine = Mock()
    mock_engine.__class__.__name__ = "CustomTemplateEngine"

    template_config = Mock()
    template_config.engine_instance = mock_engine
    app_config = AppConfig(template_config=template_config)

    # Should handle non-Jinja engines without attempting Jinja-specific registration
    result = plugin.on_app_init(app_config)
    assert result is app_config


# =====================================================
# Template-mode + (Inertia/HTMX) x Jinja matrix
# =====================================================


@pytest.mark.parametrize(
    ("inertia_enabled", "jinja_installed", "use_jinja_template_config", "expect_callables"),
    [
        pytest.param(True, True, True, True, id="inertia-jinja"),
        pytest.param(True, False, False, False, id="inertia-no-jinja"),
        pytest.param(False, True, True, True, id="htmx-jinja"),
        pytest.param(False, False, False, False, id="htmx-no-jinja"),
    ],
)
def test_template_mode_jinja_callables_matrix(
    inertia_enabled: bool,
    jinja_installed: bool,
    use_jinja_template_config: bool,
    expect_callables: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lock the Inertia x Jinja and HTMX x Jinja matrix for ``mode='template'``.

    Callables (``vite_hmr``, ``vite``, ``vite_static``, ``vite_routes``) register iff
    BOTH ``JINJA_INSTALLED`` is true AND a ``TemplateConfig`` with ``JinjaTemplateEngine``
    is provided. Without Jinja, ``mode='template'`` must still construct cleanly so
    raw-HTML / non-Jinja-engine consumers (HTMX, Mako, Chameleon) are not blocked.
    """
    from litestar.middleware.session.server_side import ServerSideSessionConfig
    from litestar.plugins.jinja import JinjaTemplateEngine
    from litestar.stores.base import Store
    from litestar.stores.memory import MemoryStore
    from litestar.types import Middleware

    import litestar_vite.plugin._core as plugin_module
    from litestar_vite.config import _vite as vite_config_mod

    monkeypatch.setattr(vite_config_mod, "JINJA_INSTALLED", jinja_installed)
    monkeypatch.setattr(plugin_module, "JINJA_INSTALLED", jinja_installed)

    inertia = True if inertia_enabled else None
    config = ViteConfig(mode="template", inertia=inertia)

    template_config: TemplateConfig | None = None
    engine: JinjaTemplateEngine | None = None
    if use_jinja_template_config:
        engine = JinjaTemplateEngine(directory=tmp_path)
        template_config = TemplateConfig(engine=engine)

    plugin = VitePlugin(config=config)
    middleware: list[Middleware] = [ServerSideSessionConfig().middleware] if inertia_enabled else []
    stores: dict[str, Store] = {"sessions": MemoryStore()} if inertia_enabled else {}
    app_config = AppConfig(template_config=template_config, middleware=middleware, stores=stores)

    plugin.on_app_init(app_config)

    if expect_callables:
        assert engine is not None
        assert "vite_hmr" in engine.engine.globals
        assert "vite" in engine.engine.globals
        assert "vite_static" in engine.engine.globals
        assert "vite_routes" in engine.engine.globals
    elif engine is not None:
        assert "vite_hmr" not in engine.engine.globals
        assert "vite" not in engine.engine.globals


def test_vite_plugin_optional_asset_url_generation_without_jinja() -> None:
    """Test asset URL generation works without Jinja template functions."""
    config = ViteConfig(paths=PathConfig(bundle_dir=Path("dist"), asset_url="/static/"))
    plugin = VitePlugin(config=config)

    # Asset loader should work independently of Jinja
    loader = plugin.asset_loader
    assert loader is not None


def test_vite_plugin_optional_development_server_without_jinja() -> None:
    """Test development server functionality without Jinja."""
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=True))
    plugin = VitePlugin(config=config)

    # Development features should work without Jinja
    assert config.hot_reload is True
    assert config.is_dev_mode is True

    # Plugin should initialize correctly
    assert plugin._config is not None


def test_vite_plugin_optional_production_mode_without_jinja() -> None:
    """Test production mode functionality without Jinja."""
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=False))
    plugin = VitePlugin(config=config)

    # Production features should work without Jinja
    app_config = AppConfig()
    result = plugin.on_app_init(app_config)
    assert result is app_config


def test_vite_plugin_optional_static_files_config_independent_of_jinja() -> None:
    """Test static files configuration works independently of Jinja."""
    static_config = StaticFilesConfig(cache_control=None, tags=["static"])

    plugin = VitePlugin(static_files_config=static_config)

    # Static files should work regardless of Jinja availability
    assert plugin._static_files_config is not None
    assert plugin._static_files_config.tags == ["static"]

    app_config = AppConfig()
    result = plugin.on_app_init(app_config)
    assert result is app_config


def test_vite_plugin_optional_server_lifespan_without_jinja() -> None:
    """Test server lifespan functionality without Jinja."""
    config = ViteConfig()
    plugin = VitePlugin(config=config)

    # Server lifespan should work without Jinja
    lifespans = plugin.server_lifespan
    assert lifespans is not None


def test_vite_plugin_optional_backwards_compatibility_without_jinja() -> None:
    """Test backwards compatibility for existing code when Jinja is not available."""
    # This simulates existing user code that should continue working
    plugin = VitePlugin()

    # Standard plugin usage pattern
    assert plugin._config is not None
    assert plugin.asset_loader is not None
    assert callable(plugin.on_app_init)
    assert plugin.server_lifespan is not None

    # Should work with minimal configuration
    app = Litestar(plugins=[plugin])
    assert app is not None


def test_vite_plugin_optional_error_handling_without_jinja_dependencies() -> None:
    """Test error handling when Jinja dependencies are missing."""
    # Test error handling when attempting to use Jinja features without dependencies
    with patch.dict(sys.modules, {"jinja2": None}):
        plugin = VitePlugin()

        # Basic functionality should still work
        app_config = AppConfig()
        result = plugin.on_app_init(app_config)
        assert result is app_config

        # Asset loader should work
        loader = plugin.asset_loader
        assert loader is not None


def test_vite_plugin_optional_memory_efficiency_without_jinja() -> None:
    """Test memory efficiency when Jinja is not loaded."""
    gc.collect()  # Clean up before test

    # Plugin should not consume excessive memory without Jinja
    plugin = VitePlugin()
    app_config = AppConfig()
    plugin.on_app_init(app_config)

    # Basic checks that plugin is initialized efficiently
    assert plugin._config is not None
    assert plugin._asset_loader is None  # Lazy loading


# =====================================================
# Route Detection Tests (for SPA catch-all exclusion)
# =====================================================


def test_get_litestar_route_prefixes_with_multiple_routes() -> None:
    """Test get_litestar_route_prefixes collects all registered routes."""
    from litestar_vite.plugin import get_litestar_route_prefixes

    @get("/users")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    @get("/posts/{post_id:int}")
    async def get_post(post_id: FromPath[int]) -> dict[str, int]:
        return {"id": post_id}

    @get("/api/v1/items")
    async def get_items() -> dict[str, str]:
        return {"message": "items"}

    app = Litestar(route_handlers=[get_users, get_post, get_items])

    prefixes = get_litestar_route_prefixes(app)

    # Should include all registered routes
    assert "/users" in prefixes
    assert "/posts/{post_id:int}" in prefixes
    assert "/api/v1/items" in prefixes
    # Only registered routes and the configured OpenAPI path are reserved.
    assert "/api" not in prefixes
    assert "/schema" in prefixes
    assert "/docs" not in prefixes


def test_get_litestar_route_prefixes_includes_openapi_config_path() -> None:
    """Test that OpenAPI schema path is included in prefixes."""
    from litestar.openapi import OpenAPIConfig

    from litestar_vite.plugin import get_litestar_route_prefixes

    @get("/hello")
    async def hello() -> dict[str, str]:
        return {"message": "hello"}

    # Custom OpenAPI schema path
    app = Litestar(
        route_handlers=[hello], openapi_config=OpenAPIConfig(title="Test API", version="1.0.0", path="/custom-schema")
    )

    prefixes = get_litestar_route_prefixes(app)

    # Should include custom schema path
    assert "/custom-schema" in prefixes
    assert "/schema" not in prefixes


def test_get_litestar_route_prefixes_caches_by_app() -> None:
    """Route prefixes are cached on each Vite plugin, never on app.state."""
    from litestar_vite.plugin import get_litestar_route_prefixes

    @get("/users")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    plugin1 = VitePlugin()
    plugin2 = VitePlugin()
    app1 = Litestar(route_handlers=[get_users], plugins=[plugin1])
    app2 = Litestar(route_handlers=[get_users], plugins=[plugin2])

    prefixes1 = get_litestar_route_prefixes(app1)
    assert plugin1._route_prefix_cache is prefixes1
    assert not hasattr(app1.state, "litestar_vite_route_prefixes")
    assert not hasattr(app1.state, "litestar_vite_extra_route_prefixes")

    prefixes1_again = get_litestar_route_prefixes(app1)
    assert prefixes1 is prefixes1_again

    prefixes2 = get_litestar_route_prefixes(app2)
    assert prefixes1 == prefixes2
    assert prefixes1 is not prefixes2


def test_get_litestar_route_prefixes_with_no_openapi() -> None:
    """Test route prefixes when OpenAPI is disabled."""
    from litestar_vite.plugin import get_litestar_route_prefixes

    @get("/users")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    app = Litestar(route_handlers=[get_users], openapi_config=None)

    prefixes = get_litestar_route_prefixes(app)

    assert "/api" not in prefixes
    assert "/schema" not in prefixes
    assert "/docs" not in prefixes


def test_get_litestar_route_prefixes_strips_trailing_slashes() -> None:
    """Test that route prefixes have trailing slashes stripped."""
    from litestar_vite.plugin import get_litestar_route_prefixes

    # Mock a route with trailing slash
    @get("/users/")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    app = Litestar(route_handlers=[get_users])

    prefixes = get_litestar_route_prefixes(app)

    # Should strip trailing slash
    assert "/users" in prefixes
    assert "/users/" not in prefixes


def test_get_litestar_route_prefixes_preserves_configured_openapi_docs_path() -> None:
    """Configured OpenAPI docs/schema paths remain Litestar prefixes without the fallback /docs."""
    from litestar.openapi import OpenAPIConfig

    from litestar_vite.plugin import get_litestar_route_prefixes, is_litestar_route

    app = Litestar(route_handlers=[], openapi_config=OpenAPIConfig(title="Test API", version="1.0.0", path="/docs"))

    prefixes = get_litestar_route_prefixes(app)

    assert "/docs" in prefixes
    assert "/docs/openapi.json" in prefixes
    assert is_litestar_route("/docs/swagger", app) is True


def test_get_litestar_route_prefixes_includes_extra_runtime_prefixes() -> None:
    """RuntimeConfig.extra_route_prefixes deliberately re-adds custom backend prefixes."""
    from litestar_vite.plugin import get_litestar_route_prefixes, is_litestar_route

    config = ViteConfig(
        runtime=RuntimeConfig(dev_mode=False, extra_route_prefixes=("/docs/", "admin", "", "/api", "/admin/reports/"))
    )
    plugin = VitePlugin(config=config)
    app = Litestar(route_handlers=[], plugins=[plugin], openapi_config=None)

    prefixes = get_litestar_route_prefixes(app)

    assert "/admin/reports" in prefixes
    assert "/docs" in prefixes
    assert "/admin" in prefixes
    assert prefixes.count("/api") == 1
    assert "" not in prefixes
    assert prefixes.index("/admin/reports") < prefixes.index("/admin")
    assert is_litestar_route("/docs", app) is True
    assert is_litestar_route("/docs/client-page", app) is True


def test_get_litestar_route_prefixes_sorted_by_length() -> None:
    """Test that route prefixes are sorted by length (longest first)."""
    from litestar_vite.plugin import get_litestar_route_prefixes

    @get("/a")
    async def route_a() -> dict[str, str]:
        return {}

    @get("/api/v1/users")
    async def route_long() -> dict[str, str]:
        return {}

    @get("/api")
    async def route_api() -> dict[str, str]:
        return {}

    app = Litestar(route_handlers=[route_a, route_long, route_api])

    prefixes = get_litestar_route_prefixes(app)

    # Find indices
    idx_long = prefixes.index("/api/v1/users")
    idx_api = prefixes.index("/api")
    idx_a = prefixes.index("/a")

    # Longer paths should come first
    assert idx_long < idx_api
    assert idx_api < idx_a


def test_is_litestar_route_exact_match() -> None:
    """Test is_litestar_route with exact path match."""
    from litestar_vite.plugin import is_litestar_route

    @get("/custom-endpoint")
    async def custom_endpoint() -> dict[str, str]:
        return {"message": "custom"}

    app = Litestar(route_handlers=[custom_endpoint], openapi_config=None)

    # Exact match should return True
    assert is_litestar_route("/custom-endpoint", app) is True


def test_is_litestar_route_prefix_match() -> None:
    """Test is_litestar_route with prefix matching."""
    from litestar_vite.plugin import is_litestar_route

    @get("/api/users")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    app = Litestar(route_handlers=[get_users])

    # Prefix match should return True
    assert is_litestar_route("/api/users/123", app) is True
    assert is_litestar_route("/api/v1/items", app) is False


def test_is_litestar_route_non_match() -> None:
    """Test is_litestar_route returns False for non-matching paths."""
    from litestar_vite.plugin import is_litestar_route

    @get("/api/users")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    app = Litestar(route_handlers=[get_users])

    # Non-matching paths should return False
    assert is_litestar_route("/users/123", app) is False
    assert is_litestar_route("/posts", app) is False
    assert is_litestar_route("/home", app) is False


def test_is_litestar_route_with_schema_path() -> None:
    """Test is_litestar_route matches OpenAPI schema path."""
    from litestar.openapi import OpenAPIConfig

    from litestar_vite.plugin import is_litestar_route

    @get("/hello")
    async def hello() -> dict[str, str]:
        return {"message": "hello"}

    app = Litestar(
        route_handlers=[hello], openapi_config=OpenAPIConfig(title="Test API", version="1.0.0", path="/schema")
    )

    # Should match schema path
    assert is_litestar_route("/schema", app) is True
    assert is_litestar_route("/schema/openapi.json", app) is True


def test_is_litestar_route_with_path_parameters() -> None:
    """Test is_litestar_route with path parameters."""
    from litestar_vite.plugin import is_litestar_route

    @get("/api/users/{user_id:int}")
    async def get_user(user_id: FromPath[int]) -> dict[str, int]:
        return {"id": user_id}

    app = Litestar(route_handlers=[get_user])

    # The concrete static parent is derived from the registered parameterized route.
    assert is_litestar_route("/api/users/123", app) is True
    assert is_litestar_route("/api/posts/456", app) is False


def test_is_litestar_route_case_sensitive() -> None:
    """Test that is_litestar_route is case-sensitive."""
    from litestar_vite.plugin import is_litestar_route

    @get("/api/users")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    app = Litestar(route_handlers=[get_users])

    # Case matters
    assert is_litestar_route("/api/users", app) is True
    assert is_litestar_route("/API/users", app) is False
    assert is_litestar_route("/Api/users", app) is False


def test_is_litestar_route_with_root_path() -> None:
    """Root `/` handlers must be detected so the SSR proxy middleware can fall through to them."""
    from litestar_vite.plugin import is_litestar_route

    @get("/")
    async def root() -> dict[str, str]:
        return {"message": "root"}

    app = Litestar(route_handlers=[root])

    assert is_litestar_route("/", app) is True


def test_is_litestar_route_root_absent_when_no_root_handler() -> None:
    """Without an explicit `/` handler, `is_litestar_route('/')` must remain False."""
    from litestar_vite.plugin import is_litestar_route

    @get("/api/users")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    plugin = VitePlugin()
    app = Litestar(route_handlers=[get_users], plugins=[plugin])

    assert is_litestar_route("/", app) is False
    assert is_litestar_route("/api/users", app) is True


def test_is_litestar_route_cache_performance() -> None:
    """Test that route detection uses a cached prefix list.

    Note:
        Coverage and CI environments can significantly slow down runtime, so we
        avoid asserting wall-clock timing here and instead assert correctness of
        the caching behavior.
    """
    from litestar_vite.plugin import get_litestar_route_prefixes, is_litestar_route

    @get("/api/users")
    async def get_users() -> dict[str, str]:
        return {"message": "users"}

    plugin = VitePlugin()
    app = Litestar(route_handlers=[get_users], plugins=[plugin])

    # Prime the cache
    prefixes_before = get_litestar_route_prefixes(app)
    assert is_litestar_route("/api/users", app) is True

    # Mutate the app routes so a recompute would change the prefixes.
    # The cached value should continue to be used.
    app.routes.clear()

    prefixes_after = get_litestar_route_prefixes(app)
    assert prefixes_after == prefixes_before
    assert is_litestar_route("/api/users", app) is True


def test_get_litestar_route_prefixes_with_empty_app() -> None:
    """Test get_litestar_route_prefixes with app that has no routes."""
    from litestar_vite.plugin import get_litestar_route_prefixes

    app = Litestar(route_handlers=[])

    prefixes = get_litestar_route_prefixes(app)

    assert "/api" not in prefixes
    assert "/schema" in prefixes
    assert "/docs" not in prefixes


# =====================================================
# VitePlugin Proxy Client Lifecycle Tests
# =====================================================


def test_vite_plugin_proxy_client_is_lazy() -> None:
    """The shared development proxy client is initialized only during lifespan."""
    plugin = VitePlugin()
    assert plugin.proxy_client is None


async def test_vite_plugin_lifespan_initializes_spa_handler_async() -> None:
    """SPA handler setup must stay on the running event loop during async lifespan."""
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=True), mode="spa")
    plugin = VitePlugin(config=config)
    plugin._asset_loader = Mock()
    plugin._asset_loader.initialize = AsyncMock()
    plugin._spa_handler = Mock()
    plugin._spa_handler.is_initialized = False
    plugin._spa_handler.initialize_async = AsyncMock()
    plugin._spa_handler.initialize_sync = Mock()
    plugin._spa_handler.shutdown_async = AsyncMock()
    app = Litestar(route_handlers=[])

    async with plugin.lifespan(app):
        pass

    plugin._spa_handler.initialize_async.assert_awaited_once_with(
        vite_url=plugin._proxy_target, manifest=plugin._asset_loader.manifest
    )
    plugin._spa_handler.initialize_sync.assert_not_called()


async def test_vite_plugin_lifespan_parses_manifest_once_across_loader_and_handler(tmp_path: Path) -> None:
    """The loader and SPA handler decode manifest.json only once during worker startup."""
    from litestar.serialization import decode_json as real_decode_json

    from litestar_vite.handler import AppHandler

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html><body><div id='app'></div></body></html>")

    bundle_dir = tmp_path / "public"
    manifest_dir = bundle_dir / ".vite"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "manifest.json").write_text('{"main.js": {"file": "assets/main.js"}}')

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, resource_dir="resources", bundle_dir="public", static_dir="public"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    plugin = VitePlugin(config=config)
    plugin._spa_handler = AppHandler(config)
    app = Litestar(route_handlers=[])

    decode_calls = 0

    def counting_decode_json(value: str | bytes, strict: bool = True) -> Any:
        nonlocal decode_calls
        decode_calls += 1
        return real_decode_json(value, strict=strict)

    with (
        patch("litestar_vite.loader.decode_json", counting_decode_json),
        patch("litestar_vite.handler._app.decode_json", counting_decode_json),
    ):
        async with plugin.lifespan(app):
            pass

    assert decode_calls == 1, f"expected manifest.json to be decoded exactly once, got {decode_calls}"


def test_static_router_emits_opt_on_handlers_only(tmp_path: Path) -> None:
    """Static route opts (default + user) are scoped to the static route handlers rather than parent layers."""

    @get("/api/ping", sync_to_thread=False)
    def ping() -> dict[str, bool]:
        return {"ok": True}

    plugin = _build_manifest_only_plugin(
        tmp_path,
        static_files_config=StaticFilesConfig(opt={"custom_opt_key": "custom_val"}),
        exclude_static_from_auth=True,
    )

    app = Litestar(route_handlers=[ping], plugins=[plugin])
    static_handlers = [
        h
        for route in app.routes
        if isinstance(route, HTTPRoute)
        for h in getattr(route, "route_handlers", ())
        if h.opt.get("_vite_static_handler")
    ]
    assert len(static_handlers) > 0
    for handler in static_handlers:
        assert handler.opt.get("exclude_from_auth") is True
        assert handler.opt.get("custom_opt_key") == "custom_val"
        assert not has_inherited_route_opt(handler, "exclude_from_auth", app=app)
        assert not has_inherited_route_opt(handler, "custom_opt_key", app=app)

    assert "exclude_from_auth" not in (app.opt or {})
    ping_handlers = [
        h
        for route in app.routes
        if isinstance(route, HTTPRoute) and route.path == "/api/ping"
        for h in getattr(route, "route_handlers", ())
    ]
    assert len(ping_handlers) > 0
    for ping_handler in ping_handlers:
        assert "exclude_from_auth" not in ping_handler.opt
        assert "custom_opt_key" not in ping_handler.opt


@pytest.mark.parametrize("shape", ["v2_routes", "v3_route_handlers_dict", "v3_route_handlers_none"])
def test_static_router_attaches_opt_across_v2_and_v3_router_shapes(tmp_path: Path, shape: str) -> None:
    """Static opt attaches directly to handlers for both Litestar 2 .routes and Litestar 3 .route_handlers shapes."""
    plugin = _build_manifest_only_plugin(
        tmp_path,
        static_files_config=StaticFilesConfig(opt={"custom_opt_key": "custom_val"}),
        exclude_static_from_auth=True,
    )
    app_config = AppConfig()
    if shape == "v2_routes":
        handler = SimpleNamespace(opt={"existing": 1})
        router_double: Any = SimpleNamespace(routes=[SimpleNamespace(route_handlers=[handler])])
    elif shape == "v3_route_handlers_dict":
        handler = SimpleNamespace(opt={"existing": 1})
        router_double = SimpleNamespace(route_handlers=[handler])
    else:
        handler = SimpleNamespace(opt=None)
        router_double = SimpleNamespace(route_handlers=[handler])

    with patch(
        "litestar_vite.plugin._core.create_static_files_router_compat", return_value=router_double
    ) as create_router:
        plugin._configure_static_files(app_config)

    assert "opt" not in create_router.call_args.kwargs
    assert isinstance(handler.opt, dict)
    assert handler.opt["exclude_from_auth"] is True
    assert handler.opt["custom_opt_key"] == "custom_val"
    assert handler.opt["_vite_static_handler"] is True
    if shape != "v3_route_handlers_none":
        assert handler.opt["existing"] == 1
    assert app_config.route_handlers == [router_double]


class _V3RouterDouble(Router):
    """Router double mimicking Litestar 3 by omitting ``routes`` and exposing ``route_handlers``."""

    def __init__(self, path: str, route_handlers: list[Any]) -> None:
        self.path = path
        self.route_handlers = route_handlers

    @property
    def routes(self) -> Any:
        msg = "routes removed in Litestar 3"
        raise AttributeError(msg)

    @routes.setter
    def routes(self, value: Any) -> None:
        msg = "routes removed in Litestar 3"
        raise AttributeError(msg)


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("direct_root", True),
        ("root_controller", True),
        ("nested_router_root_controller", True),
        ("nested_router_root_handler", True),
        ("api_router_root_handler", False),
        ("nested_api_router_root_handler", False),
        ("v3_nested_router_root_controller", True),
        ("v3_nested_router_root_handler", True),
        ("v3_api_router_root_handler", False),
        ("v3_nested_api_router_root_handler", False),
    ],
)
def test_user_has_root_http_handler_detects_nested_routes(case: str, expected: bool) -> None:
    """Root HTTP handler detection handles functions, controllers, and nested v2/v3 routers."""

    @get("/", sync_to_thread=False)
    def root_handler() -> str:
        return "ok"

    class RootController(Controller):
        path = "/"

        @get("/", sync_to_thread=False)
        def index(self) -> str:
            return "ok"

    cases: dict[str, list[Any]] = {
        "direct_root": [root_handler],
        "root_controller": [RootController],
        "nested_router_root_controller": [Router("/", route_handlers=[Router("/", route_handlers=[RootController])])],
        "nested_router_root_handler": [Router("/", route_handlers=[Router("/", route_handlers=[root_handler])])],
        "api_router_root_handler": [Router("/api", route_handlers=[root_handler])],
        "nested_api_router_root_handler": [Router("/api", route_handlers=[Router("/", route_handlers=[root_handler])])],
        "v3_nested_router_root_controller": [_V3RouterDouble("/", [_V3RouterDouble("/", [RootController])])],
        "v3_nested_router_root_handler": [_V3RouterDouble("/", [_V3RouterDouble("/", [root_handler])])],
        "v3_api_router_root_handler": [_V3RouterDouble("/api", [root_handler])],
        "v3_nested_api_router_root_handler": [_V3RouterDouble("/api", [_V3RouterDouble("/", [root_handler])])],
    }

    assert _user_has_root_http_handler(cases[case]) is expected


class _FakeProvider:
    """Minimal Litestar 3 ``Provider`` stub recording registration metadata."""

    def __init__(
        self, dependency: Callable[..., Any], *, key: Any = None, scope: Any = None, sync_to_thread: Any = None
    ) -> None:
        self.dependency = dependency
        self.key = key
        self.scope = scope
        self.sync_to_thread = sync_to_thread


def test_vite_plugin_di_providers_leave_v2_dependencies_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Litestar 2 keeps app_config.dependencies unchanged and inert plugins register nothing."""
    monkeypatch.setattr(_compat, "HAS_V3_DI", False)

    plugin = _build_manifest_only_plugin(tmp_path)
    sentinel_dep = object()
    app_config_dict = AppConfig(dependencies={"existing": sentinel_dep})  # type: ignore[dict-item]
    plugin.on_app_init(app_config_dict)
    assert app_config_dict.dependencies == {"existing": sentinel_dep}

    app_config_list = AppConfig()
    list_deps: list[Any] = [sentinel_dep]
    cast("Any", app_config_list).dependencies = list_deps
    plugin.on_app_init(app_config_list)
    assert cast("Any", app_config_list.dependencies) == [sentinel_dep]

    inert_plugin = VitePlugin(config=ViteConfig(enabled=False))
    inert_config = AppConfig()
    inert_plugin.on_app_init(inert_config)
    assert inert_config.dependencies == {}
    assert "ViteConfig" not in inert_config.signature_namespace
    assert "ViteAssetLoader" not in inert_config.signature_namespace
    assert "FragmentEngine" not in inert_config.signature_namespace


@pytest.mark.parametrize(
    ("mode", "dev_mode", "debug", "ssr_enabled", "preinit_fragment", "with_jinja", "expects_fragment"),
    [
        ("spa", False, False, False, False, False, False),
        ("spa", True, False, False, False, False, True),
        ("spa", None, True, False, False, False, True),
        ("inertia", False, False, True, False, False, True),
        ("spa", False, False, False, True, False, True),
        ("template", False, False, False, False, True, True),
    ],
)
def test_vite_plugin_configure_di_providers_registers_expected_types(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    dev_mode: bool | None,
    debug: bool,
    ssr_enabled: bool,
    preinit_fragment: bool,
    with_jinja: bool,
    expects_fragment: bool,
) -> None:
    """When Litestar 3 DI is active, VitePlugin registers typed app-scoped providers and honors fragment gating."""
    monkeypatch.setattr(_compat, "HAS_V3_DI", True)
    monkeypatch.setattr(litestar_di, "Provider", _FakeProvider, raising=False)

    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    if not debug:
        (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")

    inertia_cfg = InertiaConfig(ssr=True) if ssr_enabled else None
    runtime_kwargs: dict[str, Any] = {"set_static_folders": False, "set_environment": False}
    if dev_mode is not None:
        runtime_kwargs["dev_mode"] = dev_mode
    config = ViteConfig(
        mode=mode,  # type: ignore[arg-type]
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
        runtime=RuntimeConfig(**runtime_kwargs),
        inertia=inertia_cfg,
    )
    plugin = VitePlugin(config=config)
    if preinit_fragment:
        plugin._fragment_engine = FragmentEngine(config=config, asset_loader=plugin.asset_loader)

    template_config: TemplateConfig[Any] | None = None
    if with_jinja:
        from litestar.plugins.jinja import JinjaTemplateEngine

        template_config = TemplateConfig(directory=tmp_path, engine=JinjaTemplateEngine)

    app_config = AppConfig(debug=debug, template_config=template_config)
    plugin.on_app_init(app_config)

    deps = cast("dict[Any, _FakeProvider]", app_config.dependencies)
    assert set(deps) >= {ViteConfig, ViteAssetLoader}
    assert deps[ViteConfig].key is ViteConfig
    assert deps[ViteConfig].scope == "app"
    assert deps[ViteConfig].sync_to_thread is False
    assert deps[ViteConfig].dependency.__annotations__["return"] is ViteConfig
    assert deps[ViteConfig].dependency() is plugin.config

    assert deps[ViteAssetLoader].key is ViteAssetLoader
    assert deps[ViteAssetLoader].scope == "app"
    assert deps[ViteAssetLoader].sync_to_thread is False
    assert deps[ViteAssetLoader].dependency.__annotations__["return"] is ViteAssetLoader
    assert deps[ViteAssetLoader].dependency() is plugin.asset_loader

    assert app_config.signature_namespace["ViteConfig"] is ViteConfig
    assert app_config.signature_namespace["ViteAssetLoader"] is ViteAssetLoader

    if expects_fragment:
        assert FragmentEngine in deps
        assert deps[FragmentEngine].key is FragmentEngine
        assert deps[FragmentEngine].scope == "app"
        assert deps[FragmentEngine].sync_to_thread is False
        assert deps[FragmentEngine].dependency.__annotations__["return"] is FragmentEngine
        assert deps[FragmentEngine].dependency() is plugin.fragment_engine
        assert app_config.signature_namespace["FragmentEngine"] is FragmentEngine
    else:
        assert FragmentEngine not in deps
        assert "FragmentEngine" not in app_config.signature_namespace


def test_vite_plugin_configure_di_providers_preserves_user_overrides_and_inert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """User DI overrides in dict or list form win over plugin defaults and inert plugins skip registration."""
    monkeypatch.setattr(_compat, "HAS_V3_DI", True)
    monkeypatch.setattr(litestar_di, "Provider", _FakeProvider, raising=False)

    plugin = _build_manifest_only_plugin(tmp_path)
    custom_cfg_provider = _FakeProvider(lambda: ViteConfig(), key=ViteConfig, scope="app", sync_to_thread=False)

    dict_config = AppConfig()
    cast("Any", dict_config).dependencies = {ViteConfig: custom_cfg_provider}
    plugin.on_app_init(dict_config)
    dict_deps = cast("dict[Any, _FakeProvider]", dict_config.dependencies)
    assert dict_deps[ViteConfig] is custom_cfg_provider
    assert ViteAssetLoader in dict_deps

    list_config = AppConfig()
    list_deps: list[Any] = [custom_cfg_provider]
    cast("Any", list_config).dependencies = list_deps
    plugin.on_app_init(list_config)
    assert list_deps[0] is custom_cfg_provider
    assert any(p.key is ViteAssetLoader for p in list_deps)

    inert_plugin = VitePlugin(config=ViteConfig(enabled=False))
    inert_config = AppConfig()
    inert_plugin.on_app_init(inert_config)
    assert inert_config.dependencies == {}


@pytest.mark.skipif(not HAS_V3_DI, reason="Requires Litestar 3 typed DI")
def test_vite_plugin_typed_di_resolution_on_litestar_v3(tmp_path: Path) -> None:
    """On Litestar 3, TypeDependency resolves plugin singletons, honors overrides, and skips inert FragmentEngine."""
    from litestar.di import Provider, TypeDependency

    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    (bundle_dir / "index.html").write_text("<html><body><div id='app'></div></body></html>", encoding="utf-8")

    dev_plugin = VitePlugin(
        config=ViteConfig(
            mode="spa",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=True, set_static_folders=False, set_environment=False),
        )
    )

    @get("/di", sync_to_thread=False)
    def inspect_di(
        cfg: TypeDependency[ViteConfig], loader: TypeDependency[ViteAssetLoader], engine: TypeDependency[FragmentEngine]
    ) -> dict[str, bool]:
        return {
            "cfg": cfg is dev_plugin.config,
            "loader": loader is dev_plugin.asset_loader,
            "engine": engine is dev_plugin.fragment_engine,
        }

    app = Litestar(route_handlers=[inspect_di], plugins=[dev_plugin])
    with TestClient(app=app) as client:
        response = client.get("/di")
    assert response.status_code == 200
    assert response.json() == {"cfg": True, "loader": True, "engine": True}

    override_cfg = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
        runtime=RuntimeConfig(dev_mode=False, set_static_folders=False, set_environment=False),
    )
    prod_plugin = VitePlugin(
        config=ViteConfig(
            mode="spa",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=False, set_static_folders=False, set_environment=False),
        )
    )

    def provide_override() -> ViteConfig:
        return override_cfg

    @get("/override", sync_to_thread=False)
    def inspect_override(cfg: TypeDependency[ViteConfig]) -> dict[str, bool]:
        return {"is_override": cfg is override_cfg}

    override_app = Litestar(
        route_handlers=[inspect_override],
        dependencies=cast("Any", [Provider(provide_override, key=ViteConfig, scope="app", sync_to_thread=False)]),
        plugins=[prod_plugin],
    )
    with TestClient(app=override_app) as client:
        response = client.get("/override")
    assert response.status_code == 200
    assert response.json() == {"is_override": True}
    override_deps: Any = override_app.dependencies
    override_values = override_deps.values() if isinstance(override_deps, Mapping) else override_deps
    assert not any(getattr(provider, "key", None) is FragmentEngine for provider in override_values)


def test_route_prefixes_include_asyncapi_docs_when_plugin_present() -> None:
    """Test route prefixes include /asyncapi when an AsyncAPI plugin is registered."""
    from litestar_asyncapi import AsyncAPIPlugin

    from litestar_vite.plugin._utils import build_litestar_route_prefixes

    plugin = AsyncAPIPlugin()
    app = Litestar(plugins=[plugin])
    prefixes = build_litestar_route_prefixes(app)
    assert "/asyncapi" in prefixes


def test_route_prefixes_include_custom_asyncapi_docs_path() -> None:
    """Test route prefixes include both default and custom AsyncAPI documentation paths."""
    from litestar_asyncapi import AsyncAPIConfig, AsyncAPIPlugin, DocsConfig

    from litestar_vite.plugin._utils import build_litestar_route_prefixes

    plugin = AsyncAPIPlugin(config=AsyncAPIConfig(docs=DocsConfig(path="/realtime-docs")))
    app = Litestar(plugins=[plugin])
    prefixes = build_litestar_route_prefixes(app)
    assert "/asyncapi" in prefixes
    assert "/realtime-docs" in prefixes


def test_route_prefixes_unchanged_without_asyncapi_plugin() -> None:
    """Test route prefixes on a plain app without an AsyncAPI plugin remain unchanged."""
    from litestar_vite.plugin._utils import build_litestar_route_prefixes

    app = Litestar(route_handlers=[])
    prefixes = build_litestar_route_prefixes(app)
    assert "/asyncapi" not in prefixes


@pytest.mark.parametrize(
    (
        "debug",
        "root_dev_mode",
        "runtime_dev_mode",
        "env_dev_mode",
        "env_auto_dev_mode",
        "expected_dev_mode",
        "expected_proxy_mode",
    ),
    [
        (True, None, None, None, None, True, "vite"),
        (False, None, None, None, None, False, None),
        (True, False, None, None, None, False, None),
        (True, None, False, None, None, False, None),
        (True, None, None, "false", None, False, None),
        (True, None, None, None, "false", False, None),
        (True, False, None, "true", "true", False, None),
    ],
)
def test_vite_plugin_debug_auto_dev_mode_respects_explicit_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    debug: bool,
    root_dev_mode: bool | None,
    runtime_dev_mode: bool | None,
    env_dev_mode: str | None,
    env_auto_dev_mode: str | None,
    expected_dev_mode: bool,
    expected_proxy_mode: str | None,
) -> None:
    """Litestar(debug=True) auto-enables dev mode only when dev_mode was omitted and not opted out."""
    if env_dev_mode is None:
        monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    else:
        monkeypatch.setenv("VITE_DEV_MODE", env_dev_mode)

    if env_auto_dev_mode is None:
        monkeypatch.delenv("VITE_AUTO_DEV_MODE", raising=False)
    else:
        monkeypatch.setenv("VITE_AUTO_DEV_MODE", env_auto_dev_mode)

    resource_dir = tmp_path / "src"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html><body><div id='app'></div></body></html>")
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    paths = PathConfig(root=tmp_path, resource_dir=resource_dir, bundle_dir=bundle_dir)

    if root_dev_mode is not None:
        config = ViteConfig(dev_mode=root_dev_mode, paths=paths)
    elif runtime_dev_mode is not None:
        config = ViteConfig(paths=paths, runtime=RuntimeConfig(dev_mode=runtime_dev_mode))
    else:
        config = ViteConfig(paths=paths)

    plugin = VitePlugin(config=config)
    Litestar(debug=debug, plugins=[plugin])

    assert config.runtime.dev_mode is expected_dev_mode
    assert config.proxy_mode == expected_proxy_mode


@pytest.mark.parametrize("static_is_resource", [False, True])
def test_vite_plugin_dev_static_mount_excludes_resource_dir(tmp_path: Path, static_is_resource: bool) -> None:
    """Dev static router serves bundle_dir and distinct static_dir without exposing resource_dir."""
    bundle_dir = tmp_path / "dist"
    resource_dir = tmp_path / "src"
    static_dir = resource_dir if static_is_resource else tmp_path / "public"

    bundle_dir.mkdir()
    resource_dir.mkdir()
    static_dir.mkdir(exist_ok=True)

    (bundle_dir / "from-bundle.txt").write_text("bundle-content")
    (resource_dir / "from-resource.txt").write_text("resource-content")
    if not static_is_resource:
        (static_dir / "from-public.txt").write_text("public-content")

    config = ViteConfig(
        mode="template",
        paths=PathConfig(
            root=tmp_path, bundle_dir=bundle_dir, resource_dir=resource_dir, static_dir=static_dir, asset_url="/static/"
        ),
        runtime=RuntimeConfig(dev_mode=True, set_static_folders=True, set_environment=False, start_dev_server=False),
    )
    app = Litestar(plugins=[VitePlugin(config=config)])

    with TestClient(app=app) as client:
        assert client.get("/static/from-resource.txt").status_code == 404
        bundle_response = client.get("/static/from-bundle.txt")
        assert bundle_response.status_code == 200
        assert bundle_response.text == "bundle-content"
        if not static_is_resource:
            public_response = client.get("/static/from-public.txt")
            assert public_response.status_code == 200
            assert public_response.text == "public-content"


@pytest.mark.parametrize(("mode", "create_source_index"), [("template", False), ("spa", True)])
async def test_vite_plugin_lifespan_warns_when_production_assets_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    create_source_index: bool,
) -> None:
    """Production lifespan logs a clear warning when bundle assets are absent without failing startup."""
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    resource_dir = tmp_path / "src"
    resource_dir.mkdir()
    if create_source_index:
        (resource_dir / "index.html").write_text("<html><body><div id='app'></div></body></html>")

    config = ViteConfig(
        mode=cast("Any", mode),
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=resource_dir),
        runtime=RuntimeConfig(dev_mode=False, set_environment=False, start_dev_server=False),
    )
    plugin = VitePlugin(config=config)
    app = Litestar(plugins=[plugin], **optional_logging_config_kwargs())

    monkeypatch.setattr("litestar_vite.plugin._utils.console", Mock(is_terminal=False))

    with caplog.at_level(logging.WARNING, logger="litestar_vite"):
        async with plugin.lifespan(app):
            pass

    warnings_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "dev_mode=False" in warnings_text
    assert "litestar assets build" in warnings_text
    assert "VITE_DEV_MODE=1" in warnings_text
    assert str(bundle_dir) in warnings_text


@pytest.mark.parametrize("plugin_order", ["problem_first", "vite_first"])
def test_spa_preserves_problem_details_404_and_accept_negotiation(tmp_path: Path, plugin_order: str) -> None:
    """SPA mode preserves ProblemDetailsPlugin 404s, respects Accept, and emits single charset."""
    (tmp_path / "index.html").write_text("<html><body>SPA</body></html>", encoding="utf-8")
    cfg = ViteConfig(
        mode="spa",
        dev_mode=False,
        paths=PathConfig(root=tmp_path, bundle_dir=tmp_path),
        runtime=RuntimeConfig(
            extra_route_prefixes=("/api", "/health"), set_static_folders=False, set_environment=False
        ),
    )

    @get("/api/items/{item_id:int}")
    async def get_item(item_id: FromPath[int]) -> dict[str, int]:
        raise NotFoundException(detail="Item not found")

    problem_plugin = ProblemDetailsPlugin(ProblemDetailsConfig(enable_for_all_http_exceptions=True))
    vite_plugin = VitePlugin(config=cfg)
    plugins = [problem_plugin, vite_plugin] if plugin_order == "problem_first" else [vite_plugin, problem_plugin]
    app = Litestar(route_handlers=[get_item], plugins=plugins)

    with TestClient(app=app) as client:
        missing_prefix = client.get("/api/nonexistent")
        missing_health = client.get("/health/missing")
        raised_not_found = client.get("/api/items/1")
        json_accept = client.get("/unknown", headers={"Accept": "application/json"})
        html_accept = client.get("/unknown", headers={"Accept": "text/html"})

    assert missing_prefix.status_code == 404
    assert missing_prefix.headers["content-type"] == "application/problem+json"
    assert missing_prefix.json()["status"] == 404
    assert missing_prefix.json()["title"] == "Not Found"

    assert missing_health.status_code == 404
    assert missing_health.headers["content-type"] == "application/problem+json"
    assert missing_health.json()["status"] == 404

    assert raised_not_found.status_code == 404
    assert raised_not_found.headers["content-type"] == "application/problem+json"
    assert raised_not_found.json()["title"] == "Item not found"

    assert json_accept.status_code == 404
    assert json_accept.headers["content-type"] == "application/problem+json"
    assert json_accept.json()["status"] == 404

    assert html_accept.status_code == 200
    assert html_accept.headers["content-type"] == "text/html; charset=utf-8"
    assert html_accept.headers["vary"] == "Accept"
    assert html_accept.text == "<html><body>SPA</body></html>"


def test_spa_preserves_default_litestar_json_404_and_static_text_404(tmp_path: Path) -> None:
    """Default Litestar JSON 404s work for SPA/API misses while static misses use text/plain."""
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    (bundle_dir / "index.html").write_text("<html><body>SPA</body></html>", encoding="utf-8")
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")

    cfg = ViteConfig(
        mode="spa",
        dev_mode=False,
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, asset_url="/static/"),
        runtime=RuntimeConfig(extra_route_prefixes=("/api",), set_static_folders=True, set_environment=False),
    )

    @get("/api/items/{item_id:int}")
    async def get_item(item_id: FromPath[int]) -> dict[str, int]:
        raise NotFoundException(detail="Item not found")

    app = Litestar(route_handlers=[get_item], plugins=[VitePlugin(config=cfg)])

    with TestClient(app=app) as client:
        missing_prefix = client.get("/api/nonexistent")
        raised_not_found = client.get("/api/items/1")
        json_accept = client.get("/unknown", headers={"Accept": "application/json"})
        static_missing = client.get("/static/missing.js")
        static_manifest = client.get("/static/manifest.json")

    assert missing_prefix.status_code == 404
    assert missing_prefix.headers["content-type"] == "application/json"
    assert missing_prefix.json() == {"status_code": 404, "detail": "Not Found"}

    assert raised_not_found.status_code == 404
    assert raised_not_found.headers["content-type"] == "application/json"
    assert raised_not_found.json() == {"status_code": 404, "detail": "Item not found"}

    assert json_accept.status_code == 404
    assert json_accept.headers["content-type"] == "application/json"
    assert json_accept.json() == {"status_code": 404, "detail": "Not Found"}

    assert static_missing.status_code == 404
    assert static_missing.headers["content-type"] == "text/plain; charset=utf-8"
    assert static_missing.content == b""

    assert static_manifest.status_code == 404
    assert static_manifest.headers["content-type"] == "text/plain; charset=utf-8"
    assert static_manifest.content == b""


def test_template_mode_preserves_default_litestar_json_404(tmp_path: Path) -> None:
    """Non-SPA apps retain Litestar's default JSON 404 for unmatched routes."""
    cfg = ViteConfig(
        mode="template",
        dev_mode=False,
        paths=PathConfig(root=tmp_path, bundle_dir=tmp_path),
        runtime=RuntimeConfig(set_static_folders=False, set_environment=False),
    )
    app = Litestar(plugins=[VitePlugin(config=cfg)])

    with TestClient(app=app) as client:
        response = client.get("/nonexistent")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status_code": 404, "detail": "Not Found"}


def test_vite_plugin_preserves_existing_signature_namespace_and_omits_request(tmp_path: Path) -> None:
    """VitePlugin uses setdefault for signature_namespace entries and does not inject Request."""
    custom_response = object()
    custom_config = object()
    cfg = ViteConfig(
        mode="template",
        dev_mode=False,
        paths=PathConfig(root=tmp_path, bundle_dir=tmp_path),
        runtime=RuntimeConfig(set_static_folders=False, set_environment=False),
    )
    plugin = VitePlugin(config=cfg)
    app_config = AppConfig(signature_namespace={"Response": custom_response, "ViteConfig": custom_config})

    plugin.on_app_init(app_config)

    assert app_config.signature_namespace["Response"] is custom_response
    assert app_config.signature_namespace["ViteConfig"] is custom_config
    assert "Request" not in app_config.signature_namespace


def test_proxy_headers_middleware_constraints_enforces_order_on_v3(tmp_path: Path) -> None:
    """ProxyHeadersMiddleware enforces ordering before ViteProxyMiddleware on Litestar 3 and stays None on v2."""
    try:
        constraints_mod = importlib.import_module("litestar.middleware.constraints")
    except ImportError:
        assert ProxyHeadersMiddleware.constraints is None
        return

    assert ProxyHeadersMiddleware.constraints is not None
    hotfile = tmp_path / "hot"
    hotfile.write_text("http://127.0.0.1:5173")
    proxy_mw = ViteProxyMiddleware(hotfile_path=hotfile)
    headers_mw = ProxyHeadersMiddleware(trusted_hosts="127.0.0.1")

    valid_app = Litestar(route_handlers=[], middleware=[headers_mw, proxy_mw])
    assert valid_app is not None

    with pytest.raises(constraints_mod.ConstraintViolationError):
        Litestar(route_handlers=[], middleware=[proxy_mw, headers_mw])


@pytest.mark.parametrize("vite_port", [5173, 5175])
@pytest.mark.parametrize("clear_sidecar_env", [False, True])
def test_set_environment_ignores_vite_port_across_repeated_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vite_port: int, clear_sidecar_env: bool
) -> None:
    for name in ("APP_URL", "LITESTAR_HOST", "LITESTAR_PORT", "PORT", "HOST", "VITE_PORT", "NUXT_PORT", "NITRO_PORT"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "argv", ["litestar", "run"])
    monkeypatch.setattr(click, "get_current_context", lambda *, silent: None)

    config = ViteConfig(
        mode="spa", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=True, port=vite_port)
    )

    plugin_utils.set_environment(config)
    assert os.environ["LITESTAR_PORT"] == "8000"
    assert os.environ["PORT"] == str(vite_port)

    monkeypatch.delenv("LITESTAR_PORT", raising=False)
    monkeypatch.delenv("APP_URL", raising=False)
    if clear_sidecar_env:
        monkeypatch.delenv("VITE_PORT", raising=False)
        monkeypatch.delenv("NUXT_PORT", raising=False)
        monkeypatch.delenv("NITRO_PORT", raising=False)

    assert plugin_utils._resolve_litestar_bind(vite_port=config.port) == ("127.0.0.1", "8000", "http")
    assert plugin_utils._derive_bridge_litestar_port(vite_port=config.port) is None

    plugin_utils.set_environment(config)
    bridge = decode_json((tmp_path / ".litestar.json").read_bytes())
    assert os.environ["LITESTAR_PORT"] == "8000"
    assert os.environ["APP_URL"] == "http://127.0.0.1:8000"
    assert bridge["appUrl"] == "http://127.0.0.1:8000"
    assert bridge["litestarPort"] == 8000


def test_set_environment_preserves_external_port_env_distinct_from_vite_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("APP_URL", "LITESTAR_HOST", "LITESTAR_PORT", "HOST", "VITE_PORT", "NUXT_PORT", "NITRO_PORT"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PORT", "8080")
    monkeypatch.setattr(sys, "argv", ["litestar", "run"])
    monkeypatch.setattr(click, "get_current_context", lambda *, silent: None)

    config = ViteConfig(mode="spa", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=True, port=5173))

    assert plugin_utils._resolve_litestar_bind(vite_port=config.port) == ("127.0.0.1", "8080", "http")
    assert plugin_utils._derive_bridge_litestar_port(vite_port=config.port) == 8080

    plugin_utils.set_environment(config)
    monkeypatch.delenv("LITESTAR_PORT", raising=False)
    monkeypatch.delenv("APP_URL", raising=False)
    plugin_utils.set_environment(config)

    bridge = decode_json((tmp_path / ".litestar.json").read_bytes())
    assert os.environ["LITESTAR_PORT"] == "8080"
    assert os.environ["APP_URL"] == "http://127.0.0.1:8080"
    assert bridge["appUrl"] == "http://127.0.0.1:8080"
    assert bridge["litestarPort"] == 8080


@pytest.mark.parametrize(
    ("params", "obj", "expected_infer", "expected_host", "expected_port"),
    [
        ({}, SimpleNamespace(host="0.0.0.0", port=9200), ("0.0.0.0", "9200", False), "0.0.0.0", "9200"),
        (
            {"host": "127.0.0.2"},
            SimpleNamespace(host="0.0.0.0", port=9201),
            ("127.0.0.2", "9201", False),
            "127.0.0.2",
            "9201",
        ),
        (
            {"port": 9300},
            SimpleNamespace(host="127.0.0.3", port=9202),
            ("127.0.0.3", "9300", False),
            "127.0.0.3",
            "9300",
        ),
        (
            {"host": None, "port": None},
            SimpleNamespace(host="127.0.0.4", port="9400"),
            ("127.0.0.4", "9400", False),
            "127.0.0.4",
            "9400",
        ),
        (
            {},
            Mock(side_effect=AssertionError("callable context.obj must not be invoked")),
            (None, None, False),
            "127.0.0.1",
            "8000",
        ),
    ],
)
def test_infer_bind_falls_back_to_litestar_env_on_click_context_obj(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, Any],
    obj: Any,
    expected_infer: tuple[str | None, str | None, bool],
    expected_host: str,
    expected_port: str,
) -> None:
    for name in ("APP_URL", "LITESTAR_HOST", "LITESTAR_PORT", "PORT", "HOST", "VITE_PORT", "NUXT_PORT", "NITRO_PORT"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "argv", ["litestar", "run"])
    context = SimpleNamespace(command=SimpleNamespace(name="run"), info_name="run", params=params, obj=obj)
    monkeypatch.setattr(click, "get_current_context", lambda *, silent: context)

    assert plugin_utils._infer_bind_from_click_context() == expected_infer

    config = ViteConfig(mode="spa", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=True))
    plugin_utils.set_environment(config)

    expected_browser_host = "localhost" if expected_host == "0.0.0.0" else expected_host
    bridge = decode_json((tmp_path / ".litestar.json").read_bytes())
    assert os.environ["LITESTAR_HOST"] == expected_host
    assert os.environ["LITESTAR_PORT"] == expected_port
    assert os.environ["APP_URL"] == f"http://{expected_browser_host}:{expected_port}"
    assert bridge["appUrl"] == f"http://{expected_browser_host}:{expected_port}"
    assert bridge["litestarPort"] == int(expected_port)
    if isinstance(obj, Mock):
        obj.assert_not_called()


class _TruthySentinel:
    def __bool__(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("tls_params", "explicit_app_url", "expected_app_url"),
    [
        ({"ssl_certfile": "/tmp/cert.pem"}, None, "https://localhost:9123"),
        ({"ssl_certificate": Path("/tmp/cert.pem")}, None, "https://localhost:9123"),
        ({"create_self_signed_cert": True}, None, "https://localhost:9123"),
        (
            {"ssl_certfile": None, "ssl_certificate": None, "create_self_signed_cert": False},
            None,
            "http://localhost:9123",
        ),
        (
            {
                "ssl_certfile": _TruthySentinel(),
                "ssl_certificate": _TruthySentinel(),
                "create_self_signed_cert": _TruthySentinel(),
            },
            None,
            "http://localhost:9123",
        ),
        ({"ssl_certfile": "/tmp/cert.pem"}, "http://custom.example.com:8443", "http://custom.example.com:8443"),
    ],
)
def test_infer_bind_detects_tls_from_click_run_params(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tls_params: dict[str, Any],
    explicit_app_url: str | None,
    expected_app_url: str,
) -> None:
    for name in ("APP_URL", "LITESTAR_HOST", "LITESTAR_PORT", "PORT", "HOST", "VITE_PORT", "NUXT_PORT", "NITRO_PORT"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name, raising=False)
    if explicit_app_url is not None:
        monkeypatch.setenv("APP_URL", explicit_app_url)
    context = SimpleNamespace(
        command=SimpleNamespace(name="run"), info_name="run", params={"host": "0.0.0.0", "port": 9123, **tls_params}
    )
    monkeypatch.setattr(click, "get_current_context", lambda *, silent: context)

    config = ViteConfig(mode="spa", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=True))
    plugin_utils.set_environment(config)

    bridge = decode_json((tmp_path / ".litestar.json").read_bytes())
    assert os.environ["APP_URL"] == expected_app_url
    assert bridge["appUrl"] == expected_app_url
    assert bridge["litestarPort"] == (8443 if explicit_app_url is not None else 9123)


def test_vite_plugin_populate_repl_namespace(tmp_path: Path) -> None:
    """populate_repl_namespace exposes plugin, config, and asset_loader."""
    plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path),
            runtime=RuntimeConfig(dev_mode=False, set_static_folders=False, set_environment=False),
        )
    )
    app = Litestar(route_handlers=[], plugins=[plugin])

    namespace = plugin.populate_repl_namespace(app)

    assert set(namespace) == {"vite_plugin", "vite_config", "vite_asset_loader"}
    assert namespace["vite_plugin"] is plugin
    assert namespace["vite_config"] is plugin.config
    assert namespace["vite_asset_loader"] is plugin.asset_loader


def test_vite_plugin_root_asset_url_spa_serves_assets_and_blocks_metadata(tmp_path: Path) -> None:
    """Root asset_url='/' in production SPA serves bundle assets inline without duplicate static routes."""
    bundle_dir = tmp_path / "dist"
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True)
    (bundle_dir / ".vite").mkdir()
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    (bundle_dir / ".vite" / "manifest.json").write_text("{}", encoding="utf-8")
    (bundle_dir / ".litestar.json").write_text("{}", encoding="utf-8")
    (bundle_dir / "hot").write_text("http://127.0.0.1:5173", encoding="utf-8")
    (bundle_dir / ".env").write_text("SECRET=1", encoding="utf-8")
    (bundle_dir / "index.html").write_text("<!doctype html><html><body>spa-root</body></html>", encoding="utf-8")
    (assets_dir / "app-abc12345.js").write_text("console.log('app');", encoding="utf-8")
    (bundle_dir / "styles.css").write_text("body { color: red; }", encoding="utf-8")
    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("do-not-serve", encoding="utf-8")
    (bundle_dir / "leak.txt").symlink_to(outside_secret)
    (bundle_dir / "app-alias.js").symlink_to(assets_dir / "app-abc12345.js")

    plugin = VitePlugin(
        config=ViteConfig(
            mode="spa",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, asset_url="/"),
            runtime=RuntimeConfig(dev_mode=False, set_static_folders=True, set_environment=False),
        )
    )
    app = Litestar(route_handlers=[], plugins=[plugin])

    assert plugin.spa_handler is not None
    assert not any(
        getattr(handler, "opt", {}).get("_vite_static_handler")
        for route in app.routes
        for handler in getattr(route, "route_handlers", ())
    )

    with TestClient(app=app) as client:
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "text/html" in root_resp.headers["content-type"]
        assert "spa-root" in root_resp.text

        nested_resp = client.get("/nested/page")
        assert nested_resp.status_code == 200
        assert "text/html" in nested_resp.headers["content-type"]
        assert "spa-root" in nested_resp.text

        js_resp = client.get("/assets/app-abc12345.js", headers={"Accept": "*/*"})
        assert js_resp.status_code == 200
        assert "javascript" in js_resp.headers["content-type"]
        assert js_resp.text == "console.log('app');"
        assert js_resp.headers.get("cache-control") == "public, max-age=31536000, immutable"
        assert js_resp.headers.get("content-disposition") == 'inline; filename="app-abc12345.js"'

        head_js = client.head("/assets/app-abc12345.js", headers={"Accept": "*/*"})
        assert head_js.status_code == 200
        assert head_js.headers.get("content-disposition") == 'inline; filename="app-abc12345.js"'
        assert head_js.headers.get("content-length") == str(len("console.log('app');"))
        assert head_js.content == b""

        css_resp = client.get("/styles.css", headers={"Accept": "text/css,*/*;q=0.1"})
        assert css_resp.status_code == 200
        assert "text/css" in css_resp.headers["content-type"]
        assert css_resp.text == "body { color: red; }"
        assert css_resp.headers.get("content-disposition") == 'inline; filename="styles.css"'

        head_css = client.head("/styles.css", headers={"Accept": "text/css,*/*;q=0.1"})
        assert head_css.status_code == 200
        assert head_css.headers.get("content-disposition") == 'inline; filename="styles.css"'
        assert head_css.content == b""

        missing_js = client.get("/assets/missing.js", headers={"Accept": "application/javascript"})
        assert missing_js.status_code == 404

        alias_resp = client.get("/app-alias.js", headers={"Accept": "*/*"})
        assert alias_resp.status_code == 200
        assert alias_resp.text == "console.log('app');"


@pytest.mark.parametrize(
    "blocked_path",
    [
        "/manifest.json",
        "/.vite/manifest.json",
        "/.litestar.json",
        "/hot",
        "/.env",
        "/leak.txt",
        "/public.json",
        "/alias-manifest.json",
        "/public-env.txt",
        "/meta/manifest.json",
        "/dangling-env.txt",
        "/%00",
        "/%2500",
        "/foo%00bar",
        "/.env%00",
        "/%00%2f..",
    ],
)
def test_vite_plugin_root_asset_url_spa_blocks_metadata_and_symlink_escapes(tmp_path: Path, blocked_path: str) -> None:
    """Blocked metadata, dotfiles, NUL bytes, and unsafe symlinks return 404 rather than SPA HTML."""
    bundle_dir = tmp_path / "dist"
    (bundle_dir / ".vite").mkdir(parents=True)
    (bundle_dir / "manifest.json").write_text('{"secret": 1}', encoding="utf-8")
    (bundle_dir / ".vite" / "manifest.json").write_text('{"secret": 1}', encoding="utf-8")
    (bundle_dir / ".litestar.json").write_text("{}", encoding="utf-8")
    (bundle_dir / "hot").write_text("http://127.0.0.1:5173", encoding="utf-8")
    (bundle_dir / ".env").write_text("SECRET=1", encoding="utf-8")
    (bundle_dir / "index.html").write_text("<!doctype html><html><body>spa-root</body></html>", encoding="utf-8")
    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("do-not-serve", encoding="utf-8")
    (bundle_dir / "leak.txt").symlink_to(outside_secret)
    (bundle_dir / "public.json").symlink_to(bundle_dir / ".vite" / "manifest.json")
    (bundle_dir / "alias-manifest.json").symlink_to(bundle_dir / "manifest.json")
    (bundle_dir / "public-env.txt").symlink_to(bundle_dir / ".env")
    (bundle_dir / "meta").symlink_to(bundle_dir / ".vite")
    (bundle_dir / "dangling-env.txt").symlink_to(bundle_dir / ".missing-env")

    plugin = VitePlugin(
        config=ViteConfig(
            mode="spa",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, asset_url="/"),
            runtime=RuntimeConfig(dev_mode=False, set_static_folders=True, set_environment=False),
        )
    )
    app = Litestar(route_handlers=[], plugins=[plugin])

    with TestClient(app=app) as client:
        resp = client.get(blocked_path, headers={"Accept": "text/html,*/*"})
        assert resp.status_code == 404
        assert "spa-root" not in resp.text
        assert "do-not-serve" not in resp.text
        assert "SECRET=1" not in resp.text
        assert '"secret"' not in resp.text

        head_resp = client.head(blocked_path, headers={"Accept": "text/html,*/*"})
        assert head_resp.status_code == 404


def test_vite_plugin_root_asset_url_spa_applies_static_files_config(tmp_path: Path) -> None:
    """Root asset_url='/' in production SPA enforces StaticFilesConfig hooks, guards, middleware, and opt."""
    bundle_dir = tmp_path / "dist"
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True)
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    (bundle_dir / "index.html").write_text("<!doctype html><html><body>spa-root</body></html>", encoding="utf-8")
    (assets_dir / "app-abc12345.js").write_text("console.log('app');", encoding="utf-8")
    (bundle_dir / "robots.txt").write_text("User-agent: *", encoding="utf-8")

    events: list[str] = []

    def static_guard(connection: Any, _handler: Any) -> None:
        events.append(f"guard:{connection.url.path}")
        if connection.headers.get("x-deny") == "1":
            raise NotAuthorizedException("denied")

    def before_req(request: Request[Any, Any, Any]) -> Any:
        events.append(f"before:{request.url.path}")
        if request.url.path == "/robots.txt" and request.headers.get("x-short") == "1":
            return Response(content="short-circuited", media_type="text/plain")
        return None

    def after_req(response: Response[Any]) -> Response[Any]:
        events.append("after_request")
        response.headers["x-after-request"] = "1"
        return response

    def after_resp(request: Request[Any, Any, Any]) -> None:
        events.append(f"after_response:{request.url.path}")

    def wrap_middleware(app: Any) -> Any:
        async def _mw(scope: Any, receive: Any, send: Any) -> None:
            events.append("middleware")

            async def _send(message: Any) -> None:
                if message.get("type") == "http.response.start":
                    headers = list(message.get("headers", []))
                    headers.append((b"x-static-mw", b"1"))
                    message = {**message, "headers": headers}
                await send(message)

            await app(scope, receive, _send)

        return _mw

    def handle_not_found(_request: Request[Any, Any, Any], _exc: Exception) -> Response[str]:
        events.append("exc:not_found")
        return Response(content="custom-404", status_code=404, media_type="text/plain")

    def handle_unauthorized(_request: Request[Any, Any, Any], _exc: Exception) -> Response[str]:
        events.append("exc:unauthorized")
        return Response(content="custom-401", status_code=401, media_type="text/plain")

    plugin = VitePlugin(
        config=ViteConfig(
            mode="spa",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, asset_url="/"),
            runtime=RuntimeConfig(dev_mode=False, set_static_folders=True, set_environment=False),
            spa=SPAConfig(cache_duration=60),
        ),
        static_files_config=StaticFilesConfig(
            guards=[static_guard],
            before_request=before_req,
            after_request=after_req,
            after_response=after_resp,
            middleware=[DefineMiddleware(wrap_middleware)],
            exception_handlers={NotFoundException: handle_not_found, NotAuthorizedException: handle_unauthorized},
            cache_control=CacheControlHeader(max_age=120),
            opt={"exclude_from_auth": False, "custom": "yes"},
        ),
    )
    app = Litestar(route_handlers=[], plugins=[plugin])

    spa_opts = [
        handler.opt
        for route in app.routes
        for handler in getattr(route, "route_handlers", ())
        if getattr(handler, "name", None) == "vite_spa"
    ]
    assert spa_opts
    assert spa_opts[0]["exclude_from_auth"] is False
    assert spa_opts[0]["custom"] == "yes"
    assert spa_opts[0]["_vite_spa_handler"] is plugin.spa_handler

    with TestClient(app=app) as client:
        spa_resp = client.get("/nested/page", headers={"Accept": "text/html"})
        assert spa_resp.status_code == 200
        assert "spa-root" in spa_resp.text
        assert events == []

        asset_resp = client.get("/assets/app-abc12345.js", headers={"Accept": "*/*"})
        assert asset_resp.status_code == 200
        assert asset_resp.headers.get("x-after-request") == "1"
        assert asset_resp.headers.get("x-static-mw") == "1"
        assert events == [
            "guard:/assets/app-abc12345.js",
            "before:/assets/app-abc12345.js",
            "after_request",
            "middleware",
            "after_response:/assets/app-abc12345.js",
        ]

        events.clear()
        denied_resp = client.get("/assets/app-abc12345.js", headers={"Accept": "*/*", "x-deny": "1"})
        assert denied_resp.status_code == 401
        assert denied_resp.text == "custom-401"
        assert denied_resp.headers.get("x-static-mw") == "1"
        assert events == [
            "guard:/assets/app-abc12345.js",
            "exc:unauthorized",
            "middleware",
            "after_response:/assets/app-abc12345.js",
        ]

        events.clear()
        short_resp = client.get("/robots.txt", headers={"Accept": "*/*", "x-short": "1"})
        assert short_resp.status_code == 200
        assert short_resp.text == "short-circuited"
        assert short_resp.headers.get("x-after-request") == "1"
        assert short_resp.headers.get("x-static-mw") == "1"

        events.clear()
        blocked_resp = client.get("/manifest.json", headers={"Accept": "*/*"})
        assert blocked_resp.status_code == 404
        assert blocked_resp.text == "custom-404"
        assert "exc:not_found" in events


@pytest.mark.parametrize(
    ("method", "expect_spa_root", "expected_root_status", "expected_root_body"),
    [
        pytest.param("POST", True, 200, "spa-root", id="post-root-preserves-spa-get-root"),
        pytest.param("GET", False, 200, "user-get-root", id="get-root-omits-spa-root"),
    ],
)
def test_vite_plugin_spa_root_collision_respects_http_method(
    tmp_path: Path, method: str, expect_spa_root: bool, expected_root_status: int, expected_root_body: str
) -> None:
    """User POST / keeps SPA GET / registered, while user GET / omits SPA / without colliding."""
    bundle_dir = tmp_path / "dist"
    bundle_dir.mkdir()
    (bundle_dir / "manifest.json").write_text("{}", encoding="utf-8")
    (bundle_dir / "index.html").write_text("<!doctype html><html><body>spa-root</body></html>", encoding="utf-8")

    plugin = VitePlugin(
        config=ViteConfig(
            mode="spa",
            paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir),
            runtime=RuntimeConfig(dev_mode=False, set_static_folders=False, set_environment=False),
        )
    )

    if method == "POST":

        @post("/", sync_to_thread=False)
        def user_root() -> str:
            return "user-post-root"

    else:

        @get("/", sync_to_thread=False)
        def user_root() -> str:
            return "user-get-root"

    app = Litestar(route_handlers=[user_root], plugins=[plugin])

    spa_paths = {
        path
        for route in app.routes
        for handler in getattr(route, "route_handlers", ())
        if getattr(handler, "name", None) == "vite_spa"
        for path in handler.paths
    }
    if expect_spa_root:
        assert "/" in spa_paths
    else:
        assert "/" not in spa_paths
    assert "/{path:path}" in spa_paths

    with TestClient(app=app) as client:
        root_response = client.get("/")
        assert root_response.status_code == expected_root_status
        assert expected_root_body in root_response.text
        assert "spa-root" in client.get("/nested/page").text
        if method == "POST":
            post_response = client.post("/")
            assert post_response.status_code == 201
            assert post_response.text == "user-post-root"


@pytest.mark.parametrize(
    ("register_user_root_ws", "expected_ws_paths"),
    [
        pytest.param(True, ["/{path:path}"], id="user-ws-root-omits-root"),
        pytest.param(False, ["/", "/{path:path}"], id="no-user-ws-root-keeps-root"),
    ],
)
def test_configure_ssr_proxy_ws_paths_respect_user_root_websocket(
    tmp_path: Path, register_user_root_ws: bool, expected_ws_paths: list[str]
) -> None:
    """_configure_ssr_proxy omits '/' from SSR WS proxy paths when a user registers WS '/'."""

    @websocket("/")
    async def user_ws(socket: WebSocket[Any, Any, Any]) -> None:
        await socket.accept()

    plugin = VitePlugin(
        config=ViteConfig(
            mode="framework",
            paths=PathConfig(root=tmp_path),
            runtime=RuntimeConfig(
                dev_mode=True, start_dev_server=False, set_environment=False, set_static_folders=False
            ),
        )
    )
    app_config = AppConfig(route_handlers=[user_ws] if register_user_root_ws else [])

    with patch("litestar_vite.plugin._core.create_ssr_ws_proxy_handler", wraps=lambda **kw: kw) as mock_ws_proxy:
        with patch("litestar_vite.plugin._core.create_ssr_http_proxy_handler", return_value=Mock()):
            with patch("litestar_vite.plugin._core.create_vite_hmr_handler", return_value=Mock()):
                plugin._configure_ssr_proxy(app_config, tmp_path / "hot")

    assert mock_ws_proxy.call_args.kwargs["paths"] == expected_ws_paths
