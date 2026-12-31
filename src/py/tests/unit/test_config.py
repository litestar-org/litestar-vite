import sys
from pathlib import Path, PosixPath
from typing import Any, cast

import pytest

from litestar_vite.config import (
    JINJA_INSTALLED,
    DeployConfig,
    ExternalDevServer,
    PathConfig,
    RuntimeConfig,
    SPAConfig,
    TypeGenConfig,
    ViteConfig,
)
from litestar_vite.config._inertia import InertiaConfig, InertiaSSRConfig
from litestar_vite.config._runtime import _cached_resolve_proxy_mode
from litestar_vite.executor import BunExecutor, NodeenvExecutor, NodeExecutor
from litestar_vite.inertia.helpers import always, defer, lazy, merge, once, optional

# C2 narrowed ViteConfig.mode to a Literal union; parametrize over `str` for
# readability and cast at the call site so mypy is satisfied without burying the
# parametrize tables behind type aliases.
_ViteMode = Any


def test_default_vite_config() -> None:
    config = ViteConfig()
    assert isinstance(config.bundle_dir, Path)
    assert isinstance(config.static_dir, Path)
    assert config.ssr_output_dir is None
    assert isinstance(config.resource_dir, Path)
    assert isinstance(config.root_dir, (Path, PosixPath))
    # Default root is current working directory
    assert config.root_dir == Path.cwd()


def test_default_executor_node() -> None:
    config = ViteConfig()
    assert isinstance(config.executor, NodeExecutor)


def test_opt_in_nodeenv_executor() -> None:
    with pytest.warns(DeprecationWarning, match="detect_nodeenv=True"):
        config = ViteConfig(runtime=RuntimeConfig(detect_nodeenv=True))
    assert isinstance(config.executor, NodeenvExecutor)


def test_config_health_check_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure env defaults don't leak into config
    monkeypatch.delenv("VITE_BASE_URL", raising=False)
    config = ViteConfig()
    assert config.health_check is False
    assert config.base_url is None


def test_config_custom_health_check() -> None:
    config = ViteConfig(runtime=RuntimeConfig(health_check=True), base_url="https://cdn.example.com/")
    assert config.health_check is True
    assert config.base_url == "https://cdn.example.com/"


def test_new_config_structure() -> None:
    """Test the new nested config structure."""
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(bundle_dir=Path("/app/dist"), resource_dir=Path("/app/src")),
        runtime=RuntimeConfig(
            dev_mode=True,
            proxy_mode="vite",  # Use new field
            executor="bun",
        ),
        types=True,  # Shorthand for TypeGenConfig()
    )
    assert config.mode == "spa"
    assert config.bundle_dir == Path("/app/dist")
    assert config.resource_dir == Path("/app/src")
    assert config.is_dev_mode is True
    assert config.hot_reload is True  # Derived from proxy_mode
    assert isinstance(config.types, TypeGenConfig)  # Presence = enabled
    assert isinstance(config.executor, BunExecutor)


def test_dev_mode_shortcut() -> None:
    """Test the dev_mode shortcut on root config."""
    config = ViteConfig(dev_mode=True)
    assert config.runtime.dev_mode is True
    assert config.is_dev_mode is True


# ===== ViteConfig.enabled / inert resolution =====


def test_vite_config_enabled_defaults_to_none_auto() -> None:
    assert ViteConfig().enabled is None


def test_vite_config_enabled_explicit_false_is_preserved() -> None:
    assert ViteConfig(enabled=False).enabled is False


def test_vite_config_enabled_reads_vite_enabled_env_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VITE_ENABLED", "false")

    assert ViteConfig().enabled is False


def test_vite_config_enabled_constructor_beats_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VITE_ENABLED", "false")

    assert ViteConfig(enabled=True).enabled is True


def test_mode_auto_detection_spa_with_index_html(tmp_path: Path) -> None:
    """Test mode auto-detection when index.html exists."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html></html>")

    config = ViteConfig(paths=PathConfig(resource_dir=resource_dir))

    assert config.mode == "spa"
    assert config._mode_auto_detected is True


def test_proxy_mode_defaults_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """proxy_mode defaults to None when env var is unset; ViteConfig auto-derives from mode."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode

    monkeypatch.delenv("VITE_PROXY_MODE", raising=False)
    _cached_resolve_proxy_mode.cache_clear()

    config = RuntimeConfig()

    assert config.proxy_mode is None


def test_proxy_mode_direct_env_coerces_to_vite(
    monkeypatch: pytest.MonkeyPatch, recwarn: pytest.WarningsRecorder
) -> None:
    """VITE_PROXY_MODE=direct is deprecated; coerces to vite with DeprecationWarning."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode

    monkeypatch.setenv("VITE_PROXY_MODE", "direct")
    _cached_resolve_proxy_mode.cache_clear()

    config = RuntimeConfig()

    assert config.proxy_mode == "vite"
    assert any(issubclass(w.category, DeprecationWarning) for w in recwarn.list)


def test_proxy_mode_respects_none_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test VITE_PROXY_MODE=none disables proxy."""
    monkeypatch.setenv("VITE_PROXY_MODE", "none")

    config = RuntimeConfig()

    assert config.proxy_mode is None


def test_proxy_mode_respects_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test VITE_PROXY_MODE=proxy is recognized."""
    monkeypatch.setenv("VITE_PROXY_MODE", "proxy")

    config = RuntimeConfig(external_dev_server="http://localhost:4200")

    assert config.proxy_mode == "proxy"


@pytest.mark.parametrize("value", ["vite_direct", "ssr", "external_proxy", "external", "disabled", "off", ""])
def test_proxy_mode_invalid_env_raises(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """Test legacy/invalid VITE_PROXY_MODE values raise (no compatibility aliases)."""
    monkeypatch.setenv("VITE_PROXY_MODE", value)
    with pytest.raises(ValueError, match="VITE_PROXY_MODE"):
        RuntimeConfig()


def test_resolve_proxy_mode_cached_by_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify proxy-mode env parsing is cached by normalized value."""
    monkeypatch.setenv("VITE_PROXY_MODE", "vite")

    _cached_resolve_proxy_mode.cache_clear()

    RuntimeConfig()
    RuntimeConfig()

    cache_info = _cached_resolve_proxy_mode.cache_info()
    assert cache_info.misses == 1
    assert cache_info.hits >= 1


