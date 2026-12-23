"""Tests for SPA mode handler."""

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
from litestar import Litestar, get
from litestar.config.csrf import CSRFConfig
from litestar.connection import Request
from litestar.exceptions import ImproperlyConfiguredException
from litestar.params import FromPath, FromQuery
from litestar.testing import AsyncTestClient

from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig, ViteConfig
from litestar_vite.handler import AppHandler
from litestar_vite.handler import _app as app_module
from litestar_vite.handler._routing import request_accepts_html
from litestar_vite.plugin import is_litestar_route

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


@pytest.fixture
def temp_resource_dir(tmp_path: Path) -> Path:
    """Create a temporary resource directory with index.html.

    Returns:
        Temporary resource directory path.
    """
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    index_html = resource_dir / "index.html"
    index_html.write_text(
        """
        <!DOCTYPE html>
        <html>
        <head><title>Test SPA</title></head>
        <body><div id="app"></div></body>
        </html>
        """
    )
    return resource_dir


@pytest.fixture
def temp_resource_dir_with_entry(tmp_path: Path) -> Path:
    """Create a temporary resource directory with an entry point script.

    Returns:
        The fixture value.
    """
    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    index_html = resource_dir / "index.html"
    index_html.write_text(
        """
        <!DOCTYPE html>
        <html>
        <head><title>Test SPA</title></head>
        <body>
          <div id="app"></div>
          <script type="module" src="/resources/main.tsx"></script>
        </body>
        </html>
        """
    )
    return resource_dir


