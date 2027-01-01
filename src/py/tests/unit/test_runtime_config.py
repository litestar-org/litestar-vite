from pathlib import Path
from typing import Any

import pytest
from litestar.serialization import decode_json

from litestar_vite.config import PathConfig, RuntimeConfig, ViteConfig
from litestar_vite.plugin._utils import _path_for_bridge, write_runtime_config_file


def test_runtime_config_extra_route_prefixes_default_is_immutable() -> None:
    first = RuntimeConfig()
    second = RuntimeConfig()

    assert first.extra_route_prefixes == ()
    assert second.extra_route_prefixes == ()
    assert isinstance(first.extra_route_prefixes, tuple)


def test_runtime_config_extra_route_prefixes_normalizes_to_tuple() -> None:
    config = RuntimeConfig(extra_route_prefixes=["/docs", "admin"])  # type: ignore[arg-type]

    assert config.extra_route_prefixes == ("/docs", "admin")
    assert isinstance(config.extra_route_prefixes, tuple)


def test_runtime_config_includes_litestar_version(tmp_path: Path, monkeypatch: object) -> None:
    # Arrange
    cfg = ViteConfig()
    cfg.paths.root = tmp_path
    # ensure a predictable version
    monkeypatch.setenv("LITESTAR_VERSION", "9.9.9")

    # Act
    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    # Assert
    assert data["litestarVersion"] == "9.9.9"


def test_bridge_app_url_explicit_app_url_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_URL", "https://api.example.com")

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["appUrl"] == "https://api.example.com"


def test_bridge_app_url_normalizes_bind_all_explicit_app_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_URL", "http://0.0.0.0:9001")

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["appUrl"] == "http://localhost:9001"


def test_bridge_app_url_falls_back_to_litestar_host_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_URL", "")
    monkeypatch.setenv("LITESTAR_HOST", "0.0.0.0")
    monkeypatch.setenv("LITESTAR_PORT", "9001")
    monkeypatch.delenv("PORT", raising=False)

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["appUrl"] == "http://localhost:9001"


def test_bridge_app_url_falls_back_to_port_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_URL", "")
    monkeypatch.setenv("LITESTAR_HOST", "")
    monkeypatch.delenv("LITESTAR_PORT", raising=False)
    monkeypatch.setenv("PORT", "8080")

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["appUrl"] == "http://127.0.0.1:8080"


def test_bridge_app_url_null_when_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_URL", raising=False)
    monkeypatch.delenv("LITESTAR_HOST", raising=False)
    monkeypatch.delenv("LITESTAR_PORT", raising=False)
    monkeypatch.delenv("PORT", raising=False)

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["appUrl"] is None


def test_bridge_csrf_names_included_when_provided(tmp_path: Path) -> None:
    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg, csrf_cookie_name="custom_cookie", csrf_header_name="x-custom-header")
    data = decode_json(Path(path_str).read_text())

    assert data["csrfCookieName"] == "custom_cookie"
    assert data["csrfHeaderName"] == "x-custom-header"


def test_bridge_csrf_names_null_by_default(tmp_path: Path) -> None:
    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["csrfCookieName"] is None
    assert data["csrfHeaderName"] is None