# ============================================================================
# ExternalDevServer tests
# ============================================================================


def test_external_dev_server_defaults() -> None:
    """Test ExternalDevServer has sensible defaults."""
    ext = ExternalDevServer()

    assert ext.target is None  # None = dynamic target via hotfile
    assert ext.http2 is False
    assert ext.enabled is True


def test_external_dev_server_custom_values() -> None:
    """Test ExternalDevServer with custom values."""
    ext = ExternalDevServer(target="http://localhost:3000", http2=True, enabled=False)

    assert ext.target == "http://localhost:3000"
    assert ext.http2 is True
    assert ext.enabled is False


def test_typegen_config_defaults_from_output_path() -> None:
    config = TypeGenConfig(output=cast(Path, "src/generated"))
    assert config.output == Path("src/generated")
    assert config.openapi_path == Path("src/generated/openapi.json")
    assert config.routes_path == Path("src/generated/routes.json")
    assert config.routes_ts_path == Path("src/generated/routes.ts")
    assert config.page_props_path == Path("src/generated/inertia-pages.json")
    assert config.schemas_ts_path == Path("src/generated/schemas.ts")


def test_typegen_config_string_paths_normalize() -> None:
    config = TypeGenConfig(
        output=cast(Path, "src/generated"),
        openapi_path=cast(Path, "openapi.json"),
        routes_path=cast(Path, "routes.json"),
        routes_ts_path=cast(Path, "routes.ts"),
        page_props_path=cast(Path, "pages.json"),
        schemas_ts_path=cast(Path, "schemas.ts"),
    )
    assert config.openapi_path == Path("openapi.json")
    assert config.routes_path == Path("routes.json")
    assert config.routes_ts_path == Path("routes.ts")
    assert config.page_props_path == Path("pages.json")
    assert config.schemas_ts_path == Path("schemas.ts")


def test_typegen_config_route_filter_defaults() -> None:
    config = TypeGenConfig()
    assert config.exclude_routes == ()
    assert config.only_routes == ()


@pytest.mark.parametrize(
    ("exclude_routes", "only_routes"), [(["admin"], ("api",)), (("internal", "debug"), ["public"]), ([], ())]
)
def test_typegen_config_route_filter_custom_values(
    exclude_routes: list[str] | tuple[str, ...], only_routes: list[str] | tuple[str, ...]
) -> None:
    config = TypeGenConfig(exclude_routes=exclude_routes, only_routes=only_routes)
    assert config.exclude_routes == exclude_routes
    assert config.only_routes == only_routes


def test_runtime_config_external_dev_server_string_normalization() -> None:
    """Test external_dev_server string is normalized to ExternalDevServer."""
    config = RuntimeConfig(proxy_mode="proxy", external_dev_server="http://localhost:3000")

    assert isinstance(config.external_dev_server, ExternalDevServer)
    assert config.external_dev_server.target == "http://localhost:3000"


def test_runtime_config_external_dev_server_object() -> None:
    """Test external_dev_server can be passed as object."""
    ext = ExternalDevServer(target="http://localhost:4200", http2=True)
    config = RuntimeConfig(proxy_mode="proxy", external_dev_server=ext)

    assert config.external_dev_server is ext
    assert isinstance(config.external_dev_server, ExternalDevServer)
    assert config.external_dev_server.http2 is True


def test_runtime_config_proxy_mode_without_target() -> None:
    """Test proxy mode works without external_dev_server (uses hotfile)."""
    # No longer raises - proxy mode can read target URL from hotfile
    config = RuntimeConfig(proxy_mode="proxy", external_dev_server=None)
    assert config.proxy_mode == "proxy"
    assert config.external_dev_server is None


def test_vite_config_proxy_mode() -> None:
    """proxy_mode='proxy' requires mode='framework' after C3."""
    config = ViteConfig(
        mode="framework",
        runtime=RuntimeConfig(
            dev_mode=True, proxy_mode="proxy", external_dev_server=ExternalDevServer(target="http://localhost:4200")
        ),
    )

    assert config.proxy_mode == "proxy"
    assert config.external_dev_server is not None
    assert config.external_dev_server.target == "http://localhost:4200"
    # HMR is supported in proxy mode (SSR frameworks use Vite internally).
    assert config.hot_reload is True


def test_hot_reload_derived_from_vite_mode() -> None:
    """Test hot_reload is True for vite mode."""
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=True, proxy_mode="vite"))

    assert config.hot_reload is True


def test_hot_reload_disabled_when_proxy_mode_none() -> None:
    """proxy_mode='direct' is gone after C3; verify hot_reload is False with no proxy."""
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=False, proxy_mode=None))
    assert config.hot_reload is False


def test_hot_reload_enabled_for_proxy_mode() -> None:
    """hot_reload is True for proxy mode (SSR frameworks use Vite internally)."""
    config = ViteConfig(
        mode="framework",
        runtime=RuntimeConfig(dev_mode=True, proxy_mode="proxy", external_dev_server="http://localhost:4200"),
    )

    assert config.hot_reload is True


def test_mode_auto_detection_template_with_jinja(tmp_path: Path) -> None:
    """Test mode auto-detection defaults to template when Jinja2 installed."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    # No index.html

    config = ViteConfig(paths=PathConfig(resource_dir=resource_dir))

    # Should default to template if Jinja2 is available, otherwise spa
    if JINJA_INSTALLED:
        assert config.mode == "template"
    else:
        assert config.mode == "spa"
    assert config._mode_auto_detected is True


def test_mode_explicit_overrides_detection(tmp_path: Path) -> None:
    """Test explicit mode overrides auto-detection."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html></html>")

    # Explicitly set to template even though index.html exists
    config = ViteConfig(mode="template", paths=PathConfig(resource_dir=resource_dir))

    assert config.mode == "template"
    assert config._mode_auto_detected is False