@pytest.fixture
def spa_config(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> ViteConfig:
    """Create a ViteConfig for SPA mode.

    Returns:
        The fixture value.
    """
    from litestar_vite.config import PathConfig, RuntimeConfig

    # Clear environment variables that might affect config
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    return ViteConfig(
        mode="spa", paths=PathConfig(resource_dir=temp_resource_dir), runtime=RuntimeConfig(dev_mode=False)
    )


def test_load_manifest_sync_reads_vite_default_manifest_path(tmp_path: Path) -> None:
    """AppHandler should load Vite's default bundle_dir/.vite/manifest.json."""
    from litestar_vite.config import PathConfig, RuntimeConfig

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<html></html>")

    bundle_dir = tmp_path / "public"
    manifest_path = bundle_dir / ".vite" / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text('{"main.js":{"file":"assets/main.hash.js"}}')

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, resource_dir="resources", bundle_dir="public", static_dir="public"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    handler = AppHandler(config)

    handler._load_manifest_sync()

    assert handler._manifest == {"main.js": {"file": "assets/main.hash.js"}}


def test_load_manifest_sync_absent_manifest_does_not_log_path(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from litestar_vite.config import PathConfig, RuntimeConfig

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, resource_dir="resources", bundle_dir="public", static_dir="public"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    handler = AppHandler(config)
    with caplog.at_level("WARNING"):
        handler._load_manifest_sync()
    assert str(config.resolve_manifest_path()) not in caplog.text


@pytest.mark.anyio
async def test_load_manifest_async_absent_manifest_does_not_log_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from litestar_vite.config import PathConfig, RuntimeConfig

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, resource_dir="resources", bundle_dir="public", static_dir="public"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    handler = AppHandler(config)
    with caplog.at_level("WARNING"):
        await handler._load_manifest_async()
    assert str(config.resolve_manifest_path()) not in caplog.text


@pytest.fixture
def spa_config_dev(temp_resource_dir: Path) -> ViteConfig:
    """Create a ViteConfig for SPA mode in development.

    Returns:
        The fixture value.
    """
    from litestar_vite.config import PathConfig, RuntimeConfig

    return ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        dev_mode=True,
        runtime=RuntimeConfig(dev_mode=True),
    )


@pytest.fixture
def hybrid_config_dev(temp_resource_dir_with_entry: Path) -> ViteConfig:
    """Create a ViteConfig for hybrid (Inertia) mode in development.

    Returns:
        The fixture value.
    """
    from litestar_vite.config import InertiaConfig, PathConfig, RuntimeConfig

    return ViteConfig(
        mode="hybrid",
        inertia=InertiaConfig(),
        paths=PathConfig(resource_dir=temp_resource_dir_with_entry),
        dev_mode=True,
        runtime=RuntimeConfig(dev_mode=True),
    )


async def test_spa_handler_initialization(spa_config: ViteConfig) -> None:
    """Test SPA handler initialization."""
    handler = AppHandler(spa_config)

    assert handler._config == spa_config
    assert handler._cached_html is None
    assert not handler._initialized

    await handler.initialize_async()

    assert handler._initialized
    assert handler._cached_html is not None
    assert "Test SPA" in handler._cached_html


async def test_spa_handler_production_mode(spa_config: ViteConfig) -> None:
    """Test SPA handler serves cached HTML in production."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    @get("/")
    async def index() -> str:
        return "placeholder"

    app = Litestar(route_handlers=[index])
    async with AsyncTestClient(app=app) as client:
        # Create a mock request by making an actual request
        await client.get("/")
        mock_request = Mock(spec=Request)
        mock_request.app = app
        mock_request.scope = {}

        html = await handler.get_html(mock_request)

        assert html is not None
        assert "Test SPA" in html
        assert '<div id="app"></div>' in html


async def test_spa_handler_not_initialized_error(spa_config: ViteConfig) -> None:
    """Test that calling get_html before initialization raises error."""
    handler = AppHandler(spa_config)

    mock_request = Mock()
    with pytest.raises(ImproperlyConfiguredException, match="not initialized"):
        await handler.get_html(mock_request)


@pytest.mark.asyncio
async def test_spa_get_bytes_lazy_initialize(tmp_path: Path) -> None:
    """get_bytes should lazily initialize when lifespan didn't run."""
    from litestar_vite.config import PathConfig, RuntimeConfig

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text("<!doctype html><html></html>")

    config = ViteConfig(
        mode="spa",
        dev_mode=False,
        paths=PathConfig(root=tmp_path, resource_dir=resource_dir, bundle_dir=tmp_path / "public"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    handler = AppHandler(config)
    # Simulate a worker that never ran initialize()
    handler._initialized = False

    data = await handler.get_bytes()

    assert data.startswith(b"<!doctype html>")


async def test_spa_handler_missing_index_html(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that missing index.html raises error."""
    from litestar_vite.config import PathConfig, RuntimeConfig

    # Clear environment variables
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    # No index.html created

    config = ViteConfig(mode="spa", paths=PathConfig(resource_dir=resource_dir), runtime=RuntimeConfig(dev_mode=False))
    handler = AppHandler(config)

    with pytest.raises(ImproperlyConfiguredException, match=r"index\.html not found"):
        await handler.initialize_async()


async def test_spa_handler_dev_mode_proxy(spa_config_dev: ViteConfig, mocker: "MockerFixture") -> None:
    """Test SPA handler proxies to Vite dev server in dev mode."""
    handler = AppHandler(spa_config_dev)

    expected_url = "http://127.0.0.1:5173"
    fetch_mock = Mock(return_value="<html><head></head><body>Dev Server HTML</body></html>")
    with patch.object(AppHandler, "_fetch_vite_url_sync", fetch_mock):
        await handler.initialize_async(vite_url=expected_url)

        mock_request = Mock(scope={})
        html = await handler.get_html(mock_request)

        assert "Dev Server HTML" in html
        fetch_mock.assert_called_once_with(f"{expected_url}/")


async def test_hybrid_dev_mode_uses_local_index_and_injects_vite(hybrid_config_dev: ViteConfig) -> None:
    """Hybrid mode should serve local index.html and use Vite HTML transforms."""
    handler = AppHandler(hybrid_config_dev)
    await handler.initialize_async(vite_url="http://127.0.0.1:5173")

    mock_request = Mock(scope={})
    proxy_mock = AsyncMock()
    transform_mock = AsyncMock(
        return_value='<html><script src="/static/@vite/client"></script>'
        '<script type="module" src="/static/resources/main.tsx"></script></html>'
    )
    with (
        patch.object(AppHandler, "_proxy_to_dev_server", proxy_mock),
        patch.object(AppHandler, "_transform_html_with_vite", transform_mock),
    ):
        html = await handler.get_html(mock_request, page_data={"component": "Home", "props": {}, "url": "/landing"})

    assert "/static/@vite/client" in html
    assert "/static/resources/main.tsx" in html
    proxy_mock.assert_not_called()
    transform_mock.assert_called_once()


async def test_spa_handler_dev_mode_proxy_error(spa_config_dev: ViteConfig) -> None:
    """Test SPA handler returns startup page when dev server not ready."""
    handler = AppHandler(spa_config_dev)

    with patch.object(AppHandler, "_fetch_vite_url_sync", Mock(side_effect=OSError("Connection refused"))):
        await handler.initialize_async(vite_url="http://127.0.0.1:5173")

        mock_request = Mock(scope={})
        result = await handler.get_html(mock_request)
        assert "server" in result.lower() and "starting" in result.lower()
        assert 'meta http-equiv="refresh"' in result
        assert "http://127.0.0.1:5173" in result


async def test_spa_handler_shutdown(spa_config_dev: ViteConfig) -> None:
    """Test SPA handler shutdown completes cleanly."""
    handler = AppHandler(spa_config_dev)

    await handler.initialize_async(vite_url="http://127.0.0.1:5173")
    assert handler.is_initialized is True

    await handler.shutdown_async()


async def test_spa_handler_create_route_handler(spa_config: ViteConfig) -> None:
    """Test creating a Litestar route handler from SPA handler."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Verify it's a valid route handler (decorated function)
    assert callable(route)
    # The @get decorator returns a decorated function, not the raw function
    assert route.__class__.__name__ in ("get", "HTTPRouteHandler")


async def test_spa_handler_route_handler_integration(spa_config: ViteConfig) -> None:
    """Test SPA handler route handler in a Litestar app."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    app = Litestar(route_handlers=[route])

    async with AsyncTestClient(app=app) as client:
        # Test root path
        response = await client.get("/")
        assert response.status_code == 200
        assert "Test SPA" in response.text

        # Test nested path (catch-all)
        response = await client.get("/users/123")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_caches_html(spa_config: ViteConfig, temp_resource_dir: Path) -> None:
    """Test that SPA handler caches HTML and doesn't reload on every request."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    mock_request = Mock(scope={})
    html1 = await handler.get_html(mock_request)

    # Modify the file on disk
    index_html = temp_resource_dir / "index.html"
    index_html.write_text("<html><body>MODIFIED</body></html>")

    # Get HTML second time - should still be cached
    html2 = await handler.get_html(mock_request)

    assert html1 == html2
    assert "MODIFIED" not in html2
    assert "Test SPA" in html2


async def test_spa_handler_double_initialization(spa_config: ViteConfig) -> None:
    """Test that double initialization is safe (idempotent)."""
    handler = AppHandler(spa_config)

    await handler.initialize_async()
    cached_html_1 = handler._cached_html

    await handler.initialize_async()
    cached_html_2 = handler._cached_html

    # Should not reload
    assert cached_html_1 == cached_html_2


async def test_spa_handler_fallback_load(spa_config: ViteConfig) -> None:
    """Test that handler can load HTML even if not pre-initialized."""
    handler = AppHandler(spa_config)
    # Don't call initialize()

    handler._initialized = True  # Fake initialization to bypass check
    handler._cached_html = None  # But no cached HTML

    mock_request = Mock(scope={})
    html = await handler.get_html(mock_request)

    assert html is not None
    assert "Test SPA" in html


# ============================================================================
# SPA Handler Transformation Tests
# ============================================================================


@pytest.fixture
def spa_config_for_caching(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> ViteConfig:
    """Create a ViteConfig for testing SPA caching behavior.

    Note: No InertiaConfig to avoid auto-enabling CSRF which breaks mock requests.

    Returns:
        ViteConfig: Configured for SPA with transformations enabled.
    """
    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    # Clear environment variables
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    return ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=False, app_selector="#app"),
    )


@pytest.fixture
def spa_config_with_script_element(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> ViteConfig:
    """Create a ViteConfig with Inertia script element mode enabled.

    Note: InertiaConfig auto-enables CSRF, so these tests pass page_data which
    bypasses the CSRF check path.

    Returns:
        The fixture value.
    """
    from litestar_vite.config import InertiaConfig, PathConfig, RuntimeConfig, SPAConfig

    # Clear environment variables
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    return ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(app_selector="#app"),  # CSRF auto-enabled by InertiaConfig
        inertia=InertiaConfig(use_script_element=True),  # v2.3+ optimization
    )


async def test_spa_handler_transform_html_with_page_data(spa_config_with_script_element: ViteConfig) -> None:
    """Test that get_html injects page data as script element."""
    handler = AppHandler(spa_config_with_script_element)
    await handler.initialize_async()

    page_data = {"component": "Home", "props": {"user": "test"}}

    mock_request = Mock(scope={})
    html = await handler.get_html(mock_request, page_data=page_data)

    assert '<script type="application/json" id="app_page" data-page="app">' in html
    assert "Home" in html
    assert "test" in html


async def test_spa_handler_caches_transformed_html(spa_config_for_caching: ViteConfig) -> None:
    """Test that transformed HTML is cached in production."""
    handler = AppHandler(spa_config_for_caching)
    await handler.initialize_async()

    mock_request = Mock()

    # First call should cache
    html1 = await handler.get_html(mock_request)
    assert handler._cached_transformed_html is not None

    # Second call should use cache
    html2 = await handler.get_html(mock_request)
    assert html1 == html2


async def test_spa_handler_page_data_bypasses_cache(spa_config_for_caching: ViteConfig) -> None:
    """Test that page_data bypasses transformed HTML cache."""
    handler = AppHandler(spa_config_for_caching)
    await handler.initialize_async()

    mock_request = Mock()

    # Call without page_data to populate cache
    html_cached = await handler.get_html(mock_request)
    assert handler._cached_transformed_html is not None

    # Call with page_data should get fresh transformation
    page_data = {"component": "About", "props": {}}
    html_with_data = await handler.get_html(mock_request, page_data=page_data)

    # Should have page data
    assert "About" in html_with_data
    # But the cached version shouldn't have page data
    assert "About" not in html_cached


async def test_spa_handler_get_html_sync(spa_config_for_caching: ViteConfig) -> None:
    """Test the synchronous get_html_sync method."""
    handler = AppHandler(spa_config_for_caching)
    await handler.initialize_async()

    # Should work synchronously
    html = handler.get_html_sync()

    assert "Test SPA" in html


async def test_spa_handler_get_html_sync_with_page_data(spa_config_with_script_element: ViteConfig) -> None:
    """Test get_html_sync with page_data using script element."""
    handler = AppHandler(spa_config_with_script_element)
    await handler.initialize_async()

    page_data = {"component": "Home", "props": {"message": "Hello"}}

    html = handler.get_html_sync(page_data=page_data)

    # use_script_element=True - page data injected as script element
    assert '<script type="application/json" id="app_page" data-page="app">' in html
    assert "Home" in html


@pytest.fixture
def spa_config_with_data_page_attr(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> ViteConfig:
    """Create a ViteConfig with legacy data-page attribute mode (use_script_element=False).

    Returns:
        ViteConfig: Configured for SPA with data-page attribute mode.
    """
    from litestar_vite.config import InertiaConfig, PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    return ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=False, app_selector="#app"),
        inertia=InertiaConfig(use_script_element=False),  # Legacy mode: use data-page attribute (default)
    )


async def test_spa_handler_legacy_data_page_attribute(spa_config_with_data_page_attr: ViteConfig) -> None:
    """Test that page data is injected as data-page attribute when use_script_element=False."""
    handler = AppHandler(spa_config_with_data_page_attr)
    await handler.initialize_async()

    page_data = {"component": "Home", "props": {"user": "test"}}

    mock_request = Mock(scope={})
    html = await handler.get_html(mock_request, page_data=page_data)

    assert 'data-page="' in html
    assert '<script type="application/json" id="app_page">' not in html
    assert "Home" in html


async def test_spa_handler_legacy_data_page_sync(spa_config_with_data_page_attr: ViteConfig) -> None:
    """Test get_html_sync with legacy data-page attribute mode."""
    handler = AppHandler(spa_config_with_data_page_attr)
    await handler.initialize_async()

    page_data = {"component": "About", "props": {"message": "Hello"}}

    html = handler.get_html_sync(page_data=page_data)

    # Legacy mode: page data injected as data-page attribute
    assert 'data-page="' in html
    assert "About" in html


async def test_spa_handler_get_html_sync_works_in_dev_mode(spa_config_dev: ViteConfig) -> None:
    """Test that get_html_sync works in dev mode."""
    handler = AppHandler(spa_config_dev)

    fetch_mock = Mock(return_value="<html><head></head><body>Dev Mode</body></html>")
    with patch.object(AppHandler, "_fetch_vite_url_sync", fetch_mock):
        await handler.initialize_async(vite_url="http://127.0.0.1:5173")

        html = handler.get_html_sync()
        assert "Dev Mode" in html
        fetch_mock.assert_called_once()


async def test_spa_handler_no_transform_when_spa_config_disabled(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that HTML is not transformed when spa=False."""
    from litestar_vite.config import PathConfig, RuntimeConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=False,  # Transformations disabled
    )
    handler = AppHandler(config)
    await handler.initialize_async()

    mock_request = Mock()
    html = await handler.get_html(mock_request)

    # Should not have any injected routes
    assert "window.__" not in html
    # Should still have original content
    assert "Test SPA" in html


async def test_spa_handler_csrf_injection(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test CSRF token injection into HTML."""
    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, csrf_var_name="__LITESTAR_CSRF__"),
    )

    handler = AppHandler(config)
    await handler.initialize_async()

    # Mock request with scope that has state
    mock_request = Mock()
    mock_request.scope = {"state": {"csrf_token": "test-csrf-token-12345"}}

    # Patch litestar ScopeState.from_scope to return a mock with our token
    mock_scope_state = Mock()
    mock_scope_state.csrf_token = "test-csrf-token-12345"

    with patch("litestar.utils.scope.state.ScopeState.from_scope", return_value=mock_scope_state):
        html = await handler.get_html(mock_request)

    # Should have CSRF token injected
    assert 'window.__LITESTAR_CSRF__ = "test-csrf-token-12345"' in html
    assert "Test SPA" in html


async def test_spa_handler_csrf_injection_sync(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test CSRF token injection with get_html_sync."""
    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, csrf_var_name="__LITESTAR_CSRF__"),
    )

    handler = AppHandler(config)
    await handler.initialize_async()

    # Sync method requires explicit CSRF token
    html = handler.get_html_sync(csrf_token="sync-csrf-token")

    # Should have CSRF token injected
    assert 'window.__LITESTAR_CSRF__ = "sync-csrf-token"' in html
    assert "Test SPA" in html


async def test_spa_handler_csrf_names_injection(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Configured CSRF cookie/header names are injected alongside the token."""
    from litestar.config.csrf import CSRFConfig

    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, csrf_var_name="__LITESTAR_CSRF__"),
    )
    handler = AppHandler(
        config, csrf_config=CSRFConfig(secret="s", cookie_name="custom_cookie", header_name="x-custom-header")
    )
    await handler.initialize_async()
    mock_scope_state = Mock()
    mock_scope_state.csrf_token = "tok"

    with patch("litestar.utils.scope.state.ScopeState.from_scope", return_value=mock_scope_state):
        html = await handler.get_html(Mock())

    assert 'window.__LITESTAR_CSRF_HEADER_NAME__ = "x-custom-header";' in html
    assert 'window.__LITESTAR_CSRF_COOKIE_NAME__ = "custom_cookie";' in html