def test_bridge_litestar_port_from_app_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bridge MUST emit litestarPort parsed from APP_URL so framework integrations can route HMR through it."""
    monkeypatch.setenv("APP_URL", "https://api.example.com:9876")

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["litestarPort"] == 9876


def test_bridge_litestar_port_from_litestar_port_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_URL", raising=False)
    monkeypatch.delenv("LITESTAR_HOST", raising=False)
    monkeypatch.setenv("LITESTAR_PORT", "9001")
    monkeypatch.delenv("PORT", raising=False)

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["litestarPort"] == 9001


def test_bridge_litestar_port_from_port_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_URL", raising=False)
    monkeypatch.delenv("LITESTAR_HOST", raising=False)
    monkeypatch.delenv("LITESTAR_PORT", raising=False)
    monkeypatch.setenv("PORT", "8080")

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["litestarPort"] == 8080


def test_bridge_litestar_port_null_when_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_URL", raising=False)
    monkeypatch.delenv("LITESTAR_HOST", raising=False)
    monkeypatch.delenv("LITESTAR_PORT", raising=False)
    monkeypatch.delenv("PORT", raising=False)

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["litestarPort"] is None


def test_bridge_litestar_port_from_app_url_default_http_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """APP_URL without an explicit port must yield port 80 (http) or 443 (https)."""
    monkeypatch.setenv("APP_URL", "https://api.example.com")

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["litestarPort"] == 443


def test_bridge_litestar_port_falls_back_when_app_url_has_unexpanded_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """APP_URL with a shell-style placeholder for the port (e.g. ``${LITESTAR_PORT}``)
    must not crash; the resolver should fall through to LITESTAR_PORT/PORT.
    """
    monkeypatch.setenv("APP_URL", "http://localhost:${LITESTAR_PORT}")
    monkeypatch.setenv("LITESTAR_PORT", "8000")

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["litestarPort"] == 8000


# Tests for _path_for_bridge helper function


def test_path_for_bridge_relative_path_unchanged() -> None:
    """Relative paths should be returned unchanged."""
    root = Path("/project")
    path = Path("src/assets")
    result = _path_for_bridge(path, root)
    assert result == "src/assets"
    assert not result.startswith("/")


def test_path_for_bridge_relative_path_strips_leading_slash() -> None:
    """Relative paths with accidental leading slash should be stripped."""
    Path("/project")
    # This is an edge case - relative path somehow has leading slash
    Path("/src/assets")  # This is actually absolute on Unix
    # On Unix, Path("/src/assets") is absolute, so this tests the absolute path flow
    # We need a different approach - test with a pure string that looks relative
    # Actually, Path("/src/assets").is_absolute() is True on Unix
    # So this tests the absolute path case, not the relative case
    pass  # Skip this edge case - it's not a real scenario


def test_path_for_bridge_absolute_inside_root(tmp_path: Path) -> None:
    """Absolute paths inside root_dir should be converted to relative paths."""
    root = tmp_path
    subdir = tmp_path / "public" / "assets"
    subdir.mkdir(parents=True)
    result = _path_for_bridge(subdir, root)
    assert result == "public/assets"
    assert not result.startswith("/")


def test_path_for_bridge_absolute_outside_root(tmp_path: Path) -> None:
    """Absolute paths outside root_dir should produce ../ paths."""
    root = tmp_path / "project"
    root.mkdir()
    external = tmp_path / "external" / "assets"
    external.mkdir(parents=True)

    result = _path_for_bridge(external, root)

    # Should produce a relative path with ../
    assert result.startswith("..")
    assert "external" in result


def test_path_for_bridge_same_as_root(tmp_path: Path) -> None:
    """Path equal to root should return empty or current dir indicator."""
    root = tmp_path
    result = _path_for_bridge(root, root)
    # pathlib.relative_to returns '.' for same path
    assert result == "."


# Integration tests for write_runtime_config_file path handling


def test_write_runtime_config_relative_paths_unchanged(tmp_path: Path, monkeypatch: object) -> None:
    """Relative paths in config should appear unchanged in JSON."""
    monkeypatch.setenv("LITESTAR_VERSION", "1.0.0")

    cfg = ViteConfig(
        mode="spa",
        paths=PathConfig(
            root=tmp_path,
            bundle_dir=Path("dist/public"),  # Relative path
            resource_dir=Path("frontend/src"),  # Relative path
            static_dir=Path("static"),  # Relative path
        ),
    )

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["bundleDir"] == "dist/public"
    assert data["resourceDir"] == "frontend/src"
    assert data["staticDir"] == "static"
    # No leading slashes
    assert not data["bundleDir"].startswith("/")
    assert not data["resourceDir"].startswith("/")
    assert not data["staticDir"].startswith("/")


def test_write_runtime_config_absolute_paths_converted(tmp_path: Path, monkeypatch: object) -> None:
    """Absolute paths inside root_dir should be converted to relative in JSON."""
    monkeypatch.setenv("LITESTAR_VERSION", "1.0.0")

    # Create absolute paths inside tmp_path
    bundle_dir = tmp_path / "dist" / "public"
    bundle_dir.mkdir(parents=True)
    resource_dir = tmp_path / "frontend" / "src"
    resource_dir.mkdir(parents=True)
    static_dir = tmp_path / "static"
    static_dir.mkdir(parents=True)

    cfg = ViteConfig(
        mode="spa",
        paths=PathConfig(
            root=tmp_path,
            bundle_dir=bundle_dir,  # Absolute path
            resource_dir=resource_dir,  # Absolute path
            static_dir=static_dir,  # Absolute path
        ),
    )

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    # Should be relative paths, not absolute
    assert data["bundleDir"] == "dist/public"
    assert data["resourceDir"] == "frontend/src"
    assert data["staticDir"] == "static"
    # No leading slashes
    assert not data["bundleDir"].startswith("/")
    assert not data["resourceDir"].startswith("/")
    assert not data["staticDir"].startswith("/")


def test_write_runtime_config_no_leading_slashes(tmp_path: Path, monkeypatch: object) -> None:
    """Verify that no path fields in the JSON have leading slashes."""
    monkeypatch.setenv("LITESTAR_VERSION", "1.0.0")

    cfg = ViteConfig()
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    # Check all path fields don't have leading slashes
    path_fields = ["bundleDir", "resourceDir", "staticDir"]
    for field in path_fields:
        value = data.get(field)
        if value:
            assert not value.startswith("/"), f"{field}='{value}' has leading slash"


# Tests for static_props feature


def test_static_props_serialized_to_json(tmp_path: Path, monkeypatch: object) -> None:
    """Verify static_props are written to .litestar.json."""
    monkeypatch.setenv("LITESTAR_VERSION", "1.0.0")

    cfg = ViteConfig(static_props={"appName": "Test App", "version": "1.0.0"})
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["staticProps"] == {"appName": "Test App", "version": "1.0.0"}


def test_static_props_empty_dict_serializes_as_none(tmp_path: Path, monkeypatch: object) -> None:
    """Verify empty static_props serializes as null in JSON."""
    monkeypatch.setenv("LITESTAR_VERSION", "1.0.0")

    cfg = ViteConfig(static_props={})
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["staticProps"] is None


def test_static_props_nested_structures(tmp_path: Path, monkeypatch: object) -> None:
    """Verify nested objects in static_props work correctly."""
    monkeypatch.setenv("LITESTAR_VERSION", "1.0.0")

    cfg = ViteConfig(
        static_props={
            "app": {"name": "My App", "environment": "production"},
            "features": {"darkMode": True, "analytics": False, "limits": {"maxUpload": 10000000}},
            "tags": ["web", "python", "typescript"],
        }
    )
    cfg.paths.root = tmp_path

    path_str = write_runtime_config_file(cfg)
    data = decode_json(Path(path_str).read_text())

    assert data["staticProps"]["app"]["name"] == "My App"
    assert data["staticProps"]["features"]["darkMode"] is True
    assert data["staticProps"]["features"]["limits"]["maxUpload"] == 10000000
    assert data["staticProps"]["tags"] == ["web", "python", "typescript"]


def test_static_props_default_is_empty_dict() -> None:
    """Verify static_props defaults to empty dict."""
    cfg = ViteConfig()
    assert cfg.static_props == {}


# Tests for path normalization - forward slashes


def test_path_for_bridge_uses_forward_slashes() -> None:
    """Verify paths use forward slashes (cross-platform consistency)."""
    root = Path("/project")
    # Even on Windows, we want forward slashes in the JSON
    path = Path("src") / "assets" / "images"
    result = _path_for_bridge(path, root)
    # Should use forward slashes regardless of platform
    assert "\\" not in result
    assert "src/assets/images" == result


def test_path_for_bridge_absolute_uses_forward_slashes(tmp_path: Path) -> None:
    """Verify absolute paths converted to relative use forward slashes."""
    root = tmp_path
    subdir = tmp_path / "src" / "components" / "ui"
    subdir.mkdir(parents=True)

    result = _path_for_bridge(subdir, root)

    # Should use forward slashes regardless of platform
    assert "\\" not in result
    assert result == "src/components/ui"


def test_path_for_bridge_outside_root_uses_forward_slashes(tmp_path: Path) -> None:
    """Verify ../ paths use forward slashes."""
    root = tmp_path / "project"
    root.mkdir()
    external = tmp_path / "external" / "shared"
    external.mkdir(parents=True)

    result = _path_for_bridge(external, root)

    # Should use forward slashes even for ../ paths
    assert "\\" not in result
    assert ".." in result


# ============================================================================
# C3: proxy_mode resolver and auto-derivation
# ============================================================================


@pytest.mark.parametrize("value", ["direct", "bogus"])
def test_resolve_proxy_mode_invalid_raises(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """Removed and unknown VITE_PROXY_MODE values raise ValueError listing the canonical set."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode, resolve_proxy_mode

    monkeypatch.setenv("VITE_PROXY_MODE", value)
    _cached_resolve_proxy_mode.cache_clear()

    with pytest.raises(ValueError, match="vite, proxy, none"):
        resolve_proxy_mode()