def test_mode_normalization_htmx_to_template(tmp_path: Path) -> None:
    """ViteConfig(mode='htmx') normalizes to mode='template' (htmx is an alias)."""
    config = ViteConfig(mode="htmx", paths=PathConfig(resource_dir=tmp_path))
    assert config.mode == "template"


def test_mode_normalization_inertia_to_hybrid(tmp_path: Path) -> None:
    """ViteConfig(mode='inertia') normalizes to mode='hybrid' (existing alias)."""
    config = ViteConfig(mode="inertia", paths=PathConfig(resource_dir=tmp_path))
    assert config.mode == "hybrid"


def test_mode_normalization_ssr_to_framework(tmp_path: Path) -> None:
    """ViteConfig(mode='ssr') normalizes to mode='framework' (existing alias)."""
    config = ViteConfig(mode="ssr", paths=PathConfig(resource_dir=tmp_path))
    assert config.mode == "framework"


def test_mode_normalization_ssg_to_framework(tmp_path: Path) -> None:
    """ViteConfig(mode='ssg') normalizes to mode='framework' (existing alias)."""
    config = ViteConfig(mode="ssg", paths=PathConfig(resource_dir=tmp_path))
    assert config.mode == "framework"


def test_mode_htmx_with_inertia_normalizes_and_validates(tmp_path: Path) -> None:
    """mode='htmx' + inertia=True normalizes to template and is allowed (Jinja hosts Inertia)."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    config = ViteConfig(mode="htmx", inertia=True, paths=PathConfig(resource_dir=resource_dir))
    assert config.mode == "template"
    config.validate_mode()  # must not raise


def test_validate_mode_spa_missing_index_html(tmp_path: Path) -> None:
    """Test validation fails for SPA mode without index.html in production."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()

    config = ViteConfig(mode="spa", paths=PathConfig(resource_dir=resource_dir), dev_mode=False)

    with pytest.raises(ValueError, match=r"SPA mode requires index\.html"):
        config.validate_mode()


def test_type_paths_resolve_relative_and_cascade(tmp_path: Path) -> None:
    """TypeGen paths resolve under paths.root and cascade when only output is set."""
    root = tmp_path / "js"
    config = ViteConfig(
        paths=PathConfig(root=root),
        types=TypeGenConfig(
            output=Path("src/generated/types")  # only output overridden
        ),
    )

    assert isinstance(config.types, TypeGenConfig)
    assert config.types.output == root / "src/generated/types"
    # openapi/routes cascade under output when not explicitly set
    assert config.types.openapi_path == root / "src/generated/types/openapi.json"
    assert config.types.routes_path == root / "src/generated/types/routes.json"


def test_dev_mode_not_auto_enabled_when_mode_explicit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Explicit mode should skip auto dev-mode even when no built assets."""
    monkeypatch.setenv("VITE_AUTO_DEV_MODE", "True")
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()

    config = ViteConfig(
        mode="spa",  # explicit
        dev_mode=False,
        paths=PathConfig(root=tmp_path, resource_dir=resource_dir, bundle_dir=tmp_path / "public"),
    )

    assert config.runtime.dev_mode is False


def test_auto_enabled_dev_mode_recomputes_proxy_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VITE_AUTO_DEV_MODE", "True")
    resource_dir = tmp_path / "src"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<div></div>")

    config = ViteConfig(paths=PathConfig(root=tmp_path, resource_dir=resource_dir, bundle_dir=tmp_path / "public"))

    assert config.runtime.dev_mode is True
    assert config.runtime.proxy_mode == "vite"
    assert config.hot_reload is True


def test_has_built_assets_detects_manifest_in_vite_dir(tmp_path: Path) -> None:
    """Built-asset detection should include bundle_dir/.vite/manifest.json."""
    bundle_dir = tmp_path / "dist"
    (bundle_dir / ".vite").mkdir(parents=True)
    (bundle_dir / ".vite" / "manifest.json").write_text('{"entry":{"file":"assets/main.js"}}')

    config = ViteConfig(mode="spa", dev_mode=False, paths=PathConfig(bundle_dir=bundle_dir))

    assert config.has_built_assets() is True


def test_vite_config_reacts_to_cached_package_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Verify package.json reads for react detection are memoized for unchanged files."""
    from litestar_vite.config import _vite as config_module

    package_json = tmp_path / "package.json"
    package_json.write_text('{"devDependencies": {"@vitejs/plugin-react": "^5.0.0"}}')

    call_count = {"decode_calls": 0}
    original_decode_json = config_module.decode_json

    def _counting_decode_json(payload: str) -> object:
        call_count["decode_calls"] += 1
        return original_decode_json(payload)

    monkeypatch.setattr(config_module, "decode_json", _counting_decode_json)

    cfg1 = ViteConfig(paths=PathConfig(root=tmp_path))
    cfg2 = ViteConfig(paths=PathConfig(root=tmp_path))

    assert cfg1.runtime.is_react
    assert cfg2.runtime.is_react
    assert call_count["decode_calls"] == 1


def test_vite_config_reacts_to_package_json_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Verify package.json changes invalidate the react detection cache."""
    from litestar_vite.config import _vite as config_module

    package_json = tmp_path / "package.json"
    package_json.write_text('{"devDependencies": {"@vitejs/plugin-react": "^5.0.0"}}')

    call_count = {"decode_calls": 0}
    original_decode_json = config_module.decode_json

    def _counting_decode_json(payload: str) -> object:
        call_count["decode_calls"] += 1
        return original_decode_json(payload)

    monkeypatch.setattr(config_module, "decode_json", _counting_decode_json)

    cfg1 = ViteConfig(paths=PathConfig(root=tmp_path))
    assert cfg1.runtime.is_react

    package_json.write_text('{"devDependencies": {}}')

    cfg2 = ViteConfig(paths=PathConfig(root=tmp_path))
    assert not cfg2.runtime.is_react
    assert call_count["decode_calls"] == 2


def test_validate_mode_spa_dev_mode_allows_missing_index(tmp_path: Path) -> None:
    """Test validation passes for SPA mode in dev mode even without index.html."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()

    config = ViteConfig(mode="spa", paths=PathConfig(resource_dir=resource_dir), dev_mode=True)

    # Should not raise
    config.validate_mode()


