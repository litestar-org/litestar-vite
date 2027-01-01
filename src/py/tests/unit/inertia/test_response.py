import asyncio
import html
import json
import re
from pathlib import Path
from time import sleep
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import markupsafe
import pytest
from litestar import Request, delete, get, post
from litestar.exceptions import ImproperlyConfiguredException, NotAuthorizedException
from litestar.middleware.session.client_side import CookieBackendConfig
from litestar.middleware.session.server_side import ServerSideSessionConfig
from litestar.params import FromPath, FromQuery
from litestar.plugins.jinja import JinjaTemplateEngine
from litestar.response import Response
from litestar.status_codes import HTTP_200_OK, HTTP_201_CREATED, HTTP_202_ACCEPTED, HTTP_204_NO_CONTENT
from litestar.stores.memory import MemoryStore
from litestar.template.config import TemplateConfig
from litestar.testing import RequestFactory, create_test_client  # pyright: ignore[reportUnknownVariableType]
from litestar.types import HTTPScope
from litestar.utils.scope.state import ScopeState

from litestar_vite.config import InertiaConfig, PathConfig, RuntimeConfig, ViteConfig
from litestar_vite.handler import AppHandler
from litestar_vite.inertia import InertiaHeaders, InertiaPlugin
from litestar_vite.inertia.helpers import (
    DeferredProp,
    MergeProp,
    OnceProp,
    OptionalProp,
    StaticProp,
    clear_history,
    defer,
    error,
    except_,
    extract_deferred_props,
    extract_merge_props,
    flash,
    is_lazy_prop,
    is_merge_prop,
    is_or_contains_lazy_prop,
    lazy,
    lazy_render,
    merge,
    once,
    only,
    optional,
    share,
    should_render,
)
from litestar_vite.inertia.plugin import _resolve_inertia_response_data
from litestar_vite.inertia.response import (
    InertiaBack,
    InertiaExternalRedirect,
    InertiaRedirect,
    InertiaResponse,
    _InertiaSSRResult,
    _parse_inertia_ssr_payload,
    _render_inertia_ssr,
)
from litestar_vite.inertia.types import PageProps
from litestar_vite.plugin import VitePlugin