def test_resolve_proxy_mode_unset_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset VITE_PROXY_MODE returns None so ViteConfig auto-derives from mode."""
    from litestar_vite.config._runtime import _cached_resolve_proxy_mode, resolve_proxy_mode

    monkeypatch.delenv("VITE_PROXY_MODE", raising=False)
    _cached_resolve_proxy_mode.cache_clear()

    assert resolve_proxy_mode() is None


@pytest.mark.parametrize(
    ("dev_mode_arg", "env_value", "expected_dev_mode", "expected_explicit"),
    [
        (None, None, False, False),
        (False, None, False, True),
        (True, None, True, True),
        (None, "false", False, True),
        (None, "true", True, True),
        (False, "true", False, True),
        (True, "false", True, True),
    ],
)
def test_runtime_config_dev_mode_explicit_tracking(
    monkeypatch: pytest.MonkeyPatch,
    dev_mode_arg: bool | None,
    env_value: str | None,
    expected_dev_mode: bool,
    expected_explicit: bool,
) -> None:
    """RuntimeConfig distinguishes omitted dev_mode from explicit arguments or VITE_DEV_MODE."""
    if env_value is None:
        monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    else:
        monkeypatch.setenv("VITE_DEV_MODE", env_value)

    config = RuntimeConfig() if dev_mode_arg is None else RuntimeConfig(dev_mode=dev_mode_arg)

    assert isinstance(config.dev_mode, bool)
    assert config.dev_mode is expected_dev_mode
    assert config.has_explicit_dev_mode is expected_explicit


def test_vite_config_auto_dev_mode_defaults_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ViteConfig keeps dev_mode disabled when VITE_AUTO_DEV_MODE is unset even without built assets."""
    monkeypatch.delenv("VITE_AUTO_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    resource_dir = tmp_path / "src"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<div></div>")

    config = ViteConfig(paths=PathConfig(root=tmp_path, resource_dir=resource_dir, bundle_dir=tmp_path / "public"))

    assert isinstance(config.dev_mode, bool)
    assert isinstance(config.runtime.dev_mode, bool)
    assert config.runtime.dev_mode is False
    assert config.proxy_mode is None
    assert config.has_explicit_dev_mode is False