def test_asset_url_uses_deploy_asset_url_in_production() -> None:
    config = ViteConfig(
        deploy=DeployConfig(enabled=True, asset_url="https://cdn.example.com/assets/"),
        dev_mode=False,
        paths=PathConfig(asset_url="https://runtime.example.com/static/"),
    )

    # Deploy asset_url should not change runtime asset_url; it's used for build-time base via `.litestar.json`.
    assert config.asset_url == "https://runtime.example.com/static/"


def test_asset_url_ignores_deploy_asset_url_in_dev_mode() -> None:
    config = ViteConfig(deploy=DeployConfig(enabled=True, asset_url="https://cdn.example.com/assets/"), dev_mode=True)

    # Dev mode should keep the normal asset_url (default /static/)
    assert config.asset_url == "/static/"


def test_vite_config_template_mode_without_jinja_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    """mode='template' without Jinja installed must not raise.

    HTMX returning raw HTML strings, Mako/Chameleon engines, and ``mode='htmx'``
    aliasing all need template mode to construct without Jinja. The Jinja-callable
    registration in ``VitePlugin._configure_jinja_callables`` already gates on
    both ``JINJA_INSTALLED`` and a ``JinjaTemplateEngine`` template_config, so the
    config-level pre-check is redundant.
    """
    from litestar_vite.config import _vite as vite_module

    monkeypatch.setattr(vite_module, "JINJA_INSTALLED", False)

    config = ViteConfig(mode="template")
    config.validate_mode()

    assert config.mode == "template"


def test_vite_config_template_mode_with_jinja_works() -> None:
    """mode='template' with Jinja installed continues to work (existing behavior)."""
    config = ViteConfig(mode="template")
    config.validate_mode()
    assert config.mode == "template"


def test_vite_config_htmx_alias_normalizes_without_jinja(monkeypatch: pytest.MonkeyPatch) -> None:
    """mode='htmx' alias normalizes to template even without Jinja installed."""
    from litestar_vite.config import _vite as vite_module

    monkeypatch.setattr(vite_module, "JINJA_INSTALLED", False)

    config = ViteConfig(mode="htmx")
    config.validate_mode()

    assert config.mode == "template"


def test_mode_detection_prefers_index_html_over_jinja(tmp_path: Path) -> None:
    """Test that index.html presence takes priority in mode detection."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html></html>")

    config = ViteConfig(paths=PathConfig(resource_dir=resource_dir))

    # Even if Jinja2 is installed, should prefer SPA mode due to index.html
    assert config.mode == "spa"


# ============================================================================
# SPAConfig tests
# ============================================================================


def test_spa_config_defaults() -> None:
    """Test SPAConfig has sensible defaults."""
    spa_config = SPAConfig()

    assert spa_config.inject_csrf is True
    assert spa_config.csrf_var_name == "__LITESTAR_CSRF__"
    assert spa_config.app_selector == "#app"
    assert spa_config.cache_transformed_html is True


def test_spa_config_custom_values() -> None:
    """Test SPAConfig with custom values."""
    spa_config = SPAConfig(
        inject_csrf=False, csrf_var_name="CSRF_TOKEN", app_selector="#root", cache_transformed_html=False
    )

    assert spa_config.inject_csrf is False
    assert spa_config.csrf_var_name == "CSRF_TOKEN"
    assert spa_config.app_selector == "#root"
    assert spa_config.cache_transformed_html is False


@pytest.mark.parametrize("csrf_var_name", ["__LITESTAR_CSRF__", "$csrf", "_token1", "_x1", "CSRF_TOKEN"])
def test_spa_config_valid_csrf_var_name(csrf_var_name: str) -> None:
    """Test SPAConfig accepts valid JavaScript identifiers for csrf_var_name."""
    spa_config = SPAConfig(csrf_var_name=csrf_var_name)

    assert spa_config.csrf_var_name == csrf_var_name


@pytest.mark.parametrize(
    "csrf_var_name",
    ["", "1abc", "1token", "a.b", "a;alert(1)", "x;y", "foo-bar", "foo bar", "a b", "__LITESTAR_CSRF__\n"],
)
def test_spa_config_invalid_csrf_var_name(csrf_var_name: str) -> None:
    """Test SPAConfig rejects invalid JavaScript identifiers for csrf_var_name."""
    with pytest.raises(ValueError, match="csrf_var_name"):
        SPAConfig(csrf_var_name=csrf_var_name)


def test_vite_config_spa_bool_shortcut() -> None:
    """Test spa=True creates SPAConfig with defaults."""
    config = ViteConfig(spa=True)

    assert isinstance(config.spa, SPAConfig)
    assert config.spa_config is not None
    assert config.spa_config.inject_csrf is True
    assert config.spa_config.csrf_var_name == "__LITESTAR_CSRF__"


def test_vite_config_spa_false() -> None:
    """Test spa=False explicitly disables SPA config."""
    config = ViteConfig(mode="spa", spa=False)

    assert config.spa is False
    assert config.spa_config is None


def test_vite_config_spa_explicit_config() -> None:
    """Test spa can be set to an explicit SPAConfig."""
    spa_config = SPAConfig(csrf_var_name="__CUSTOM_CSRF__", app_selector="#custom-app")
    config = ViteConfig(spa=spa_config)

    assert config.spa is spa_config
    assert config.spa_config is spa_config
    assert config.spa_config.csrf_var_name == "__CUSTOM_CSRF__"
    assert config.spa_config.app_selector == "#custom-app"


def test_vite_config_spa_auto_enabled_for_spa_mode(tmp_path: Path) -> None:
    """Test that SPAConfig is auto-enabled when mode='spa'."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html></html>")

    # Don't explicitly set spa - it should be auto-enabled for mode="spa"
    config = ViteConfig(mode="spa", paths=PathConfig(resource_dir=resource_dir))

    assert isinstance(config.spa, SPAConfig)
    assert config.spa_config is not None
    assert config.spa_config.inject_csrf is True