async def test_spa_handler_csrf_names_injection_uses_litestar_defaults(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Litestar's default configured names are injected explicitly."""
    from litestar.config.csrf import CSRFConfig

    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, csrf_var_name="__LITESTAR_CSRF__"),
    )
    handler = AppHandler(config, csrf_config=CSRFConfig(secret="s"))
    await handler.initialize_async()
    mock_scope_state = Mock()
    mock_scope_state.csrf_token = "tok"

    with patch("litestar.utils.scope.state.ScopeState.from_scope", return_value=mock_scope_state):
        html = await handler.get_html(Mock())

    assert 'window.__LITESTAR_CSRF_HEADER_NAME__ = "x-csrftoken";' in html
    assert 'window.__LITESTAR_CSRF_COOKIE_NAME__ = "csrftoken";' in html


async def test_spa_handler_csrf_names_absent_without_csrf_config(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No configured CSRF names are injected when CSRF is disabled."""
    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, csrf_var_name="__LITESTAR_CSRF__"),
    )
    handler = AppHandler(config)
    await handler.initialize_async()
    mock_scope_state = Mock()
    mock_scope_state.csrf_token = "tok"

    with patch("litestar.utils.scope.state.ScopeState.from_scope", return_value=mock_scope_state):
        html = await handler.get_html(Mock())

    assert "__LITESTAR_CSRF_HEADER_NAME__" not in html
    assert "__LITESTAR_CSRF_COOKIE_NAME__" not in html


@pytest.mark.parametrize(
    "raw_value",
    [
        'test-token-placeholder"quoted',
        r"test-token-placeholder\backslash",
        "test-token-placeholder</script><script>alert(1)</script>",
        "test-token-placeholder<!--<script>alert(1)</script>",
        "test-token-placeholder'single&amp",
        "test-token-placeholder\u2028line-sep\u2029para-sep",
    ],
)
async def test_spa_handler_csrf_script_values_escaped(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch, raw_value: str
) -> None:
    """Injected CSRF token, header name, and cookie name serialize as HTML-safe JSON literals."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, csrf_var_name="__LITESTAR_CSRF__"),
    )
    csrf_config = CSRFConfig(secret="test-token-placeholder", cookie_name=raw_value, header_name=raw_value)
    handler = AppHandler(config, csrf_config=csrf_config)
    await handler.initialize_async()

    html = handler.get_html_sync(csrf_token=raw_value)

    assert html.count("<script>") == 1
    assert html.count("</script>") == 1
    _, _, remainder = html.partition("<script>")
    script_body, _, _ = remainder.partition("</script>")
    assert "</script>" not in script_body
    assert "<!--<script>" not in script_body
    assert "<" not in script_body
    assert ">" not in script_body
    assert "'" not in script_body
    assert "&" not in script_body
    assert "\u2028" not in script_body
    assert "\u2029" not in script_body

    token_match = re.search(r"^window\.__LITESTAR_CSRF__ = (.+);$", script_body, re.MULTILINE)
    header_match = re.search(r"^window\.__LITESTAR_CSRF_HEADER_NAME__ = (.+);$", script_body, re.MULTILINE)
    cookie_match = re.search(r"^window\.__LITESTAR_CSRF_COOKIE_NAME__ = (.+);$", script_body, re.MULTILINE)
    assert token_match is not None
    assert header_match is not None
    assert cookie_match is not None
    assert json.loads(token_match.group(1)) == raw_value
    assert json.loads(header_match.group(1)) == raw_value
    assert json.loads(cookie_match.group(1)) == raw_value