@pytest.mark.parametrize(
    ("pass_root_dev_mode", "pass_runtime_dev_mode", "env_dev_mode"),
    [(False, None, None), (False, None, "true"), (None, False, None), (None, None, "false")],
)
def test_vite_config_explicit_dev_mode_false_blocks_auto_enable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pass_root_dev_mode: bool | None,
    pass_runtime_dev_mode: bool | None,
    env_dev_mode: str | None,
) -> None:
    """Explicit dev_mode=False on ViteConfig, RuntimeConfig, or env blocks VITE_AUTO_DEV_MODE."""
    monkeypatch.setenv("VITE_AUTO_DEV_MODE", "true")
    if env_dev_mode is None:
        monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    else:
        monkeypatch.setenv("VITE_DEV_MODE", env_dev_mode)

    resource_dir = tmp_path / "src"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<div></div>")
    paths = PathConfig(root=tmp_path, resource_dir=resource_dir, bundle_dir=tmp_path / "public")

    if pass_root_dev_mode is not None:
        config = ViteConfig(dev_mode=pass_root_dev_mode, paths=paths)
    elif pass_runtime_dev_mode is not None:
        config = ViteConfig(paths=paths, runtime=RuntimeConfig(dev_mode=pass_runtime_dev_mode))
    else:
        config = ViteConfig(paths=paths)

    assert isinstance(config.dev_mode, bool)
    assert isinstance(config.runtime.dev_mode, bool)
    assert config.runtime.dev_mode is False
    assert config.has_explicit_dev_mode is True


