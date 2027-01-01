"""Tests for Inertia helper functions (scroll_props, clear_history, should_render)."""

import hashlib
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from litestar import Request, get, post
from litestar.exceptions import ImproperlyConfiguredException, NotAuthorizedException, ValidationException
from litestar.middleware.session.server_side import ServerSideSessionConfig
from litestar.stores.memory import MemoryStore
from litestar.template.config import TemplateConfig
from litestar.testing import create_test_client

from litestar_vite.config import InertiaConfig
from litestar_vite.inertia import InertiaHeaders, InertiaPlugin
from litestar_vite.inertia import state as inertia_state
from litestar_vite.inertia.helpers import clear_history, error, flash, lazy, scroll_props, share, should_render
from litestar_vite.inertia.response import InertiaRedirect, InertiaResponse
from litestar_vite.inertia.state import _REDIRECT_COOKIE_DOMAIN_PREFIX, _REDIRECT_COOKIE_NAME, _encode_redirect_cookie
from litestar_vite.plugin import VitePlugin


def test_materialize_shared_props_to_session_is_deprecated_compatibility_shim(recwarn: pytest.WarningsRecorder) -> None:
    """The former materializer should persist staged state for one deprecation cycle."""
    from litestar_vite.inertia.helpers import materialize_shared_props_to_session, share
    from litestar_vite.inertia.state import peek_transient_state

    request = MagicMock()
    request.scope = {"session": {}}
    share(request, "auth", {"user": "Ada"})

    materialize_shared_props_to_session(request)

    assert request.scope["session"]["_shared"] == {"auth": {"user": "Ada"}}
    assert peek_transient_state(request) is None
    warning = recwarn.pop(DeprecationWarning)
    assert "will be removed in v0.30.0" in str(warning.message)


# =====================================================
# scroll_props() Helper Tests
# =====================================================


def test_get_shared_props_includes_csrf_token_from_scope() -> None:
    """Shared props should always expose the scope CSRF token for page-state helpers."""
    from litestar.utils.scope.state import ScopeState

    from litestar_vite.inertia.helpers import get_shared_props

    request = MagicMock()
    request.headers.get.return_value = None
    request.session = {}
    request.scope = {}
    ScopeState.from_scope(request.scope).csrf_token = "scope-csrf-token"
    request.logger = MagicMock()

    inertia_plugin = MagicMock()
    inertia_plugin.config.extra_static_page_props = {}
    inertia_plugin.config.extra_session_page_props = []
    request.app.plugins.get.return_value = inertia_plugin

    shared_props = get_shared_props(request)

    assert shared_props["csrf_token"] == "scope-csrf-token"


def test_get_shared_props_includes_scope_props_when_session_is_unavailable() -> None:
    """Request-scope shared props should survive requests excluded from session middleware."""
    from litestar_vite.inertia.helpers import get_shared_props, share
    from litestar_vite.inertia.state import peek_transient_state

    request = MagicMock()
    request.headers.get.return_value = None
    request.session.pop.side_effect = ImproperlyConfiguredException("No session")
    request.scope = {}
    request.logger = MagicMock()
    share(request, "auth", {"user": "Ada"})

    inertia_plugin = MagicMock()
    inertia_plugin.config.extra_static_page_props = {}
    inertia_plugin.config.extra_session_page_props = []
    request.app.plugins.get.return_value = inertia_plugin

    shared_props = get_shared_props(request)

    assert shared_props["auth"] == {"user": "Ada"}
    assert peek_transient_state(request) is None


async def test_transient_helpers_render_direct_response_without_route_session(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Current-request state should not require a session-enabled route."""
    from litestar_vite.inertia.helpers import error, flash, share

    @get("/current", component="Current")
    async def current_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        clear_history(request)
        return {
            "share_result": share(request, "auth", {"user": "Ada"}),
            "flash_result": flash(request, "Saved", "success"),
            "error_result": error(request, "email", "Invalid email"),
        }

    @get("/next", component="Next")
    async def next_handler() -> dict[str, str]:
        return {"page": "next"}

    with (
        patch("litestar_vite.inertia.state.logger.warning") as warning,
        create_test_client(
            route_handlers=[current_handler, next_handler],
            template_config=template_config,
            plugins=[inertia_plugin, vite_plugin],
            middleware=[ServerSideSessionConfig(exclude=["/current", "/next"]).middleware],
            stores={"sessions": MemoryStore()},
        ) as client,
    ):
        current_response = client.get("/current", headers={InertiaHeaders.ENABLED.value: "true"})
        next_response = client.get("/next", headers={InertiaHeaders.ENABLED.value: "true"})

    current_page = current_response.json()
    assert current_page["props"]["auth"] == {"user": "Ada"}
    assert current_page["props"]["errors"] == {"email": "Invalid email"}
    assert current_page["flash"] == {"success": ["Saved"]}
    assert current_page["clearHistory"] is True
    assert current_page["props"]["share_result"] is True
    assert current_page["props"]["flash_result"] is True
    assert current_page["props"]["error_result"] is True

    next_page = next_response.json()
    assert "auth" not in next_page["props"]
    assert next_page["props"]["errors"] == {}
    assert next_page["flash"] == {}
    assert "clearHistory" not in next_page
    warning.assert_not_called()


async def test_transient_state_overrides_session_handoff_without_eager_persistence(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Local state wins while incoming session-handoff flash keeps stable ordering."""
    from litestar_vite.inertia.helpers import error, flash, share

    captured_session: dict[str, Any] = {}

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, bool]:
        request.session.update({
            "_shared": {"auth": {"user": "Grace"}},
            "_errors": {"email": "Legacy error"},
            "_messages": [{"category": "success", "message": "Legacy"}],
        })
        results = {
            "share_result": share(request, "auth", {"user": "Ada"}),
            "flash_result": flash(request, "Saved", "success"),
            "error_result": error(request, "email", "Invalid email"),
        }
        clear_history(request)
        captured_session.update({
            "_shared": dict(request.session["_shared"]),
            "_errors": dict(request.session["_errors"]),
            "_messages": list(request.session["_messages"]),
            "clear_history": request.session.get("_inertia_clear_history"),
        })
        return results

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})

    page = response.json()
    assert page["props"]["auth"] == {"user": "Ada"}
    assert page["props"]["errors"] == {"email": "Invalid email"}
    assert page["flash"] == {"success": ["Legacy", "Saved"]}
    assert page["clearHistory"] is True
    assert captured_session == {
        "_shared": {"auth": {"user": "Grace"}},
        "_errors": {"email": "Legacy error"},
        "_messages": [{"category": "success", "message": "Legacy"}],
        "clear_history": None,
    }


def test_scroll_props_helper_creates_config() -> None:
    """Test scroll_props() helper creates correct ScrollPropsConfig."""
    config = scroll_props(page_name="page", current_page=2, previous_page=1, next_page=3)

    assert config.page_name == "page"
    assert config.current_page == 2
    assert config.previous_page == 1
    assert config.next_page == 3


def test_scroll_props_helper_defaults() -> None:
    """Test scroll_props() helper with default values."""
    config = scroll_props()

    assert config.page_name == "page"
    assert config.current_page == 1
    assert config.previous_page is None
    assert config.next_page is None


def test_scroll_props_helper_custom_page_name() -> None:
    """Test scroll_props() with custom page parameter name."""
    config = scroll_props(page_name="offset", current_page=10, previous_page=9, next_page=11)

    assert config.page_name == "offset"
    assert config.current_page == 10


def test_scroll_props_helper_first_page() -> None:
    """Test scroll_props() for first page (no previous)."""
    config = scroll_props(current_page=1, previous_page=None, next_page=2)

    assert config.current_page == 1
    assert config.previous_page is None
    assert config.next_page == 2


def test_scroll_props_helper_last_page() -> None:
    """Test scroll_props() for last page (no next)."""
    config = scroll_props(current_page=10, previous_page=9, next_page=None)

    assert config.current_page == 10
    assert config.previous_page == 9
    assert config.next_page is None


# =====================================================
# clear_history() Helper Tests
# =====================================================