async def test_share_sync_special_prop_delivered_across_redirect(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """A shared sync prop is materialized once when an in-frame redirect needs it."""
    calls: list[int] = []

    def load_config() -> dict[str, int]:
        calls.append(1)
        return {"a": 1}

    @get("/")
    async def redirect_handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        share(request, "cfg", once("cfg", load_config))
        return InertiaRedirect(request, "/next")

    @get("/next", component="Next")
    async def next_handler() -> dict[str, Any]:
        return {}

    with create_test_client(
        route_handlers=[redirect_handler, next_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=True)

    assert response.status_code == 200
    assert response.json()["props"]["cfg"] == {"a": 1}
    assert calls == [1]


async def test_share_async_special_prop_not_persisted_across_redirect(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """An async shared special prop remains request-local across redirects."""

    async def fetch_slow() -> dict[str, int]:
        return {"a": 1}

    @get("/")
    async def redirect_handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        share(request, "slow", defer("slow", fetch_slow))
        return InertiaRedirect(request, "/next")

    @get("/next", component="Next")
    async def next_handler() -> dict[str, Any]:
        return {}

    with create_test_client(
        route_handlers=[redirect_handler, next_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        redirect_response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        assert redirect_response.status_code == 307
        response = client.get("/next", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=True)

    assert "slow" not in response.json()["props"]


async def test_transient_state_delivered_across_session_backed_redirect(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Supported local state should use the session handoff keys across PRG."""

    @post("/submit")
    async def submit_handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        share(request, "auth", {"user": "Ada"})
        flash(request, "Saved", "success")
        error(request, "email", "Invalid email")
        clear_history(request)
        return InertiaRedirect(request, "/next")

    @get("/next", component="Next")
    async def next_handler() -> dict[str, Any]:
        return {}

    with create_test_client(
        route_handlers=[submit_handler, next_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.post("/submit", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=True)

    page = response.json()
    assert response.status_code == 200
    assert page["props"]["auth"] == {"user": "Ada"}
    assert page["props"]["errors"] == {"email": "Invalid email"}
    assert page["flash"] == {"success": ["Saved"]}
    assert page["clearHistory"] is True


async def test_transient_state_delivered_across_encrypted_cookie_redirect_without_warning(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Encrypted cookie sessions provide store-free PRG persistence."""

    @post("/submit")
    async def submit_handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        share(request, "auth", {"user": "Ada"})
        flash(request, "Saved", "success")
        error(request, "email", "Invalid email")
        clear_history(request)
        return InertiaRedirect(request, "/next")

    @get("/next", component="Next")
    async def next_handler() -> dict[str, Any]:
        return {}

    with (
        patch("litestar_vite.inertia.state.logger.warning") as warning,
        create_test_client(
            route_handlers=[submit_handler, next_handler],
            template_config=template_config,
            plugins=[inertia_plugin, vite_plugin],
            middleware=[CookieBackendConfig(secret=b"x" * 32).middleware],
        ) as client,
    ):
        response = client.post("/submit", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=True)

    page = response.json()
    assert response.status_code == 200
    assert page["props"]["auth"] == {"user": "Ada"}
    assert page["props"]["errors"] == {"email": "Invalid email"}
    assert page["flash"] == {"success": ["Saved"]}
    assert page["clearHistory"] is True
    warning.assert_not_called()


async def test_route_excluded_from_session_discards_redirect_state_with_one_warning(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Route exclusions use actual request capability and diagnose lost state once."""

    @post("/submit")
    async def submit_handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        flash(request, "Saved", "success")
        error(request, "email", "Invalid email")
        return InertiaRedirect(request, "/next")

    @get("/next", component="Next")
    async def next_handler() -> dict[str, Any]:
        return {}

    with (
        patch("litestar_vite.inertia.state.logger.warning") as warning,
        create_test_client(
            route_handlers=[submit_handler, next_handler],
            template_config=template_config,
            plugins=[inertia_plugin, vite_plugin],
            middleware=[ServerSideSessionConfig(exclude=["/submit"]).middleware],
            stores={"sessions": MemoryStore()},
        ) as client,
    ):
        response = client.post("/submit", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=True)

    page = response.json()
    assert response.status_code == 200
    assert page["props"]["errors"] == {}
    assert page["flash"] == {}
    warning.assert_called_once()
    assert "no writable Litestar session" in warning.call_args.args[0]


async def test_sessionless_redirect_without_pending_state_is_quiet(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Redirects only diagnose actual pending-state loss."""

    @get("/")
    async def redirect_handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        return InertiaRedirect(request, "/next")

    @get("/next", component="Next")
    async def next_handler() -> dict[str, Any]:
        return {}

    with (
        patch("litestar_vite.inertia.state.logger.warning") as warning,
        create_test_client(
            route_handlers=[redirect_handler, next_handler],
            template_config=template_config,
            plugins=[inertia_plugin, vite_plugin],
        ) as client,
    ):
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)

    assert response.status_code == 307
    warning.assert_not_called()


async def test_plain_response_does_not_attempt_redirect_persistence() -> None:
    """Plain responses should not probe redirect transport for request-local state."""
    request = MagicMock(spec=Request)
    response = Response({"ok": True})

    with patch("litestar_vite.inertia.state.persist_transient_state_for_redirect") as persist:
        result = await _resolve_inertia_response_data(response, request)

    assert result is response
    persist.assert_not_called()


async def test_component_enabled(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/")
        assert response.text.startswith("<!DOCTYPE html>")


async def test_component_inertia_header_enabled(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        assert data["component"] == "Home"
        assert data["url"] == "/"
        assert "version" in data  # version is a hash, not a fixed value
        # v2.3+ protocol: flash at top-level (always {} when empty for router.flash() support)
        assert data["flash"] == {}
        # Flash should NOT be in props anymore
        assert "flash" not in data["props"]
        assert data["props"]["errors"] == {}
        assert data["props"]["csrf_token"] == ""
        assert data["props"]["thing"] == "value"
        assert "content" not in data["props"]


async def test_component_inertia_partial_except_excludes_plain_route_content(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Partial-except reloads should filter plain dict route props, not only lazy/shared props."""

    @get("/", component="Dashboard")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"stats": {"views": 100}, "posts": [1, 2, 3]}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Dashboard",
                InertiaHeaders.PARTIAL_EXCEPT.value: "stats",
            },
        )

    props = response.json()["props"]
    assert props["posts"] == [1, 2, 3]
    assert "stats" not in props


async def test_response_skips_merge_unwrap_when_no_merge_props(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": {"nested": "value"}}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        with patch("litestar_vite.inertia.response.unwrap_merge_props", side_effect=AssertionError("unused")):
            response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})

    assert response.json()["props"]["thing"] == {"nested": "value"}


async def test_component_inertia_flash_header_enabled(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        flash(request, "a flash message", "info")
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        assert data["component"] == "Home"
        assert data["url"] == "/"
        assert "version" in data  # version is a hash, not a fixed value
        # v2.3+ protocol: flash is now top-level, NOT in props
        assert data["flash"] == {"info": ["a flash message"]}
        assert "flash" not in data["props"]
        assert data["props"]["errors"] == {}
        assert data["props"]["csrf_token"] == ""
        assert data["props"]["thing"] == "value"
        assert "content" not in data["props"]


async def test_component_inertia_shared_flash_header_enabled(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        flash(request, "a flash message", "info")
        share(request, "auth", {"user": "nobody"})
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        assert data["component"] == "Home"
        assert data["url"] == "/"
        assert "version" in data  # version is a hash, not a fixed value
        assert data["props"]["auth"] == {"user": "nobody"}
        # v2.3+ protocol: flash is now top-level, NOT in props
        assert data["flash"] == {"info": ["a flash message"]}
        assert "flash" not in data["props"]
        assert data["props"]["errors"] == {}
        assert data["props"]["csrf_token"] == ""
        assert data["props"]["thing"] == "value"
        assert "content" not in data["props"]


async def test_component_inertia_multiple_flash_categories(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that multiple flash categories work correctly with v2.3+ protocol."""

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        flash(request, "Success message", "success")
        flash(request, "Error message", "error")
        flash(request, "Another error", "error")
        flash(request, "Warning message", "warning")
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # v2.3+ protocol: flash is at top level with multiple categories
        assert data["flash"] == {
            "success": ["Success message"],
            "error": ["Error message", "Another error"],
            "warning": ["Warning message"],
        }
        # Flash should NOT be in props
        assert "flash" not in data["props"]


async def test_default_route_response_no_component(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/")
        assert response.content == b'{"thing":"value"}'


async def test_component_inertia_version_mismatch_returns_409(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that version mismatch returns 409 with X-Inertia-Location header per protocol."""

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/", headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.VERSION.value: "wrong"}
        )
        # Per Inertia protocol: version mismatch returns 409 with X-Inertia-Location
        assert response.status_code == 409
        assert InertiaHeaders.LOCATION.value in response.headers
        assert response.headers[InertiaHeaders.LOCATION.value] == "http://testserver.local/"


async def test_unauthenticated_redirect(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        raise NotAuthorizedException(detail="User not authenticated")

    @get("/login", component="Login")
    async def login_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    inertia_plugin.config.redirect_unauthorized_to = "/login"

    with create_test_client(
        route_handlers=[handler, login_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == 200
        assert response.url.path == "/login"


async def test_unauthenticated_redirect_with_query_param_fallback(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that sessionless unauthorized redirects retain the query fallback.

    The fallback is selected before local flash state is staged.
    """

    @get("/protected", component="Protected")
    async def protected_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        raise NotAuthorizedException(detail="Authentication required")

    @get("/login", component="Login")
    async def login_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"page": "login"}

    inertia_plugin.config.redirect_unauthorized_to = "/login"

    with (
        patch("litestar_vite.inertia.state.logger.warning") as warning,
        create_test_client(
            route_handlers=[protected_handler, login_handler],
            template_config=template_config,
            plugins=[inertia_plugin, vite_plugin],
        ) as client,
    ):
        response = client.get("/protected", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)

    assert response.status_code == 307 or response.status_code == 302
    location = response.headers.get("location", "")
    assert "/login" in location
    assert "error=" in location
    assert "Authentication%20required" in location or "Authentication+required" in location
    warning.assert_not_called()


async def test_unauthenticated_redirect_no_query_param_when_flash_succeeds(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that unauthorized redirect does NOT include query param when flash succeeds.

    When session is available and flash() succeeds, the error message should be
    in the flash, not the query string.
    """

    @get("/protected", component="Protected")
    async def protected_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        raise NotAuthorizedException(detail="Authentication required")

    @get("/login", component="Login")
    async def login_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"page": "login"}

    inertia_plugin.config.redirect_unauthorized_to = "/login"

    with create_test_client(
        route_handlers=[protected_handler, login_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/protected", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        # Should redirect without query param (flash succeeded)
        assert response.status_code == 307 or response.status_code == 302
        location = response.headers.get("location", "")
        assert location == "/login"  # No query params
        assert "error=" not in location


async def test_unauthenticated_redirect_query_param_with_special_chars(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that error messages with special characters are properly URL-encoded."""

    @get("/protected", component="Protected")
    async def protected_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        raise NotAuthorizedException(detail="Access denied: user 'test@example.com' not authorized!")

    @get("/login", component="Login")
    async def login_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"page": "login"}

    inertia_plugin.config.redirect_unauthorized_to = "/login"

    with create_test_client(
        route_handlers=[protected_handler, login_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
    ) as client:
        response = client.get("/protected", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)

    location = response.headers.get("location", "")
    assert "error=" in location
    assert "@" not in location.split("error=")[1] if "error=" in location else True


async def test_unauthenticated_redirect_preserves_existing_query_params(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that error query param is appended to existing query params."""

    @get("/protected", component="Protected")
    async def protected_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        raise NotAuthorizedException(detail="Auth required")

    @get("/login", component="Login")
    async def login_handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"page": "login"}

    # Redirect URL has existing query params
    inertia_plugin.config.redirect_unauthorized_to = "/login?redirect=/dashboard"

    with create_test_client(
        route_handlers=[protected_handler, login_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
    ) as client:
        response = client.get("/protected", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)

    location = response.headers.get("location", "")
    assert "redirect=" in location
    assert "error=" in location
    assert "?" in location
    assert "&" in location


async def test_404_redirect(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    inertia_plugin.config.redirect_404 = "/"

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/not-found", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == 200
        assert response.url.path == "/"


async def test_inertia_external_redirect(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/external", component="External")
    async def handler(request: Request[Any, Any, Any]) -> InertiaExternalRedirect:
        return InertiaExternalRedirect(request, "/external")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/external", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        assert response.status_code == 409
        assert response.headers.get("X-Inertia-Location") == "/external"


async def test_inertia_back(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/back", headers={InertiaHeaders.ENABLED.value: "true", "Referer": "/previous"}, follow_redirects=False
        )
        assert response.status_code == 307
        assert response.headers.get("location") == "/previous"


async def test_props_flattened_and_preserve_explicit_content(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "overlap", "shared")
        return {"overlap": "route", "content": {"keep": True}, "books": [1, 2]}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        props = response.json()["props"]
        # route content overrides shared props for overlapping keys
        assert props["overlap"] == "route"
        # explicit content key is preserved alongside flattened keys
        assert props["content"] == {"keep": True}
        # other content entries are lifted to top level
        assert props["books"] == [1, 2]


async def test_non_mapping_content_remains_nested(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> list[int]:
        return [1, 2, 3]

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        props = response.json()["props"]
        assert props["content"] == [1, 2, 3]
        assert "0" not in props  # ensure list not spread


def test_deferred_prop_render_sync_callback() -> None:
    """Sync callbacks resolve inline on direct render()."""

    def simulated_expensive_sync_function() -> str:
        sleep(0.01)
        return "callable_result"

    test_prop_1 = lazy("test_prop_1", simulated_expensive_sync_function)
    assert test_prop_1.render() == "callable_result"


async def test_deferred_prop_render_async_callback_raises_without_resolve() -> None:
    """Calling render() directly on an unresolved async DeferredProp raises a
    clear error — async callbacks must be pre-resolved on the request loop by
    InertiaResponse before render() runs."""

    async def simulated_expensive_async_function() -> str:
        return "async_result"

    test_prop = lazy("test_prop", simulated_expensive_async_function)
    with pytest.raises(RuntimeError, match="Async prop callback is unresolved"):
        test_prop.render()


async def test_deferred_prop_render_after_resolve_async() -> None:
    """``await resolve_async()`` populates the prop's cache so subsequent
    sync ``render()`` returns the awaited value."""

    async def async_callable_func() -> str:
        return "async_result"

    prop = DeferredProp[str, str](key="async_callable", value=async_callable_func)
    await prop.resolve_async()
    assert prop.render() == "async_result"


async def test_static_prop_render() -> None:
    # Test rendering a static value
    prop_static_1 = StaticProp(key="static", value="static_value")
    assert prop_static_1.render() == "static_value"

    prop_static_2 = StaticProp(key="static", value=1)
    assert prop_static_2.render() == 1

    class RenderableObject:
        def __str__(self) -> str:
            return "test_class_result"

    prop_static_3 = StaticProp(key="static", value=RenderableObject())
    assert isinstance(prop_static_3.render(), RenderableObject)

    prop_static_4 = lazy("static", None)
    assert prop_static_4.render() is None

    vals: list[int] = []
    prop_static_5 = StaticProp(key="static", value=vals)
    assert prop_static_5.render() == []

    vals2: dict[str, int] = {}
    prop_static_6 = StaticProp(key="static", value=vals2)
    assert prop_static_6.render() == {}

    vals3: tuple[int] = (1,)
    prop_static_7 = StaticProp(key="static", value=vals3)
    assert prop_static_7.render() == (1,)


async def test_is_deferred_prop() -> None:
    async def simulated_expensive_async_function() -> str:
        await asyncio.sleep(0.5)
        return "async_result"

    assert is_lazy_prop(DeferredProp(key="test", value=simulated_expensive_async_function)) is True
    assert is_lazy_prop(StaticProp(key="static", value="static_value")) is True

    assert is_lazy_prop("string") is False
    assert is_lazy_prop(123) is False
    assert is_lazy_prop(None) is False


async def test_should_render() -> None:
    prop = lazy("test", "value")
    assert should_render(prop) is False
    assert should_render(prop, partial_data={"test"}) is True
    assert should_render(prop, partial_data={"other"}) is False
    assert should_render("string") is True


async def test_is_or_contains_lazy_prop() -> None:
    assert is_or_contains_lazy_prop(lazy("test", "value")) is True
    assert is_or_contains_lazy_prop({"key": lazy("key", "value")}) is True
    assert is_or_contains_lazy_prop(["string", lazy("string", "value")]) is True
    assert is_or_contains_lazy_prop("string") is False
    assert is_or_contains_lazy_prop({"key": "value"}) is False


async def test_filter_deferred_props() -> None:
    data: dict[str, Any] = {
        "static": "value",
        "deferred": lazy("deferred", "deferred_value"),
        "nested": {"nested_deferred": lazy("nested_deferred", "nested_deferred_value")},
        "list": [lazy("list_deferred", "list_deferred_value")],
    }

    # No partial data, all deferred props should not be rendered
    standard_response = lazy_render(data)
    assert standard_response == {"static": "value", "nested": {}, "list": []}

    # Partial data, only specified deferred props should be rendered
    partial_response_deferred = lazy_render(data, partial_data={"deferred"})
    assert partial_response_deferred == {"deferred": "deferred_value"}

    partial_response_list = lazy_render(data, partial_data={"list", "list_deferred"})
    assert partial_response_list == {"list": ["list_deferred_value"]}

    partial_response_multiple = lazy_render(data, partial_data={"nested", "nested_deferred", "list", "list_deferred"})
    assert partial_response_multiple == {
        "nested": {"nested_deferred": "nested_deferred_value"},
        "list": ["list_deferred_value"],
    }

    partial_response_nested_deferred = lazy_render(data, partial_data={"nested", "nested_deferred"})
    assert partial_response_nested_deferred == {"nested": {"nested_deferred": "nested_deferred_value"}}


async def test_lazy_helper() -> None:
    prop = lazy("test", "value")
    assert isinstance(prop, StaticProp)
    assert prop.key == "test"
    assert prop.render() == "value"

    def test_func() -> str:
        return "value"

    prop2 = lazy("test", test_func)
    assert isinstance(prop2, DeferredProp)
    assert prop2.key == "test"
    assert prop2.render() == "value"


async def test_component_inertia_deferred_props(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    async def simulated_expensive_async_function() -> str:
        await asyncio.sleep(0.5)
        return "async_result"

    def simulated_expensive_sync_function() -> str:
        return "sync_result"

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {
            "static": "value",
            "deferred": lazy("deferred", "deferred_value"),
            "optional": lazy("optional", simulated_expensive_async_function),
            "sync": lazy("sync", simulated_expensive_sync_function),
            "list_deferred": lazy("list_deferred", ["list_deferred_value"]),
        }

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # No partial data, all deferred props should be rendered
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.json()["props"]["static"] == "value"
        assert "content" not in response.json()["props"]

        # Partial data, only specified deferred props should be rendered
        response_partial = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "deferred,list_deferred",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        props = response_partial.json()["props"]
        assert props["deferred"] == "deferred_value"
        assert props["list_deferred"] == ["list_deferred_value"]
        assert "static" not in props

        assert "content" not in response_partial.json()["props"]
        # Partial data, only specified deferred props should be rendered
        response_partial2 = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "deferred,list_deferred",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        props2 = response_partial2.json()["props"]
        assert props2["deferred"] == "deferred_value"
        assert props2["list_deferred"] == ["list_deferred_value"]
        assert "static" not in props2
        assert "content" not in props2

        response_partial3 = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "deferred,optional,list_deferred,sync",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        props3 = response_partial3.json()["props"]
        assert props3["deferred"] == "deferred_value"
        assert props3["optional"] == "async_result"
        assert props3["list_deferred"] == ["list_deferred_value"]
        assert props3["sync"] == "sync_result"
        assert "static" not in props3
        assert "content" not in response_partial3.json()["props"]


# =====================================================
# Inertia.js v2 Protocol Tests
# =====================================================


async def test_defer_helper_with_groups() -> None:
    """Test defer() helper creates DeferredProp with group support."""

    def get_teams() -> list[str]:
        return ["team1", "team2"]

    def get_projects() -> list[str]:
        return ["project1", "project2"]

    # Default group
    prop1 = defer("permissions", lambda: ["read", "write"])
    assert isinstance(prop1, DeferredProp)
    assert prop1.key == "permissions"
    assert prop1.group == "default"
    assert prop1.render() == ["read", "write"]

    # Custom group
    prop2 = defer("teams", get_teams, group="attributes")
    assert prop2.key == "teams"
    assert prop2.group == "attributes"
    assert prop2.render() == ["team1", "team2"]

    prop3 = defer("projects", get_projects, group="attributes")
    assert prop3.key == "projects"
    assert prop3.group == "attributes"
    assert prop3.render() == ["project1", "project2"]


async def test_extract_deferred_props() -> None:
    """Test extract_deferred_props extracts group metadata."""
    props: dict[str, Any] = {
        "users": ["user1", "user2"],  # regular prop
        "teams": defer("teams", lambda: [], group="attributes"),
        "projects": defer("projects", lambda: [], group="attributes"),
        "permissions": defer("permissions", lambda: []),  # default group
    }

    groups = extract_deferred_props(props)
    assert "default" in groups
    assert "attributes" in groups
    assert groups["default"] == ["permissions"]
    assert sorted(groups["attributes"]) == ["projects", "teams"]


async def test_extract_deferred_props_uses_nested_dot_paths() -> None:
    """Test nested deferred props emit v3 dot-path metadata."""
    props: dict[str, Any] = {
        "profile": {
            "permissions": defer("permissions", lambda: ["read"]),
            "teams": defer("teams", lambda: [], group="attributes"),
        },
        "settings": defer("settings", lambda: {}).once(),
    }

    groups = extract_deferred_props(props)

    assert groups == {"default": ["profile.permissions"], "attributes": ["profile.teams"]}


async def test_merge_helper() -> None:
    """Test merge() helper creates MergeProp with strategies."""
    # Default append strategy
    prop1 = merge("posts", [{"id": 1}])
    assert isinstance(prop1, MergeProp)
    assert prop1.key == "posts"
    assert prop1.value == [{"id": 1}]
    assert prop1.strategy == "append"
    assert prop1.match_on is None

    # Prepend strategy
    prop2 = merge("messages", ["msg1"], strategy="prepend")
    assert prop2.strategy == "prepend"

    # Deep merge strategy
    prop3 = merge("user_data", {"name": "test"}, strategy="deep")
    assert prop3.strategy == "deep"

    # With match_on (string)
    prop4 = merge("items", [{"id": 1}], match_on="id")
    assert prop4.match_on == ["id"]

    # With match_on (list)
    prop5 = merge("items", [{"id": 1, "type": "x"}], match_on=["id", "type"])
    assert prop5.match_on == ["id", "type"]


async def test_is_merge_prop() -> None:
    """Test is_merge_prop type guard."""
    assert is_merge_prop(merge("test", [])) is True
    assert is_merge_prop(MergeProp("test", [])) is True
    assert is_merge_prop("string") is False
    assert is_merge_prop([]) is False
    assert is_merge_prop(lazy("test", "value")) is False


async def test_extract_merge_props() -> None:
    """Test extract_merge_props extracts strategy metadata."""
    props: dict[str, Any] = {
        "users": ["user1"],  # regular prop
        "posts": merge("posts", [{"id": 1}]),  # append
        "messages": merge("messages", [], strategy="prepend"),
        "config": merge("config", {}, strategy="deep"),
        "items": merge("items", [], match_on="id"),
    }

    merge_list, prepend_list, deep_list, match_on = extract_merge_props(props)

    assert sorted(merge_list) == ["items", "posts"]
    assert prepend_list == ["messages"]
    assert deep_list == ["config"]
    assert match_on == ["items.id"]


async def test_extract_merge_props_uses_nested_dot_paths() -> None:
    """Test nested merge props emit v3 dot-path metadata."""
    props: dict[str, Any] = {
        "feed": {
            "posts": merge("posts", [{"id": 1}], match_on="id"),
            "messages": merge("messages", [], strategy="prepend"),
            "config": merge("config", {}, strategy="deep", match_on=["id", "type"]),
        }
    }

    merge_list, prepend_list, deep_list, match_on = extract_merge_props(props)

    assert merge_list == ["feed.posts"]
    assert prepend_list == ["feed.messages"]
    assert deep_list == ["feed.config"]
    assert match_on == ["feed.posts.id", "feed.config.id", "feed.config.type"]


async def test_should_render_with_partial_except() -> None:
    """Test should_render with v2 partial_except parameter."""
    prop = lazy("test", "value")

    # No filtering - lazy props not rendered
    assert should_render(prop) is False

    # partial_data - include if in set
    assert should_render(prop, partial_data={"test"}) is True
    assert should_render(prop, partial_data={"other"}) is False

    # partial_except - exclude if in set (v2)
    assert should_render(prop, partial_except={"test"}) is False
    assert should_render(prop, partial_except={"other"}) is True

    # partial_except takes precedence
    assert should_render(prop, partial_data={"test"}, partial_except={"test"}) is False

    # Regular values always render
    assert should_render("regular") is True


async def test_lazy_render_with_partial_except() -> None:
    """Test lazy_render with v2 partial_except parameter."""
    data = {"static": "value", "deferred1": lazy("deferred1", "val1"), "deferred2": lazy("deferred2", "val2")}

    # partial_except - render all except specified
    result = lazy_render(data, partial_except={"deferred1"})
    assert result == {"static": "value", "deferred2": "val2"}

    # Multiple exclusions
    result2 = lazy_render(data, partial_except={"deferred1", "deferred2"})
    assert result2 == {"static": "value"}


# =====================================================
# X-Inertia-Version Header Tests
# =====================================================


async def test_inertia_response_includes_version_header_json(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that X-Inertia-Version header is included in JSON responses."""

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        # X-Inertia-Version header must be present per protocol
        assert "X-Inertia-Version" in response.headers
        # Version should match the asset version
        assert response.headers["X-Inertia-Version"] == response.json()["version"]


async def test_inertia_response_uses_x_inertia_vary_header(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that Inertia responses vary on the Inertia header."""

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        json_response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        html_response = client.get("/")

        assert json_response.headers["Vary"] == "X-Inertia"
        assert html_response.headers["Vary"] == "X-Inertia"


async def test_html_bootstrap_response_uses_text_html_content_type(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """The HTML bootstrap branch must send ``Content-Type: text/html``.

    Regression for the 0.23.x bug: ``create_response_handler`` (used after the
    handler-wrapping change in #249) forwards the route's declared
    ``media_type`` — ``MediaType.JSON`` for ``@get`` by default — into
    ``InertiaResponse.to_asgi_response``. The bootstrap branch renders HTML
    unconditionally and must ignore that leaked default.
    """

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html"), (
            f"expected text/html bootstrap, got {response.headers['content-type']!r}"
        )
        assert response.text.startswith("<!DOCTYPE html>")


async def test_html_bootstrap_response_uses_text_html_content_type_for_custom_template_suffix(
    tmp_path: Path, inertia_plugin: InertiaPlugin, vite_plugin: VitePlugin
) -> None:
    (tmp_path / "app.jinja2").write_text(
        '<!DOCTYPE html><html><body><div id="app" data-page="{{ inertia | escape }}"></div></body></html>'
    )

    @get("/", component="Home")
    async def handler() -> Any:
        from litestar_vite.inertia.response import InertiaResponse

        return InertiaResponse(content={"thing": "value"}, template_name="app.jinja2")

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=TemplateConfig(engine=JinjaTemplateEngine(directory=tmp_path)),
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html"), (
            f"expected text/html bootstrap, got {response.headers['content-type']!r}"
        )
        assert response.text.startswith("<!DOCTYPE html>")


async def test_inertia_partial_response_uses_application_json_content_type(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """The Inertia partial branch (X-Inertia: true) must remain JSON."""

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"thing": "value"}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.json()["component"] == "Home"


async def test_explicit_response_media_type_is_respected_in_bootstrap(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """An explicit ``media_type`` set on the ``InertiaResponse`` object wins.

    The bootstrap branch ignores the route's ``media_type`` kwarg, but a value
    set directly on the response object must still flow through
    ``_determine_media_type``.
    """
    from litestar_vite.inertia.response import InertiaResponse

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, Any]]:
        return InertiaResponse(content={"thing": "value"}, media_type="application/xhtml+xml")

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/xhtml+xml")


async def test_auto_wrapped_post_preserves_default_created_status(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @post("/create")
    async def handler() -> dict[str, bool]:
        return {"ok": True}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.post("/create")
        assert response.status_code == HTTP_201_CREATED
        assert response.json() == {"ok": True}


async def test_auto_wrapped_delete_preserves_default_no_content_status(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @delete("/thing/{item_id:int}")
    async def handler(item_id: FromPath[int]) -> None:
        assert item_id == 1

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.delete("/thing/1")
        assert response.status_code == HTTP_204_NO_CONTENT
        assert response.content == b""


async def test_user_constructed_inertia_response_status_is_honored(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @post("/submit", component="Submit")
    async def handler() -> InertiaResponse[dict[str, str]]:
        return InertiaResponse({"message": "accepted"}, status_code=HTTP_202_ACCEPTED)

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.post("/submit", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == HTTP_202_ACCEPTED
        assert response.json()["props"]["message"] == "accepted"


async def test_auto_wrapped_inertia_get_still_uses_default_ok_status(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler() -> dict[str, str]:
        return {"message": "ok"}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == HTTP_200_OK
        assert response.json()["props"]["message"] == "ok"


async def test_prop_filter_only_limits_route_props(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/u", component="U")
    async def handler() -> InertiaResponse[dict[str, list[int]]]:
        return InertiaResponse({"users": [1], "teams": [2], "stats": [3]}, prop_filter=only("users"))

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/u", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()

    assert response.status_code == HTTP_200_OK
    assert data["props"]["users"] == [1]
    assert "teams" not in data["props"]
    assert "stats" not in data["props"]
    assert "errors" in data["props"]
    assert "csrf_token" in data["props"]
    assert data["flash"] == {}


async def test_prop_filter_except_excludes_route_props(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/u", component="U")
    async def handler() -> InertiaResponse[dict[str, list[int]]]:
        return InertiaResponse({"users": [1], "teams": [2], "stats": [3]}, prop_filter=except_("stats"))

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/u", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()

    assert response.status_code == HTTP_200_OK
    assert data["props"]["users"] == [1]
    assert data["props"]["teams"] == [2]
    assert "stats" not in data["props"]


async def test_only_and_except_applied_sequentially(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    @get("/", component="Home")
    async def handler() -> dict[str, int]:
        return {"a": 1, "b": 2, "c": 3}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "a,b",
                InertiaHeaders.PARTIAL_EXCEPT.value: "b",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        props = response.json()["props"]

    assert props["a"] == 1
    assert "b" not in props
    assert "c" not in props


async def test_hybrid_ssr_replaces_shell_root_and_injects_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that hybrid SSR replaces the root element instead of nesting it."""
    from litestar_vite.config import InertiaConfig, InertiaSSRConfig, PathConfig, RuntimeConfig, SPAConfig, ViteConfig

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text(
        '<!DOCTYPE html><html><head><title>Shell</title></head><body><div id="app"></div></body></html>'
    )

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    inertia_config = InertiaConfig(root_template="index.html", ssr=InertiaSSRConfig())
    inertia_plugin = InertiaPlugin(config=inertia_config)
    vite_plugin = VitePlugin(
        config=ViteConfig(
            mode="hybrid",
            paths=PathConfig(resource_dir=resource_dir),
            runtime=RuntimeConfig(dev_mode=False),
            spa=SPAConfig(app_selector="#app"),
            inertia=inertia_config,
        )
    )

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"message": "Hello"}

    with patch(
        "litestar_vite.inertia.response._render_inertia_ssr",
        new_callable=AsyncMock,
        return_value=_InertiaSSRResult(
            head=["<title>SSR</title>"],
            body='<div id="app" data-page=\'{"component":"Home"}\'><span>SSR body</span></div>',
        ),
    ):
        with create_test_client(
            route_handlers=[handler],
            plugins=[inertia_plugin, vite_plugin],
            middleware=[ServerSideSessionConfig().middleware],
            stores={"sessions": MemoryStore()},
        ) as client:
            response = client.get("/")

    assert response.status_code == 200
    assert "<title>SSR</title>" in response.text
    assert "<span>SSR body</span>" in response.text
    assert response.text.count('id="app"') == 1
    assert '<div id="app"><div id="app"' not in response.text


async def test_hybrid_ssr_script_element_replaces_shell_without_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that script-element SSR replaces the shell without duplicate bootstrap tags."""
    from litestar_vite.config import InertiaConfig, InertiaSSRConfig, PathConfig, RuntimeConfig, SPAConfig, ViteConfig
    from litestar_vite.inertia.plugin import InertiaPlugin

    resource_dir = tmp_path / "resources"
    resource_dir.mkdir()
    (resource_dir / "index.html").write_text(
        '<!DOCTYPE html><html><head><title>Shell</title></head><body><div id="app"></div></body></html>'
    )

    monkeypatch.delenv("VITE_DEV_MODE", raising=False)
    monkeypatch.delenv("VITE_HOT_RELOAD", raising=False)

    inertia_config = InertiaConfig(root_template="index.html", ssr=InertiaSSRConfig(), use_script_element=True)
    inertia_plugin = InertiaPlugin(config=inertia_config)
    vite_plugin = VitePlugin(
        config=ViteConfig(
            mode="hybrid",
            paths=PathConfig(resource_dir=resource_dir),
            runtime=RuntimeConfig(dev_mode=False),
            spa=SPAConfig(app_selector="#app"),
            inertia=inertia_config,
        )
    )

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"message": "Hello"}

    with patch(
        "litestar_vite.inertia.response._render_inertia_ssr",
        new_callable=AsyncMock,
        return_value=_InertiaSSRResult(
            head=[],
            body=(
                '<script data-page="app" type="application/json">{"component":"Home","props":{}}</script>'
                '<div id="app"><span>SSR body</span></div>'
            ),
        ),
    ):
        with create_test_client(
            route_handlers=[handler],
            plugins=[inertia_plugin, vite_plugin],
            middleware=[ServerSideSessionConfig().middleware],
            stores={"sessions": MemoryStore()},
        ) as client:
            response = client.get("/")

    assert response.status_code == 200
    assert response.text.count('data-page="app"') == 1
    assert response.text.count('id="app"') == 1
    assert "<span>SSR body</span>" in response.text


async def test_inertia_response_includes_version_header_html(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that X-Inertia-Version header is included in HTML responses."""

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Request without X-Inertia header (initial page load)
        response = client.get("/")
        # X-Inertia-Version header should be present for HTML responses too
        assert "X-Inertia-Version" in response.headers
        # Should be a valid version string
        assert len(response.headers["X-Inertia-Version"]) > 0


# =====================================================
# History Encryption Tests (v2)
# =====================================================


async def test_encrypt_history_response_parameter(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that encrypt_history parameter sets encryptHistory in page props."""
    from litestar_vite.inertia.response import InertiaResponse

    @get("/secure", component="Secure")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, str]]:
        return InertiaResponse({"secret": "data"}, encrypt_history=True)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/secure", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # encryptHistory should be true (camelCase in JSON)
        assert data["encryptHistory"] is True


async def test_encrypt_history_defaults_to_false(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that encrypt_history defaults to false when not set."""

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # encryptHistory is an optional v3 key and should be omitted when false
        assert "encryptHistory" not in data


async def test_encrypt_history_config_default(
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaConfig.encrypt_history sets the default."""
    from litestar_vite.config import InertiaConfig
    from litestar_vite.inertia.plugin import InertiaPlugin

    # Create plugin with encrypt_history enabled globally
    inertia_config = InertiaConfig(root_template="index.html.j2", encrypt_history=True)
    inertia_plugin_encrypted = InertiaPlugin(config=inertia_config)

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin_encrypted, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Should inherit from config
        assert data["encryptHistory"] is True


async def test_encrypt_history_response_overrides_config(
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that response-level encrypt_history overrides config default."""
    from litestar_vite.config import InertiaConfig
    from litestar_vite.inertia.plugin import InertiaPlugin
    from litestar_vite.inertia.response import InertiaResponse

    # Create plugin with encrypt_history enabled globally
    inertia_config = InertiaConfig(root_template="index.html.j2", encrypt_history=True)
    inertia_plugin_encrypted = InertiaPlugin(config=inertia_config)

    @get("/public", component="Public")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, str]]:
        # Explicitly disable for this response
        return InertiaResponse({"data": "value"}, encrypt_history=False)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin_encrypted, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/public", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Response parameter should override config and omit the false optional v3 key
        assert "encryptHistory" not in data


async def test_clear_history_parameter(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that clear_history parameter sets clearHistory in page props."""
    from litestar_vite.inertia.response import InertiaResponse

    @get("/logout", component="Logout")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, str]]:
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
        # clearHistory should be true (camelCase in JSON)
        assert data["clearHistory"] is True


async def test_clear_history_defaults_to_false(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that clear_history defaults to false."""

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # clearHistory is an optional v3 key and should be omitted when false
        assert "clearHistory" not in data


async def test_nested_special_props_emit_v3_dot_path_metadata(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test nested deferred, once, and merge props serialize with v3 dot paths."""

    @get("/profile", component="Profile")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {
            "profile": {
                "name": "Ada",
                "permissions": defer("permissions", lambda: ["read"]),
                "settings": once("settings", {"theme": "dark"}),
                "posts": merge("posts", [{"id": 1, "title": "Hello"}], match_on="id"),
            }
        }

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/profile", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()

        assert "encryptHistory" not in data
        assert "clearHistory" not in data
        assert data["deferredProps"] == {"default": ["profile.permissions"]}
        assert data["onceProps"] == {"settings": {"prop": "profile.settings"}}
        assert data["mergeProps"] == ["profile.posts"]
        assert data["matchPropsOn"] == ["profile.posts.id"]
        assert data["props"]["profile"] == {
            "name": "Ada",
            "settings": {"theme": "dark"},
            "posts": [{"id": 1, "title": "Hello"}],
        }


async def test_nested_optional_prop_renders_for_dot_path_partial_reload(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test nested optional props render when requested by v3 dot path."""

    @get("/profile", component="Profile")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {
            "profile": {"name": "Ada", "permissions": optional("permissions", lambda: ["read"])},
            "summary": "visible",
        }

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/profile",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Profile",
                InertiaHeaders.PARTIAL_DATA.value: "profile.permissions",
            },
        )
        data = response.json()

        assert data["props"]["profile"] == {"permissions": ["read"]}
        assert "summary" not in data["props"]


async def test_nested_optional_prop_renders_for_legacy_local_key_partial_reload(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test nested optional props still render when requested by legacy local key."""

    @get("/profile", component="Profile")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"profile": {"permissions": optional("permissions", lambda: ["read"])}}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/profile",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Profile",
                InertiaHeaders.PARTIAL_DATA.value: "permissions",
            },
        )
        data = response.json()

        assert data["props"]["profile"] == {"permissions": ["read"]}


async def test_nested_once_metadata_survives_except_once_header(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test nested once metadata stays available when the cached prop is omitted."""

    @get("/profile", component="Profile")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"profile": {"settings": once("settings", {"theme": "dark"})}}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/profile",
            headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.EXCEPT_ONCE_PROPS.value: "settings"},
        )
        data = response.json()

        assert data["props"]["profile"] == {}
        assert data["onceProps"] == {"settings": {"prop": "profile.settings"}}


# =====================================================
# Scroll Props Tests (v2)
# =====================================================


async def test_scroll_props_emitted_as_record_keyed_by_data_prop(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that infinite scroll props are keyed by the paginated data prop."""
    from dataclasses import dataclass

    @dataclass
    class MockPagination:
        items: list[str]
        limit: int
        offset: int
        total: int

    @get("/posts", component="Posts", key="posts", infinite_scroll=True)
    async def handler(request: Request[Any, Any, Any]) -> MockPagination:
        return MockPagination(items=["post1", "post2"], limit=10, offset=10, total=50)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/posts", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()

    assert data["scrollProps"] == {"posts": {"pageName": "page", "currentPage": 2, "previousPage": 1, "nextPage": 3}}


async def test_scroll_props_parameter(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that scroll_props parameter sets scroll config in page props."""
    from litestar_vite.inertia.helpers import scroll_props
    from litestar_vite.inertia.response import InertiaResponse

    @get("/posts", component="Posts", key="posts")
    async def handler(request: Request[Any, Any, Any], page: FromQuery[int] = 1) -> InertiaResponse[dict[str, Any]]:
        posts = [{"id": i, "title": f"Post {i}"} for i in range((page - 1) * 10, page * 10)]
        return InertiaResponse(
            {"posts": posts},
            scroll_props=scroll_props(
                current_page=page,
                previous_page=page - 1 if page > 1 else None,
                next_page=page + 1 if page < 5 else None,
            ),
        )

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/posts?page=2", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # scrollProps should be present with correct data (camelCase)
        assert "scrollProps" in data
        scroll_config = data["scrollProps"]["posts"]
        assert scroll_config["pageName"] == "page"
        assert scroll_config["currentPage"] == 2
        assert scroll_config["previousPage"] == 1
        assert scroll_config["nextPage"] == 3


async def test_scroll_props_parameter_uses_route_content_key_without_route_opt(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Explicit scroll props should be keyed by the data prop the client reads."""
    from litestar_vite.inertia.helpers import scroll_props
    from litestar_vite.inertia.response import InertiaResponse

    @get("/feed", component="Feed")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, list[str]]]:
        return InertiaResponse(
            {"posts": ["post1", "post2"]}, scroll_props=scroll_props(current_page=2, previous_page=1, next_page=3)
        )

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/feed", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()

    assert data["props"]["posts"] == ["post1", "post2"]
    assert "items" not in data["scrollProps"]
    assert data["scrollProps"]["posts"] == {"pageName": "page", "currentPage": 2, "previousPage": 1, "nextPage": 3}


async def test_scroll_props_first_page(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test scroll_props on first page (no previous)."""
    from litestar_vite.inertia.helpers import scroll_props
    from litestar_vite.inertia.response import InertiaResponse

    @get("/items", component="Items")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, list[int]]]:
        return InertiaResponse(
            {"items": [1, 2, 3]}, scroll_props=scroll_props(current_page=1, previous_page=None, next_page=2)
        )

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/items", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        scroll_config = data["scrollProps"]["items"]
        assert scroll_config["currentPage"] == 1
        # previousPage should not be in JSON when None (Inertia protocol)
        assert "previousPage" not in scroll_config
        assert scroll_config["nextPage"] == 2


async def test_scroll_props_last_page(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test scroll_props on last page (no next)."""
    from litestar_vite.inertia.helpers import scroll_props
    from litestar_vite.inertia.response import InertiaResponse

    @get("/items", component="Items")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, list[int]]]:
        return InertiaResponse(
            {"items": [91, 92, 93]}, scroll_props=scroll_props(current_page=10, previous_page=9, next_page=None)
        )

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/items", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        scroll_config = data["scrollProps"]["items"]
        assert scroll_config["currentPage"] == 10
        assert scroll_config["previousPage"] == 9
        # nextPage should not be in JSON when None
        assert "nextPage" not in scroll_config


# =====================================================
# Exception Handler Tests (GitHub #122)
# =====================================================


async def test_http_exception_preserves_status_code_for_non_inertia_requests(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that HTTPExceptions preserve their status code for non-Inertia requests.

    GitHub #122: The exception handler was converting HTTPExceptions (like
    NotAuthorizedException with 401) to InternalServerException (500) for
    non-Inertia requests.
    """

    @get("/api/protected")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        raise NotAuthorizedException(detail="User not authenticated")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Non-Inertia request (no X-Inertia header)
        response = client.get("/api/protected")
        # Should return 401, NOT 500
        assert response.status_code == 401


async def test_http_exception_403_preserved_for_non_inertia_requests(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that PermissionDeniedException (403) is preserved for non-Inertia requests."""
    from litestar.exceptions import PermissionDeniedException

    @get("/api/admin")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        raise PermissionDeniedException(detail="Admin access required")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/api/admin")
        # Should return 403, NOT 500
        assert response.status_code == 403


async def test_http_exception_404_preserved_for_non_inertia_requests(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that NotFoundException (404) is preserved for non-Inertia requests."""
    from litestar.exceptions import NotFoundException

    @get("/api/items/{item_id:int}")
    async def handler(request: Request[Any, Any, Any], item_id: FromPath[int]) -> dict[str, Any]:
        raise NotFoundException(detail=f"Item {item_id} not found")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/api/items/999")
        # Should return 404, NOT 500
        assert response.status_code == 404


# Pagination Container Tests


async def test_pagination_container_default_key(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that pagination containers flatten metadata as siblings with items under default key."""
    from dataclasses import dataclass

    @dataclass
    class MockPagination:
        items: list[str]
        limit: int
        offset: int
        total: int

    @get("/users", component="Users")
    async def handler(request: Request[Any, Any, Any]) -> MockPagination:
        return MockPagination(items=["user1", "user2"], limit=10, offset=0, total=2)

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/users", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Items under default "items" key, metadata flattened as siblings
        assert data["props"]["items"] == ["user1", "user2"]
        assert data["props"]["total"] == 2
        assert data["props"]["limit"] == 10
        assert data["props"]["offset"] == 0


async def test_pagination_container_custom_key(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that pagination containers use route's 'key' opt with metadata flattened as siblings."""
    from dataclasses import dataclass

    @dataclass
    class MockPagination:
        items: list[str]
        limit: int
        offset: int
        total: int

    @get("/users", component="Users", key="users")
    async def handler(request: Request[Any, Any, Any]) -> MockPagination:
        return MockPagination(items=["user1", "user2"], limit=10, offset=0, total=2)

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/users", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Items under custom "users" key, metadata flattened as siblings
        assert data["props"]["users"] == ["user1", "user2"]
        assert data["props"]["total"] == 2
        assert data["props"]["limit"] == 10
        assert data["props"]["offset"] == 0
        # Top-level "items" should not exist (custom key used)
        assert "items" not in data["props"]


async def test_pagination_in_dict_preserves_key(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that pagination in dict uses dict key with metadata flattened as siblings."""
    from dataclasses import dataclass

    @dataclass
    class MockPagination:
        items: list[str]
        limit: int
        offset: int
        total: int

    @get("/users", component="Users", key="ignored")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"members": MockPagination(items=["user1", "user2"], limit=10, offset=0, total=2)}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/users", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Items under dict key "members", metadata flattened as siblings
        assert data["props"]["members"] == ["user1", "user2"]
        assert data["props"]["total"] == 2
        assert data["props"]["limit"] == 10
        assert data["props"]["offset"] == 0
        assert "ignored" not in data["props"]


async def test_merge_and_pagination_props_processed_together(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test combined merge and pagination prop transforms remain stable in one pass."""
    from dataclasses import dataclass

    @dataclass
    class MockPagination:
        items: list[str]
        limit: int
        offset: int
        total: int

    @get("/feed", component="Feed")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {
            "users": merge("users", ["alice", "bob"]),
            "members": MockPagination(items=["member1", "member2"], limit=10, offset=0, total=2),
            "note": "visible",
        }

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/feed", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()["props"]

        assert data["users"] == ["alice", "bob"]
        assert data["members"] == ["member1", "member2"]
        assert data["note"] == "visible"
        assert data["total"] == 2
        assert data["limit"] == 10
        assert data["offset"] == 0


async def test_pagination_with_infinite_scroll_opt(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that infinite_scroll=True calculates scroll_props with metadata flattened as siblings."""
    from dataclasses import dataclass

    @dataclass
    class MockPagination:
        items: list[str]
        limit: int
        offset: int
        total: int

    @get("/posts", component="Posts", key="posts", infinite_scroll=True)
    async def handler(request: Request[Any, Any, Any]) -> MockPagination:
        # Page 2 of 5 (offset=10, limit=10, total=50)
        return MockPagination(items=["post1", "post2"], limit=10, offset=10, total=50)

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/posts", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Items under custom key, metadata flattened as siblings
        assert data["props"]["posts"] == ["post1", "post2"]
        assert data["props"]["total"] == 50
        assert data["props"]["limit"] == 10
        assert data["props"]["offset"] == 10
        # scroll_props should be calculated from pagination metadata
        assert "scrollProps" in data
        assert data["scrollProps"]["posts"]["currentPage"] == 2  # offset=10, limit=10 -> page 2
        assert data["scrollProps"]["posts"]["previousPage"] == 1
        assert data["scrollProps"]["posts"]["nextPage"] == 3


async def test_pagination_classic_style_metadata(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that ClassicPagination style metadata is flattened with camelCase keys."""
    from dataclasses import dataclass

    @dataclass
    class MockClassicPagination:
        items: list[str]
        page_size: int
        current_page: int
        total_pages: int

    @get("/articles", component="Articles", key="articles")
    async def handler(request: Request[Any, Any, Any]) -> MockClassicPagination:
        return MockClassicPagination(items=["article1", "article2"], page_size=20, current_page=1, total_pages=5)

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/articles", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Items under custom key, classic pagination metadata flattened as siblings (camelCase)
        assert data["props"]["articles"] == ["article1", "article2"]
        assert data["props"]["pageSize"] == 20
        assert data["props"]["currentPage"] == 1
        assert data["props"]["totalPages"] == 5


# =====================================================
# Security Tests - Open Redirect Prevention (GitHub #123)
# =====================================================


async def test_inertia_back_rejects_cross_origin_referer(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaBack rejects cross-origin Referer headers (fixes #123)."""

    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Cross-origin Referer should be rejected
        response = client.get(
            "/back",
            headers={InertiaHeaders.ENABLED.value: "true", "Referer": "https://evil.com/malicious"},
            follow_redirects=False,
        )
        assert response.status_code == 307
        # Should redirect to base URL, not evil.com
        assert response.headers.get("location") == "http://testserver.local/"


async def test_inertia_back_allows_same_origin_referer(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaBack allows same-origin Referer headers."""

    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Same-origin Referer should be allowed
        response = client.get(
            "/back",
            headers={InertiaHeaders.ENABLED.value: "true", "Referer": "http://testserver.local/previous-page"},
            follow_redirects=False,
        )
        assert response.status_code == 307
        assert response.headers.get("location") == "http://testserver.local/previous-page"


async def test_inertia_back_allows_relative_referer(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaBack allows relative URL Referer headers."""

    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Relative URLs should be allowed (they're safe)
        response = client.get(
            "/back", headers={InertiaHeaders.ENABLED.value: "true", "Referer": "/previous-page"}, follow_redirects=False
        )
        assert response.status_code == 307
        assert response.headers.get("location") == "/previous-page"


async def test_inertia_back_rejects_javascript_scheme(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaBack rejects javascript: scheme in Referer."""

    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # javascript: scheme should be rejected
        response = client.get(
            "/back",
            headers={InertiaHeaders.ENABLED.value: "true", "Referer": "javascript:alert(1)"},
            follow_redirects=False,
        )
        assert response.status_code == 307
        # Should redirect to base URL, not execute JS
        assert response.headers.get("location") == "http://testserver.local/"


async def test_inertia_back_rejects_protocol_relative_url(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaBack rejects protocol-relative URLs (//evil.com)."""

    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Protocol-relative URLs should be rejected (they redirect to external domain)
        response = client.get(
            "/back",
            headers={InertiaHeaders.ENABLED.value: "true", "Referer": "//evil.com/path"},
            follow_redirects=False,
        )
        assert response.status_code == 307
        # Should redirect to base URL, not evil.com
        assert response.headers.get("location") == "http://testserver.local/"


async def test_inertia_back_missing_referer_uses_base_url(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaBack uses base_url when Referer is missing."""

    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # No Referer header - should use base URL
        response = client.get("/back", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        assert response.status_code == 307
        assert response.headers.get("location") == "http://testserver.local/"


async def test_inertia_redirect_rejects_cross_origin_url(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaRedirect rejects cross-origin redirect_to URLs."""
    from litestar_vite.inertia.response import InertiaRedirect

    @get("/redirect", component="Redirect")
    async def handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        # Attempt cross-origin redirect
        return InertiaRedirect(request, redirect_to="https://evil.com/malicious")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/redirect", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        assert response.status_code == 307
        # Should redirect to base URL, not evil.com
        assert response.headers.get("location") == "http://testserver.local/"


async def test_inertia_redirect_allows_relative_url(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaRedirect allows relative URLs."""
    from litestar_vite.inertia.response import InertiaRedirect

    @get("/redirect", component="Redirect")
    async def handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        return InertiaRedirect(request, redirect_to="/dashboard")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/redirect", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        assert response.status_code == 307
        assert response.headers.get("location") == "/dashboard"


async def test_inertia_redirect_with_fragment_uses_inertia_redirect_header(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test same-origin fragment redirects use the v3 X-Inertia-Redirect protocol."""
    from litestar_vite.inertia.response import InertiaRedirect

    @get("/redirect", component="Redirect")
    async def handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        return InertiaRedirect(request, redirect_to="/dashboard#details")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/redirect", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        assert response.status_code == 409
        assert response.headers.get("x-inertia-redirect") == "/dashboard#details"
        assert "location" not in response.headers


async def test_standard_redirect_with_fragment_keeps_location_header(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test non-Inertia fragment redirects stay standard HTTP redirects."""
    from litestar_vite.inertia.response import InertiaRedirect

    @get("/redirect", component="Redirect")
    async def handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        return InertiaRedirect(request, redirect_to="/dashboard#details")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/redirect", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers.get("location") == "/dashboard#details"


# =====================================================
# Security Tests - Cookie Leak Prevention (GitHub #126)
# =====================================================


async def test_inertia_back_no_cookie_echo(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaBack does not echo request cookies (fixes #126)."""

    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Send request with a cookie (set on client to avoid deprecation warning)
        client.cookies.set("session_id", "secret_session_value")
        response = client.get(
            "/back", headers={InertiaHeaders.ENABLED.value: "true", "Referer": "/previous"}, follow_redirects=False
        )
        # The response should NOT have Set-Cookie header echoing the session_id
        set_cookie_headers = response.headers.get_list("set-cookie")
        session_cookie_echoed = any("session_id=secret_session_value" in c for c in set_cookie_headers)
        assert not session_cookie_echoed, "Request cookies should not be echoed in response"


async def test_inertia_external_redirect_no_cookie_echo(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that InertiaExternalRedirect does not echo request cookies (fixes #126)."""

    @get("/external", component="External")
    async def handler(request: Request[Any, Any, Any]) -> InertiaExternalRedirect:
        return InertiaExternalRedirect(request, redirect_to="https://external-site.com/callback")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Set cookie on client to avoid deprecation warning
        client.cookies.set("auth_token", "secret_token")
        response = client.get("/external", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        assert response.status_code == 409
        # The response should NOT have Set-Cookie header echoing the auth_token
        set_cookie_headers = response.headers.get_list("set-cookie")
        token_cookie_echoed = any("auth_token=secret_token" in c for c in set_cookie_headers)
        assert not token_cookie_echoed, "Request cookies should not be echoed in response"


# =====================================================
# Query Parameter Preservation Tests (Inertia Protocol)
# =====================================================


async def test_inertia_response_preserves_query_params(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that query parameters are preserved in page props URL.

    Per Inertia.js protocol, the URL in page props must include query parameters
    so that page state (filters, pagination, etc.) is preserved on refresh.
    See: https://inertiajs.com/the-protocol
    """

    @get("/reports", component="Reports")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/reports?status=active&page=2", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # URL must include query parameters
        assert data["url"] == "/reports?status=active&page=2"


async def test_inertia_response_url_without_query_params(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that URLs without query parameters work unchanged."""

    @get("/dashboard", component="Dashboard")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/dashboard", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # URL without query params should be just the path
        assert data["url"] == "/dashboard"


async def test_inertia_response_preserves_special_chars_in_query(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that special characters in query parameters are preserved."""

    @get("/search", component="Search")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"results": []}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # URL-encoded special characters
        response = client.get(
            "/search?q=hello%20world&filter=name%3Dtest", headers={InertiaHeaders.ENABLED.value: "true"}
        )
        data = response.json()
        # Query string should be preserved (URL-decoded by server)
        assert "q=" in data["url"]
        assert "/search?" in data["url"]


async def test_inertia_response_preserves_array_style_query_params(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that array-style query parameters are preserved."""

    @get("/items", component="Items")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"items": []}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=template_config,
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/items?ids=1&ids=2&ids=3", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        # Multiple same-named params should be preserved
        assert data["url"].startswith("/items?")
        assert "ids=" in data["url"]


async def test_get_relative_url_helper() -> None:
    """Test the _get_relative_url helper function directly."""
    from unittest.mock import MagicMock

    from litestar_vite.inertia.response import _get_relative_url

    # Mock request with query string
    mock_request = MagicMock()
    mock_request.url.path = "/reports"
    mock_request.url.query = "status=active&page=2"

    result = _get_relative_url(mock_request)
    assert result == "/reports?status=active&page=2"

    # Mock request without query string
    mock_request_no_query = MagicMock()
    mock_request_no_query.url.path = "/dashboard"
    mock_request_no_query.url.query = ""

    result_no_query = _get_relative_url(mock_request_no_query)
    assert result_no_query == "/dashboard"

    # Mock request with None query
    mock_request_none = MagicMock()
    mock_request_none.url.path = "/home"
    mock_request_none.url.query = None

    result_none = _get_relative_url(mock_request_none)
    assert result_none == "/home"


# =====================================================
async def test_inertia_plugin_excludes_ssr_client_and_exposes_ipc_transport() -> None:
    """Test that InertiaPlugin exposes ipc_transport and circuit_breaker instead of ssr_client."""
    from litestar_vite.config import InertiaConfig
    from litestar_vite.inertia.plugin import InertiaPlugin

    inertia_config = InertiaConfig(root_template="index.html.j2")
    inertia_plugin = InertiaPlugin(config=inertia_config)

    assert not hasattr(inertia_plugin, "ssr_client")
    assert inertia_plugin.ipc_transport is None
    assert inertia_plugin.circuit_breaker is None


async def test_deferred_prop_async_callback_resolved_via_pipeline() -> None:
    """Async ``defer()`` callbacks are pre-resolved by InertiaResponse on the
    request loop and serialized correctly on partial reload."""
    import asyncio

    from litestar.middleware.session.server_side import ServerSideSessionConfig
    from litestar.stores.memory import MemoryStore
    from litestar.testing import create_test_client

    from litestar_vite.config import InertiaConfig, PathConfig, RuntimeConfig, ViteConfig
    from litestar_vite.inertia.plugin import InertiaPlugin
    from litestar_vite.plugin import VitePlugin

    inertia_config = InertiaConfig(root_template="index.html.j2")
    inertia_plugin = InertiaPlugin(config=inertia_config)

    vite_config = ViteConfig(paths=PathConfig(), runtime=RuntimeConfig(dev_mode=True))
    vite_plugin = VitePlugin(config=vite_config)

    async def async_prop_callback() -> str:
        await asyncio.sleep(0.001)
        return "async_value"

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"static_data": "value", "async_prop": defer("async_prop", async_prop_callback)}

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "async_prop",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["props"]["async_prop"] == "async_value"


async def test_ssr_request_body_uses_provided_type_encoders() -> None:
    class Widget:
        def __init__(self, n: int) -> None:
            self.n = n

    class StubTransport:
        payload: dict[str, Any] | None = None

        async def send_request(self, payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
            self.payload = payload
            return {"head": [], "body": "<div></div>"}

    with pytest.raises(Exception):
        await _render_inertia_ssr({"widget": Widget(5)}, StubTransport(), 1.0)  # type: ignore[arg-type]

    transport = StubTransport()
    result = await _render_inertia_ssr(
        {"widget": Widget(5)},
        transport,  # type: ignore[arg-type]
        1.0,
        type_encoders={Widget: lambda widget: {"w": widget.n}},
    )

    assert result.body == "<div></div>"
    assert transport.payload == {"method": "render", "params": {"widget": {"w": 5}}}


# ===== SSR Response Size Validation =====


def test_parse_inertia_ssr_payload_rejects_oversized_body() -> None:
    """SSR responses with excessively large body should be rejected to prevent DoS."""
    oversized_body = "x" * (10 * 1024 * 1024 + 1)  # > 10 MiB
    payload: dict[str, Any] = {"body": oversized_body, "head": []}
    with pytest.raises(ImproperlyConfiguredException, match="exceeds maximum allowed size"):
        _parse_inertia_ssr_payload(payload, "http://localhost:13714/render")


def test_parse_inertia_ssr_payload_rejects_oversized_head() -> None:
    """SSR responses with excessively large head entries should be rejected."""
    oversized_head = ["<meta>" * 500_000] * 20  # large head content
    payload = {"body": "<div>ok</div>", "head": oversized_head}
    total_head_size = sum(len(h) for h in oversized_head)
    if total_head_size > 10 * 1024 * 1024:
        with pytest.raises(ImproperlyConfiguredException, match="exceeds maximum allowed size"):
            _parse_inertia_ssr_payload(payload, "http://localhost:13714/render")


def test_parse_inertia_ssr_payload_accepts_normal_response() -> None:
    """Normal-sized SSR responses should be accepted."""
    payload = {"body": "<div>Hello</div>", "head": ["<title>Test</title>"]}
    result = _parse_inertia_ssr_payload(payload, "http://localhost:13714/render")
    assert result.body == "<div>Hello</div>"
    assert result.head == ["<title>Test</title>"]


def test_issue_236_metadata_loss() -> None:
    """Verify that deferred props metadata is present in the initial response.

    In Issue #236, the 'deferredProps' key is missing from the initial JSON
    response because 'lazy_render' strips the metadata during value extraction.
    """

    @get("/", component="TestComponent")
    async def handler() -> dict[str, Any]:
        return {"eager_data": "loads immediately", "slow_data": defer("slow_data", lambda: {"items": [1, 2, 3]})}

    with create_test_client(
        route_handlers=[handler],
        plugins=[InertiaPlugin(config=InertiaConfig()), VitePlugin(config=ViteConfig())],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # Initial load (not a partial reload)
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == 200

        data = response.json()

        # 1. Eager data should be present
        assert data["props"]["eager_data"] == "loads immediately"

        # 2. Slow data value should NOT be present (it's deferred)
        assert "slow_data" not in data["props"]

        # 3. METADATA should be present (This is what fails in #236)
        assert "deferredProps" in data, "deferredProps metadata missing from response"
        assert "default" in data["deferredProps"]
        assert "slow_data" in data["deferredProps"]["default"]


def test_issue_236_shared_deferred_props_metadata_loss() -> None:
    """Deferred props registered through ``share()`` also need metadata on the
    initial response so the client can fetch them later.
    """

    @get("/", component="TestComponent")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        share(request, "shared_slow_data", defer("shared_slow_data", lambda: {"items": [1, 2, 3]}))
        return {"eager_data": "loads immediately"}

    with create_test_client(
        route_handlers=[handler],
        plugins=[InertiaPlugin(config=InertiaConfig()), VitePlugin(config=ViteConfig())],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        assert response.status_code == 200

        data = response.json()
        assert data["props"]["eager_data"] == "loads immediately"
        assert "shared_slow_data" not in data["props"]
        assert "shared_slow_data" in data["deferredProps"]["default"]


def test_async_prop_asgi_dispatch_fallback_removed() -> None:
    """Async prop resolution must not be deferred to ASGI dispatch, which runs
    after yield-based dependency cleanup.
    """
    from litestar_vite.inertia import response as response_module

    assert not hasattr(response_module, "_AsyncInertiaASGIResponse")


def test_inertia_deferred_props_full_cycle() -> None:
    """Test full cycle of deferred props: initial load and partial reload."""

    @get("/", component="Home")
    async def handler() -> dict[str, Any]:
        return {"immediate": "fast", "deferred": defer("deferred", lambda: "slow_result")}

    with create_test_client(
        route_handlers=[handler],
        plugins=[InertiaPlugin(config=InertiaConfig()), VitePlugin()],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        # 1. Initial request
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        data = response.json()
        assert "deferred" not in data["props"]
        assert "deferred" in data["deferredProps"]["default"]

        # 2. Partial reload requesting the deferred prop
        response_partial = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "deferred",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        data_partial = response_partial.json()
        assert data_partial["props"]["deferred"] == "slow_result"
        assert "immediate" not in data_partial["props"]
        assert data_partial.get("deferredProps") in (None, {})


def test_deferred_props_partial_reload_strips_resolved_keys_from_metadata() -> None:
    """A partial reload for a deferred key must not echo it back in `deferredProps`."""

    @get("/", component="Home")
    async def handler() -> dict[str, Any]:
        return {"fast": "loads immediately", "slow": defer("slow", lambda: "computed")}

    with create_test_client(
        route_handlers=[handler],
        plugins=[InertiaPlugin(config=InertiaConfig()), VitePlugin()],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        partial = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "slow",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        body = partial.json()
        assert body["props"]["slow"] == "computed"
        # With the only deferred key resolved, `deferredProps` must drop out entirely.
        assert body.get("deferredProps") in (None, {}), body.get("deferredProps")


def test_deferred_props_partial_reload_omits_unrequested_metadata() -> None:
    """Partial reloads do not advertise deferred props metadata."""

    @get("/", component="Home")
    async def handler() -> dict[str, Any]:
        return {"first": defer("first", lambda: "value-1"), "second": defer("second", lambda: "value-2")}

    with create_test_client(
        route_handlers=[handler],
        plugins=[InertiaPlugin(config=InertiaConfig()), VitePlugin()],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        partial = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "first",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        body = partial.json()
        assert body["props"]["first"] == "value-1"
        assert body.get("deferredProps") in (None, {}), body.get("deferredProps")


def test_deferred_props_grouped_partial_reload_omits_all_groups() -> None:
    """Grouped deferred props metadata is omitted on partial reloads."""

    @get("/", component="Home")
    async def handler() -> dict[str, Any]:
        return {
            "stats": defer("stats", lambda: {"hits": 1}, group="metrics"),
            "perms": defer("perms", lambda: ["read"], group="security"),
        }

    with create_test_client(
        route_handlers=[handler],
        plugins=[InertiaPlugin(config=InertiaConfig()), VitePlugin()],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        partial = client.get(
            "/",
            headers={
                InertiaHeaders.ENABLED.value: "true",
                InertiaHeaders.PARTIAL_DATA.value: "stats",
                InertiaHeaders.PARTIAL_COMPONENT.value: "Home",
            },
        )
        body = partial.json()
        assert body["props"]["stats"] == {"hits": 1}
        assert body.get("deferredProps") in (None, {}), body.get("deferredProps")


def test_deferred_props_initial_response_still_advertises_all_keys() -> None:
    """The fix must NOT affect the initial response — every deferred key must
    still be advertised so the client knows to fetch them. Regression guard
    against over-correcting #236 / PR #241.
    """

    @get("/", component="Home")
    async def handler() -> dict[str, Any]:
        return {"a": defer("a", lambda: 1), "b": defer("b", lambda: 2, group="other")}

    with create_test_client(
        route_handlers=[handler],
        plugins=[InertiaPlugin(config=InertiaConfig()), VitePlugin()],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        initial = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        body = initial.json()
        assert "a" not in body["props"]
        assert "b" not in body["props"]
        assert body["deferredProps"]["default"] == ["a"]
        assert body["deferredProps"]["other"] == ["b"]


async def test_external_redirect_non_inertia_get_returns_307(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Non-Inertia GET receives a standard 307 redirect with Location header."""

    @get("/pay", component="Pay")
    async def handler(request: Request[Any, Any, Any]) -> InertiaExternalRedirect:
        return InertiaExternalRedirect(request, "https://payments.example.com/checkout")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/pay", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == "https://payments.example.com/checkout"
    assert InertiaHeaders.LOCATION.value.lower() not in {k.lower() for k in response.headers}


async def test_external_redirect_non_inertia_post_returns_303(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Non-Inertia non-GET receives a standard 303 redirect with Location header."""

    @post("/pay", component="Pay")
    async def handler(request: Request[Any, Any, Any]) -> InertiaExternalRedirect:
        return InertiaExternalRedirect(request, "https://payments.example.com/checkout")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.post("/pay", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "https://payments.example.com/checkout"
    assert InertiaHeaders.LOCATION.value.lower() not in {k.lower() for k in response.headers}


async def test_external_redirect_inertia_client_keeps_409(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Inertia XHR clients receive 409 Conflict with X-Inertia-Location."""

    @get("/pay", component="Pay")
    async def handler(request: Request[Any, Any, Any]) -> InertiaExternalRedirect:
        return InertiaExternalRedirect(request, "https://payments.example.com/checkout")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/pay", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)

    assert response.status_code == 409
    assert response.headers[InertiaHeaders.LOCATION.value] == "https://payments.example.com/checkout"


def test_render_spa_ssr_branch_passes_page_data() -> None:
    """The SSR branch of _render_spa supplies page_data to get_html_sync."""
    response = InertiaResponse[dict[str, Any]]({"greeting": "hi"})
    response._cached_ssr_payload = _InertiaSSRResult(body='<div id="app">rendered</div>', head=["<title>Home</title>"])
    spa_handler = MagicMock()
    spa_handler.get_html_sync.return_value = '<html><head></head><body><div id="app"></div></body></html>'
    spa_handler._spa_config = None
    vite_plugin = MagicMock(spa_handler=spa_handler)
    request = MagicMock(spec=Request)
    request.scope = cast("HTTPScope", {})
    ScopeState.from_scope(request.scope).csrf_token = "csrf-token-123"
    page_props = PageProps[dict[str, Any]](component="Home", url="/", version="v1", props={"greeting": "hi"})
    result = response._render_spa(request, page_props, vite_plugin)
    assert spa_handler.get_html_sync.call_args.kwargs.get("page_data") is not None
    assert spa_handler.get_html_sync.call_args.kwargs["page_data"]["component"] == "Home"
    assert spa_handler.get_html_sync.call_args.kwargs["csrf_token"] == "csrf-token-123"
    assert b"rendered" in result
    assert b"<title>Home</title>" in result


async def test_inertia_response_component_override_wins(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """An explicit component argument on InertiaResponse takes precedence over the route component."""

    @get("/profile", component="Users/Show")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, Any]]:
        return InertiaResponse({"user": "ada"}, component="Users/ShowArchived")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/profile", headers={InertiaHeaders.ENABLED.value: "true"})

    assert response.status_code == 200
    assert response.json()["component"] == "Users/ShowArchived"


async def test_inertia_response_component_defaults_to_route_component(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """When component is omitted on InertiaResponse, the route component is used."""

    @get("/profile", component="Users/Show")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, Any]]:
        return InertiaResponse({"user": "ada"})

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/profile", headers={InertiaHeaders.ENABLED.value: "true"})

    assert response.status_code == 200
    assert response.json()["component"] == "Users/Show"


@pytest.mark.parametrize(
    "payload",
    [
        "</script><script>alert(1)</script>",
        "<!--<script>alert(1)</script>-->",
        "O'Reilly & Sons",
        "line\u2028sep\u2029end",
    ],
)
async def test_create_template_context_escapes_html_and_provides_inertia_page(
    payload: str, tmp_path: Path, inertia_plugin: InertiaPlugin, vite_plugin: VitePlugin
) -> None:
    """Template context returns plain unicode-escaped str for inertia and safe Markup for inertia_page."""
    (tmp_path / "double_attr.html.j2").write_text(
        '<!DOCTYPE html><html><body><div id="app" data-page="{{ inertia }}"></div></body></html>'
    )
    (tmp_path / "single_attr.html.j2").write_text(
        "<!DOCTYPE html><html><body><div id=\"app\" data-page='{{ inertia | safe }}'></div></body></html>"
    )
    (tmp_path / "legacy_script.html.j2").write_text(
        '<!DOCTYPE html><html><body><script type="application/json">{{ inertia | safe }}</script></body></html>'
    )
    (tmp_path / "inertia_page.html.j2").write_text(
        '<!DOCTYPE html><html><body><div id="app"></div>{{ inertia_page }}</body></html>'
    )

    captured_context: dict[str, Any] = {}

    class _CapturingInertiaResponse(InertiaResponse[dict[str, Any]]):
        def create_template_context(
            self, request: Request[Any, Any, Any], page_props: PageProps[dict[str, Any]], type_encoders: Any = None
        ) -> dict[str, Any]:
            ctx = super().create_template_context(request, page_props, type_encoders)
            captured_context.clear()
            captured_context.update(ctx)
            return ctx

    @get("/double", component="Home")
    async def double_handler() -> _CapturingInertiaResponse:
        return _CapturingInertiaResponse(content={"payload": payload}, template_name="double_attr.html.j2")

    @get("/single", component="Home")
    async def single_handler() -> InertiaResponse[dict[str, Any]]:
        return InertiaResponse(content={"payload": payload}, template_name="single_attr.html.j2")

    @get("/legacy", component="Home")
    async def legacy_handler() -> InertiaResponse[dict[str, Any]]:
        return InertiaResponse(content={"payload": payload}, template_name="legacy_script.html.j2")

    @get("/page", component="Home")
    async def page_handler() -> InertiaResponse[dict[str, Any]]:
        return InertiaResponse(content={"payload": payload}, template_name="inertia_page.html.j2")

    with create_test_client(
        route_handlers=[double_handler, single_handler, legacy_handler, page_handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=TemplateConfig(engine=JinjaTemplateEngine(directory=tmp_path)),
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        double_response = client.get("/double")
        single_response = client.get("/single")
        legacy_response = client.get("/legacy")
        page_response = client.get("/page")

    assert double_response.status_code == 200
    assert type(captured_context["inertia"]) is str
    assert not isinstance(captured_context["inertia"], markupsafe.Markup)
    assert isinstance(captured_context["inertia_page"], markupsafe.Markup)
    assert "<" not in captured_context["inertia"]
    assert ">" not in captured_context["inertia"]
    assert "&" not in captured_context["inertia"]
    assert "'" not in captured_context["inertia"]
    assert "\u2028" not in captured_context["inertia"]
    assert "\u2029" not in captured_context["inertia"]

    double_match = re.search(r'data-page="([^"]*)"', double_response.text)
    assert double_match is not None
    assert "&#34;" in double_match.group(1) or "&quot;" in double_match.group(1)
    assert json.loads(html.unescape(double_match.group(1)))["props"]["payload"] == payload

    assert single_response.status_code == 200
    single_match = re.search(r"data-page='([^']*)'", single_response.text)
    assert single_match is not None
    assert json.loads(single_match.group(1))["props"]["payload"] == payload

    assert legacy_response.status_code == 200
    assert legacy_response.text.count("</script>") == 1
    legacy_match = re.search(r'<script type="application/json">(.*?)</script>', legacy_response.text, re.DOTALL)
    assert legacy_match is not None
    assert json.loads(legacy_match.group(1))["props"]["payload"] == payload

    assert page_response.status_code == 200
    assert page_response.text.count("</script>") == 1
    page_match = re.search(
        r'<script type="application/json" id="app_page" data-page="app">(.*?)</script>', page_response.text, re.DOTALL
    )
    assert page_match is not None
    assert json.loads(page_match.group(1))["props"]["payload"] == payload


@pytest.mark.parametrize("source", ["vite_plugin", "request_state", "template_context"])
async def test_create_template_context_csp_nonce_propagation(
    source: str, tmp_path: Path, inertia_plugin: InertiaPlugin
) -> None:
    """CSP nonces from VitePlugin, request.state, or template context are HTML-escaped on inertia_page."""
    (tmp_path / "inertia_page.html.j2").write_text(
        '<!DOCTYPE html><html><body><div id="app"></div>{{ inertia_page }}</body></html>'
    )
    nonce_value = 'n"1'
    vite_plugin = VitePlugin(
        config=ViteConfig(
            mode="template",
            runtime=RuntimeConfig(csp_nonce=nonce_value if source == "vite_plugin" else None),
            inertia=inertia_plugin.config,
        )
    )

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, Any]]:
        if source == "request_state":
            request.state.csp_nonce = nonce_value
        extra_context = {"csp_nonce": nonce_value} if source == "template_context" else None
        return InertiaResponse(content={"ok": True}, template_name="inertia_page.html.j2", context=extra_context)

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=TemplateConfig(engine=JinjaTemplateEngine(directory=tmp_path)),
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/")

    assert response.status_code == 200
    match = re.search(
        r'<script type="application/json" id="app_page" data-page="app" nonce="n&quot;1">(.*?)</script>',
        response.text,
        re.DOTALL,
    )
    assert match is not None
    assert json.loads(match.group(1))["props"]["ok"] is True


async def test_create_template_context_csp_nonce_precedence_and_omission(
    tmp_path: Path, inertia_plugin: InertiaPlugin
) -> None:
    """Context nonce overrides request.state nonce, which overrides VitePlugin nonce, and empty omits nonce."""
    (tmp_path / "inertia_page.html.j2").write_text(
        '<!DOCTYPE html><html><body><div id="app"></div>{{ inertia_page }}</body></html>'
    )
    vite_plugin = VitePlugin(
        config=ViteConfig(
            mode="template", runtime=RuntimeConfig(csp_nonce="plugin-nonce"), inertia=inertia_plugin.config
        )
    )

    @get("/ctx-wins", component="Home")
    async def ctx_wins(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, Any]]:
        request.state.csp_nonce = "state-nonce"
        return InertiaResponse(
            content={"ok": True}, template_name="inertia_page.html.j2", context={"csp_nonce": "ctx-nonce"}
        )

    @get("/state-wins", component="Home")
    async def state_wins(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, Any]]:
        request.state.csp_nonce = "state-nonce"
        return InertiaResponse(content={"ok": True}, template_name="inertia_page.html.j2")

    with create_test_client(
        route_handlers=[ctx_wins, state_wins],
        plugins=[inertia_plugin, vite_plugin],
        template_config=TemplateConfig(engine=JinjaTemplateEngine(directory=tmp_path)),
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        ctx_response = client.get("/ctx-wins")
        state_response = client.get("/state-wins")

    assert 'nonce="ctx-nonce"' in ctx_response.text
    assert 'nonce="state-nonce"' in state_response.text

    no_nonce_plugin = VitePlugin(config=ViteConfig(mode="template", inertia=inertia_plugin.config))

    @get("/none", component="Home")
    async def no_nonce_handler() -> InertiaResponse[dict[str, Any]]:
        return InertiaResponse(content={"ok": True}, template_name="inertia_page.html.j2")

    with create_test_client(
        route_handlers=[no_nonce_handler],
        plugins=[inertia_plugin, no_nonce_plugin],
        template_config=TemplateConfig(engine=JinjaTemplateEngine(directory=tmp_path)),
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        none_response = client.get("/none")

    assert "nonce=" not in none_response.text


@pytest.mark.parametrize(
    ("csrf_token", "expected_value"),
    [
        ('tok"><script>', "tok&quot;&gt;&lt;script&gt;"),
        ("a&b'c<d>e\"f", "a&amp;b&#x27;c&lt;d&gt;e&quot;f"),
        ("test-token-placeholder", "test-token-placeholder"),
        ("", ""),
        (None, ""),
    ],
)
async def test_create_template_context_escapes_csrf_input(
    csrf_token: str | None, expected_value: str, tmp_path: Path, inertia_plugin: InertiaPlugin, vite_plugin: VitePlugin
) -> None:
    """csrf_input escapes HTML attribute special characters and renders empty string when absent."""
    (tmp_path / "csrf.html.j2").write_text(
        "<!DOCTYPE html><html><body><form>{{ csrf_input | safe }}</form></body></html>"
    )

    @get("/", component="Home")
    async def handler(request: Request[Any, Any, Any]) -> InertiaResponse[dict[str, Any]]:
        if csrf_token is not None:
            ScopeState.from_scope(request.scope).csrf_token = csrf_token
        return InertiaResponse(content={"ok": True}, template_name="csrf.html.j2")

    with create_test_client(
        route_handlers=[handler],
        plugins=[inertia_plugin, vite_plugin],
        template_config=TemplateConfig(engine=JinjaTemplateEngine(directory=tmp_path)),
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert f'<input type="hidden" name="_csrf_token" value="{expected_value}" />' in response.text


_UNSAFE_REDIRECT_URLS = [
    "//example.org",
    "///example.org",
    "///example.org/path",
    "////example.org",
    "/\\example.org",
    "\\\\example.org",
    "\\example.org",
    "/path\\with\\backslash",
    "dashboard",
    "example.org/path",
    "\t/dashboard",
    "\t//example.org",
    "/ok\r\n",
    "/ok\r\nX-Header: 1",
    "/a\r\nb",
    "\x7f/dashboard",
    "javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "ftp://testserver.local/",
    "http://[::1",
    "https://example.org/x",
    "http://testserver.local\\@example.org",
    "http://testserver.local/path\\with\\backslash",
    "   ",
]


@pytest.mark.parametrize("unsafe_url", _UNSAFE_REDIRECT_URLS)
async def test_inertia_redirect_rejects_unsafe_urls(
    unsafe_url: str,
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig[JinjaTemplateEngine],
) -> None:
    """InertiaRedirect falls back to base_url for unsafe, malformed, or cross-origin redirect targets."""

    @get("/redirect", component="Redirect")
    async def handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        return InertiaRedirect(request, redirect_to=unsafe_url)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/redirect", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)

    assert response.status_code == 307
    assert response.headers.get("location") == "http://testserver.local/"


@pytest.mark.parametrize("unsafe_url", _UNSAFE_REDIRECT_URLS)
async def test_inertia_back_rejects_unsafe_referer_urls(
    unsafe_url: str,
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig[JinjaTemplateEngine],
) -> None:
    """InertiaBack falls back to base_url for unsafe, malformed, or cross-origin Referer headers."""

    @get("/back", component="Back")
    async def handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/back", headers={InertiaHeaders.ENABLED.value: "true", "Referer": unsafe_url}, follow_redirects=False
        )

    assert response.status_code == 307
    assert response.headers.get("location") == "http://testserver.local/"


@pytest.mark.parametrize("mode", ["redirect", "back"])
@pytest.mark.parametrize(
    ("safe_url", "is_fragment"),
    [
        ("/", False),
        ("/dashboard", False),
        ("/dashboard?tab=1#details", True),
        ("http://testserver.local/previous-page", False),
        ("http://testserver.local/a?b=1", False),
    ],
)
async def test_inertia_redirect_and_back_accept_safe_urls(
    mode: str,
    safe_url: str,
    is_fragment: bool,
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig[JinjaTemplateEngine],
) -> None:
    """InertiaRedirect and InertiaBack preserve valid single-slash relative and same-origin URLs."""

    @get("/redirect", component="Redirect")
    async def redirect_handler(request: Request[Any, Any, Any]) -> InertiaRedirect:
        return InertiaRedirect(request, redirect_to=safe_url)

    @get("/back", component="Back")
    async def back_handler(request: Request[Any, Any, Any]) -> InertiaBack:
        return InertiaBack(request)

    with create_test_client(
        route_handlers=[redirect_handler, back_handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        if mode == "redirect":
            response = client.get("/redirect", headers={InertiaHeaders.ENABLED.value: "true"}, follow_redirects=False)
        else:
            response = client.get(
                "/back", headers={InertiaHeaders.ENABLED.value: "true", "Referer": safe_url}, follow_redirects=False
            )

    if is_fragment:
        assert response.status_code == 409
        assert response.headers.get("x-inertia-redirect") == safe_url
        assert "location" not in response.headers
    else:
        assert response.status_code == 307
        assert response.headers.get("location") == safe_url


@pytest.mark.parametrize("call_shape", ["v2_pos", "v2_kw", "v3_pos", "v3_kw"])
@pytest.mark.parametrize("is_xhr", [True, False], ids=["json", "html"])
def test_inertia_response_to_asgi_response_dual_signatures(
    call_shape: str,
    is_xhr: bool,
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig[JinjaTemplateEngine],
) -> None:
    """InertiaResponse.to_asgi_response accepts both Litestar 2 and Litestar 3 call shapes."""
    from litestar.response.base import ASGIResponse

    @get("/", component="Home")
    async def handler() -> dict[str, str]:
        return {"greeting": "hello"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        headers = {InertiaHeaders.ENABLED.value: "true"} if is_xhr else {}
        root_handler = next(
            handler_obj
            for route in client.app.routes
            if route.path == "/"
            for handler_obj in getattr(route, "route_handlers", ())
        )
        request = RequestFactory(app=client.app).get("/", headers=headers, route_handler=root_handler)
        response = InertiaResponse(content={"greeting": "hello"}, component="Home")
        if call_shape == "v2_pos":
            asgi_response = response.to_asgi_response(client.app, request)
        elif call_shape == "v2_kw":
            asgi_response = response.to_asgi_response(app=client.app, request=request)
        elif call_shape == "v3_pos":
            asgi_response = response.to_asgi_response(request)
        else:
            asgi_response = response.to_asgi_response(request=request)

    assert isinstance(asgi_response, ASGIResponse)
    assert asgi_response.status_code == 200
    assert asgi_response.headers.get("vary") == InertiaHeaders.ENABLED.value
    if is_xhr:
        payload = json.loads(asgi_response.body)
        assert payload["component"] == "Home"
        assert payload["props"]["greeting"] == "hello"
    else:
        assert asgi_response.body.startswith(b"<!DOCTYPE html>")
        assert b"data-page=" in asgi_response.body


@pytest.mark.parametrize("call_shape", ["v2_pos", "v2_kw", "v3_pos", "v3_kw"])
@pytest.mark.parametrize("is_fragment", [False, True], ids=["standard", "fragment"])
def test_inertia_redirect_to_asgi_response_dual_signatures(call_shape: str, is_fragment: bool) -> None:
    """InertiaRedirect.to_asgi_response supports both Litestar 2 and Litestar 3 call shapes."""
    from litestar.response.base import ASGIResponse

    target_url = "/dashboard?tab=1#details" if is_fragment else "/dashboard"
    request = RequestFactory().get("/", headers={InertiaHeaders.ENABLED.value: "true"})
    redirect = InertiaRedirect(request, redirect_to=target_url)

    if call_shape == "v2_pos":
        asgi_response = redirect.to_asgi_response(None, request)
    elif call_shape == "v2_kw":
        asgi_response = redirect.to_asgi_response(app=None, request=request)
    elif call_shape == "v3_pos":
        asgi_response = redirect.to_asgi_response(request)
    else:
        asgi_response = redirect.to_asgi_response(request=request)

    assert isinstance(asgi_response, ASGIResponse)
    if is_fragment:
        assert asgi_response.status_code == 409
        assert asgi_response.headers.get("x-inertia-redirect") == target_url
        assert "location" not in asgi_response.headers
    else:
        assert asgi_response.status_code == 307
        assert asgi_response.headers.get("location") == target_url


def test_inertia_response_resolve_type_encoders_uses_compat_on_v3(monkeypatch: pytest.MonkeyPatch) -> None:
    """InertiaResponse._resolve_type_encoders avoids deprecated resolve_type_encoders on Litestar 3."""
    import warnings
    from types import SimpleNamespace

    from litestar_vite import _compat

    monkeypatch.setattr(_compat, "HAS_OWNERSHIP_LAYERS", False)

    def _deprecated_resolve() -> dict[type[Any], Any]:
        warnings.warn("deprecated resolve_type_encoders", DeprecationWarning, stacklevel=1)
        return {}

    def route_encoder(val: Any) -> str:
        return f"route:{val}"

    def response_encoder(val: Any) -> str:
        return f"resp:{val}"

    fake_handler: Any = SimpleNamespace(type_encoders={int: route_encoder}, resolve_type_encoders=_deprecated_resolve)
    request = RequestFactory().get("/", route_handler=fake_handler)
    response: InertiaResponse[dict[str, Any]] = InertiaResponse(content={}, type_encoders={str: response_encoder})

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        encoders = response._resolve_type_encoders(request)

    assert not caught
    assert encoders[int] is route_encoder
    assert encoders[str] is response_encoder


def test_dev_mode_spa_inertia_request_prefetches_html_without_get_html_sync(tmp_path: Path) -> None:
    """Dev-mode SPA Inertia requests pre-fetch HTML asynchronously without invoking get_html_sync."""
    index_html = tmp_path / "index.html"
    index_html.write_text('<!DOCTYPE html><html><head></head><body><div id="app"></div></body></html>')
    config = ViteConfig(
        mode="hybrid",
        dev_mode=True,
        inertia=True,
        paths=PathConfig(root=tmp_path, resource_dir=tmp_path, bundle_dir=tmp_path / "public"),
        runtime=RuntimeConfig(dev_mode=True, start_dev_server=False, set_static_folders=False),
    )

    @get("/wrapped", component="WrappedPage")
    async def wrapped_route() -> dict[str, str]:
        return {"source": "wrapped"}

    @get("/direct", component="DirectPage")
    async def direct_route() -> InertiaResponse[dict[str, str]]:
        return InertiaResponse({"source": "direct"}, component="DirectPage")

    def _forbid_sync(*_args: Any, **_kwargs: Any) -> str:
        msg = "get_html_sync must not be called on async dev-mode SPA requests"
        raise AssertionError(msg)

    with (
        patch.object(AppHandler, "get_html_sync", side_effect=_forbid_sync),
        patch.object(
            AppHandler,
            "_transform_html_with_vite",
            AsyncMock(return_value='<!DOCTYPE html><html><head></head><body><div id="app"></div></body></html>'),
        ),
        create_test_client(route_handlers=[wrapped_route, direct_route], plugins=[VitePlugin(config=config)]) as client,
    ):
        wrapped_resp = client.get("/wrapped")
        direct_resp = client.get("/direct")

        direct_handler = next(
            handler_obj
            for route in client.app.routes
            if route.path == "/direct"
            for handler_obj in getattr(route, "route_handlers", ())
        )
        req = RequestFactory(app=client.app).get("/direct", route_handler=direct_handler)
        unwrapped_asgi = InertiaResponse({"source": "unwrapped"}, component="UnwrappedPage").to_asgi_response(
            app=None, request=req
        )
        events: list[dict[str, Any]] = []

        async def _capture_send(event: Any) -> None:
            events.append(event)

        async def _empty_receive() -> Any:
            return {"type": "http.request", "body": b"", "more_body": False}

        asyncio.run(unwrapped_asgi(req.scope, _empty_receive, _capture_send))

    assert wrapped_resp.status_code == 200
    assert "WrappedPage" in wrapped_resp.text
    assert direct_resp.status_code == 200
    assert "DirectPage" in direct_resp.text
    unwrapped_body = b"".join(event.get("body", b"") for event in events if event.get("type") == "http.response.body")
    assert b"UnwrappedPage" in unwrapped_body


@pytest.mark.anyio
async def test_cached_callable_props_preserve_public_types_and_cache_isolation() -> None:
    """DeferredProp, OnceProp, and OptionalProp preserve public contracts and request-isolated caching."""
    calls = 0

    def counter() -> int:
        nonlocal calls
        calls += 1
        return calls

    deferred = defer("stats", counter, group="metrics")
    deferred_once = deferred.once()
    once_prop: OnceProp[str, int] = OnceProp("config", counter)
    static_once = once("static", "v1")
    opt_prop = optional("details", counter)

    assert isinstance(deferred, DeferredProp)
    assert deferred.group == "metrics"
    assert deferred.is_once is False
    assert deferred_once.is_once is True
    assert isinstance(once_prop, OnceProp)
    assert static_once.render() == "v1"
    assert isinstance(opt_prop, OptionalProp)

    req_cache_a: dict[int, tuple[Any, Any]] = {}
    req_cache_b: dict[int, tuple[Any, Any]] = {}
    assert once_prop.render(cache=req_cache_a) == 1
    assert once_prop.render(cache=req_cache_a) == 1
    assert once_prop.render(cache=req_cache_b) == 2
    assert opt_prop.render(cache=req_cache_a) == 3
    assert opt_prop.render(cache=req_cache_a) == 3
    assert deferred.render() == 4
    assert deferred.render() == 4