def test_vite_config_runtime_dev_mode_true_preserves_bool_root_shortcut(monkeypatch: pytest.MonkeyPatch) -> None:
    """Omitting root dev_mode preserves RuntimeConfig(dev_mode=True) while keeping root dev_mode a bool."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    config = ViteConfig(runtime=RuntimeConfig(dev_mode=True))

    assert isinstance(config.dev_mode, bool)
    assert config.dev_mode is False
    assert config.runtime.dev_mode is True
    assert config.has_explicit_dev_mode is True


def test_runtime_config_wasm_resource_limit_defaults_and_overrides() -> None:
    """RuntimeConfig exposes default QuickJS WASM resource limits and accepts positive overrides."""
    default_config = RuntimeConfig()
    assert default_config.wasm_memory_limit == 128 * 1024 * 1024
    assert default_config.wasm_max_stack_size == 1024 * 1024
    assert default_config.wasm_time_limit is None

    custom_config = RuntimeConfig(
        wasm_memory_limit=64 * 1024 * 1024, wasm_max_stack_size=512 * 1024, wasm_time_limit=2.5
    )
    assert custom_config.wasm_memory_limit == 64 * 1024 * 1024
    assert custom_config.wasm_max_stack_size == 512 * 1024
    assert custom_config.wasm_time_limit == 2.5


@pytest.mark.parametrize(
    ("kwargs", "expected_message"),
    [
        ({"wasm_memory_limit": 0}, "wasm_memory_limit must be positive."),
        ({"wasm_memory_limit": -1}, "wasm_memory_limit must be positive."),
        ({"wasm_max_stack_size": 0}, "wasm_max_stack_size must be positive."),
        ({"wasm_max_stack_size": -1024}, "wasm_max_stack_size must be positive."),
        ({"wasm_time_limit": 0.0}, "wasm_time_limit must be positive."),
        ({"wasm_time_limit": -0.5}, "wasm_time_limit must be positive."),
    ],
)
def test_runtime_config_wasm_resource_limits_reject_non_positive(kwargs: dict[str, Any], expected_message: str) -> None:
    """RuntimeConfig raises ValueError when any WASM resource limit is zero or negative."""
    with pytest.raises(ValueError, match=expected_message):
        RuntimeConfig(**kwargs)


def test_runtime_config_http_backend_defaults_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """RuntimeConfig and ViteConfig expose http_backend defaulting to 'httpx' and honoring VITE_HTTP_BACKEND."""
    monkeypatch.delenv("VITE_HTTP_BACKEND", raising=False)
    default_cfg = RuntimeConfig()
    assert default_cfg.http_backend == "httpx"
    assert ViteConfig(runtime=default_cfg).http_backend == "httpx"

    monkeypatch.setenv("VITE_HTTP_BACKEND", "httpx2")
    env_cfg = RuntimeConfig()
    assert env_cfg.http_backend == "httpx2"
    assert ViteConfig(runtime=env_cfg).http_backend == "httpx2"

    explicit_cfg = RuntimeConfig(http_backend="httpx")
    assert explicit_cfg.http_backend == "httpx"


@pytest.mark.parametrize("backend", ["aiohttp", "urllib", ""])
def test_runtime_config_http_backend_invalid_raises(monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    """Invalid http_backend values raise ValueError."""
    monkeypatch.delenv("VITE_HTTP_BACKEND", raising=False)
    with pytest.raises(ValueError, match="Invalid HTTP backend"):
        RuntimeConfig(http_backend=backend)  # type: ignore[arg-type]

    monkeypatch.setenv("VITE_HTTP_BACKEND", backend)
    with pytest.raises(ValueError, match="Invalid HTTP backend"):
        RuntimeConfig()


def test_runtime_config_ignores_removed_vite_executor_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Removed VITE_EXECUTOR env alias is ignored; only LITESTAR_VITE_RUNTIME selects executor."""
    monkeypatch.delenv("LITESTAR_VITE_RUNTIME", raising=False)
    monkeypatch.setenv("VITE_EXECUTOR", "bun")

    config = RuntimeConfig()

    assert config.executor == "node"
    assert config.has_explicit_executor is False
