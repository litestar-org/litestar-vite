"""ASGI middleware enforcing Inertia.js asset version checks and `409 Conflict` reloads."""

from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from litestar.enums import ScopeType
from litestar.middleware import ASGIMiddleware

from litestar_vite.inertia.request import InertiaRequest
from litestar_vite.inertia.response import InertiaExternalRedirect
from litestar_vite.plugin import VitePlugin

if TYPE_CHECKING:
    from collections.abc import Iterable

    from litestar.types import ASGIApp, Receive, Scope, Send


_current_inertia_scope: ContextVar["Scope | None"] = ContextVar("current_inertia_scope", default=None)


class InertiaMiddleware(ASGIMiddleware):
    """Middleware for handling Inertia.js protocol requirements.

    This middleware:
    1. Detects version mismatches between client and server assets
    2. Returns 409 Conflict with X-Inertia-Location header when versions differ
    3. Triggers client-side hard refresh to reload the updated assets
    """

    scopes = (ScopeType.HTTP,)

    async def handle(self, scope: "Scope", receive: "Receive", send: "Send", next_app: "ASGIApp") -> None:
        """Enforce Inertia asset version checks and expose the current request scope.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive callable.
            send: The ASGI send callable.
            next_app: The next ASGI application in the middleware stack.
        """
        if scope["type"] != ScopeType.HTTP:
            await next_app(scope, receive, send)
            return

        token = _current_inertia_scope.set(scope)
        try:
            if not _is_inertia_request(scope["headers"]):
                await next_app(scope, receive, send)
                return

            request: InertiaRequest[Any, Any, Any] = InertiaRequest(scope=scope)
            redirect = redirect_on_asset_version_mismatch(request)
            if redirect is not None:
                response = redirect.to_asgi_response(app=None, request=request)  # pyright: ignore[reportUnknownMemberType]
                await response(scope, receive, send)
            else:
                await next_app(scope, receive, send)
        finally:
            _current_inertia_scope.reset(token)


def get_current_inertia_request() -> "InertiaRequest[Any, Any, Any] | None":
    """Return the current request from the Inertia middleware context."""
    scope = _current_inertia_scope.get()
    return InertiaRequest(scope=scope) if scope is not None else None


def _is_inertia_request(scope_headers: "Iterable[tuple[bytes, bytes]]") -> bool:
    """Return ``True`` when this request explicitly identifies as an Inertia request."""
    return any(key == b"x-inertia" and value == b"true" for key, value in scope_headers)


def redirect_on_asset_version_mismatch(request: "InertiaRequest[Any, Any, Any]") -> "InertiaExternalRedirect | None":
    """Return redirect response when client and server asset versions differ.

    The Inertia asset-version check applies to GET requests only. Non-GET
    requests must never be converted into a version-mismatch redirect, or the
    client downgrades the submission to a GET and the request body is lost.

    Returns:
        An InertiaExternalRedirect when versions differ on a GET, otherwise None.
    """
    if request.method != "GET":
        return None

    if not request.is_inertia:
        return None

    inertia_version = request.inertia_version
    if inertia_version is None:
        return None

    vite_plugin = request.app.plugins.get(VitePlugin)
    if inertia_version == vite_plugin.asset_loader.version_id:
        return None

    return InertiaExternalRedirect(request, redirect_to=str(request.url))