async def test_clear_history_helper_sets_session_flag(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test clear_history() helper sets session flag for next response."""

    @get("/logout", component="Logout")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, str]:
        # Set flag that will be consumed by next InertiaResponse
        clear_history(request)
        return {"message": "Logged out"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/logout", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # clearHistory should be true from session flag
        assert data["clearHistory"] is True


async def test_clear_history_helper_consumed_once(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test clear_history() flag is consumed after first use."""

    @get("/logout", component="Logout")
    async def logout_handler(request: Request[Any, Any, Any]) -> dict[str, str]:
        clear_history(request)
        return {"message": "Logged out"}

    @get("/home", component="Home")
    async def home_handler(request: Request[Any, Any, Any]) -> dict[str, str]:
        return {"message": "Home"}

    with create_test_client(
        route_handlers=[logout_handler, home_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # First request - clear_history flag is set
        logout_response = client.get("/logout", headers={InertiaHeaders.ENABLED.value: "true"})
        assert logout_response.json()["clearHistory"] is True

        # Second request - flag should be consumed (popped)
        home_response = client.get("/home", headers={InertiaHeaders.ENABLED.value: "true"})
        assert "clearHistory" not in home_response.json()


async def test_clear_history_helper_response_param_takes_precedence(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaResponse clear_history=True parameter works alongside session flag."""

    @get("/logout", component="Logout")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, str]]:
        # Both set the flag AND use response parameter explicitly True
        clear_history(request)
        # Response parameter explicitly True should work
        return InertiaResponse({"message": "Logged out"}, clear_history=True)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/logout", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Both flags set to True
        assert data["clearHistory"] is True


# =====================================================
# should_render() with key Parameter Tests (v2)
# =====================================================


def test_should_render_with_key_partial_data() -> None:
    """Test should_render() with key parameter for partial_data filtering."""
    # Without key - regular value always renders
    assert should_render("value") is True

    # With key and partial_data - only render if key is in set
    assert should_render("value", partial_data={"field1", "field2"}, key="field1") is True
    assert should_render("value", partial_data={"field1", "field2"}, key="field3") is False


def test_should_render_with_key_partial_except() -> None:
    """Test should_render() with key parameter for partial_except filtering (v2)."""
    # With key and partial_except - exclude if key is in set
    assert should_render("value", partial_except={"field1"}, key="field1") is False
    assert should_render("value", partial_except={"field1"}, key="field2") is True


def test_should_render_with_key_partial_except_precedence() -> None:
    """Test that partial_except takes precedence over partial_data with key."""
    # partial_except takes precedence - exclude even if in partial_data
    assert should_render("value", partial_data={"field1"}, partial_except={"field1"}, key="field1") is False


def test_should_render_lazy_prop_with_key() -> None:
    """Test should_render() for lazy props uses prop.key, not external key parameter."""
    prop = lazy("lazy_field", "value")

    # Lazy props use their own key for filtering
    assert should_render(prop, partial_data={"lazy_field"}) is True
    assert should_render(prop, partial_data={"other_field"}) is False

    # partial_except with lazy props
    assert should_render(prop, partial_except={"lazy_field"}) is False
    assert should_render(prop, partial_except={"other_field"}) is True


def test_should_render_filters_all_props_with_partial_data() -> None:
    """Test should_render() filters all props (not just lazy) when key is provided."""
    # Regular value with key and partial_data
    regular_value = {"data": "value"}

    # Without key - always render
    assert should_render(regular_value) is True

    # With key - filter based on partial_data
    assert should_render(regular_value, partial_data={"config"}, key="config") is True
    assert should_render(regular_value, partial_data={"config"}, key="other") is False


def test_should_render_filters_all_props_with_partial_except() -> None:
    """Test should_render() filters all props with partial_except when key is provided."""
    regular_value = {"data": "value"}

    # With key and partial_except - exclude if key matches
    assert should_render(regular_value, partial_except={"config"}, key="config") is False
    assert should_render(regular_value, partial_except={"config"}, key="other") is True


async def test_partial_reload_filters_shared_props(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that partial reload filters shared props with partial_data."""
    from litestar_vite.inertia.helpers import share

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        # Share some props
        share(request, "user", {"name": "Alice"})
        share(request, "settings", {"theme": "dark"})
        share(request, "notifications", ["msg1", "msg2"])
        # Route handler props are filtered by the same partial-data keys
        return {"posts": [1, 2, 3], "comments": [4, 5, 6]}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Full request - all props present
        full_response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        full_props = full_response.json()["props"]
        assert "user" in full_props
        assert "settings" in full_props
        assert "notifications" in full_props
        assert "posts" in full_props
        assert "comments" in full_props

        # Partial request with partial_data - filters shared props
        partial_response = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "user,posts",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        partial_props = partial_response.json()["props"]
        # user is requested and present in shared props
        assert "user" in partial_props
        # Route handler props follow partial-data filtering
        assert "posts" in partial_props
        assert "comments" not in partial_props
        # Shared props not requested are filtered out
        assert "settings" not in partial_props
        assert "notifications" not in partial_props


async def test_partial_reload_with_partial_except(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test partial reload with partial_except (v2) excludes specified props."""
    from litestar_vite.inertia.helpers import share

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "user", {"name": "Bob"})
        share(request, "settings", {"theme": "light"})
        share(request, "cache", {"data": "sensitive"})
        return {"posts": [1, 2, 3]}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Partial request with partial_except - all props EXCEPT specified ones
        response = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_EXCEPT.value: "cache,settings",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        props = response.json()["props"]
        # These should be present
        assert "user" in props
        assert "posts" in props
        # These should be excluded
        assert "cache" not in props
        assert "settings" not in props


async def test_optional_prop_included_under_partial_except(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """optional() behaves like lazy() for partial-except reloads."""
    from litestar_vite.inertia.helpers import optional

    @get("/", component="Home")
    async def handler() -> dict[str, Any]:
        return {"a": 1, "opt": optional("opt", lambda: "v")}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_EXCEPT.value: "a",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )

    props = response.json()["props"]
    assert props["opt"] == "v"
    assert "a" not in props


# =====================================================
# pagination_to_dict() Helper Tests
# =====================================================


def test_pagination_to_dict_offset_pagination() -> None:
    """Test pagination_to_dict with OffsetPagination-style data."""
    from dataclasses import dataclass

    from litestar_vite.inertia.helpers import pagination_to_dict

    @dataclass
    class MockOffsetPagination:
        items: list[str]
        limit: int
        offset: int
        total: int

    pagination = MockOffsetPagination(items=["a", "b", "c"], limit=10, offset=20, total=100)
    result = pagination_to_dict(pagination)

    assert result["items"] == ["a", "b", "c"]
    assert result["total"] == 100
    assert result["limit"] == 10
    assert result["offset"] == 20


def test_pagination_to_dict_classic_pagination() -> None:
    """Test pagination_to_dict with ClassicPagination-style data."""
    from dataclasses import dataclass

    from litestar_vite.inertia.helpers import pagination_to_dict

    @dataclass
    class MockClassicPagination:
        items: list[str]
        page_size: int
        current_page: int
        total_pages: int

    pagination = MockClassicPagination(items=["x", "y"], page_size=15, current_page=2, total_pages=10)
    result = pagination_to_dict(pagination)

    assert result["items"] == ["x", "y"]
    # camelCase conversion
    assert result["pageSize"] == 15
    assert result["currentPage"] == 2
    assert result["totalPages"] == 10


def test_pagination_to_dict_custom_pagination() -> None:
    """Test pagination_to_dict with custom pagination class having extra attributes."""
    from dataclasses import dataclass

    from litestar_vite.inertia.helpers import pagination_to_dict

    @dataclass
    class CustomPagination:
        items: list[int]
        total: int
        has_more: bool
        next_cursor: str | None

    pagination = CustomPagination(items=[1, 2, 3], total=50, has_more=True, next_cursor="abc123")
    result = pagination_to_dict(pagination)

    assert result["items"] == [1, 2, 3]
    assert result["total"] == 50
    assert result["hasMore"] is True
    assert result["nextCursor"] == "abc123"


def test_pagination_to_dict_empty_items() -> None:
    """Test pagination_to_dict with empty items list."""
    from dataclasses import dataclass

    from litestar_vite.inertia.helpers import pagination_to_dict

    @dataclass
    class MockPagination:
        items: list[str]
        limit: int
        offset: int
        total: int

    pagination = MockPagination(items=[], limit=10, offset=0, total=0)
    result = pagination_to_dict(pagination)

    assert result["items"] == []
    assert result["total"] == 0
    assert result["limit"] == 10
    assert result["offset"] == 0


def test_pagination_to_dict_mixed_attributes() -> None:
    """Test pagination_to_dict with mix of known pagination attributes."""
    from dataclasses import dataclass

    from litestar_vite.inertia.helpers import pagination_to_dict

    @dataclass
    class MixedPagination:
        items: list[str]
        total: int
        limit: int
        offset: int
        page_size: int  # Both offset and classic style
        current_page: int

    # Has both offset and classic pagination attributes
    pagination = MixedPagination(items=["item1"], total=100, limit=10, offset=0, page_size=10, current_page=1)
    result = pagination_to_dict(pagination)

    # All found attributes should be included
    assert result["items"] == ["item1"]
    assert result["total"] == 100
    assert result["limit"] == 10
    assert result["offset"] == 0
    assert result["pageSize"] == 10
    assert result["currentPage"] == 1


# =====================================================
# flash() Helper Tests (GitHub #164)
# =====================================================


async def test_flash_returns_true_with_session(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test flash() returns True when session is available."""
    from litestar_vite.inertia.helpers import flash

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        result = flash(request, "Test message", "success")
        return {"flash_result": result}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # flash should have succeeded
        assert data["props"]["flash_result"] is True
        # Message should be in flash
        assert data["flash"] == {"success": ["Test message"]}


def test_flash_stages_locally_when_session_access_fails() -> None:
    """Test flash() succeeds locally when session access fails.

    This simulates the scenario where session middleware is configured but
    the session itself is not accessible (e.g., for unauthenticated users
    on their first request before a session is created).
    """
    from unittest.mock import MagicMock

    from litestar.exceptions import ImproperlyConfiguredException

    from litestar_vite.inertia.helpers import flash

    # Create a mock connection where session access raises an exception
    mock_connection = MagicMock()
    mock_connection.scope = {}
    mock_connection.session.setdefault.side_effect = ImproperlyConfiguredException("No session")
    mock_connection.logger = MagicMock()

    result = flash(mock_connection, "Test message", "error")

    assert result is True
    mock_connection.session.setdefault.assert_not_called()
    mock_connection.logger.debug.assert_not_called()


def test_flash_stages_locally_without_accessing_session_setdefault() -> None:
    """Test flash() does not touch a broken session mapping."""
    from unittest.mock import MagicMock

    from litestar_vite.inertia.helpers import flash

    # Create a mock connection where session.setdefault raises AttributeError
    mock_connection = MagicMock()
    mock_connection.scope = {}
    mock_connection.session.setdefault.side_effect = AttributeError("session attribute error")
    mock_connection.logger = MagicMock()

    result = flash(mock_connection, "Test message", "error")

    assert result is True
    mock_connection.session.setdefault.assert_not_called()
    mock_connection.logger.debug.assert_not_called()


# =====================================================
# share() Helper Tests (GitHub #164)
# =====================================================


async def test_share_returns_true_with_session(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test share() returns True when session is available."""
    from litestar_vite.inertia.helpers import share

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        result = share(request, "user", {"name": "Alice"})
        return {"share_result": result}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # share should have succeeded
        assert data["props"]["share_result"] is True
        # Shared value should be in props
        assert data["props"]["user"] == {"name": "Alice"}


async def test_share_defers_sync_special_prop_materialization(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Sync special props remain scope-only until the response consumes them."""
    from litestar_vite.inertia.helpers import once, share

    captured: dict[str, Any] = {}

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "count", once("count", lambda: 42))
        captured["shared"] = dict(request.session.get("_shared", {}))
        return {}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == 200

    assert "count" not in captured["shared"]
    assert response.json()["props"]["count"] == 42


async def test_share_does_not_execute_discarded_deferred_callable(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """A withheld shared deferred prop is not rendered at share() time."""
    from litestar_vite.inertia.helpers import defer, share

    calls: list[int] = []

    def load_slow_prop() -> dict[str, int]:
        calls.append(1)
        return {"x": 1}

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "slow", defer("slow", load_slow_prop))
        return {"eager": "ok"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == 200
        assert "slow" not in response.json()["props"]

    assert calls == []


async def test_share_stages_async_special_prop_for_current_response(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Async special props stage locally even though redirects cannot persist them."""
    from litestar_vite.inertia.helpers import defer, share

    captured: dict[str, Any] = {}

    async def fetch() -> int:
        return 1

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        captured["result"] = share(request, "slow", defer("slow", fetch))
        captured["shared"] = dict(request.session.get("_shared", {}))
        return {}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == 200

    assert captured["result"] is True
    assert "slow" not in captured["shared"]


async def test_share_special_prop_survives_redirect(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test shared sync special props do not break session serialization on redirects."""
    from litestar_vite.inertia import InertiaRedirect
    from litestar_vite.inertia.helpers import once, share

    @get("/")
    async def handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        share(request, "cfg", once("cfg", lambda: {"a": 1}))
        return InertiaRedirect(request, "/next")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", follow_redirects=False)
        assert response.status_code == 307


def test_share_stages_locally_when_session_fails() -> None:
    """Test share() succeeds locally when session access fails."""
    from unittest.mock import MagicMock

    from litestar.exceptions import ImproperlyConfiguredException

    from litestar_vite.inertia.helpers import share

    mock_connection = MagicMock()
    mock_connection.scope = {}
    mock_connection.session.setdefault.side_effect = ImproperlyConfiguredException("No session")
    mock_connection.logger = MagicMock()

    result = share(mock_connection, "key", "value")

    assert result is True
    mock_connection.session.setdefault.assert_not_called()
    mock_connection.logger.debug.assert_not_called()


# =====================================================
# error() Helper Tests (GitHub #164)
# =====================================================


async def test_error_returns_true_with_session(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test error() returns True when session is available."""
    from litestar_vite.inertia.helpers import error

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        result = error(request, "email", "Invalid email format")
        return {"error_result": result}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # error should have succeeded
        assert data["props"]["error_result"] is True
        # Error should be in props.errors
        assert data["props"]["errors"]["email"] == "Invalid email format"


def test_error_stages_locally_when_session_fails() -> None:
    """Test error() succeeds locally when session access fails."""
    from unittest.mock import MagicMock

    from litestar.exceptions import ImproperlyConfiguredException

    from litestar_vite.inertia.helpers import error

    mock_connection = MagicMock()
    mock_connection.scope = {}
    mock_connection.session.setdefault.side_effect = ImproperlyConfiguredException("No session")
    mock_connection.logger = MagicMock()

    result = error(mock_connection, "field", "Error message")

    assert result is True
    mock_connection.session.setdefault.assert_not_called()
    mock_connection.logger.debug.assert_not_called()


# =====================================================
# once() Helper Tests (v2.2.20+)
# =====================================================


def test_once_with_static_value() -> None:
    """Test once() helper with a static value."""
    from litestar_vite.inertia.helpers import once

    prop = once("settings", {"theme": "dark"})

    assert prop.key == "settings"
    result = prop.render()
    assert result == {"theme": "dark"}


def test_once_with_callable() -> None:
    """Test once() helper with a callable."""
    from litestar_vite.inertia.helpers import OnceProp, once

    call_count = 0

    def get_settings() -> dict[str, str]:
        nonlocal call_count
        call_count += 1
        return {"theme": "light"}

    prop: OnceProp[str, dict[str, str]] = once("settings", get_settings)

    assert prop.key == "settings"
    # First render
    result1 = prop.render()
    assert result1 == {"theme": "light"}
    assert call_count == 1

    # Second render should return cached value
    result2 = prop.render()
    assert result2 == {"theme": "light"}
    assert call_count == 1  # Should not call again


def test_once_is_recognized_by_type_guard() -> None:
    """Test is_once_prop type guard recognizes OnceProp."""
    from litestar_vite.inertia.helpers import is_once_prop, once

    prop = once("key", "value")
    assert is_once_prop(prop) is True
    assert is_once_prop("value") is False
    assert is_once_prop(None) is False


def test_once_should_render_uses_stable_filters() -> None:
    """Test once props respect stable partial-reload filtering semantics."""
    from litestar_vite.inertia.helpers import once, should_render

    prop = once("settings", {"value": 1})

    # Always render without partial filters
    assert should_render(prop) is True

    # Partial reloads only include explicitly requested once props
    assert should_render(prop, partial_data={"other"}) is False
    assert should_render(prop, partial_data={"settings"}) is True

    # Respect partial_except
    assert should_render(prop, partial_except={"settings"}) is False


# =====================================================
# optional() Helper Tests (v2 WhenVisible)
# =====================================================


def test_optional_only_included_when_requested() -> None:
    """Test optional() props only render when explicitly requested."""
    from litestar_vite.inertia.helpers import optional, should_render

    call_count = 0

    def get_comments() -> list[str]:
        nonlocal call_count
        call_count += 1
        return ["comment1", "comment2"]

    prop = optional("comments", get_comments)

    # Never render on initial load (no partial_data)
    assert should_render(prop) is False

    # Never render when other props requested
    assert should_render(prop, partial_data={"posts"}) is False

    # Only render when explicitly requested
    assert should_render(prop, partial_data={"comments"}) is True


def test_optional_should_render_respects_partial_except() -> None:
    """optional() props are included by partial-except unless excluded."""
    from litestar_vite.inertia.helpers import optional, should_render

    prop = optional("opt", lambda: 1)

    assert should_render(prop, partial_except={"opt"}, key="opt") is False
    assert should_render(prop, partial_except={"other"}, key="opt") is True


def test_optional_callback_only_called_when_needed() -> None:
    """Test optional() callback only evaluated when prop is requested."""
    from litestar_vite.inertia.helpers import optional

    call_count = 0

    def expensive_query() -> list[int]:
        nonlocal call_count
        call_count += 1
        return [1, 2, 3]

    prop = optional("data", expensive_query)

    assert call_count == 0  # Not called yet

    # Render the prop
    result = prop.render()
    assert result == [1, 2, 3]
    assert call_count == 1

    # Cached on second render
    result2 = prop.render()
    assert result2 == [1, 2, 3]
    assert call_count == 1


def test_optional_is_recognized_by_type_guard() -> None:
    """Test is_optional_prop type guard recognizes OptionalProp."""
    from litestar_vite.inertia.helpers import is_optional_prop, optional

    prop = optional("key", lambda: "value")
    assert is_optional_prop(prop) is True
    assert is_optional_prop("value") is False
    assert is_optional_prop(None) is False


# =====================================================
# always() Helper Tests (v2)
# =====================================================


def test_always_included_in_every_response() -> None:
    """Test always() props bypass all filtering."""
    from litestar_vite.inertia.helpers import always, should_render

    prop = always("auth", {"user": "Alice", "role": "admin"})

    # Always render without filters
    assert should_render(prop) is True

    # Always render even with partial_data
    assert should_render(prop, partial_data={"posts"}) is True

    # Always render even with partial_except (bypasses filtering)
    assert should_render(prop, partial_except={"auth"}) is True


def test_always_value_accessible() -> None:
    """Test always() prop value is directly accessible."""
    from litestar_vite.inertia.helpers import always

    prop = always("permissions", ["read", "write"])

    assert prop.key == "permissions"
    assert prop.value == ["read", "write"]
    assert prop.render() == ["read", "write"]


def test_always_is_recognized_by_type_guard() -> None:
    """Test is_always_prop type guard recognizes AlwaysProp."""
    from litestar_vite.inertia.helpers import always, is_always_prop

    prop = always("key", "value")
    assert is_always_prop(prop) is True
    assert is_always_prop("value") is False
    assert is_always_prop(None) is False


# =====================================================
# defer().once() Chaining Tests (v2.2.20+)
# =====================================================


def test_defer_once_chaining() -> None:
    """Test defer().once() creates a deferred prop with once behavior."""
    from litestar_vite.inertia.helpers import defer, is_deferred_prop

    prop = defer("stats", lambda: {"views": 100}).once()

    assert is_deferred_prop(prop) is True
    assert prop.is_once is True
    assert prop.key == "stats"


def test_defer_once_not_in_deferred_props_extraction() -> None:
    """Test defer().once() props are excluded from deferred_props metadata."""
    from litestar_vite.inertia.helpers import defer, extract_deferred_props

    props = {
        "regular_deferred": defer("regular_deferred", lambda: "value"),
        "once_deferred": defer("once_deferred", lambda: "cached").once(),
    }

    deferred = extract_deferred_props(props)

    # Regular deferred should be in metadata
    assert "regular_deferred" in deferred.get("default", [])
    # Once deferred should NOT be in metadata
    assert "once_deferred" not in deferred.get("default", [])


def test_defer_once_in_once_props_extraction() -> None:
    """Test defer().once() props are included in once_props extraction."""
    from litestar_vite.inertia.helpers import defer, extract_once_props, once

    props = {
        "regular": "value",
        "once_value": once("once_value", {"data": 1}),
        "deferred_once": defer("deferred_once", lambda: "cached").once(),
    }

    once_keys = extract_once_props(props)

    assert "once_value" in once_keys
    assert "deferred_once" in once_keys
    assert "regular" not in once_keys


# =====================================================
# extract_once_props() Tests
# =====================================================


def test_extract_once_props_empty() -> None:
    """Test extract_once_props with no once props."""
    from litestar_vite.inertia.helpers import extract_once_props

    props = {"user": "Alice", "posts": [1, 2, 3]}
    result = extract_once_props(props)

    assert result == []


def test_extract_once_props_mixed() -> None:
    """Test extract_once_props with mixed prop types."""
    from litestar_vite.inertia.helpers import defer, extract_once_props, lazy, once

    props = {
        "user": "Alice",
        "settings": once("settings", {"theme": "dark"}),
        "lazy_data": lazy("lazy_data", "value"),
        "cached_stats": defer("cached_stats", lambda: {}).once(),
    }

    result = extract_once_props(props)

    assert "settings" in result
    assert "cached_stats" in result
    assert "user" not in result
    assert "lazy_data" not in result


def test_extract_once_props_nested_keeps_stable_once_keys() -> None:
    """Test nested once props keep stable keys while path metadata can use dot paths."""
    from litestar_vite.inertia.helpers import build_once_props_metadata, extract_once_props, once

    props = {"profile": {"settings": once("settings", {"theme": "dark"})}}

    result = extract_once_props(props)

    assert result == ["settings"]
    assert build_once_props_metadata([("settings", "profile.settings")]) == {"settings": {"prop": "profile.settings"}}


def test_should_render_once_prop_with_except_once_props() -> None:
    """Test that once props honor the except-once header unless explicitly requested."""
    from litestar_vite.inertia.helpers import once, should_render

    prop = once("settings", {"theme": "dark"})

    assert should_render(prop, except_once_props={"settings"}) is False
    assert should_render(prop, partial_data={"settings"}, except_once_props={"settings"}) is True


def test_should_render_special_props_matches_dot_path_and_legacy_key() -> None:
    """Test nested special props can be selected by v3 dot paths or legacy local keys."""
    from litestar_vite.inertia.helpers import lazy, optional, should_render

    prop = optional("permissions", lambda: ["read"])
    deferred = lazy("permissions", ["read"])

    assert should_render(prop, partial_data={"profile.permissions"}, key="profile.permissions") is True
    assert should_render(prop, partial_data={"permissions"}, key="profile.permissions") is True
    assert should_render(prop, partial_except={"profile.permissions"}, key="profile.permissions") is False
    assert should_render(prop, partial_except={"permissions"}, key="profile.permissions") is False

    assert should_render(deferred, partial_data={"profile.permissions"}, key="profile.permissions") is True
    assert should_render(deferred, partial_data={"permissions"}, key="profile.permissions") is True


# =====================================================
# is_special_prop() and is_or_contains_special_prop() Tests
# =====================================================


def test_is_special_prop_recognizes_all_types() -> None:
    """Test is_special_prop recognizes all special prop types."""
    from litestar_vite.inertia.helpers import always, defer, is_special_prop, lazy, once, optional

    assert is_special_prop(lazy("k", "v")) is True
    assert is_special_prop(defer("k", lambda: "v")) is True
    assert is_special_prop(once("k", "v")) is True
    assert is_special_prop(optional("k", lambda: "v")) is True
    assert is_special_prop(always("k", "v")) is True
    assert is_special_prop("regular") is False
    assert is_special_prop(123) is False


def test_is_or_contains_special_prop_nested() -> None:
    """Test is_or_contains_special_prop finds nested special props."""
    from litestar_vite.inertia.helpers import always, is_or_contains_special_prop, once

    # Direct special prop
    assert is_or_contains_special_prop(once("k", "v")) is True

    # Nested in dict
    nested_dict = {"data": {"inner": once("inner", "value")}}
    assert is_or_contains_special_prop(nested_dict) is True

    # Nested in list
    nested_list = [always("auth", {"user": "Alice"})]
    assert is_or_contains_special_prop(nested_list) is True

    # No special props
    assert is_or_contains_special_prop({"a": 1, "b": [2, 3]}) is False
    assert is_or_contains_special_prop("string") is False


# =====================================================
# Integration Tests for New Prop Types
# =====================================================


async def test_once_prop_in_response(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test once props are included in response with once_props metadata."""
    from litestar_vite.inertia.helpers import once, share

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "settings", once("settings", {"theme": "dark"}))
        return {"message": "Hello"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()

        # Props should include the rendered once prop
        assert data["props"]["settings"] == {"theme": "dark"}
        # once_props metadata should use the stable object shape
        assert data["onceProps"] == {"settings": {"prop": "settings"}}


async def test_once_prop_respects_except_once_props_header(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that once props can be omitted after first load while retaining metadata."""
    from litestar_vite.inertia.helpers import once, share

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "settings", once("settings", {"theme": "dark"}))
        return {"message": "Hello"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/", headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.EXCEPT_ONCE_PROPS.value: "settings"}
        )
        data = response.json()

        assert "settings" not in data["props"]
        assert data["onceProps"] == {"settings": {"prop": "settings"}}


async def test_optional_prop_excluded_from_initial(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test optional props are excluded from initial page load."""
    from litestar_vite.inertia.helpers import optional, share

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "comments", optional("comments", lambda: ["c1", "c2"]))
        return {"post": "Hello World"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Initial request - optional props should be excluded
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()

        assert "post" in data["props"]
        assert "comments" not in data["props"]


async def test_optional_prop_included_when_requested(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test optional props are included when explicitly requested via partial reload."""
    from litestar_vite.inertia.helpers import optional, share

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "comments", optional("comments", lambda: ["c1", "c2"]))
        return {"post": "Hello World"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Partial request specifically requesting comments
        response = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "comments",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        data = response.json()

        # Comments should be included when requested
        assert data["props"]["comments"] == ["c1", "c2"]


async def test_always_prop_included_in_partial(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test always props are included even during partial reloads for other props."""
    from litestar_vite.inertia.helpers import always, lazy, share

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "auth", always("auth", {"user": "Alice"}))
        share(request, "analytics", lazy("analytics", {"views": 100}))
        return {"data": "content"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Partial request for analytics only
        response = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "analytics",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        data = response.json()

        # Always prop should be included even though not requested
        assert data["props"]["auth"] == {"user": "Alice"}
        # Lazy prop should be included (was requested)
        assert data["props"]["analytics"] == {"views": 100}


def test_determine_media_type_falls_back_to_html_when_unset() -> None:
    """``_determine_media_type`` returns HTML when the response has no media_type.

    The bootstrap branch in ``to_asgi_response`` calls
    ``_determine_media_type(self.media_type)``. When the user did not set one,
    ``self.media_type`` is ``None`` and the helper must fall back to HTML —
    the route's declared ``media_type`` (forwarded via
    ``create_response_handler`` after #249) must not leak in.
    """
    from litestar.enums import MediaType

    resp: InertiaResponse[dict[str, Any]] = InertiaResponse(content={})
    assert resp._determine_media_type(resp.media_type) == MediaType.HTML  # pyright: ignore[reportPrivateUsage]


def test_determine_media_type_honours_explicit_response_media_type() -> None:
    """Explicit ``media_type`` set on ``InertiaResponse`` is preserved."""
    resp: InertiaResponse[dict[str, Any]] = InertiaResponse(content={}, media_type="application/xhtml+xml")
    assert resp._determine_media_type(resp.media_type) == "application/xhtml+xml"  # pyright: ignore[reportPrivateUsage]


def test_declaring_shared_prop_types_does_not_change_the_wire(
    inertia_plugin: InertiaPlugin, vite_plugin: VitePlugin, template_config: "TemplateConfig[Any]"
) -> None:
    """Typing some share() props must not stop undeclared ones from being sent.

    shared_page_prop_types only feeds type generation, so adopting it gradually has
    to leave every undeclared prop reaching the response untouched.
    """
    from dataclasses import dataclass

    from litestar_vite.inertia.helpers import share

    @dataclass
    class AuthProps:
        is_authenticated: bool

    inertia_plugin.config.shared_page_prop_types = {"auth": AuthProps}

    @get("/mixed", component="Mixed", sync_to_thread=False)
    def mixed(request: Request[Any, Any, Any]) -> dict[str, str]:
        share(request, "auth", {"isAuthenticated": True})
        share(request, "locale", "en")
        share(request, "featureFlags", {"beta": True})
        return {"page": "mixed"}

    with create_test_client(
        route_handlers=[mixed], template_config=template_config, plugins=[inertia_plugin, vite_plugin]
    ) as client:
        page = client.get("/mixed", headers={InertiaHeaders.ENABLED.value: "true"}).json()

    props = page["props"]
    assert props["auth"] == {"isAuthenticated": True}, "declared prop must still be sent"
    assert props["locale"] == "en", "undeclared prop must still be sent"
    assert props["featureFlags"] == {"beta": True}, "undeclared prop must still be sent"


@pytest.mark.parametrize("container", [list, tuple])
def test_lazy_render_preserves_plain_dicts_in_sequences_under_partial_data(
    container: type[list[Any]] | type[tuple[Any, ...]],
) -> None:
    """Plain dicts inside list or tuple props retain all keys during partial_data reloads."""
    from litestar_vite.inertia.helpers import lazy_render

    payload = {"users": container([{"id": 1, "name": "Ada"}, {"id": 2, "name": "Grace"}]), "stats": 42}

    result = lazy_render(payload, partial_data={"users"})

    assert result == {"users": container([{"id": 1, "name": "Ada"}, {"id": 2, "name": "Grace"}])}


@pytest.mark.parametrize("container", [list, tuple])
def test_lazy_render_preserves_plain_dicts_in_sequences_under_partial_except(
    container: type[list[Any]] | type[tuple[Any, ...]],
) -> None:
    """Top-level partial_except excludes root keys without stripping matching keys inside sequences."""
    from litestar_vite.inertia.helpers import lazy_render

    payload = {"id": "page-1", "users": container([{"id": 1, "name": "Ada"}])}

    result = lazy_render(payload, partial_except={"id"})

    assert result == {"users": container([{"id": 1, "name": "Ada"}])}


@pytest.mark.parametrize(
    ("partial_data", "partial_except", "expected"),
    [
        (None, None, {"items": [{"id": 1, "meta": {}}]}),
        ({"items"}, None, {"items": [{"id": 1, "meta": {}}]}),
        ({"items", "item_lazy", "extra"}, None, {"items": ["v", {"id": 1, "meta": {}, "extra": 2}]}),
        (None, {"id"}, {"items": ["v", {"id": 1, "meta": {}, "extra": 2}]}),
        (None, {"extra"}, {"items": ["v", {"id": 1, "meta": {}}]}),
    ],
)
def test_lazy_render_sequence_special_props_and_mixed_dicts(
    partial_data: set[str] | None, partial_except: set[str] | None, expected: dict[str, Any]
) -> None:
    """Sequences preserve plain keys and empty nested dicts while filtering special props."""
    from litestar_vite.inertia.helpers import lazy_render, optional

    payload = {"items": [lazy("item_lazy", "v"), {"id": 1, "meta": {}, "extra": optional("extra", lambda: 2)}]}

    result = lazy_render(payload, partial_data=partial_data, partial_except=partial_except)

    assert result == expected


@pytest.mark.parametrize(
    ("partial_data", "expected"), [(None, {"list": []}), ({"list", "list_deferred"}, {"list": ["val"]})]
)
def test_lazy_render_sequence_with_only_special_prop(partial_data: set[str] | None, expected: dict[str, Any]) -> None:
    """Lists containing direct lazy props keep existing inclusion and omission semantics."""
    from litestar_vite.inertia.helpers import lazy_render

    payload = {"list": [lazy("list_deferred", "val")]}

    assert lazy_render(payload, partial_data=partial_data) == expected


def test_lazy_render_sequence_nested_dict_retains_empty_mapping_after_special_prop_omission() -> None:
    """Nested mappings inside sequence elements are preserved even if all nested special props are omitted."""
    from litestar_vite.inertia.helpers import lazy_render, optional

    payload = {"items": [{"id": 1, "details": {"extra": optional("extra", lambda: 2)}}]}

    assert lazy_render(payload, partial_data={"items"}) == {"items": [{"id": 1, "details": {}}]}
    assert lazy_render(payload, partial_data={"items", "extra"}) == {"items": [{"id": 1, "details": {"extra": 2}}]}


def test_lazy_render_nested_mapping_tree_preserves_dot_path_filtering() -> None:
    """Pure mapping trees keep dot-path partial_data inclusion and partial_except ancestor exclusion."""
    from litestar_vite.inertia.helpers import lazy_render, optional

    payload = {
        "profile": {"name": "Ada", "permissions": optional("permissions", lambda: ["read"])},
        "profile_extra": {"label": "keep"},
    }

    assert lazy_render(payload, partial_data={"profile.permissions"}) == {"profile": {"permissions": ["read"]}}
    assert lazy_render(payload, partial_except={"profile"}) == {"profile_extra": {"label": "keep"}}
    assert lazy_render(payload, partial_except={"prof"}) == {
        "profile": {"name": "Ada", "permissions": ["read"]},
        "profile_extra": {"label": "keep"},
    }


def test_should_render_uses_precomputed_partial_data_ancestors() -> None:
    """Precomputed ancestor sets match dot-path prefixes without recomputing prefixes per call."""
    from litestar_vite.inertia.helpers import lazy_render
    from litestar_vite.inertia.request import build_partial_ancestors

    partial_data = {"a.b.c", "x"}
    ancestors = build_partial_ancestors(partial_data)

    assert ancestors == frozenset({"a", "a.b"})
    assert should_render({}, partial_data=partial_data, key="a", _partial_data_ancestors=ancestors) is True
    assert should_render({}, partial_data=partial_data, key="a.b", _partial_data_ancestors=ancestors) is True
    assert should_render({}, partial_data=partial_data, key="a.b.c", _partial_data_ancestors=ancestors) is True
    assert should_render({}, partial_data=partial_data, key="a.other", _partial_data_ancestors=ancestors) is False
    assert should_render({}, partial_data=partial_data, key="ab", _partial_data_ancestors=ancestors) is False

    nested_payload = {"a": {"b": {"c": 1, "d": 2}, "other": 3}, "x": 4, "y": 5}
    with patch("litestar_vite.inertia.helpers.build_partial_ancestors", wraps=build_partial_ancestors) as spy:
        assert lazy_render(nested_payload, partial_data=partial_data) == {"a": {"b": {"c": 1}}, "x": 4}
        assert spy.call_count == 1

    with patch("litestar_vite.inertia.helpers.build_partial_ancestors", wraps=build_partial_ancestors) as spy:
        assert lazy_render(nested_payload, partial_data=partial_data, _partial_data_ancestors=ancestors) == {
            "a": {"b": {"c": 1}},
            "x": 4,
        }
        assert spy.call_count == 0


@pytest.mark.anyio
async def test_async_props_in_sequences_resolve_only_when_in_scope() -> None:
    """has_unresolved_async_props and resolve_async_props mirror sequence filtering semantics."""
    from litestar_vite.inertia.helpers import (
        OptionalProp,
        has_unresolved_async_props,
        lazy_render,
        optional,
        resolve_async_props,
    )

    calls = 0

    async def load_extra() -> str:
        nonlocal calls
        calls += 1
        return "resolved"

    extra_prop: OptionalProp[str, str] = optional("extra", load_extra)
    payload: dict[str, Any] = {"items": [{"id": 1, "extra": extra_prop}, {"id": 2, "name": "Ada"}]}

    assert has_unresolved_async_props(payload, partial_data={"other"}) is False
    await resolve_async_props(payload, partial_data={"other"})
    assert calls == 0

    assert has_unresolved_async_props(payload, partial_data={"items"}) is False
    await resolve_async_props(payload, partial_data={"items"})
    assert calls == 0
    assert lazy_render(payload, partial_data={"items"}) == {"items": [{"id": 1}, {"id": 2, "name": "Ada"}]}

    assert has_unresolved_async_props(payload, partial_data={"items", "extra"}) is True
    await resolve_async_props(payload, partial_data={"items", "extra"})
    assert calls == 1
    assert has_unresolved_async_props(payload, partial_data={"items", "extra"}) is False
    assert lazy_render(payload, partial_data={"items", "extra"}) == {
        "items": [{"id": 1, "extra": "resolved"}, {"id": 2, "name": "Ada"}]
    }


@pytest.mark.parametrize(
    ("prop_kind", "headers"),
    [
        pytest.param("once", {InertiaHeaders.ENABLED.value: "true"}, id="once"),
        pytest.param(
            "defer",
            {
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "val",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
            id="defer",
        ),
        pytest.param(
            "optional",
            {
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "val",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
            id="optional",
        ),
    ],
)
def test_shared_sync_prop_isolated_across_requests(
    prop_kind: str,
    headers: dict[str, str],
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,
) -> None:
    """Reusing a sync special prop instance across HTTP requests evaluates fresh per request without mutation."""
    from litestar_vite.inertia.helpers import defer, once, optional

    counter = 0

    def next_value() -> int:
        nonlocal counter
        counter += 1
        return counter

    shared_prop: Any = (
        once("val", next_value)
        if prop_kind == "once"
        else defer("val", next_value)
        if prop_kind == "defer"
        else optional("val", next_value)
    )

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"val": shared_prop}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        resp1 = client.get("/", headers=headers)
        resp2 = client.get("/", headers=headers)

    assert resp1.status_code == 200
    assert resp2.status_code == 200
    assert resp1.json()["props"]["val"] == 1
    assert resp2.json()["props"]["val"] == 2
    assert counter == 2
    assert shared_prop._evaluated is False


@pytest.mark.parametrize("redirect_kind", ["redirect", "back"])
@pytest.mark.parametrize("prop_kind", ["once", "defer", "optional"])
def test_shared_sync_prop_materialized_across_inertia_redirect_and_back(
    redirect_kind: str,
    prop_kind: str,
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,
) -> None:
    """Sharing a reusable sync prop across InertiaRedirect or InertiaBack evaluates fresh per request."""
    from litestar import post

    from litestar_vite.inertia import InertiaBack, InertiaRedirect
    from litestar_vite.inertia.helpers import defer, once, optional, share

    counter = 0

    def next_value() -> int:
        nonlocal counter
        counter += 1
        return counter

    shared_prop: Any = (
        once("k", next_value)
        if prop_kind == "once"
        else defer("k", next_value)
        if prop_kind == "defer"
        else optional("k", next_value)
    )

    @post("/trigger")
    async def trigger(request: Request[Any, Any, Any]) -> InertiaRedirect:
        share(request, "k", shared_prop)
        if redirect_kind == "back":
            return InertiaBack(request)
        return InertiaRedirect(request, redirect_to="/target")

    @get("/target", component="Target")
    async def target(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"page": "target"}

    with create_test_client(
        route_handlers=[trigger, target],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        req_headers = {"Referer": "/target"} if redirect_kind == "back" else {}
        r1 = client.post("/trigger", headers=req_headers, follow_redirects=False)
        assert r1.status_code == 303
        page1 = client.get("/target", headers={InertiaHeaders.ENABLED.value: "true"})
        assert page1.status_code == 200
        assert page1.json()["props"]["k"] == 1
        assert shared_prop._evaluated is False

        r2 = client.post("/trigger", headers=req_headers, follow_redirects=False)
        assert r2.status_code == 303
        page2 = client.get("/target", headers={InertiaHeaders.ENABLED.value: "true"})
        assert page2.status_code == 200
        assert page2.json()["props"]["k"] == 2
        assert shared_prop._evaluated is False


def test_shared_sync_prop_returning_none_cached_within_single_request(
    inertia_plugin: InertiaPlugin, vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """A shared sync prop returning None is evaluated once per request and preserves None."""
    from litestar_vite.inertia.helpers import OnceProp, once, share

    calls = 0

    def compute_none() -> None:
        nonlocal calls
        calls += 1
        return

    shared_prop: OnceProp[str, None] = once("empty", compute_none)

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "shared_empty", shared_prop)
        return {"route_empty": shared_prop}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        resp1 = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert resp1.status_code == 200
        assert resp1.json()["props"]["shared_empty"] is None
        assert resp1.json()["props"]["route_empty"] is None
        assert calls == 1
        assert shared_prop._evaluated is False

        resp2 = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert resp2.status_code == 200
        assert resp2.json()["props"]["shared_empty"] is None
        assert resp2.json()["props"]["route_empty"] is None
        assert calls == 2
        assert shared_prop._evaluated is False


def test_runtime_mutated_extra_static_page_props_resolves_special_props(
    inertia_plugin: InertiaPlugin, vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """Special props mutated into extra_static_page_props after init resolve cleanly per request."""
    from litestar_vite.inertia.helpers import OnceProp, StaticProp, always, once

    counter = 0

    def next_value() -> int:
        nonlocal counter
        counter += 1
        return counter

    shared_once: OnceProp[str, int] = once("dynamic_once", next_value)
    inertia_plugin.config.extra_static_page_props["dynamic_once"] = shared_once
    inertia_plugin.config.extra_static_page_props["lazy_static"] = StaticProp("lazy_static", "static-val")
    inertia_plugin.config.extra_static_page_props["always_key"] = always("always_key", "always-val")

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"ok": True}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        resp1 = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert resp1.status_code == 200
        props1 = resp1.json()["props"]
        assert props1["dynamic_once"] == 1
        assert props1["always_key"] == "always-val"
        assert "lazy_static" not in props1
        assert shared_once._evaluated is False

        resp2 = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert resp2.status_code == 200
        assert resp2.json()["props"]["dynamic_once"] == 2
        assert shared_once._evaluated is False

        resp_cached = client.get(
            "/", headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.EXCEPT_ONCE_PROPS.value: "dynamic_once"}
        )
        assert resp_cached.status_code == 200
        assert "dynamic_once" not in resp_cached.json()["props"]
        assert counter == 2

        resp_partial = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
                InertiaHeaders.PARTIAL_DATA.value: "lazy_static",
            },
        )
        assert resp_partial.status_code == 200
        assert resp_partial.json()["props"]["lazy_static"] == "static-val"
        assert resp_partial.json()["props"]["always_key"] == "always-val"


def test_inertia_response_threads_precomputed_partial_data_ancestors(
    inertia_plugin: InertiaPlugin, vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """InertiaResponse reuses InertiaDetails.partial_data_ancestors without recomputing prefixes in helpers."""
    from litestar_vite.inertia.request import build_partial_ancestors

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"profile": {"details": {"name": "Ada", "bio": "Math"}, "extra": 1}, "other": 2}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        with patch("litestar_vite.inertia.helpers.build_partial_ancestors", wraps=build_partial_ancestors) as spy:
            resp = client.get(
                "/",
                headers={
                    InertiaHeaders.ENABLED.value: "true",
                    InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
                    InertiaHeaders.PARTIAL_DATA.value: "profile.details.name",
                },
            )
            assert resp.status_code == 200
            assert resp.json()["props"]["profile"] == {"details": {"name": "Ada"}}
            assert spy.call_count == 0


def test_deferred_prop_type_encoder_does_not_mutate_shared_instance(
    inertia_plugin: InertiaPlugin, vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """InertiaPlugin DeferredProp type encoder renders into a fresh cache without mutating the prop."""
    from litestar_vite.inertia.helpers import defer

    counter = 0

    def next_value() -> int:
        nonlocal counter
        counter += 1
        return counter

    shared_prop = defer("metric", next_value)

    @get("/plain")
    async def plain() -> dict[str, Any]:
        return {"metric": shared_prop}

    with create_test_client(
        route_handlers=[plain],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        resp1 = client.get("/plain")
        resp2 = client.get("/plain")
        assert resp1.status_code == 200
        assert resp2.status_code == 200
        assert resp1.json() == {"metric": 1}
        assert resp2.json() == {"metric": 2}
        assert shared_prop._evaluated is False


def test_redirect_cookie_persists_state_without_session_middleware(
    vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """redirect_cookie_secret persists flash, errors, shared props, and clear_history across redirects with no session."""

    @post("/items", component="Items")
    async def create_item(request: Request[Any, Any, Any]) -> InertiaRedirect:
        flash(request, "Item saved", category="success")
        error(request, "name", "Already exists")
        share(request, "notice", "updated")
        clear_history(request)
        return InertiaRedirect(request, redirect_to="/items")

    @get("/items", component="Items")
    async def list_items() -> dict[str, Any]:
        return {"items": ["a"]}

    plugin = InertiaPlugin(config=InertiaConfig(root_template="index.html.j2", redirect_cookie_secret="test-secret"))

    with create_test_client(
        route_handlers=[create_item, list_items], plugins=[plugin, vite_plugin], template_config=template_config
    ) as client:
        redirect_resp = client.post("/items", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        assert redirect_resp.status_code == 303
        set_cookie_header = redirect_resp.headers.get("set-cookie", "")
        assert f"{_REDIRECT_COOKIE_NAME}=" in set_cookie_header
        assert "HttpOnly" in set_cookie_header
        assert "SameSite=lax" in set_cookie_header

        page_resp = client.get("/items", headers={InertiaHeaders.ENABLED.value: "true"})
        assert page_resp.status_code == 200
        body = page_resp.json()
        assert body["flash"] == {"success": ["Item saved"]}
        assert body["props"]["errors"] == {"name": "Already exists"}
        assert body["props"]["notice"] == "updated"
        assert body["clearHistory"] is True
        assert "Max-Age=0" in page_resp.headers.get("set-cookie", "")

        second_resp = client.get("/items", headers={InertiaHeaders.ENABLED.value: "true"})
        assert second_resp.status_code == 200
        second_body = second_resp.json()
        assert not second_body.get("flash")
        assert second_body["props"]["errors"] == {}
        assert "notice" not in second_body["props"]
        assert "clearHistory" not in second_body


def test_redirect_cookie_not_cleared_by_concurrent_non_inertia_request(
    vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """Non-Inertia API routes leave the redirect cookie intact for the follow-up Inertia page load."""

    @post("/save", component="Home")
    async def save(request: Request[Any, Any, Any]) -> InertiaRedirect:
        flash(request, "Saved", category="success")
        return InertiaRedirect(request, redirect_to="/home")

    @get("/api/ping")
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    @get("/home", component="Home")
    async def home() -> dict[str, Any]:
        return {"ok": True}

    plugin = InertiaPlugin(config=InertiaConfig(root_template="index.html.j2", redirect_cookie_secret="test-secret"))

    with create_test_client(
        route_handlers=[save, ping, home], plugins=[plugin, vite_plugin], template_config=template_config
    ) as client:
        client.post("/save", follow_redirects=False)
        ping_resp = client.get("/api/ping")
        assert ping_resp.status_code == 200
        assert _REDIRECT_COOKIE_NAME not in ping_resp.headers.get("set-cookie", "")

        home_resp = client.get("/home", headers={InertiaHeaders.ENABLED.value: "true"})
        assert home_resp.status_code == 200
        assert home_resp.json()["flash"] == {"success": ["Saved"]}
        assert "Max-Age=0" in home_resp.headers.get("set-cookie", "")


def test_redirect_cookie_survives_chained_redirects(vite_plugin: VitePlugin, template_config: TemplateConfig) -> None:
    """Chained Inertia redirects merge and preserve earlier flash messages until the final Inertia page."""

    @post("/step1", component="Final")
    async def step1(request: Request[Any, Any, Any]) -> InertiaRedirect:
        flash(request, "Step 1", category="info")
        return InertiaRedirect(request, redirect_to="/step2")

    @get("/step2", component="Final")
    async def step2(request: Request[Any, Any, Any]) -> InertiaRedirect:
        flash(request, "Step 2", category="success")
        return InertiaRedirect(request, redirect_to="/final")

    @get("/final", component="Final")
    async def final() -> dict[str, Any]:
        return {"done": True}

    plugin = InertiaPlugin(config=InertiaConfig(root_template="index.html.j2", redirect_cookie_secret="test-secret"))

    with create_test_client(
        route_handlers=[step1, step2, final], plugins=[plugin, vite_plugin], template_config=template_config
    ) as client:
        resp = client.post("/step1", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=True)
        assert resp.status_code == 200
        assert resp.json()["flash"] == {"info": ["Step 1"], "success": ["Step 2"]}


def test_redirect_cookie_overrides_session_writes_and_reads_flash_plugin_messages(
    vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """When both session middleware and redirect_cookie_secret exist, redirects write to the cookie and still read session _messages."""
    seen_session_keys: list[set[str]] = []

    @post("/save", component="Home")
    async def save(request: Request[Any, Any, Any]) -> InertiaRedirect:
        request.session["user_id"] = "u-1"
        flash(request, "From cookie", category="success")
        resp = InertiaRedirect(request, redirect_to="/home")
        seen_session_keys.append(set(request.session.keys()))
        return resp

    @get("/home", component="Home")
    async def home(request: Request[Any, Any, Any]) -> dict[str, Any]:
        request.session["_messages"] = [{"category": "info", "message": "From session"}]
        return {"ok": True}

    plugin = InertiaPlugin(config=InertiaConfig(root_template="index.html.j2", redirect_cookie_secret="test-secret"))

    with create_test_client(
        route_handlers=[save, home],
        plugins=[plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        resp = client.post("/save", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=True)
        assert resp.status_code == 200
        assert seen_session_keys == [{"user_id"}]
        assert resp.json()["flash"] == {"info": ["From session"], "success": ["From cookie"]}


def test_redirect_cookie_handles_exception_redirects_without_session(
    vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """Validation and unauthorized exception redirects persist errors and flash via signed cookie without session middleware."""

    @get("/form", component="Form")
    async def form_page() -> dict[str, Any]:
        return {}

    @post("/form", component="Form")
    async def submit_form() -> dict[str, Any]:
        raise ValidationException(extra=[{"key": "email", "message": "Invalid email"}])

    @get("/secret", component="Secret")
    async def secret_page() -> dict[str, Any]:
        raise NotAuthorizedException(detail="Login required")

    @get("/login", component="Login")
    async def login_page() -> dict[str, Any]:
        return {}

    plugin = InertiaPlugin(
        config=InertiaConfig(
            root_template="index.html.j2", redirect_unauthorized_to="/login", redirect_cookie_secret="test-secret"
        )
    )

    with create_test_client(
        route_handlers=[form_page, submit_form, secret_page, login_page],
        plugins=[plugin, vite_plugin],
        template_config=template_config,
        raise_server_exceptions=False,
    ) as client:
        val_resp = client.post(
            "/form", headers={InertiaHeaders.ENABLED.value: "true", "Referer": "/form"}, follow_redirects=True
        )
        assert val_resp.status_code == 200
        assert val_resp.json()["props"]["errors"] == {"root.email": "Invalid email"}
        assert "error" in val_resp.json()["flash"]

        unauth_redirect = client.get("/secret", follow_redirects=False)
        assert unauth_redirect.status_code == 307
        assert unauth_redirect.headers["location"] == "/login"
        assert "?" not in unauth_redirect.headers["location"]

        login_resp = client.get("/login", headers={InertiaHeaders.ENABLED.value: "true"})
        assert login_resp.status_code == 200
        assert login_resp.json()["flash"] == {"error": ["Login required"]}


@pytest.mark.parametrize("bad_case", ["tampered", "malformed", "non_ascii_sig", "wrong_secret", "expired"])
def test_redirect_cookie_rejects_and_clears_invalid_or_expired_cookies(
    vite_plugin: VitePlugin, template_config: TemplateConfig, bad_case: str
) -> None:
    """Tampered, malformed, non-ASCII signature, wrong-secret, or expired redirect cookies are ignored and cleared."""
    secret = "good-secret"
    key = hashlib.sha256(_REDIRECT_COOKIE_DOMAIN_PREFIX + secret.encode("utf-8")).digest()
    wrong_key = hashlib.sha256(_REDIRECT_COOKIE_DOMAIN_PREFIX + b"wrong-secret").digest()

    if bad_case == "tampered":
        valid = _encode_redirect_cookie({"ts": int(time.time()), "m": [{"category": "info", "message": "hi"}]}, key)
        body_part, sig_part = valid.split(".")
        bad_value = f"{body_part}.{'A' if sig_part[0] != 'A' else 'B'}{sig_part[1:]}"
    elif bad_case == "malformed":
        bad_value = "not-a-valid-cookie"
    elif bad_case == "non_ascii_sig":
        bad_value = "abc.%C3%A9"
    elif bad_case == "wrong_secret":
        bad_value = _encode_redirect_cookie(
            {"ts": int(time.time()), "m": [{"category": "info", "message": "hi"}]}, wrong_key
        )
    else:
        bad_value = _encode_redirect_cookie(
            {"ts": int(time.time()) - 120, "m": [{"category": "info", "message": "old"}]}, key
        )

    @get("/home", component="Home")
    async def home() -> dict[str, Any]:
        return {"ok": True}

    plugin = InertiaPlugin(config=InertiaConfig(root_template="index.html.j2", redirect_cookie_secret=secret))

    with create_test_client(
        route_handlers=[home], plugins=[plugin, vite_plugin], template_config=template_config
    ) as client:
        headers = {InertiaHeaders.ENABLED.value: "true"}
        if bad_case == "non_ascii_sig":
            headers["Cookie"] = f"{_REDIRECT_COOKIE_NAME}={bad_value}"
        else:
            client.cookies.set(_REDIRECT_COOKIE_NAME, bad_value)
        resp = client.get("/home", headers=headers)
        assert resp.status_code == 200
        assert not resp.json().get("flash")
        assert "Max-Age=0" in resp.headers.get("set-cookie", "")


def test_redirect_cookie_drops_oversized_and_unserializable_shared_props_while_keeping_flash(
    vite_plugin: VitePlugin, template_config: TemplateConfig
) -> None:
    """Oversized or unserializable shared props are dropped with a warning while flash messages survive."""

    @post("/oversized", component="Home")
    async def oversized(request: Request[Any, Any, Any]) -> InertiaRedirect:
        flash(request, "Kept flash", category="success")
        share(request, "huge", "x" * 5000)
        share(request, "bad", object())
        return InertiaRedirect(request, redirect_to="/home")

    @get("/home", component="Home")
    async def home() -> dict[str, Any]:
        return {"ok": True}

    plugin = InertiaPlugin(config=InertiaConfig(root_template="index.html.j2", redirect_cookie_secret="test-secret"))

    with (
        patch.object(inertia_state.logger, "warning") as warning_mock,
        create_test_client(
            route_handlers=[oversized, home], plugins=[plugin, vite_plugin], template_config=template_config
        ) as client,
    ):
        resp = client.post("/oversized", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=True)
        assert resp.status_code == 200
        body = resp.json()
        assert body["flash"] == {"success": ["Kept flash"]}
        assert "huge" not in body["props"]
        assert "bad" not in body["props"]
        warning_mock.assert_called_once()
        assert "dropped shared prop" in warning_mock.call_args.args[0]


def test_redirect_cookie_sets_secure_flag_on_https(vite_plugin: VitePlugin, template_config: TemplateConfig) -> None:
    """The signed redirect cookie sets the Secure attribute on HTTPS requests."""

    @post("/save", component="Home")
    async def save(request: Request[Any, Any, Any]) -> InertiaRedirect:
        flash(request, "Secure", category="info")
        return InertiaRedirect(request, redirect_to="/home")

    @get("/home", component="Home")
    async def home() -> dict[str, Any]:
        return {"ok": True}

    plugin = InertiaPlugin(config=InertiaConfig(root_template="index.html.j2", redirect_cookie_secret="test-secret"))

    with create_test_client(
        route_handlers=[save, home],
        plugins=[plugin, vite_plugin],
        template_config=template_config,
        base_url="https://testserver.local",
    ) as client:
        redirect_resp = client.post("/save", follow_redirects=False)
        assert redirect_resp.status_code == 303
        assert "Secure" in redirect_resp.headers.get("set-cookie", "")