def test_vite_config_spa_not_auto_enabled_for_template_mode() -> None:
    """Test that SPAConfig is NOT auto-enabled for template mode."""
    config = ViteConfig(mode="template")

    # spa should remain False for template mode
    assert config.spa is False
    assert config.spa_config is None


def test_vite_config_spa_can_be_explicitly_disabled() -> None:
    """Test that spa=False prevents auto-enabling even for SPA mode."""
    config = ViteConfig(mode="spa", spa=False)

    # Explicitly disabled, should stay False
    assert config.spa is False
    assert config.spa_config is None


# ============================================================================
# Hybrid mode tests
# ============================================================================


def test_hybrid_mode_explicit() -> None:
    """Test that mode='hybrid' can be explicitly set."""
    from litestar_vite.inertia import InertiaConfig

    config = ViteConfig(mode="hybrid", inertia=InertiaConfig())

    assert config.mode == "hybrid"
    # Hybrid mode should auto-enable SPAConfig like spa mode
    assert isinstance(config.spa, SPAConfig)
    assert config.spa_config is not None


def test_hybrid_mode_auto_detected_with_inertia() -> None:
    """Test that hybrid mode is auto-detected when Inertia is enabled."""
    from litestar_vite.inertia import InertiaConfig

    config = ViteConfig(inertia=InertiaConfig())

    assert config.mode == "hybrid"
    assert config._mode_auto_detected is True


def test_hybrid_mode_auto_detected_with_index_html(tmp_path: Path) -> None:
    """Test that hybrid mode is auto-detected when Inertia enabled + index.html exists."""
    from litestar_vite.inertia import InertiaConfig

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html></html>")

    # No spa_mode set - should auto-detect hybrid from index.html
    config = ViteConfig(
        paths=PathConfig(resource_dir=resource_dir),
        inertia=InertiaConfig(),  # No spa_mode=True needed!
    )

    assert config.mode == "hybrid"
    assert config._mode_auto_detected is True


def test_hybrid_mode_auto_detected_when_inertia_enabled(tmp_path: Path) -> None:
    """Test that hybrid mode is auto-detected when InertiaConfig is present.

    When InertiaConfig is provided, we default to hybrid mode because:
    1. In dev mode, Vite dev server serves the index.html
    2. In production, built assets include index.html
    Users who want Jinja2 templates with Inertia should set mode="template" explicitly.
    """
    from litestar_vite.inertia import InertiaConfig

    # Empty directory - no index.html (doesn't matter, defaults to hybrid)
    config = ViteConfig(paths=PathConfig(resource_dir=tmp_path), inertia=InertiaConfig())

    assert config.mode == "hybrid"
    assert config._mode_auto_detected is True


def test_hybrid_mode_validation_requires_index_html(tmp_path: Path) -> None:
    """Test that hybrid mode validation requires index.html in production."""
    from litestar_vite.inertia import InertiaConfig

    # Empty directory - no index.html
    config = ViteConfig(mode="hybrid", paths=PathConfig(resource_dir=tmp_path), inertia=InertiaConfig())

    with pytest.raises(ValueError, match=r"Hybrid mode requires index\.html"):
        config.validate_mode()


def test_hybrid_mode_validation_passes_in_dev_mode(tmp_path: Path) -> None:
    """Test that hybrid mode validation passes in dev mode without index.html."""
    from litestar_vite.inertia import InertiaConfig

    # Empty directory - no index.html, but dev_mode=True
    config = ViteConfig(mode="hybrid", dev_mode=True, paths=PathConfig(resource_dir=tmp_path), inertia=InertiaConfig())

    # Should not raise
    config.validate_mode()


def test_hybrid_mode_validation_passes_with_index_html(tmp_path: Path) -> None:
    """Test that hybrid mode validation passes when index.html exists."""
    from litestar_vite.inertia import InertiaConfig

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html></html>")

    config = ViteConfig(
        mode="hybrid",
        paths=PathConfig(resource_dir=resource_dir),
        inertia=InertiaConfig(),  # Auto-detects hybrid from index.html
    )

    # Should not raise
    config.validate_mode()


def test_inertia_presence_means_enabled(tmp_path: Path) -> None:
    """Test that presence of InertiaConfig means Inertia is enabled."""
    from litestar_vite.inertia import InertiaConfig

    # Passing InertiaConfig instance means enabled
    # Defaults to hybrid mode regardless of index.html presence
    config = ViteConfig(paths=PathConfig(resource_dir=tmp_path), inertia=InertiaConfig())
    assert isinstance(config.inertia, InertiaConfig)
    assert config.mode == "hybrid"  # InertiaConfig present → hybrid

    # Passing True enables with defaults
    config2 = ViteConfig(paths=PathConfig(resource_dir=tmp_path), inertia=True)
    assert isinstance(config2.inertia, InertiaConfig)
    assert config2.mode == "hybrid"

    # Passing False/None means disabled
    config3 = ViteConfig(inertia=False)
    assert config3.inertia is None

    config4 = ViteConfig(inertia=None)
    assert config4.inertia is None


# ============================================================================
# Mode alias tests
# ============================================================================


def test_mode_alias_ssg_to_framework() -> None:
    """Test that mode='ssg' is normalized to 'framework'."""
    config = ViteConfig(mode="ssg")

    assert config.mode == "framework"


def test_mode_alias_inertia_to_hybrid() -> None:
    """Test that mode='inertia' is normalized to 'hybrid'."""
    config = ViteConfig(mode="inertia")

    assert config.mode == "hybrid"
    # Hybrid mode should auto-enable SPAConfig
    assert isinstance(config.spa, SPAConfig)


# ===== Mode + Inertia Conflict Validation =====


