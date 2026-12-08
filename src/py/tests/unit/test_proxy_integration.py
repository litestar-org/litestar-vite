"""Tests for ViteProxyMiddleware integration."""

from pathlib import Path
from typing import cast

import pytest
from litestar.types import Receive, Scope, Send

from litestar_vite.plugin import ViteProxyMiddleware
from litestar_vite.plugin import _proxy as proxy_module

pytestmark = pytest.mark.anyio


@pytest.fixture
def hotfile(tmp_path: Path) -> Path:
    """Create a hotfile with a test Vite server URL.

    Returns:
        The fixture value.
    """
    hotfile_path = tmp_path / "hot"
    hotfile_path.write_text("http://upstream")
    return hotfile_path


async def test_proxy_http_forwarding(monkeypatch: pytest.MonkeyPatch, hotfile: Path) -> None:
    """Ensure HTTP requests to Vite paths are proxied to the upstream server."""

    async def fake_proxy(*, send: Send, **_kwargs: object) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": [(b"x-upstream", b"1")]})
        await send({"type": "http.response.body", "body": b"from-upstream", "more_body": False})

    monkeypatch.setattr(proxy_module, "_proxy_http_request", fake_proxy)

    sent: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = cast(
        "Scope",
        {
            "type": "http",
            "path": "/@vite/client",
            "raw_path": b"/@vite/client",
            "query_string": b"",
            "headers": [],
            "method": "GET",
        },
    )

    async def downstream(_scope: Scope, _receive: Receive, _send: Send) -> None:
        return None

    middleware = ViteProxyMiddleware(hotfile_path=hotfile)
    app = middleware(downstream)
    await app(scope, cast("Receive", receive), cast("Send", send))
    statuses = [m for m in sent if m.get("type") == "http.response.start"]
    bodies = [m for m in sent if m.get("type") == "http.response.body"]
    assert statuses and statuses[0]["status"] == 200
    assert bodies and bodies[0]["body"] == b"from-upstream"


async def test_proxy_falls_through_when_hotfile_missing(tmp_path: Path) -> None:
    """Ensure middleware falls through when Vite server is not running."""
    hotfile_path = tmp_path / "nonexistent_hot"

    sent: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = cast(
        "Scope",
        {
            "type": "http",
            "path": "/@vite/client",
            "raw_path": b"/@vite/client",
            "query_string": b"",
            "headers": [],
            "method": "GET",
        },
    )

    async def downstream(_scope: Scope, _receive: Receive, _send: Send) -> None:
        await _send({"type": "http.response.start", "status": 404, "headers": []})
        await _send({"type": "http.response.body", "body": b"downstream", "more_body": False})

    middleware = ViteProxyMiddleware(hotfile_path=hotfile_path)
    app = middleware(downstream)
    await app(scope, cast("Receive", receive), cast("Send", send))
    statuses = [m for m in sent if m.get("type") == "http.response.start"]
    bodies = [m for m in sent if m.get("type") == "http.response.body"]
    assert statuses and statuses[0]["status"] == 404
    assert bodies and bodies[0]["body"] == b"downstream"