# ============================================================================
# SPA Handler Route Exclusion Tests (Vite Proxy Route Exclusion Fix)
# ============================================================================


async def test_spa_handler_route_exclusion_schema_path(spa_config: ViteConfig) -> None:
    """Test that /schema raises NotFoundException when matched by SPA handler.

    This test verifies that the route detection logic correctly identifies
    /schema as a Litestar route and raises NotFoundException. In practice,
    the VitePlugin should register the SPA handler last to allow other routes
    to take precedence.
    """

    from litestar_vite.plugin import is_litestar_route

    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Create app with SPA route only
    app = Litestar(route_handlers=[route])

    # Verify route detection works
    assert is_litestar_route("/schema", app) is True

    async with AsyncTestClient(app=app, raise_server_exceptions=False) as client:
        # /schema should return 404 since SPA handler raises NotFoundException
        # (In real usage, OpenAPI routes would be registered first)
        response = await client.get("/schema")
        # The SPA handler should raise NotFoundException, resulting in 404
        # (or redirect to OpenAPI schema if registered first)
        assert response.status_code in (404, 200)  # 200 if OpenAPI caught it, 404 if not

        # Verify SPA still works for non-excluded paths
        response = await client.get("/users/123")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_route_exclusion_api_path(spa_config: ViteConfig) -> None:
    """Test that /api/* routes work correctly when API handlers are registered.

    This test demonstrates the correct usage pattern: register API routes first,
    then the SPA catch-all. The route exclusion in SPA handler prevents it from
    shadowing API routes.
    """
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    # Add real API routes BEFORE SPA handler
    @get("/api/users")
    async def get_users() -> dict[str, list[str]]:
        return {"users": ["alice", "bob"]}

    @get("/api/posts/{post_id:int}")
    async def get_post(post_id: FromPath[int]) -> dict[str, int]:
        return {"id": post_id}

    # SPA route should be registered LAST
    route = handler.create_route_handler()

    # Register API routes first, then SPA (important for routing precedence)
    app = Litestar(route_handlers=[get_users, get_post, route])

    async with AsyncTestClient(app=app) as client:
        # API routes should work normally
        response = await client.get("/api/users")
        assert response.status_code == 200
        assert response.json() == {"users": ["alice", "bob"]}

        response = await client.get("/api/posts/123")
        assert response.status_code == 200
        assert response.json() == {"id": 123}

        # Should NOT serve SPA HTML for API routes
        assert "Test SPA" not in response.text

        # SPA routes should still work
        response = await client.get("/dashboard")
        assert response.status_code == 200
        assert "Test SPA" in response.text

    spa_only_handler = AppHandler(spa_config)
    await spa_only_handler.initialize_async()
    spa_only_app = Litestar(route_handlers=[spa_only_handler.create_route_handler()], openapi_config=None)
    async with AsyncTestClient(app=spa_only_app) as client:
        # With no backend route claiming /api, it remains available to the SPA.
        response = await client.get("/api/playground")
        assert response.status_code == 200
        assert "Test SPA" in response.text


def test_server_starting_html_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(app_module, "_SERVER_STARTING_PATH", tmp_path / "missing.html")
    app_module._load_server_starting_template.cache_clear()

    html = app_module._get_server_starting_html("http://127.0.0.1:5173")

    assert "Starting" in html
    assert "127.0.0.1:5173" in html
    assert "127.0.0.1:5173" in html


async def test_proxy_to_dev_server_returns_starting_html_on_error(spa_config_dev: ViteConfig) -> None:
    handler = AppHandler(spa_config_dev)

    with patch.object(AppHandler, "_fetch_vite_url_sync", Mock(side_effect=OSError("boom"))):
        await handler.initialize_async(vite_url="http://127.0.0.1:5173")
        html = await handler._proxy_to_dev_server(Mock())

    assert "Starting" in html
    assert "127.0.0.1:5173" in html


async def test_hybrid_dev_mode_falls_back_to_injected_scripts(hybrid_config_dev: ViteConfig) -> None:
    handler = AppHandler(hybrid_config_dev)

    with (
        patch.object(AppHandler, "_transform_html_with_vite", AsyncMock(side_effect=RuntimeError("boom"))),
        patch.object(AppHandler, "_inject_dev_scripts", return_value="<html>fallback</html>"),
    ):
        await handler.initialize_async(vite_url="http://127.0.0.1:5173")
        request = Mock()
        request.url = Mock(path="/")
        html = await handler._get_dev_html(request)

    assert "fallback" in html


def test_resolve_vite_url_from_hotfile(tmp_path: Path) -> None:
    from litestar_vite.config import PathConfig, RuntimeConfig

    (tmp_path / "public").mkdir(parents=True, exist_ok=True)
    (tmp_path / "public" / "hot").write_text("http://127.0.0.1:5173")

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, bundle_dir="public", resource_dir="src", static_dir="public"),
        runtime=RuntimeConfig(dev_mode=True),
    )
    handler = AppHandler(config)

    assert handler._resolve_vite_url() == "http://127.0.0.1:5173"


def test_load_index_html_sync_missing_raises(tmp_path: Path) -> None:
    from litestar_vite.config import PathConfig, RuntimeConfig

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, resource_dir="missing", bundle_dir="public", static_dir="public"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    handler = AppHandler(config)

    with pytest.raises(ImproperlyConfiguredException):
        handler._load_index_html_sync()


def test_app_handler_loads_manifest_from_vite_dir(tmp_path: Path) -> None:
    from litestar_vite.config import PathConfig, RuntimeConfig

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text(
        "<html><body><script type='module' src='/src/main.ts'></script></body></html>"
    )
    bundle_dir = tmp_path / "public"
    manifest_dir = bundle_dir / ".vite"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "manifest.json").write_text('{"src/main.ts":{"file":"assets/main.js"}}')

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, resource_dir="resources", bundle_dir="public", static_dir="public"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    handler = AppHandler(config)

    handler.initialize_sync()

    assert handler._manifest == {"src/main.ts": {"file": "assets/main.js"}}


