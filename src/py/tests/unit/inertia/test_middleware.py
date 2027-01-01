"""Tests for InertiaMiddleware version mismatch detection."""

from typing import Any, cast

import pytest
from litestar import Request, delete, get, patch, post, put
from litestar.middleware import ASGIMiddleware
from litestar.middleware.session.server_side import ServerSideSessionConfig
from litestar.params import FromQuery
from litestar.stores.memory import MemoryStore
from litestar.template.config import TemplateConfig
from litestar.testing import create_test_client
from litestar.types import Receive, Scope, Send

from litestar_vite.inertia import InertiaHeaders, InertiaMiddleware, InertiaPlugin
from litestar_vite.inertia.middleware import InertiaRequest, redirect_on_asset_version_mismatch
from litestar_vite.plugin import VitePlugin


async def test_version_mismatch_returns_409_with_location_header(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that version mismatch returns 409 with X-Inertia-Location header per Inertia protocol."""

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
        response = client.get(
            "/", headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.VERSION.value: "wrong-version"}
        )
        # Per Inertia protocol: version mismatch returns 409 Conflict
        assert response.status_code == 409
        # Must include X-Inertia-Location header for client-side hard refresh
        assert InertiaHeaders.LOCATION.value in response.headers
        assert response.headers[InertiaHeaders.LOCATION.value] == "http://testserver.local/"


async def test_version_match_proceeds_normally(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that matching version allows request to proceed."""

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
        # First get the current version
        initial_response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        current_version = initial_response.json()["version"]

        # Now make a request with the correct version
        response = client.get(
            "/", headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.VERSION.value: current_version}
        )
        # Should return 200 OK with normal Inertia response
        assert response.status_code == 200
        data = response.json()
        assert data["component"] == "Home"
        assert data["props"]["data"] == "value"


async def test_version_mismatch_does_not_execute_route_handler(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that stale versions short-circuit before route handler execution."""

    @get("/")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        raise RuntimeError("Route handler should not execute on version mismatch")

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/", headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.VERSION.value: "wrong-version"}
        )

        assert response.status_code == 409
        assert response.headers[InertiaHeaders.LOCATION.value] == "http://testserver.local/"


async def test_version_mismatch_ignored_for_non_get_requests(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that stale versions do not downgrade non-GET submissions into 409 redirects."""
    ran: list[str] = []

    @post("/submit", component="Form")
    async def submit() -> dict[str, str]:
        ran.append("post")
        return {"ok": "post"}

    @put("/submit", component="Form")
    async def replace() -> dict[str, str]:
        ran.append("put")
        return {"ok": "put"}

    @patch("/submit", component="Form")
    async def update() -> dict[str, str]:
        ran.append("patch")
        return {"ok": "patch"}

    @delete("/submit", component="Form")
    async def remove() -> None:
        ran.append("delete")

    with create_test_client(
        route_handlers=[submit, replace, update, remove],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        headers = {InertiaHeaders.ENABLED.value: "true", InertiaHeaders.VERSION.value: "stale-version"}
        for method_name in ("post", "put", "patch", "delete"):
            response = getattr(client, method_name)("/submit", headers=headers, follow_redirects=False)
            assert response.status_code != 409
            assert InertiaHeaders.LOCATION.value not in response.headers

    assert ran == ["post", "put", "patch", "delete"]


async def test_non_inertia_request_bypasses_version_check(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that non-Inertia requests bypass version detection."""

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
        # Request without X-Inertia header (regular browser request)
        response = client.get("/")
        # Should return HTML template, not JSON
        assert response.status_code == 200
        assert response.text.startswith("<!DOCTYPE html>")


async def test_non_inertia_request_skips_inertia_request_construction(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that middleware does not instantiate InertiaRequest for non-Inertia traffic."""

    call_count = {"count": 0}

    class GuardedInertiaRequest(InertiaRequest[Any, Any, Any]):
        def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
            call_count["count"] += 1
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("litestar_vite.inertia.middleware.InertiaRequest", GuardedInertiaRequest)

    @get("/")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"data": "value"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert call_count["count"] == 0


async def test_version_header_missing_allows_request(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that Inertia request without version header proceeds (initial load)."""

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
        # Inertia header present but no version (first visit)
        response = client.get("/", headers={InertiaHeaders.ENABLED.value: "true"})
        # Should proceed normally
        assert response.status_code == 200
        data = response.json()
        assert data["component"] == "Home"
        assert "version" in data  # Version is included in response


async def test_version_mismatch_on_different_path(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that version mismatch works correctly with different paths."""

    @get("/about", component="About")
    async def handler(request: Request[Any, Any, Any]) -> dict[str, Any]:
        return {"title": "About Page"}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/about", headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.VERSION.value: "stale-version"}
        )
        # Should redirect to the requested path
        assert response.status_code == 409
        assert response.headers[InertiaHeaders.LOCATION.value] == "http://testserver.local/about"


async def test_version_mismatch_preserves_query_string(
    inertia_plugin: InertiaPlugin,
    vite_plugin: VitePlugin,
    template_config: TemplateConfig,  # pyright: ignore[reportUnknownParameterType,reportMissingTypeArgument]
) -> None:
    """Test that version mismatch preserves query parameters in redirect."""

    @get("/search", component="Search")
    async def handler(request: Request[Any, Any, Any], q: FromQuery[str] = "") -> dict[str, Any]:
        return {"query": q}

    with create_test_client(
        route_handlers=[handler],
        template_config=template_config,
        plugins=[inertia_plugin, vite_plugin],
        middleware=[ServerSideSessionConfig().middleware],
        stores={"sessions": MemoryStore()},
    ) as client:
        response = client.get(
            "/search?q=test", headers={InertiaHeaders.ENABLED.value: "true", InertiaHeaders.VERSION.value: "old"}
        )
        assert response.status_code == 409
        location = response.headers[InertiaHeaders.LOCATION.value]
        assert "q=test" in location


async def test_inertia_middleware_is_asgi_middleware_and_bypasses_non_http_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """InertiaMiddleware subclasses ASGIMiddleware and skips non-HTTP scopes cleanly."""
    middleware = InertiaMiddleware()
    assert isinstance(middleware, ASGIMiddleware)

    constructed = False

    class GuardedInertiaRequest(InertiaRequest[Any, Any, Any]):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            nonlocal constructed
            constructed = True
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("litestar_vite.inertia.middleware.InertiaRequest", GuardedInertiaRequest)

    downstream_called = False

    async def downstream(_scope: Scope, _receive: Receive, _send: Send) -> None:
        nonlocal downstream_called
        downstream_called = True

    wrapped = middleware(downstream)
    ws_scope = cast(
        "Scope", {"type": "websocket", "path": "/ws", "headers": [(b"x-inertia", b"true")], "route_handler": None}
    )

    async def receive() -> dict[str, Any]:
        return {}

    async def send(_message: dict[str, Any]) -> None:
        return None

    await wrapped(ws_scope, cast("Receive", receive), cast("Send", send))

    assert downstream_called is True
    assert constructed is False


def test_version_mismatch_ignored_for_query_method() -> None:
    """RFC 10008 QUERY requests carry bodies and must not trigger 409 GET-only version redirects."""
    scope = cast(
        "Scope",
        {
            "type": "http",
            "method": "QUERY",
            "path": "/search",
            "headers": [(b"x-inertia", b"true"), (b"x-inertia-version", b"stale-version")],
        },
    )
    request: InertiaRequest[Any, Any, Any] = InertiaRequest(scope=scope)

    assert redirect_on_asset_version_mismatch(request) is None