def test_validate_mode_allows_template_with_inertia(tmp_path: Path) -> None:
    """Inertia + template mode is valid: Jinja hosts the page payload and SSR shell."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    config = ViteConfig(mode="template", inertia=InertiaConfig(), paths=PathConfig(resource_dir=resource_dir))
    config.validate_mode()  # must not raise
    assert config.mode == "template"
    assert isinstance(config.inertia, InertiaConfig)


def test_validate_mode_allows_htmx_normalized_to_template_with_inertia(tmp_path: Path) -> None:
    """mode='htmx' normalizes to 'template'; inertia is allowed in either form."""
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    config = ViteConfig(mode="htmx", inertia=InertiaConfig(), paths=PathConfig(resource_dir=resource_dir))
    assert config.mode == "template"
    config.validate_mode()  # must not raise


def test_validate_mode_rejects_external_with_inertia() -> None:
    """external + Inertia is rejected. After C2 collapses external→framework, the proper error path
    runs at construction (no external_dev_server) or at validate_mode (framework not inertia_compatible).
    """
    with pytest.raises(ValueError, match="external_dev_server"):
        ViteConfig(mode="external", inertia=InertiaConfig())


def test_validate_mode_rejects_framework_with_inertia() -> None:
    """framework mode is not inertia_compatible because an external dev server owns HTML rendering."""
    config = ViteConfig(
        mode="framework",
        inertia=InertiaConfig(),
        runtime=RuntimeConfig(external_dev_server=ExternalDevServer(target="http://localhost:4200")),
    )
    with pytest.raises(ValueError, match=r"Inertia\.js cannot be used with mode"):
        config.validate_mode()


def test_validate_mode_allows_hybrid_with_inertia() -> None:
    config = ViteConfig(mode="hybrid", inertia=InertiaConfig(), runtime=RuntimeConfig(dev_mode=True))
    config.validate_mode()  # Should not raise
    assert isinstance(config.inertia, InertiaConfig)


@pytest.mark.parametrize("bad_timeout", [0, 0.0, -1.0])
def test_inertia_ssr_config_rejects_non_positive_timeout_at_init(bad_timeout: float) -> None:
    """InertiaSSRConfig validates that timeout is strictly positive at construction time."""
    with pytest.raises(ValueError, match="timeout must be positive"):
        InertiaSSRConfig(timeout=bad_timeout)


def test_inertia_config_extra_static_page_props_valid() -> None:
    """InertiaConfig accepts plain static values and nested static containers."""
    static_props: dict[str, Any] = {
        "env": "prod",
        "count": 42,
        "enabled": True,
        "empty": None,
        "raw": b"bytes",
        "flags": {"beta": True},
        "tags": ["a"],
        "pair": ("x", 1),
    }

    config = InertiaConfig(extra_static_page_props=static_props)

    assert config.extra_static_page_props == static_props


def test_inertia_config_extra_static_page_props_empty_skips_helpers_import(monkeypatch: pytest.MonkeyPatch) -> None:
    """InertiaConfig skips importing inertia helpers when extra_static_page_props is empty."""
    monkeypatch.setitem(sys.modules, "litestar_vite.inertia.helpers", None)

    default_config = InertiaConfig()
    empty_config = InertiaConfig(extra_static_page_props={})

    assert default_config.extra_static_page_props == {}
    assert empty_config.extra_static_page_props == {}


@pytest.mark.parametrize(
    ("case_name", "prop_value"),
    [
        ("static_prop", lazy("k", 1)),
        ("lazy_deferred_prop", lazy("k", lambda: 1)),
        ("deferred_prop", defer("k", lambda: 1)),
        ("once_prop", once("k", 1)),
        ("optional_prop", optional("k", lambda: 1)),
        ("always_prop", always("k", 1)),
        ("merge_prop", merge("k", [1])),
    ],
)
def test_inertia_config_extra_static_page_props_rejects_top_level_dynamic_props(
    case_name: str, prop_value: Any
) -> None:
    """InertiaConfig rejects special and merge prop wrappers at the top level."""
    with pytest.raises(ValueError, match="extra_static_page_props") as exc_info:
        InertiaConfig(extra_static_page_props={"k": prop_value})

    message = str(exc_info.value)
    assert "'k'" in message, case_name
    assert "share()" in message


@pytest.mark.parametrize(
    ("expected_key", "props"),
    [
        ("nested", {"nested": {"inner": once("inner", 1)}}),
        ("items", {"items": [defer("d", lambda: 1)]}),
        ("pair", {"pair": (always("a", 1),)}),
        ("deep", {"deep": {"entries": [{"merged": merge("m", [1])}]}}),
    ],
)
def test_inertia_config_extra_static_page_props_rejects_nested_dynamic_props(
    expected_key: str, props: dict[str, Any]
) -> None:
    """InertiaConfig rejects special and merge prop wrappers nested inside dicts, lists, and tuples."""
    with pytest.raises(ValueError, match="extra_static_page_props") as exc_info:
        InertiaConfig(extra_static_page_props=props)

    message = str(exc_info.value)
    assert repr(expected_key) in message
    assert "share()" in message


@pytest.mark.parametrize("secret", ["super-secret", b"byte-secret"])
def test_inertia_config_redirect_cookie_secret_hidden_from_repr(secret: str | bytes) -> None:
    cfg = InertiaConfig(redirect_cookie_secret=secret)
    assert cfg.redirect_cookie_secret == secret
    assert "super-secret" not in repr(cfg)
    assert "byte-secret" not in repr(cfg)


@pytest.mark.parametrize("empty_secret", ["", b""])
def test_inertia_config_redirect_cookie_secret_rejects_empty(empty_secret: str | bytes) -> None:
    with pytest.raises(ValueError, match="redirect_cookie_secret"):
        InertiaConfig(redirect_cookie_secret=empty_secret)


def test_validate_mode_rejects_negative_ssr_timeout() -> None:
    ssr = InertiaSSRConfig(timeout=1.0)
    ssr.timeout = -1.0
    config = ViteConfig(mode="hybrid", inertia=InertiaConfig(ssr=ssr), runtime=RuntimeConfig(dev_mode=True))
    with pytest.raises(ValueError, match="timeout must be positive"):
        config.validate_mode()


def test_validate_mode_rejects_zero_ssr_timeout() -> None:
    ssr = InertiaSSRConfig(timeout=1.0)
    ssr.timeout = 0
    config = ViteConfig(mode="hybrid", inertia=InertiaConfig(ssr=ssr), runtime=RuntimeConfig(dev_mode=True))
    with pytest.raises(ValueError, match="timeout must be positive"):
        config.validate_mode()


def test_validate_mode_rejects_page_props_without_inertia() -> None:
    config = ViteConfig(types=TypeGenConfig(generate_page_props=True))
    with pytest.raises(ValueError, match="generate_page_props=True requires Inertia"):
        config.validate_mode()


# ============================================================================
# C2: Capability predicates
# ============================================================================


@pytest.mark.parametrize(
    ("mode", "inertia_enabled", "expected"),
    [
        (
            "spa",
            False,
            {
                "serves_own_html": True,
                "registers_html_catchall": True,
                "wants_inertia_html_shell": False,
                "wants_html_proxy": False,
                "inertia_compatible": True,
                "wants_spa_config": True,
            },
        ),
        (
            "spa",
            True,
            {
                "serves_own_html": True,
                "registers_html_catchall": True,
                "wants_inertia_html_shell": False,
                "wants_html_proxy": False,
                "inertia_compatible": True,
                "wants_spa_config": True,
            },
        ),
        (
            "hybrid",
            False,
            {
                "serves_own_html": True,
                "registers_html_catchall": False,
                "wants_inertia_html_shell": False,
                "wants_html_proxy": False,
                "inertia_compatible": True,
                "wants_spa_config": True,
            },
        ),
        (
            "hybrid",
            True,
            {
                "serves_own_html": True,
                "registers_html_catchall": False,
                "wants_inertia_html_shell": True,
                "wants_html_proxy": False,
                "inertia_compatible": True,
                "wants_spa_config": True,
            },
        ),
        (
            "template",
            False,
            {
                "serves_own_html": True,
                "registers_html_catchall": False,
                "wants_inertia_html_shell": False,
                "wants_html_proxy": False,
                "inertia_compatible": True,
                "wants_spa_config": False,
            },
        ),
        (
            "template",
            True,
            {
                "serves_own_html": True,
                "registers_html_catchall": False,
                "wants_inertia_html_shell": True,
                "wants_html_proxy": False,
                "inertia_compatible": True,
                "wants_spa_config": False,
            },
        ),
        (
            "framework",
            False,
            {
                "serves_own_html": False,
                "registers_html_catchall": False,
                "wants_inertia_html_shell": False,
                "wants_html_proxy": True,
                "inertia_compatible": False,
                "wants_spa_config": False,
            },
        ),
    ],
)
def test_vite_config_capability_predicates(mode: str, inertia_enabled: bool, expected: dict[str, bool]) -> None:
    """Capability predicates return the expected truth table for every canonical mode."""
    inertia = InertiaConfig() if inertia_enabled else None
    config = ViteConfig(mode=cast(_ViteMode, mode), inertia=inertia)
    for prop, want in expected.items():
        assert getattr(config, prop) is want, f"{prop} for mode={mode!r}, inertia={inertia_enabled}"


@pytest.mark.parametrize(
    ("input_mode", "canonical_mode"),
    [("inertia", "hybrid"), ("htmx", "template"), ("ssr", "framework"), ("ssg", "framework")],
)
def test_vite_config_aliases_normalize_to_canonical(input_mode: str, canonical_mode: str) -> None:
    """Documentation aliases collapse to canonical modes at construction (no warnings)."""
    config = ViteConfig(mode=input_mode)  # type: ignore[arg-type]
    assert config.mode == canonical_mode


def test_vite_config_external_mode_with_dev_server_normalizes_silently(recwarn: pytest.WarningsRecorder) -> None:
    """mode='external' is a permanent alias: normalizes to framework without warning."""
    config = ViteConfig(
        mode="external", runtime=RuntimeConfig(external_dev_server=ExternalDevServer(target="http://localhost:4200"))
    )
    assert config.mode == "framework"
    assert not [w for w in recwarn.list if issubclass(w.category, DeprecationWarning)]


def test_vite_config_external_mode_matches_framework_with_dev_server() -> None:
    """``mode='external'`` and ``mode='framework'`` are equivalent given the same dev server."""
    dev_server = ExternalDevServer(target="http://localhost:4200")
    external = ViteConfig(mode="external", runtime=RuntimeConfig(external_dev_server=dev_server))
    framework = ViteConfig(mode="framework", runtime=RuntimeConfig(external_dev_server=dev_server))

    assert external.mode == framework.mode == "framework"
    assert external.runtime.external_dev_server == framework.runtime.external_dev_server
    assert external.proxy_mode == framework.proxy_mode


def test_vite_config_external_mode_without_dev_server_raises() -> None:
    """mode='external' without external_dev_server raises (cannot proxy to nothing)."""
    with pytest.raises(ValueError, match="external_dev_server"):
        ViteConfig(mode="external")


# ============================================================================
# C3: proxy_mode auto-derivation and validation
# ============================================================================


@pytest.mark.parametrize(
    ("mode", "dev_mode", "explicit_proxy_mode", "expected_proxy_mode"),
    [
        ("spa", True, None, "vite"),
        ("hybrid", True, None, "vite"),
        ("template", True, None, "vite"),
        ("framework", True, None, "proxy"),
        ("spa", False, None, None),
        ("framework", False, None, None),
        # User overrides preserved:
        ("spa", True, "vite", "vite"),
        ("framework", True, "vite", "vite"),
    ],
)
def test_vite_config_proxy_mode_auto_derivation(
    mode: str,
    dev_mode: bool,
    explicit_proxy_mode: "str | None",
    expected_proxy_mode: "str | None",
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """proxy_mode auto-derives from mode + dev_mode; explicit values are preserved."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode

    monkeypatch.delenv("VITE_PROXY_MODE", raising=False)
    _cached_resolve_proxy_mode.cache_clear()

    runtime_kwargs: dict[str, Any] = {"dev_mode": dev_mode}
    if explicit_proxy_mode is not None:
        runtime_kwargs["proxy_mode"] = explicit_proxy_mode
    config = ViteConfig(mode=cast(_ViteMode, mode), runtime=RuntimeConfig(**runtime_kwargs))
    assert config.proxy_mode == expected_proxy_mode