async def test_app_handler_initialize_async_uses_shared_manifest_without_reparsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A supplied parsed manifest is used without reading manifest.json again."""
    from litestar_vite.config import PathConfig, RuntimeConfig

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
    handler = AppHandler(config)

    load_calls = 0
    original = AppHandler._load_manifest_async

    async def counting_load_manifest_async(self: AppHandler) -> None:
        nonlocal load_calls
        load_calls += 1
        await original(self)

    monkeypatch.setattr(AppHandler, "_load_manifest_async", counting_load_manifest_async)

    shared_manifest = {"main.js": {"file": "assets/DIFFERENT.js"}}
    await handler.initialize_async(manifest=shared_manifest)

    assert load_calls == 0, "handler must not re-parse manifest.json when a manifest is supplied"
    assert handler._manifest == shared_manifest


def test_transform_asset_urls_in_html_uses_manifest(spa_config: ViteConfig) -> None:
    handler = AppHandler(spa_config)
    handler._manifest = {"entry": {"file": "assets/main.js"}}

    with patch("litestar_vite.handler._app.transform_asset_urls", return_value="transformed") as transform:
        html = handler._transform_asset_urls_in_html("<html></html>")

    assert html == "transformed"
    assert transform.called


async def test_spa_handler_route_exclusion_deep_spa_link_allowed(spa_config: ViteConfig) -> None:
    """Test that deep SPA links like /users/123 still serve SPA content."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    app = Litestar(route_handlers=[route])

    async with AsyncTestClient(app=app) as client:
        # Deep links should serve SPA
        response = await client.get("/users/123")
        assert response.status_code == 200
        assert "Test SPA" in response.text

        response = await client.get("/posts/456/comments")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_route_exclusion_root_path_allowed(spa_config: ViteConfig) -> None:
    """Test that root path / always serves SPA content."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    app = Litestar(route_handlers=[route])

    async with AsyncTestClient(app=app) as client:
        # Root should serve SPA
        response = await client.get("/")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_route_exclusion_custom_openapi_path(temp_resource_dir: Path) -> None:
    """Test route exclusion detects custom OpenAPI schema paths."""
    from litestar.openapi import OpenAPIConfig

    from litestar_vite.config import PathConfig, RuntimeConfig
    from litestar_vite.plugin import is_litestar_route

    config = ViteConfig(
        mode="spa", paths=PathConfig(resource_dir=temp_resource_dir), runtime=RuntimeConfig(dev_mode=False)
    )

    handler = AppHandler(config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Custom schema path - OpenAPI will automatically register this
    app = Litestar(
        route_handlers=[route], openapi_config=OpenAPIConfig(title="Test", version="1.0.0", path="/custom-schema")
    )

    # Verify route detection identifies custom schema path
    assert is_litestar_route("/custom-schema", app) is True

    async with AsyncTestClient(app=app, raise_server_exceptions=False) as client:
        # Custom schema path should be detected and excluded
        response = await client.get("/custom-schema")
        # Will be 404 or 200 depending on routing order
        assert response.status_code in (404, 200)

        # Regular SPA paths should still work
        response = await client.get("/about")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_route_exclusion_dev_mode(spa_config_dev: ViteConfig) -> None:
    """Test route exclusion works in development mode."""
    handler = AppHandler(spa_config_dev)

    with patch.object(
        AppHandler, "_fetch_vite_url_sync", Mock(return_value="<html><head></head><body>Dev Server HTML</body></html>")
    ):
        await handler.initialize_async(vite_url="http://127.0.0.1:5173")

        route = handler.create_route_handler()

        @get("/api/data")
        async def get_data() -> dict[str, str]:
            return {"data": "test"}

        app = Litestar(route_handlers=[route, get_data])

        async with AsyncTestClient(app=app) as client:
            response = await client.get("/api/data")
            assert response.status_code == 200
            assert response.json() == {"data": "test"}

            response = await client.get("/users/123")
            assert response.status_code == 200
            assert "Dev Server HTML" in response.text


async def test_spa_handler_route_exclusion_multiple_api_versions(spa_config: ViteConfig) -> None:
    """Test route exclusion with multiple API versions."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Multiple API versions
    @get("/api/v1/users")
    async def get_users_v1() -> dict[str, str]:
        return {"version": "v1"}

    @get("/api/v2/users")
    async def get_users_v2() -> dict[str, str]:
        return {"version": "v2"}

    app = Litestar(route_handlers=[route, get_users_v1, get_users_v2])

    async with AsyncTestClient(app=app) as client:
        # Both API versions should work
        response = await client.get("/api/v1/users")
        assert response.status_code == 200
        assert response.json() == {"version": "v1"}

        response = await client.get("/api/v2/users")
        assert response.status_code == 200
        assert response.json() == {"version": "v2"}


async def test_spa_handler_route_exclusion_docs_path(spa_config: ViteConfig) -> None:
    """Test that /docs path is excluded from SPA handler."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Add docs route
    @get("/docs")
    async def docs() -> dict[str, str]:
        return {"docs": "swagger"}

    app = Litestar(route_handlers=[route, docs])

    async with AsyncTestClient(app=app) as client:
        response = await client.get("/docs")
        assert response.status_code == 200
        assert response.json() == {"docs": "swagger"}
        assert "Test SPA" not in response.text


async def test_spa_handler_route_exclusion_nested_schema_paths(spa_config: ViteConfig) -> None:
    """Test that nested schema paths like /schema/openapi.json are excluded."""
    from litestar_vite.plugin import is_litestar_route

    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Litestar automatically registers /schema/openapi.json for OpenAPI
    app = Litestar(route_handlers=[route])

    # Verify route detection works for nested paths
    assert is_litestar_route("/schema/openapi.json", app) is True

    async with AsyncTestClient(app=app, raise_server_exceptions=False) as client:
        # Nested schema path should be detected
        response = await client.get("/schema/openapi.json")
        # Will be 404 or 200 depending on routing order
        assert response.status_code in (404, 200)

        # Regular SPA paths should work
        response = await client.get("/products/123")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_route_exclusion_with_query_params(spa_config: ViteConfig) -> None:
    """Test that route exclusion works with query parameters."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Add API route that accepts query params
    @get("/api/search")
    async def search(q: FromQuery[str]) -> dict[str, str]:
        return {"query": q}

    app = Litestar(route_handlers=[route, search])

    async with AsyncTestClient(app=app) as client:
        response = await client.get("/api/search?q=test")
        assert response.status_code == 200
        assert response.json() == {"query": "test"}
        assert "Test SPA" not in response.text


