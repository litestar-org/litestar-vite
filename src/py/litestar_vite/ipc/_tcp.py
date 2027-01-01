"""HTTP transport for communicating with Vite's development SSR middleware."""

from typing import TYPE_CHECKING, Any, cast

import anyio

from litestar_vite._http import (
    create_async_http_client,
    format_http_url,
    infer_http_backend,
    load_http_module,
    resolve_http_backend,
)
from litestar_vite.ipc._base import BaseIPCTransport, IPCError, IPCTimeoutError
from litestar_vite.plugin._utils import get_bridge_proxy_token

if TYPE_CHECKING:
    from litestar_vite._http import HttpBackend

__all__ = ("TCPStreamIPCTransport",)


class TCPStreamIPCTransport(BaseIPCTransport):
    """Send development SSR RPC requests through a pooled HTTP client."""

    __slots__ = ("_client", "_host", "_http_backend", "_path", "_port", "_proxy_token", "_scheme", "_url")

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5173,
        path: str = "/__litestar_ssr__",
        *,
        scheme: str = "http",
        proxy_token: str | None = None,
        http_backend: "HttpBackend" = "httpx",
    ) -> None:
        """Configure the Vite SSR endpoint, including HTTPS when enabled."""
        self._url = format_http_url(scheme=scheme, host=host, port=port, path=path)
        self._host = host
        self._port = port
        self._path = path if path.startswith("/") else f"/{path}"
        self._scheme = scheme
        self._proxy_token = proxy_token
        self._http_backend: HttpBackend = resolve_http_backend(http_backend)
        self._client: Any | None = None

    @property
    def host(self) -> str:
        """Return the target hostname or IP address."""
        return self._host

    @property
    def port(self) -> int:
        """Return the target TCP port."""
        return self._port

    @property
    def path(self) -> str:
        """Return the configured HTTP endpoint path."""
        return self._path

    @property
    def scheme(self) -> str:
        """Return the endpoint protocol."""
        return self._scheme

    @property
    def is_running(self) -> bool:
        """Return True because connections are established lazily on the next request."""
        return True

    async def start(self) -> None:
        """Initialize the client connection pool if needed."""
        if self._client is None or self._client.is_closed:
            self._client = create_async_http_client(self._http_backend, trust_env=False)

    async def close(self) -> None:
        """Release pooled connections."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def send_request(self, payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
        """Send an RPC request within a total deadline and validate its response.

        Raises:
            IPCTimeoutError: The request exceeded its total deadline.
            IPCError: The connection failed or the server returned an invalid response.
        """
        token = self._proxy_token if self._proxy_token is not None else get_bridge_proxy_token()
        headers = {"X-Litestar-Proxy-Token": token} if token else None
        try:
            with anyio.fail_after(timeout):
                await self.start()
                client = cast("Any", self._client)
                backend = infer_http_backend(client, self._http_backend)
                mod = load_http_module(backend)
                try:
                    response = await client.post(self._url, json=payload, headers=headers, timeout=timeout)
                except (TimeoutError, mod.TimeoutException) as exc:
                    msg = f"TCP request to {self._host}:{self._port} timed out after {timeout} seconds"
                    raise IPCTimeoutError(msg) from exc
                except mod.HTTPError as exc:
                    msg = f"TCP connection error to {self._host}:{self._port}: {exc}"
                    raise IPCError(msg) from exc
                if response.status_code != 200:
                    msg = f"Upstream SSR server returned HTTP {response.status_code}: {response.text}"
                    raise IPCError(msg)
                try:
                    result = response.json()
                except ValueError as exc:
                    msg = "SSR server returned invalid JSON"
                    raise IPCError(msg) from exc
                if not isinstance(result, dict) or ("result" not in result and "error" not in result):
                    msg = "SSR server response must be an object containing result or error"
                    raise IPCError(msg)
                return cast("dict[str, Any]", result)
        except TimeoutError as exc:
            msg = f"TCP request to {self._host}:{self._port} timed out after {timeout} seconds"
            raise IPCTimeoutError(msg) from exc