@pytest.mark.parametrize("mode", ["spa", "hybrid", "template"])
def test_vite_config_proxy_mode_proxy_with_non_framework_mode_raises(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """proxy_mode='proxy' raises for non-framework modes with a clear message."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode

    monkeypatch.delenv("VITE_PROXY_MODE", raising=False)
    _cached_resolve_proxy_mode.cache_clear()

    with pytest.raises(ValueError, match="only valid with mode='framework'"):
        ViteConfig(mode=cast(_ViteMode, mode), runtime=RuntimeConfig(dev_mode=True, proxy_mode="proxy"))


def test_vite_config_proxy_mode_proxy_with_framework_mode_works(monkeypatch: pytest.MonkeyPatch) -> None:
    """proxy_mode='proxy' is the canonical default for framework mode; no error."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode

    monkeypatch.delenv("VITE_PROXY_MODE", raising=False)
    _cached_resolve_proxy_mode.cache_clear()

    config = ViteConfig(mode="framework", runtime=RuntimeConfig(dev_mode=True, proxy_mode="proxy"))
    assert config.proxy_mode == "proxy"


def test_vite_config_template_mode_with_proxy_env_raises_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reproduce oracledb-vertexai-demo bug: template + VITE_PROXY_MODE=proxy raises at config validation,
    NOT at app construction with a confusing 'Handler already registered' error.
    """
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode

    monkeypatch.setenv("VITE_PROXY_MODE", "proxy")
    _cached_resolve_proxy_mode.cache_clear()

    with pytest.raises(ValueError, match=r"proxy_mode='proxy' is only valid with mode='framework'"):
        ViteConfig(mode="template", runtime=RuntimeConfig(dev_mode=True))


def test_vite_config_proxy_mode_none_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    """proxy_mode auto-derives to None when dev_mode=False, regardless of mode."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode

    monkeypatch.delenv("VITE_PROXY_MODE", raising=False)
    _cached_resolve_proxy_mode.cache_clear()

    for mode in ("spa", "hybrid", "template", "framework"):
        config = ViteConfig(mode=mode, runtime=RuntimeConfig(dev_mode=False))
        assert config.proxy_mode is None, f"{mode!r} should not have a proxy_mode in production"


@pytest.mark.parametrize(
    ("files", "expected_executor"),
    [
        ({"bun.lockb": ""}, "bun"),
        ({"bun.lock": ""}, "bun"),
        ({"deno.lock": "{}"}, "deno"),
        ({"deno.json": "{}"}, "deno"),
        ({"deno.jsonc": "// comment\n{}"}, "deno"),
        ({"pnpm-lock.yaml": ""}, "pnpm"),
        ({"yarn.lock": ""}, "yarn"),
        ({"package-lock.json": "{}"}, "node"),
        ({"package.json": '{"packageManager": "pnpm@9.12.0"}'}, "pnpm"),
        ({"package.json": '{"packageManager": "yarn@4.5.0"}'}, "yarn"),
        ({"package.json": '{"packageManager": "bun@1.2.4"}'}, "bun"),
        ({"package.json": '{"packageManager": "deno@2.2.0"}'}, "deno"),
        ({}, "node"),
    ],
)
def test_detect_runtime_lockfile_and_manifest_precedence(
    tmp_path: Path, files: dict[str, str], expected_executor: str
) -> None:
    """detect_runtime resolves the expected executor from lockfiles, deno configs, and packageManager."""
    from litestar_vite.config import detect_runtime

    for filename, content in files.items():
        (tmp_path / filename).write_text(content, encoding="utf-8")

    assert detect_runtime(tmp_path) == expected_executor


def test_vite_config_auto_detects_executor_from_root_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ViteConfig auto-detects runtime.executor and default commands from root_dir when not explicitly set."""
    from litestar_vite.executor import DenoExecutor

    monkeypatch.delenv("LITESTAR_VITE_RUNTIME", raising=False)
    monkeypatch.delenv("VITE_EXECUTOR", raising=False)
    (tmp_path / "deno.json").write_text('{"tasks": {"dev": "vite"}}', encoding="utf-8")

    config = ViteConfig(paths=PathConfig(root=tmp_path))

    assert config.runtime.executor == "deno"
    assert config.runtime.run_command == ["deno", "task", "dev"]
    assert config.runtime.build_command == ["deno", "task", "build"]
    assert isinstance(config.executor, DenoExecutor)


def test_vite_config_env_and_explicit_executor_override_lockfiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LITESTAR_VITE_RUNTIME and explicit RuntimeConfig(executor=...) take precedence over lockfiles."""
    (tmp_path / "deno.lock").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("LITESTAR_VITE_RUNTIME", "bun")
    env_config = ViteConfig(paths=PathConfig(root=tmp_path))
    assert env_config.runtime.executor == "bun"

    monkeypatch.delenv("LITESTAR_VITE_RUNTIME", raising=False)
    explicit_config = ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(executor="pnpm"))
    assert explicit_config.runtime.executor == "pnpm"


@pytest.mark.parametrize(
    ("filename", "content", "expected_is_react"),
    [
        (
            "deno.json",
            '{"imports": {"@vitejs/plugin-react": "npm:@vitejs/plugin-react@^4.3.0", "react": "npm:react@^19.0.0"}}',
            True,
        ),
        (
            "deno.jsonc",
            '// Deno 2 config with comments\n{"imports": {"react": "npm:react@^19.0.0", "react-dom": "npm:react-dom@^19.0.0"}}',
            True,
        ),
        ("deno.json", '{"imports": {"vue": "npm:vue@^3.5.0"}}', False),
    ],
)
def test_vite_config_auto_detect_react_from_deno_json(
    tmp_path: Path, filename: str, content: str, expected_is_react: bool
) -> None:
    """ViteConfig._auto_detect_react detects React imports inside deno.json and deno.jsonc."""
    (tmp_path / filename).write_text(content, encoding="utf-8")

    config = ViteConfig(paths=PathConfig(root=tmp_path))

    assert config.is_react is expected_is_react