async def test_spa_handler_route_exclusion_production_mode(temp_resource_dir: Path) -> None:
    """Test route exclusion in production mode with cached bytes."""
    from litestar_vite.config import PathConfig, RuntimeConfig

    config = ViteConfig(
        mode="spa", paths=PathConfig(resource_dir=temp_resource_dir), runtime=RuntimeConfig(dev_mode=False)
    )

    handler = AppHandler(config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Add API route
    @get("/api/status")
    async def status() -> dict[str, str]:
        return {"status": "ok"}

    app = Litestar(route_handlers=[route, status])

    async with AsyncTestClient(app=app) as client:
        # API route should work
        response = await client.get("/api/status")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

        # SPA route should serve cached HTML
        response = await client.get("/dashboard")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_route_exclusion_with_trailing_slash(spa_config: ViteConfig) -> None:
    """Test route exclusion handles paths with trailing slashes."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Add route with trailing slash
    @get("/api/users/")
    async def get_users() -> dict[str, str]:
        return {"users": "list"}

    app = Litestar(route_handlers=[route, get_users])

    async with AsyncTestClient(app=app) as client:
        # Should match without trailing slash too (Litestar normalizes)
        response = await client.get("/api/users")
        assert response.status_code == 200
        assert "Test SPA" not in response.text


async def test_spa_handler_route_exclusion_similar_paths(spa_config: ViteConfig) -> None:
    """Test that route exclusion handles similar but different paths correctly."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # Add specific API route
    @get("/api/users")
    async def get_users() -> dict[str, str]:
        return {"route": "api"}

    app = Litestar(route_handlers=[route, get_users])

    async with AsyncTestClient(app=app) as client:
        # API route should work
        response = await client.get("/api/users")
        assert response.status_code == 200
        assert response.json() == {"route": "api"}

        # Similar SPA path should still serve SPA
        # (Note: /apiusers is different from /api/users)
        response = await client.get("/apiusers")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_route_exclusion_empty_path_segments(spa_config: ViteConfig) -> None:
    """Test route exclusion with various path edge cases."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    app = Litestar(route_handlers=[route])

    async with AsyncTestClient(app=app) as client:
        # Root should work
        response = await client.get("/")
        assert response.status_code == 200
        assert "Test SPA" in response.text

        # Deep nested paths should work
        response = await client.get("/a/b/c/d/e")
        assert response.status_code == 200
        assert "Test SPA" in response.text


async def test_spa_handler_route_exclusion_no_false_positives(spa_config: ViteConfig) -> None:
    """Test that common SPA routes don't trigger false positive exclusions."""
    handler = AppHandler(spa_config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    app = Litestar(route_handlers=[route])

    async with AsyncTestClient(app=app) as client:
        # Common SPA routes should all work
        spa_paths = [
            "/home",
            "/about",
            "/contact",
            "/users",
            "/users/profile",
            "/dashboard",
            "/settings",
            "/products/123",
            "/blog/2024/01/post",
        ]

        for path in spa_paths:
            response = await client.get(path)
            assert response.status_code == 200, f"Failed for path: {path}"
            assert "Test SPA" in response.text, f"No SPA content for path: {path}"


async def test_spa_handler_serves_non_root_spa_path(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression test for #258: spa_path="/ui" must remain reachable.

    is_litestar_route() previously included the SPA handler's own paths in the
    prefix list, causing every request matching spa_path to self-exclude and
    return NotFoundException("Not an SPA route: ...").
    """
    from litestar_vite.config import PathConfig, RuntimeConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        spa_path="/ui",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
    )

    handler = AppHandler(config)
    await handler.initialize_async()
    route = handler.create_route_handler()

    @get("/books/{book_id:int}")
    async def get_book(book_id: FromPath[int]) -> dict:
        return {"book_id": book_id}

    app = Litestar(route_handlers=[get_book, route])

    # The SPA's own paths must not be classified as Litestar (non-SPA) routes.
    assert is_litestar_route("/ui", app) is False
    assert is_litestar_route("/ui/anything", app) is False
    assert is_litestar_route("/ui/nested/deep", app) is False
    # Sanity check: non-SPA framework routes are still detected.
    assert is_litestar_route("/schema", app) is True
    assert is_litestar_route("/schema/openapi.json", app) is True

    async with AsyncTestClient(app=app) as client:
        for path in ("/ui", "/ui/", "/ui/anything", "/ui/nested/deep"):
            response = await client.get(path)
            assert response.status_code == 200, f"Failed for path: {path}"
            assert "Test SPA" in response.text, f"No SPA content for path: {path}"

        # Real route still works.
        response = await client.get("/books/1")
        assert response.status_code == 200
        assert response.json() == {"book_id": 1}


# ============================================================================
# SPA Handler Cache Configuration Tests
# ============================================================================


async def test_spa_handler_cache_duration_default_is_zero(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that default cache_duration is 0 (no HTTP caching)."""
    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    spa_config = SPAConfig()
    assert spa_config.cache_duration == 0

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=spa_config,
    )
    handler = AppHandler(config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # With cache_duration=0, the route should NOT have cache decorator
    # We can verify this by checking the route handler doesn't have cache_config
    assert not hasattr(route, "cache") or route.cache is None or route.cache == 0


async def test_spa_handler_cache_duration_configurable(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that cache_duration enables route-level HTTP caching when inject_csrf is disabled."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=False, cache_duration=3600),
    )
    handler = AppHandler(config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    assert route.cache == 3600


async def test_spa_handler_cache_duration_with_inject_csrf_isolates_visitors(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production SPA with inject_csrf=True and cache_duration>0 omits route cache and isolates visitors."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    csrf_config = CSRFConfig(secret="test-token-placeholder")
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, cache_duration=3600),
    )
    handler = AppHandler(config, csrf_config=csrf_config)
    await handler.initialize_async()

    route = handler.create_route_handler()
    assert not route.cache

    app = Litestar(route_handlers=[route], csrf_config=csrf_config)

    async with AsyncTestClient(app=app) as client_one, AsyncTestClient(app=app) as client_two:
        response_one = await client_one.get("/")
        response_two = await client_two.get("/")

    assert response_one.status_code == 200
    assert response_two.status_code == 200
    assert "set-cookie" in response_one.headers
    assert "set-cookie" in response_two.headers

    cookie_one = response_one.cookies.get("csrftoken")
    cookie_two = response_two.cookies.get("csrftoken")
    assert cookie_one is not None
    assert cookie_two is not None
    assert cookie_one != cookie_two

    token_match_one = re.search(r"window\.__LITESTAR_CSRF__ = ([^;]+);", response_one.text)
    token_match_two = re.search(r"window\.__LITESTAR_CSRF__ = ([^;]+);", response_two.text)
    assert token_match_one is not None
    assert token_match_two is not None
    token_one = json.loads(token_match_one.group(1))
    token_two = json.loads(token_match_two.group(1))

    assert token_one == cookie_one
    assert token_two == cookie_two
    assert token_one != token_two
    assert token_one not in response_two.text


async def test_spa_handler_pre_csrf_shell_cache_ttl_refresh(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-CSRF HTML shell stays cached until monotonic expiry, then reloads with fresh CSRF."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    current_time = [1000.0]
    monkeypatch.setattr(app_module.time, "monotonic", lambda: current_time[0])

    csrf_config = CSRFConfig(secret="test-token-placeholder")
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, cache_duration=60),
    )
    handler = AppHandler(config, csrf_config=csrf_config)
    await handler.initialize_async()

    route = handler.create_route_handler()
    app = Litestar(route_handlers=[route], csrf_config=csrf_config)
    index_path = temp_resource_dir / "index.html"

    async with (
        AsyncTestClient(app=app) as client_one,
        AsyncTestClient(app=app) as client_two,
        AsyncTestClient(app=app) as client_three,
        AsyncTestClient(app=app) as client_four,
    ):
        response_one = await client_one.get("/")
        assert response_one.status_code == 200
        assert "Test SPA" in response_one.text

        index_path.write_text(
            "<!DOCTYPE html><html><head><title>Updated SPA Shell</title></head><body><div id='app'></div></body></html>"
        )
        current_time[0] = 1059.0
        response_two = await client_two.get("/")
        assert response_two.status_code == 200
        assert "Test SPA" in response_two.text
        assert "Updated SPA Shell" not in response_two.text

        current_time[0] = 1060.0
        response_three = await client_three.get("/")
        assert response_three.status_code == 200
        assert "Updated SPA Shell" in response_three.text
        assert "Test SPA" not in response_three.text

        index_path.write_text(
            "<!DOCTYPE html><html><head><title>Third SPA Shell</title></head><body><div id='app'></div></body></html>"
        )
        current_time[0] = 1119.0
        response_four = await client_four.get("/")
        assert response_four.status_code == 200
        assert "Updated SPA Shell" in response_four.text
        assert "Third SPA Shell" not in response_four.text

    def _extract_embedded_csrf(html: str) -> str:
        match = re.search(r"window\.__LITESTAR_CSRF__ = ([^;]+);", html)
        assert match is not None
        return str(json.loads(match.group(1)))

    token_one = _extract_embedded_csrf(response_one.text)
    token_two = _extract_embedded_csrf(response_two.text)
    token_three = _extract_embedded_csrf(response_three.text)
    token_four = _extract_embedded_csrf(response_four.text)

    assert token_one == response_one.cookies.get("csrftoken")
    assert token_two == response_two.cookies.get("csrftoken")
    assert token_three == response_three.cookies.get("csrftoken")
    assert token_four == response_four.cookies.get("csrftoken")
    assert len({token_one, token_two, token_three, token_four}) == 4


async def test_spa_handler_shell_cache_ttl_sync_and_bytes_and_transformed(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shell TTL expiry refreshes cached HTML across get_html_sync, get_bytes, and cached transformed HTML."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    current_time = [500.0]
    monkeypatch.setattr(app_module.time, "monotonic", lambda: current_time[0])

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=False, cache_transformed_html=True, cache_duration=30),
    )
    handler = AppHandler(config)
    await handler.initialize_async()

    mock_request = Mock(scope={})
    assert "Test SPA" in await handler.get_html(mock_request)
    assert "Test SPA" in handler.get_html_sync()
    assert b"Test SPA" in await handler.get_bytes()

    index_path = temp_resource_dir / "index.html"
    index_path.write_text(
        "<!DOCTYPE html><html><head><title>Reloaded Shell</title></head><body><div id='app'></div></body></html>"
    )

    current_time[0] = 529.0
    assert "Test SPA" in await handler.get_html(mock_request)
    assert "Test SPA" in handler.get_html_sync()
    assert b"Test SPA" in await handler.get_bytes()

    current_time[0] = 530.0
    assert "Reloaded Shell" in await handler.get_html(mock_request)

    index_path.write_text(
        "<!DOCTYPE html><html><head><title>Sync Reloaded Shell</title></head><body><div id='app'></div></body></html>"
    )
    current_time[0] = 560.0
    assert "Sync Reloaded Shell" in handler.get_html_sync()

    index_path.write_text(
        "<!DOCTYPE html><html><head><title>Bytes Reloaded Shell</title></head><body><div id='app'></div></body></html>"
    )
    current_time[0] = 590.0
    assert b"Bytes Reloaded Shell" in await handler.get_bytes()

    config_no_spa = ViteConfig(
        mode="spa", paths=PathConfig(resource_dir=temp_resource_dir), runtime=RuntimeConfig(dev_mode=False), spa=False
    )
    handler_no_spa = AppHandler(config_no_spa)
    handler_no_spa.initialize_sync()
    handler_no_spa._cached_html = None
    assert "Bytes Reloaded Shell" in handler_no_spa.get_html_sync()


async def test_spa_handler_no_cache_when_spa_config_disabled(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that no HTTP caching is applied when spa=False."""
    from litestar_vite.config import PathConfig, RuntimeConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=False,  # Transformations disabled
    )
    handler = AppHandler(config)
    await handler.initialize_async()

    route = handler.create_route_handler()

    # With spa=False, cache_duration defaults to 0 (no caching)
    assert not hasattr(route, "cache") or route.cache is None or route.cache == 0


async def test_spa_handler_prod_injects_csrf(temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Production SPA route handler should inject CSRF token and names when CSRF is enabled."""
    from litestar.config.csrf import CSRFConfig

    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    csrf_config = CSRFConfig(secret="test-secret-key-12345", cookie_name="my_csrf_cookie", header_name="x-my-csrf")
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=True, csrf_var_name="__LITESTAR_CSRF__"),
    )
    handler = AppHandler(config, csrf_config=csrf_config)
    await handler.initialize_async()

    route = handler.create_route_handler()
    app = Litestar(route_handlers=[route], csrf_config=csrf_config)

    async with AsyncTestClient(app=app) as client:
        response = await client.get("/")
        assert response.status_code == 200
        assert 'window.__LITESTAR_CSRF__ = "' in response.text
        assert 'window.__LITESTAR_CSRF_COOKIE_NAME__ = "my_csrf_cookie";' in response.text
        assert 'window.__LITESTAR_CSRF_HEADER_NAME__ = "x-my-csrf";' in response.text


async def test_spa_handler_prod_skips_csrf_when_inject_csrf_disabled(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production SPA route handler should not inject CSRF token when inject_csrf=False."""
    from litestar.config.csrf import CSRFConfig

    from litestar_vite.config import PathConfig, RuntimeConfig, SPAConfig

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    csrf_config = CSRFConfig(secret="test-secret-key-12345")
    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=False),
    )
    handler = AppHandler(config, csrf_config=csrf_config)
    await handler.initialize_async()

    route = handler.create_route_handler()
    app = Litestar(route_handlers=[route], csrf_config=csrf_config)

    async with AsyncTestClient(app=app) as client:
        response = await client.get("/")
        assert response.status_code == 200
        assert "window.__LITESTAR_CSRF__" not in response.text


@pytest.mark.parametrize("proxy_token", ["tok-app", None, ""])
def test_app_handler_post_vite_json_sync_proxy_token_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proxy_token: str | None
) -> None:
    """_post_vite_json_sync attaches X-Litestar-Proxy-Token when configured in the bridge file."""
    from litestar_vite.utils import read_bridge_config

    read_bridge_config.cache_clear()
    if proxy_token is not None:
        bridge = tmp_path / ".litestar.json"
        bridge.write_text(json.dumps({"proxyToken": proxy_token}))
        monkeypatch.setenv("LITESTAR_VITE_CONFIG_PATH", str(bridge))
    else:
        monkeypatch.setenv("LITESTAR_VITE_CONFIG_PATH", str(tmp_path / "missing.json"))
    read_bridge_config.cache_clear()

    captured: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200, text="<html>transformed</html>")

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    monkeypatch.setattr(httpx2, "Client", lambda **_kwargs: client)

    result = AppHandler._post_vite_json_sync(
        "http://127.0.0.1:5173/__litestar__/transform-index", {"url": "/", "html": "<html></html>"}
    )

    assert result == "<html>transformed</html>"
    assert len(captured) == 1
    assert captured[0].headers.get("content-type") == "application/json"
    if proxy_token:
        assert captured[0].headers.get("x-litestar-proxy-token") == proxy_token
    else:
        assert "x-litestar-proxy-token" not in captured[0].headers


@pytest.mark.parametrize(
    ("raw_headers", "expected"),
    [
        pytest.param([], True, id="missing-header"),
        pytest.param([(b"accept", b"")], True, id="empty-header"),
        pytest.param([(b"accept", b"   ")], True, id="whitespace-header"),
        pytest.param([(b"accept", b", ,")], True, id="commas-only"),
        pytest.param([(b"accept", b"*/*")], True, id="wildcard"),
        pytest.param([(b"accept", b"text/html")], True, id="exact-html"),
        pytest.param([(b"accept", b"TEXT/HTML; Q=0.8")], True, id="uppercase-with-q"),
        pytest.param([(b"accept", b"text/html; charset=utf-8")], True, id="html-with-charset"),
        pytest.param([(b"accept", b"text/*")], True, id="text-wildcard"),
        pytest.param(
            [(b"accept", b"text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")],
            True,
            id="browser-default",
        ),
        pytest.param([(b"accept", b"application/json, text/plain, */*")], True, id="axios-default"),
        pytest.param([(b"accept", b"application/json"), (b"accept", b"text/html")], True, id="multiple-headers-allow"),
        pytest.param([(b"accept", b"text/html;q=0, text/html;q=0.5")], True, id="same-specificity-max-q"),
        pytest.param([(b"accept", b"text/html;q=invalid")], True, id="invalid-q-falls-back"),
        pytest.param([(b"accept", b"application/json")], False, id="json-only"),
        pytest.param([(b"accept", b"application/vnd.api+json")], False, id="vnd-json"),
        pytest.param([(b"accept", b"text/plain")], False, id="text-plain"),
        pytest.param([(b"accept", b"text/event-stream")], False, id="sse"),
        pytest.param([(b"accept", b"application/xhtml+xml")], False, id="xhtml-only"),
        pytest.param([(b"accept", b"text/html;q=0")], False, id="html-q-zero"),
        pytest.param([(b"accept", b"*/*;q=0")], False, id="wildcard-q-zero"),
        pytest.param(
            [(b"accept", b"application/json, text/html;q=0, */*;q=0.8")], False, id="html-q-zero-overrides-wildcard"
        ),
        pytest.param(
            [(b"accept", b"application/json, text/*;q=0, */*;q=0.8")],
            False,
            id="text-wildcard-q-zero-overrides-wildcard",
        ),
        pytest.param(
            [(b"accept", b"application/json"), (b"accept", b"text/plain")], False, id="multiple-headers-reject"
        ),
    ],
)
def test_request_accepts_html_negotiation(raw_headers: list[tuple[bytes, bytes]], expected: bool) -> None:
    """RFC 9110 Accept parsing allows missing/HTML/wildcard headers and rejects non-HTML or q=0."""
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/unknown",
        "raw_path": b"/unknown",
        "query_string": b"",
        "headers": raw_headers,
        "http_version": "1.1",
        "scheme": "http",
        "server": ("testserver.local", 80),
        "client": ("127.0.0.1", 12345),
        "state": {},
    }
    request: Request[Any, Any, Any] = Request(scope=scope)  # type: ignore[arg-type]

    assert request_accepts_html(request) is expected


@pytest.mark.parametrize("dev_mode", [False, True])
@pytest.mark.parametrize(
    ("accept_header", "expected_status"),
    [
        pytest.param("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", 200, id="browser"),
        pytest.param("*/*", 200, id="wildcard"),
        pytest.param("text/*", 200, id="text-wildcard"),
        pytest.param("application/json, text/plain, */*", 200, id="axios-wildcard"),
        pytest.param("application/json", 404, id="json"),
        pytest.param("text/event-stream", 404, id="sse"),
        pytest.param("text/html;q=0, */*;q=0.8", 404, id="html-q-zero"),
    ],
)
async def test_spa_handler_accept_header_and_single_charset(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch, dev_mode: bool, accept_header: str, expected_status: int
) -> None:
    """SPA handler respects Accept negotiation and emits a single charset parameter in Content-Type."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        dev_mode=dev_mode,
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=dev_mode),
    )
    handler = AppHandler(config)

    if dev_mode:
        with patch.object(AppHandler, "_fetch_vite_url_sync", Mock(return_value="<html><body>Dev SPA</body></html>")):
            await handler.initialize_async(vite_url="http://127.0.0.1:5173")
            app = Litestar(route_handlers=[handler.create_route_handler()])
            async with AsyncTestClient(app=app) as client:
                response = await client.get("/unknown", headers={"Accept": accept_header})
    else:
        await handler.initialize_async()
        app = Litestar(route_handlers=[handler.create_route_handler()])
        async with AsyncTestClient(app=app) as client:
            response = await client.get("/unknown", headers={"Accept": accept_header})

    assert response.status_code == expected_status
    if expected_status == 200:
        assert response.headers["content-type"] == "text/html; charset=utf-8"
        assert response.headers["vary"] == "Accept"
    else:
        assert response.headers["content-type"] == "application/json"
        assert response.json() == {"status_code": 404, "detail": "Not Found"}


async def test_spa_handler_prod_preload_and_early_hints_emit_single_charset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production SPA with Link preload and Early Hints emits a single charset and preserves Vary."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    bundle_dir = tmp_path / "public"
    manifest_dir = bundle_dir / ".vite"
    manifest_dir.mkdir(parents=True)
    (bundle_dir / "index.html").write_text("<html><head></head><body>SPA</body></html>")
    (manifest_dir / "manifest.json").write_text(json.dumps({"index.html": {"file": "assets/app.js", "isEntry": True}}))

    config = ViteConfig(
        mode="spa",
        dev_mode=False,
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path / "src"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True, early_hints=True),
    )
    handler = AppHandler(config)
    await handler.initialize_async()
    app = Litestar(route_handlers=[handler.create_route_handler()])

    async with AsyncTestClient(app=app) as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["vary"] == "Accept"
    assert "/static/assets/app.js" in response.headers["link"]


async def test_spa_handler_cached_route_does_not_leak_html_to_json_accept(
    temp_resource_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Route-cached production SPA responses stay isolated from non-HTML Accept requests."""
    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(resource_dir=temp_resource_dir),
        runtime=RuntimeConfig(dev_mode=False),
        spa=SPAConfig(inject_csrf=False, cache_duration=60),
    )
    handler = AppHandler(config)
    await handler.initialize_async()
    app = Litestar(route_handlers=[handler.create_route_handler()])

    async with AsyncTestClient(app=app) as client:
        html_response = await client.get("/unknown", headers={"Accept": "text/html"})
        json_response = await client.get("/unknown", headers={"Accept": "application/json"})

    assert html_response.status_code == 200
    assert html_response.headers["content-type"] == "text/html; charset=utf-8"
    assert html_response.headers["vary"] == "Accept"
    assert json_response.status_code == 404
    assert json_response.headers["content-type"] == "application/json"
    assert json_response.json() == {"status_code": 404, "detail": "Not Found"}
