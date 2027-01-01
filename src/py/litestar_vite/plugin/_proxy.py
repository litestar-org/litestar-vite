"""HTTP/WebSocket proxy middleware and HMR handlers."""

import ipaddress
import re
import time
from collections.abc import AsyncGenerator, Awaitable
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import unquote, urlsplit

import anyio
import websockets
from litestar import Request, Response, WebSocket
from litestar.enums import ScopeType
from litestar.exceptions import WebSocketDisconnect
from litestar.middleware import ASGIMiddleware

from litestar_vite._compat import build_middleware_constraints
from litestar_vite._http import infer_http_backend, load_http_module, resolve_http_backend
from litestar_vite.plugin._utils import (
    console,
    create_proxy_client,
    is_litestar_route,
    is_proxy_debug,
    normalize_prefix,
)
from litestar_vite.utils import read_hotfile_url

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from litestar.response.base import ASGIResponse
    from litestar.types import ASGIApp, Receive, Scope, Send
    from websockets.typing import Subprotocol

    from litestar_vite._http import HttpBackend
    from litestar_vite.plugin import VitePlugin

_DISCONNECT_EXCEPTIONS = (WebSocketDisconnect, anyio.ClosedResourceError, websockets.ConnectionClosed)

_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE", "QUERY"})

_PROXY_HEADER_SCOPE_TYPES = frozenset({ScopeType.HTTP, ScopeType.WEBSOCKET})

_PROXY_ALLOW_PREFIXES: tuple[str, ...] = (
    "/@vite",
    "/@id/",
    "/@fs/",
    "/@react-refresh",
    "/@vite/client",
    "/@vite/env",
    "/vite-hmr",
    "/__vite_ping",
    "/node_modules/",
    "/@analogjs/",
)

_PROXY_ALLOW_SUFFIXES: tuple[str, ...] = (
    ".js",
    ".cjs",
    ".mjs",
    ".ts",
    ".cts",
    ".mts",
    ".jsx",
    ".tsx",
    ".vue",
    ".svelte",
    ".astro",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".html",
    ".json",
    ".xml",
    ".txt",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".avif",
    ".bmp",
    ".webp",
    ".map",
    ".ico",
    ".webmanifest",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".otf",
    ".wasm",
    ".mp4",
    ".webm",
    ".ogg",
    ".mp3",
    ".wav",
    ".flac",
    ".aac",
)

_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
})

_WS_REQUEST_SKIP_HEADERS = _HOP_BY_HOP_HEADERS | {
    "authorization",
    "cookie",
    "host",
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-protocol",
    "sec-websocket-extensions",
}

_HOTFILE_REVALIDATE_TTL_SECONDS = 0.3

_BLOCKED_PROXY_SEGMENTS: "frozenset[str]" = frozenset({".litestar.json", ".env", ".git"})

_NO_CONNECTION_TOKENS: "frozenset[str]" = frozenset()

_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$"
)
_INVALID_AUTHORITY_CHARS = frozenset(",/\\@?#")
_VALID_FORWARDED_SCHEMES = frozenset({"http", "https", "ws", "wss"})
_WS_SCHEME_MAP: dict[str, str] = {"https": "wss", "http": "ws", "ws": "ws", "wss": "wss"}


def _parse_authority_port(port_str: str) -> int | None:
    """Parse an ASCII TCP port string in the range 1..65535.

    Args:
        port_str: Raw port substring following ``:`` in an authority.

    Returns:
        The integer port when valid, or ``None`` otherwise.
    """
    if not (port_str and port_str.isascii() and port_str.isdigit()):
        return None
    port = int(port_str)
    return port if 1 <= port <= 65535 else None


def _parse_ipv6_authority(candidate: str) -> tuple[str, int | None] | None:
    """Parse a bracketed IPv6 authority with optional ``:port`` suffix.

    Args:
        candidate: Pre-validated authority string starting with ``[``.

    Returns:
        A ``(canonical_bracketed_ipv6, port)`` tuple when valid, or ``None`` otherwise.
    """
    end_idx = candidate.find("]")
    inner = candidate[1:end_idx] if end_idx != -1 else ""
    if end_idx == -1 or "%" in inner:
        return None
    try:
        ip = ipaddress.IPv6Address(inner)
    except ValueError:
        return None
    if ip.scope_id is not None:
        return None
    remainder = candidate[end_idx + 1 :]
    if not remainder:
        return (f"[{ip.compressed}]", None)
    port = _parse_authority_port(remainder[1:]) if remainder.startswith(":") else None
    return (f"[{ip.compressed}]", port) if port is not None else None


def _parse_authority(value: str) -> tuple[str, int | None] | None:
    """Parse and canonicalize a single RFC 9110 authority (host with optional port).

    Strips leading and trailing HTTP optional whitespace (spaces and tabs), rejects
    multi-value lists, path/userinfo/query/fragment delimiters, whitespace, and control
    characters, and returns a normalized ``(host, port)`` tuple or ``None`` if invalid.

    Bracketed IPv6 literals are parsed without zone identifiers and canonicalized via
    ``ipaddress.IPv6Address.compressed`` so equivalent IPv6 authorities compare equal.

    Args:
        value: Raw authority string from a ``Host`` or ``X-Forwarded-Host`` header.

    Returns:
        A ``(canonical_host, port)`` tuple when valid, or ``None`` otherwise.
    """
    candidate = value.strip(" \t")
    if not candidate or any(
        ord(ch) <= 0x20 or ord(ch) == 0x7F or ch.isspace() or ch in _INVALID_AUTHORITY_CHARS for ch in candidate
    ):
        return None

    if candidate.startswith("["):
        return _parse_ipv6_authority(candidate)

    if candidate.count(":") > 1:
        return None

    port: int | None
    if ":" in candidate:
        host, port_str = candidate.split(":", 1)
        port = _parse_authority_port(port_str)
        if port is None:
            return None
    else:
        host = candidate
        port = None

    return (host.lower(), port) if 0 < len(host) <= 253 and _HOSTNAME_RE.match(host) is not None else None


def _normalize_header_key(raw_key: Any) -> str:
    """Normalize a raw header key to a lower-cased string."""
    if isinstance(raw_key, bytes):
        return raw_key.decode("latin-1").lower()
    return str(raw_key).lower()


def _normalize_header_value(raw_value: Any) -> str:
    """Normalize a raw header value to a string."""
    if isinstance(raw_value, bytes):
        return raw_value.decode("latin-1")
    return str(raw_value)


def _collect_connection_tokens(headers: Any) -> "frozenset[str]":
    """Collect header names listed in Connection headers.

    Returns:
        A frozenset of the additional lower-cased header names to treat as hop-by-hop, or the
        shared ``_NO_CONNECTION_TOKENS`` sentinel when no ``Connection`` header is present (the
        common case) so callers can skip copying the base skip-set into a mutable set.
    """
    tokens: "set[str] | None" = None
    for key, value in headers:
        if _normalize_header_key(key) == "connection":
            if tokens is None:
                tokens = set()
            tokens.update(token.strip().lower() for token in _normalize_header_value(value).split(",") if token.strip())
    return frozenset(tokens) if tokens else _NO_CONNECTION_TOKENS


def _extract_request_headers(headers: Any, extra_skip_headers: "frozenset[str] | None" = None) -> list[tuple[str, str]]:
    """Extract request headers, excluding hop-by-hop and optional additional skip headers.

    ``extra_skip_headers``, when given, must already be a normalized (lower-cased) frozenset
    constant (e.g. ``_WS_REQUEST_SKIP_HEADERS``) -- this hot-path function trusts the caller
    and does no per-call re-normalization or frozenset re-allocation for the base skip set. A
    mutable copy is made only when the request actually carries dynamic ``Connection`` tokens
    (RFC 7230 §6.1), which is the uncommon case; otherwise the frozenset is used directly for
    membership tests.
    """
    if not headers:
        return []

    skip = extra_skip_headers if extra_skip_headers is not None else _HOP_BY_HOP_HEADERS

    connection_tokens = _collect_connection_tokens(headers)
    hop_by_hop: "frozenset[str] | set[str]" = skip | connection_tokens if connection_tokens else skip

    filtered: list[tuple[str, str]] = []
    for key, value in headers:
        normalized_key = _normalize_header_key(key)
        if normalized_key in hop_by_hop:
            continue
        filtered.append((str(key) if isinstance(key, str) else key.decode("latin-1"), _normalize_header_value(value)))

    return filtered


def _extract_proxy_response_headers(headers: Any) -> list[tuple[bytes, bytes]]:
    """Extract response headers while preserving duplicates and filtering hop-by-hop headers.

    Uses the same hop-by-hop header set as request filtering, plus any headers
    dynamically listed in the Connection header (RFC 7230 §6.1).

    Returns:
        A list of (header_name, header_value) tuples.
    """
    raw_items = headers.raw if hasattr(headers, "raw") else headers
    connection_tokens = _collect_connection_tokens(
        (key.decode("latin-1"), value.decode("latin-1")) for key, value in raw_items
    )
    hop_by_hop = _HOP_BY_HOP_HEADERS | connection_tokens if connection_tokens else _HOP_BY_HOP_HEADERS

    extracted: list[tuple[bytes, bytes]] = []
    for key, value in raw_items:
        lower_key = key.decode("latin-1").lower()
        if lower_key in hop_by_hop:
            continue
        extracted.append((lower_key.encode("latin-1"), value))

    return extracted


async def _stream_request_body(receive: "Callable[[], Awaitable[dict[str, Any]]]") -> AsyncGenerator[bytes, None]:
    """Stream request body chunks from ASGI receive events.

    Yields:
        An async generator of bytes.
    """
    while True:
        event = await receive()
        if event.get("type") != "http.request":
            continue
        body = event.get("body", b"")
        if body:
            yield cast("bytes", body)
        if not event.get("more_body", False):
            return


async def _proxy_http_request(
    url: str,
    method: str,
    headers: list[tuple[str, str]],
    request_body: "AsyncGenerator[bytes, None] | bytes | None",
    send: "Callable[[dict[str, Any]], Any]",
    timeout_duration: float = 30.0,
    error_status: int = 502,
    error_message: str | None = None,
    client: Any | None = None,
    http2: bool = True,
    http_backend: "HttpBackend" = "httpx",
) -> None:
    """Forward HTTP with pooled connections and per-operation inactivity timeouts.

    The selected HTTP backend handles HTTP framing and informational responses.
    Raw response bytes retain their Content-Encoding so browsers can decode
    compressed assets. If an upstream HTTP error occurs after
    ``http.response.start`` has been sent, the exception is re-raised to abort
    the downstream response instead of reporting truncated data as complete.
    """
    resolved_backend = (
        infer_http_backend(client, http_backend) if client is not None else resolve_http_backend(http_backend)
    )
    mod = load_http_module(resolved_backend)
    response_started = False
    async with AsyncExitStack() as stack:
        active_client: Any
        if client is None:
            active_client = create_proxy_client(http2=http2, http_backend=resolved_backend)
            await stack.enter_async_context(active_client)
        else:
            active_client = client

        try:
            async with active_client.stream(
                method, url, headers=headers, content=request_body, timeout=timeout_duration, follow_redirects=False
            ) as response:
                await send({
                    "type": "http.response.start",
                    "status": response.status_code,
                    "headers": _extract_proxy_response_headers(response.headers),
                })
                response_started = True
                async for chunk in response.aiter_raw():
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
                await send({"type": "http.response.body", "body": b"", "more_body": False})
        except mod.HTTPError as exc:
            if response_started:
                raise
            is_connect = isinstance(exc, mod.ConnectError)
            status = error_status if is_connect else 502
            message = error_message if is_connect else None
            await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain")]})
            await send({
                "type": "http.response.body",
                "body": (message or f"Upstream error: {exc}").encode("utf-8"),
                "more_body": False,
            })


class TrustedHosts:
    """Container for trusted proxy hosts and networks.

    Provides efficient lookup for IP addresses and CIDR networks.
    Following Uvicorn's security model for proxy header validation.

    Supports:
        - Wildcard "*" to trust all hosts (for controlled environments)
        - IPv4 addresses: "192.168.1.1"
        - IPv6 addresses: "::1"
        - CIDR notation: "10.0.0.0/8", "fd00::/8"
        - Literals for non-IP hosts (e.g., Unix socket paths)
    """

    __slots__ = ("always_trust", "trusted_hosts", "trusted_literals", "trusted_networks")

    def __init__(self, trusted_hosts: "list[str] | str") -> None:
        """Initialize trusted hosts container.

        Args:
            trusted_hosts: A single host, comma-separated string, or list of hosts.
                Use "*" to trust all hosts (only in controlled environments).
        """
        self.always_trust: bool = trusted_hosts in ("*", ["*"])
        self.trusted_literals: set[str] = set()
        self.trusted_hosts: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
        self.trusted_networks: set[ipaddress.IPv4Network | ipaddress.IPv6Network] = set()

        if not self.always_trust:
            hosts_list: list[str]
            if isinstance(trusted_hosts, str):
                hosts_list = [h.strip() for h in trusted_hosts.split(",") if h.strip()]
            else:
                hosts_list = trusted_hosts

            for host in hosts_list:
                if "/" in host:
                    try:
                        self.trusted_networks.add(ipaddress.ip_network(host, strict=False))
                    except ValueError:
                        self.trusted_literals.add(host)
                else:
                    try:
                        self.trusted_hosts.add(ipaddress.ip_address(host))
                    except ValueError:
                        self.trusted_literals.add(host)

    def __contains__(self, host: "str | None") -> bool:
        """Check if a host is trusted.

        Args:
            host: The host to check. Can be an IP address or literal.

        Returns:
            True if the host is trusted, False otherwise.
        """
        if not host:
            return False
        if self.always_trust:
            return True

        try:
            ip = ipaddress.ip_address(host)
            if ip in self.trusted_hosts:
                return True
            return any(ip in net for net in self.trusted_networks)
        except ValueError:
            return host in self.trusted_literals

    def get_trusted_client_host(self, x_forwarded_for: str) -> str:
        """Extract the real client IP from X-Forwarded-For header.

        The X-Forwarded-For header contains a comma-separated list of IPs.
        Each proxy appends the client IP to the list. We find the first
        untrusted host (reading from right to left) which is the real client.

        Args:
            x_forwarded_for: The X-Forwarded-For header value.

        Returns:
            The first untrusted host in the chain, or the original client
            if all hosts are trusted.
        """
        hosts = [h.strip() for h in x_forwarded_for.split(",") if h.strip()]

        if not hosts:
            return ""

        if self.always_trust:
            return hosts[0]

        for host in reversed(hosts):
            if host not in self:
                return host

        return hosts[0]


class ProxyHeadersMiddleware(ASGIMiddleware):
    """ASGI middleware for secure proxy header handling.

    Only processes X-Forwarded-* headers when the direct caller (scope["client"])
    is in the trusted hosts list. This prevents header spoofing attacks.

    Handles:
        - X-Forwarded-Proto: Sets scope["scheme"] (http/https/ws/wss)
        - X-Forwarded-For: Sets scope["client"] to the real client IP
        - X-Forwarded-Host: Optionally sets the Host header

    Security:
        Never blindly trusts headers from any client. Validates caller IP
        against trusted hosts before reading headers. Validates scheme values
        to only allow http/https/ws/wss.
    """

    scopes = (ScopeType.HTTP, ScopeType.WEBSOCKET, ScopeType.ASGI)
    constraints: Any = None

    def __init__(self, trusted_hosts: "list[str] | str" = "127.0.0.1", handle_forwarded_host: bool = True) -> None:
        """Initialize the proxy headers middleware.

        Args:
            trusted_hosts: Hosts to trust for X-Forwarded-* headers.
                Defaults to "127.0.0.1" (localhost only).
            handle_forwarded_host: Whether to handle X-Forwarded-Host header
                for Host header rewriting. Defaults to True.
        """
        self.trusted_hosts = TrustedHosts(trusted_hosts)
        self.handle_forwarded_host = handle_forwarded_host

    async def handle(self, scope: "Scope", receive: "Receive", send: "Send", next_app: "ASGIApp") -> None:
        """Process the request and apply proxy headers if trusted.

        Joins repeated ``X-Forwarded-For``, ``X-Forwarded-Proto``, and
        ``X-Forwarded-Host`` headers per RFC 9110 before applying them.

        Args:
            scope: The ASGI scope.
            receive: The receive callable.
            send: The send callable.
            next_app: The next ASGI application in the middleware stack.
        """
        scope_dict = cast("dict[str, Any]", scope)
        if scope_dict.get("type") not in _PROXY_HEADER_SCOPE_TYPES:
            await next_app(scope, receive, send)
            return

        client_addr = scope_dict.get("client")
        client_host = client_addr[0] if client_addr else None

        if client_host in self.trusted_hosts:
            raw_headers: list[tuple[bytes, bytes]] = list(scope_dict.get("headers", ()))
            xff_values: list[str] = []
            proto_values: list[str] = []
            host_values: list[str] = []
            for key, value in raw_headers:
                lower_key = key.lower()
                if lower_key == b"x-forwarded-for":
                    xff_values.append(value.decode("latin-1"))
                elif lower_key == b"x-forwarded-proto":
                    proto_values.append(value.decode("latin-1"))
                elif lower_key == b"x-forwarded-host":
                    host_values.append(value.decode("latin-1"))

            if proto_values:
                proto = ", ".join(proto_values).strip(" \t").lower()
                if proto in _VALID_FORWARDED_SCHEMES:
                    scope_dict["scheme"] = _WS_SCHEME_MAP[proto] if scope_dict["type"] == "websocket" else proto

            if xff_values:
                real_client = self.trusted_hosts.get_trusted_client_host(", ".join(xff_values))
                if real_client:
                    scope_dict["client"] = (real_client, 0)

            if self.handle_forwarded_host and host_values:
                candidate = ", ".join(host_values).strip(" \t")
                if _parse_authority(candidate) is not None:
                    scope_dict["headers"] = self._rewrite_host_header(raw_headers, candidate.encode("latin-1"))

        await next_app(scope, receive, send)

    @staticmethod
    def _rewrite_host_header(
        raw_headers: list[tuple[bytes, bytes]], forwarded_host: bytes
    ) -> list[tuple[bytes, bytes]]:
        """Replace the first ``Host`` header case-insensitively and drop duplicate ``Host`` headers.

        Appends a new ``host`` header when the original request did not carry one.

        Args:
            raw_headers: Original ASGI scope headers.
            forwarded_host: Validated ``Host`` header value encoded as Latin-1 bytes.

        Returns:
            Updated header list with a single normalized ``host`` entry.
        """
        new_headers: list[tuple[bytes, bytes]] = []
        host_replaced = False
        for key, value in raw_headers:
            if key.lower() == b"host":
                if not host_replaced:
                    new_headers.append((b"host", forwarded_host))
                    host_replaced = True
            else:
                new_headers.append((key, value))
        if not host_replaced:
            new_headers.append((b"host", forwarded_host))
        return new_headers


class ViteProxyMiddleware(ASGIMiddleware):
    """ASGI middleware to proxy Vite dev HTTP traffic to internal Vite server.

    HTTP requests use the configured HTTP client backend with connection pooling
    and optional HTTP/2 support. WebSocket traffic (used by Vite HMR) is handled
    by a dedicated WebSocket route handler created by create_vite_hmr_handler().

    The middleware reads the Vite server URL from the hotfile dynamically,
    ensuring it always connects to the correct Vite server even if the port changes.
    """

    scopes = (ScopeType.HTTP, ScopeType.ASGI)

    def __init__(
        self,
        hotfile_path: Path,
        asset_url: "str | None" = None,
        resource_dir: "Path | None" = None,
        bundle_dir: "Path | None" = None,
        root_dir: "Path | None" = None,
        http2: bool = True,
        plugin: "VitePlugin | None" = None,
        http_backend: "HttpBackend | None" = None,
    ) -> None:
        self.hotfile_path = hotfile_path
        self._get_target_url = create_target_url_getter(None, hotfile_path, [None], debug_label="vite-proxy")
        self.asset_prefix = normalize_prefix(asset_url) if asset_url else "/"
        self.http2 = http2
        self._plugin = plugin
        self._http_backend: HttpBackend | None = (
            resolve_http_backend(http_backend) if http_backend is not None else None
        )
        self._proxy_allow_prefixes = normalize_proxy_prefixes(
            base_prefixes=_PROXY_ALLOW_PREFIXES,
            asset_url=asset_url,
            resource_dir=resource_dir,
            bundle_dir=bundle_dir,
            root_dir=root_dir,
        )

    def _get_target_base_url(self) -> str | None:
        """Resolve the upstream Vite server URL with mtime-revalidated caching.

        The hotfile is both the readiness signal and the upstream target. Its
        absence means "Vite is not running, fall through to static". When the
        hotfile is present, its contents are already the resolved dev-server URL
        from the frontend side, including scheme, normalized host, and port.

        Resolution order:
            1. Hotfile contents → upstream target.
            2. Missing hotfile → None.

        Returns:
            The Vite server URL or None if unavailable.
        """
        return self._get_target_url()

    async def handle(self, scope: "Scope", receive: "Receive", send: "Send", next_app: "ASGIApp") -> None:
        """Proxy eligible Vite dev-server HTTP requests and pass other requests through.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive callable.
            send: The ASGI send callable.
            next_app: The next ASGI application in the middleware stack.
        """
        scope_dict = cast("dict[str, Any]", scope)
        if scope_dict.get("type") != ScopeType.HTTP:
            await next_app(scope, receive, send)
            return

        path = scope_dict.get("path", "")
        should = self._should_proxy(path, scope)
        if is_proxy_debug():
            console.print(f"[dim][vite-proxy] {path} → proxy={should}[/]")
        if should:
            await self._proxy_http(scope_dict, receive, send, next_app)
            return
        await next_app(scope, receive, send)

    @staticmethod
    def _has_path_traversal(path: str) -> bool:
        """Check if a path contains directory traversal sequences."""
        return ".." in path or "\\" in path

    @staticmethod
    def _has_blocked_proxy_segment(path: str) -> bool:
        """Return True when ``path`` targets the bridge config, an env or Git file, or a dotfile.

        Dot-prefixed directories such as ``node_modules/.pnpm``, ``node_modules/.vite``,
        and ``.yarn`` stay proxied because package managers and Vite serve modules from
        them. Blocked names mirror Vite's default ``server.fs.deny`` entries plus the
        Litestar bridge file, and a dot-prefixed final segment is always refused.
        """
        segments = [segment.lower() for segment in path.split("/") if segment]
        if not segments:
            return False
        if any(segment in _BLOCKED_PROXY_SEGMENTS or segment.startswith(".env.") for segment in segments):
            return True
        return segments[-1].startswith(".")

    def _should_proxy(self, path: str, scope: "Scope") -> bool:
        decoded = unquote(path) if "%" in path else path
        double_decoded = unquote(decoded) if "%" in decoded else decoded

        if self._has_path_traversal(decoded) or self._has_path_traversal(double_decoded):
            return False

        if (
            self._has_blocked_proxy_segment(path)
            or self._has_blocked_proxy_segment(decoded)
            or self._has_blocked_proxy_segment(double_decoded)
        ):
            return False

        path_lower = path.lower()
        decoded_lower = decoded.lower()

        matches_prefix = decoded.startswith(self._proxy_allow_prefixes) or path.startswith(self._proxy_allow_prefixes)
        matches_suffix = decoded_lower.endswith(_PROXY_ALLOW_SUFFIXES) or path_lower.endswith(_PROXY_ALLOW_SUFFIXES)

        if not (matches_prefix or matches_suffix):
            return False

        scope_dict = cast("dict[str, Any]", scope)
        app = scope_dict.get("litestar_app") or scope_dict.get("app")
        if not app:
            return True

        return not (is_litestar_route(path, app) or is_litestar_route(decoded, app))

    async def _proxy_http(self, scope: dict[str, Any], receive: Any, send: Any, next_app: "ASGIApp") -> None:
        """Proxy a single HTTP request to the Vite dev server.

        The upstream response is streamed directly from Vite to the client. When
        the Vite hot file is absent, the request falls through to the next ASGI
        app so static files can serve built assets when they exist.
        """
        target_base_url = self._get_target_base_url()
        if target_base_url is None:
            await next_app(cast("Scope", scope), receive, send)
            return

        raw_path = scope.get("raw_path", b"").decode()
        proxied_path = raw_path
        if self.asset_prefix != "/" and not raw_path.startswith(self.asset_prefix):
            proxied_path = f"{self.asset_prefix.rstrip('/')}{raw_path}"

        resolved_backend: HttpBackend = (
            self._http_backend
            if self._http_backend is not None
            else resolve_http_backend(self._plugin.config.http_backend)
            if self._plugin is not None
            else "httpx"
        )
        await _proxy_http_scope(
            scope=scope,
            receive=receive,
            send=send,
            target_base_url=target_base_url,
            path_override=proxied_path,
            timeout_duration=10.0,
            client=self._plugin.proxy_client if self._plugin is not None else None,
            http2=self.http2,
            http_backend=resolved_backend,
        )


ProxyHeadersMiddleware.constraints = build_middleware_constraints(before=(ViteProxyMiddleware,))


async def _proxy_http_scope(
    *,
    scope: dict[str, Any],
    receive: Any,
    send: Any,
    target_base_url: str,
    timeout_duration: float,
    client: Any | None,
    http2: bool,
    http_backend: "HttpBackend" = "httpx",
    path_override: str | None = None,
    error_status: int = 502,
    error_message: str | None = None,
    debug_prefix: str | None = None,
) -> None:
    """Forward an ASGI HTTP scope to ``target_base_url`` using ``build_proxy_url``."""
    method = scope.get("method", "GET")
    raw_path = scope.get("raw_path", b"").decode()
    query_string = scope.get("query_string", b"").decode()
    url = build_proxy_url(target_base_url, path_override if path_override is not None else raw_path, query_string)

    if debug_prefix is not None and is_proxy_debug():
        console.print(f"[dim][{debug_prefix}] {method} {raw_path} → {url}[/]")

    headers = _extract_request_headers(scope.get("headers", []))
    request_body = _stream_request_body(receive) if method in _BODY_METHODS else None

    await _proxy_http_request(
        url=url,
        method=method,
        headers=headers,
        request_body=request_body,
        send=send,
        timeout_duration=timeout_duration,
        error_status=error_status,
        error_message=error_message,
        client=client,
        http2=http2,
        http_backend=http_backend,
    )


def build_hmr_target_url(hotfile_path: Path, scope: dict[str, Any], hmr_path: str, asset_url: str) -> "str | None":
    """Build the target WebSocket URL for Vite HMR proxy.

    Vite's HMR WebSocket listens at {base}{hmr.path}, so we preserve
    the full path including the asset prefix (e.g., /static/vite-hmr).

    Resolution order:
        1. Hotfile contents → upstream target.
        2. Missing hotfile → None.

    Returns:
        The target WebSocket URL or None if no source is available.
    """
    del asset_url
    try:
        hotfile_url = read_hotfile_url(hotfile_path)
    except FileNotFoundError:
        return None
    if not hotfile_url:
        return None

    ws_url = hotfile_url.replace("http://", "ws://").replace("https://", "wss://")
    original_path = scope.get("path", hmr_path)
    query_string = scope.get("query_string", b"").decode()

    target = f"{ws_url}{original_path}"
    if query_string:
        target = f"{target}?{query_string}"

    if is_proxy_debug():
        console.print(f"[dim][vite-hmr] Connecting: {target}[/]")

    return target


def extract_forward_headers(scope: dict[str, Any]) -> list[tuple[str, str]]:
    """Extract headers to forward, excluding WebSocket handshake and credential headers.

    Excludes protocol-specific headers that websockets library handles itself as well
    as ``cookie`` and ``authorization`` credentials. The sec-websocket-protocol header
    is also excluded since we handle subprotocols separately.

    Returns:
        A list of (header_name, header_value) tuples.
    """
    return _extract_request_headers(scope.get("headers", []), extra_skip_headers=_WS_REQUEST_SKIP_HEADERS)


def _normalize_origin_host(hostname: str) -> str | None:
    """Canonicalize an origin hostname, bracketing and compressing IPv6 literals.

    Args:
        hostname: Hostname extracted from a parsed ``Origin`` URL.

    Returns:
        Canonical host string matching ``_parse_authority`` output, or ``None`` if invalid.
    """
    if ":" not in hostname:
        return hostname.lower()
    if "%" in hostname:
        return None
    try:
        ip = ipaddress.IPv6Address(hostname)
    except ValueError:
        return None
    return f"[{ip.compressed}]" if ip.scope_id is None else None


def _parse_websocket_origin(raw_origin: str) -> tuple[str, int | None, int] | None:
    """Parse and canonicalize a WebSocket ``Origin`` header value.

    Args:
        raw_origin: Raw ``Origin`` header value.

    Returns:
        A ``(canonical_host, port, default_port)`` tuple when valid, or ``None`` otherwise.
    """
    origin = raw_origin.strip()
    if (
        not origin
        or origin.lower() == "null"
        or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in origin)
        or "?" in origin
        or "#" in origin
    ):
        return None

    try:
        parsed = urlsplit(origin)
        origin_port = parsed.port
    except ValueError:
        return None

    hostname = parsed.hostname
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.netloc.endswith(":")
        or hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != ""
        or parsed.query
        or parsed.fragment
    ):
        return None

    origin_host = _normalize_origin_host(hostname)
    if origin_host is None:
        return None

    origin_default_port = 443 if parsed.scheme == "https" else 80
    return (origin_host, origin_port, origin_default_port)


def _is_allowed_websocket_origin(scope: dict[str, Any]) -> bool:
    """Validate that a WebSocket handshake ``Origin`` header matches the request ``Host``.

    Non-browser clients and test scopes that omit ``Origin`` are allowed unless
    duplicate ``Host`` headers are present. When ``Origin`` is present, exactly one
    valid ``Origin`` and one valid ``Host`` header must be supplied and their
    canonical host and effective port must match.

    Args:
        scope: ASGI WebSocket connection scope dictionary.

    Returns:
        ``True`` if the WebSocket origin is allowed, ``False`` otherwise.
    """
    origins: list[str] = []
    hosts: list[str] = []
    for raw_key, raw_value in scope.get("headers", []):
        key = _normalize_header_key(raw_key)
        if key == "origin":
            origins.append(_normalize_header_value(raw_value))
        elif key == "host":
            hosts.append(_normalize_header_value(raw_value))
        if len(origins) > 1 or len(hosts) > 1:
            return False

    if not origins:
        return True

    parsed_origin = _parse_websocket_origin(origins[0])
    parsed_host = _parse_authority(hosts[0]) if len(hosts) == 1 else None
    if parsed_origin is None or parsed_host is None:
        return False

    origin_host, origin_port, origin_default_port = parsed_origin
    req_host, req_port = parsed_host
    if origin_host != req_host:
        return False

    return (
        (origin_port if origin_port is not None else origin_default_port) == req_port
        if req_port is not None
        else (origin_port is None or origin_port == origin_default_port)
    )


def extract_subprotocols(scope: dict[str, Any]) -> list[str]:
    """Extract WebSocket subprotocols from the request headers.

    Returns:
        A list of subprotocol strings.
    """
    for key, value in scope.get("headers", []):
        if _normalize_header_key(key) == "sec-websocket-protocol":
            return [p.strip() for p in _normalize_header_value(value).split(",") if p.strip()]
    return []


async def _run_websocket_proxy(socket: Any, upstream: Any) -> None:
    """Run bidirectional WebSocket proxy between client and upstream.

    Forwards both text (``str``) and binary (``bytes``) frames in both
    directions using raw ASGI ``socket.receive()`` messages so that frame
    type is preserved exactly as the browser sent it.

    Args:
        socket: The client WebSocket connection (Litestar WebSocket).
        upstream: The upstream WebSocket connection (websockets client).
    """

    async def client_to_upstream() -> None:
        """Forward messages from browser to Vite."""
        try:
            while True:
                message = await socket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                text_data = message.get("text")
                if text_data is not None:
                    await upstream.send(text_data)
                    continue
                bytes_data = message.get("bytes")
                if bytes_data is not None:
                    await upstream.send(bytes_data)
        except (WebSocketDisconnect, anyio.ClosedResourceError, websockets.ConnectionClosed):
            pass
        finally:
            with suppress(websockets.ConnectionClosed):
                await upstream.close()

    async def upstream_to_client() -> None:
        """Forward messages from Vite to browser."""
        try:
            async for msg in upstream:
                if isinstance(msg, str):
                    await socket.send_text(msg)
                else:
                    await socket.send_bytes(msg)
        except (WebSocketDisconnect, anyio.ClosedResourceError, websockets.ConnectionClosed):
            pass
        finally:
            with suppress(anyio.ClosedResourceError, WebSocketDisconnect):
                await socket.close()

    async with anyio.create_task_group() as tg:
        tg.start_soon(client_to_upstream)
        tg.start_soon(upstream_to_client)


def create_vite_hmr_handler(hotfile_path: Path, hmr_path: str = "/static/vite-hmr", asset_url: str = "/static/") -> Any:
    """Create a WebSocket route handler for Vite HMR proxy.

    This handler proxies WebSocket connections from the browser to the Vite
    dev server for Hot Module Replacement (HMR) functionality.

    Args:
        hotfile_path: Path to the hotfile written by the Vite plugin.
        hmr_path: The path to register the WebSocket handler at.
        asset_url: The asset URL prefix to strip when connecting to Vite.

    Returns:
        A WebsocketRouteHandler that proxies HMR connections.
    """
    from litestar import websocket

    @websocket(path=hmr_path, opt={"exclude_from_auth": True})
    async def vite_hmr_proxy(socket: WebSocket[Any, Any, Any]) -> None:
        """Proxy WebSocket messages between browser and Vite dev server."""
        scope_dict = dict(socket.scope)
        if not _is_allowed_websocket_origin(scope_dict):
            await socket.close(code=1008, reason="Origin not allowed")
            return

        target = build_hmr_target_url(hotfile_path, scope_dict, hmr_path, asset_url)
        if target is None:
            console.print("[yellow][vite-hmr] Vite server not running[/]")
            await socket.close(code=1011, reason="Vite server not running")
            return

        headers = extract_forward_headers(scope_dict)
        subprotocols = extract_subprotocols(scope_dict)
        accept_subprotocol: str | None = subprotocols[0] if subprotocols else None
        typed_subprotocols: list[Subprotocol] = [cast("Subprotocol", p) for p in subprotocols]
        await socket.accept(subprotocols=accept_subprotocol)

        try:
            async with websockets.connect(
                target, additional_headers=headers, open_timeout=10, subprotocols=typed_subprotocols or None
            ) as upstream:
                if is_proxy_debug():
                    console.print("[dim][vite-hmr] ✓ Connected[/]")
                await _run_websocket_proxy(socket, upstream)
        except TimeoutError:
            if is_proxy_debug():
                console.print("[yellow][vite-hmr] Connection timeout[/]")
            with suppress(anyio.ClosedResourceError, WebSocketDisconnect):
                await socket.close(code=1011, reason="Vite HMR connection timeout")
        except OSError as exc:
            if is_proxy_debug():
                console.print(f"[yellow][vite-hmr] Connection failed: {exc}[/]")
            with suppress(anyio.ClosedResourceError, WebSocketDisconnect):
                await socket.close(code=1011, reason="Vite HMR connection failed")
        except WebSocketDisconnect:
            pass
        except BaseException as exc:
            exceptions: list[BaseException] | tuple[BaseException, ...] | None
            try:
                exceptions = cast("list[BaseException] | tuple[BaseException, ...]", exc.exceptions)  # type: ignore[attr-defined]
            except AttributeError:
                exceptions = None

            if exceptions is not None:
                if any(not isinstance(err, _DISCONNECT_EXCEPTIONS) for err in exceptions):
                    raise
                return

            if not isinstance(exc, _DISCONNECT_EXCEPTIONS):
                raise

    return vite_hmr_proxy


def create_disabled_vite_hmr_handlers(hmr_path: str = "/static/vite-hmr") -> list[Any]:
    """Create route handlers for stale Vite HMR clients.

    Production mode does not register the real HMR proxy, but browser tabs that
    loaded the dev client before a restart can keep reconnecting to the old HMR
    endpoint. Registering this explicit websocket route prevents those requests
    from matching the HTTP-only static files route and surfacing as a Litestar
    routing ``KeyError``. A matching HTTP 404 route preserves the previous
    production response for accidental HTTP requests to the same path.

    Args:
        hmr_path: The path to register the stale HMR WebSocket handler at.

    Returns:
        Route handlers for HTTP and WebSocket traffic on the HMR path.
    """
    from litestar import get, websocket
    from litestar.exceptions import NotFoundException

    @get(path=hmr_path, opt={"exclude_from_auth": True}, include_in_schema=False)
    async def disabled_vite_hmr_http() -> None:
        msg = "Vite HMR is disabled"
        raise NotFoundException(msg)

    @websocket(path=hmr_path, opt={"exclude_from_auth": True})
    async def disabled_vite_hmr(socket: WebSocket[Any, Any, Any]) -> None:
        await socket.accept()
        await socket.close(code=1001, reason="Vite HMR is disabled")

    return [disabled_vite_hmr_http, disabled_vite_hmr]


def build_proxy_url(target_url: str, path: str, query: str) -> str:
    """Build the full proxy URL from target, path, and query string.

    Returns:
        The full URL as a string.
    """
    url = f"{target_url}{path}"
    return f"{url}?{query}" if query else url


def create_target_url_getter(
    target: "str | None",
    hotfile_path: "Path | None",
    cached_target: list["str | None"],
    *,
    debug_label: str = "ssr-proxy",
) -> "Callable[[], str | None]":
    """Create a function that returns the current target URL with mtime-revalidated caching.

    Re-stats the hotfile at most once per ``_HOTFILE_REVALIDATE_TTL_SECONDS`` (a monotonic-clock
    TTL); within that window the last resolved result -- including "no target" from a missing or
    unreadable hotfile -- is returned without touching the filesystem. A dev-server restart (new
    hotfile mtime) is still observed on the next check after the TTL elapses, so cached results
    are never permanently stale.

    Returns:
        A callable that returns the target URL or None if unavailable.
    """
    cached_mtime_ns: list[int | None] = [None]
    has_cached_result: list[bool] = [False]
    last_checked_at: list[float] = [0.0]

    def _get_target_url() -> str | None:
        if target is not None:
            return target.rstrip("/")
        if hotfile_path is None:
            return None

        now = time.monotonic()
        if has_cached_result[0] and (now - last_checked_at[0]) < _HOTFILE_REVALIDATE_TTL_SECONDS:
            return cached_target[0].rstrip("/") if cached_target[0] else None

        try:
            hotfile_stat = hotfile_path.stat()
        except (FileNotFoundError, OSError):
            cached_target[0] = None
            cached_mtime_ns[0] = None
            has_cached_result[0] = True
            last_checked_at[0] = now
            return None

        if has_cached_result[0] and cached_mtime_ns[0] == hotfile_stat.st_mtime_ns:
            last_checked_at[0] = now
            return cached_target[0].rstrip("/") if cached_target[0] else None

        try:
            cached_target[0] = read_hotfile_url(hotfile_path) or None
            if is_proxy_debug() and cached_target[0]:
                console.print(f"[dim][{debug_label}] Dynamic target: {cached_target[0]}[/]")
        except (FileNotFoundError, OSError):
            cached_target[0] = None

        cached_mtime_ns[0] = hotfile_stat.st_mtime_ns
        has_cached_result[0] = True
        last_checked_at[0] = now
        return cached_target[0].rstrip("/") if cached_target[0] else None

    return _get_target_url


def create_hmr_target_getter(
    hotfile_path: "Path | None", cached_hmr_target: list["str | None"]
) -> "Callable[[], str | None]":
    """Create a function that returns the HMR target URL with mtime-revalidated caching.

    Resolution order:
        1. ``<hotfile>.hmr`` sibling file — JS writes the HMR clientPort
           override here; this MUST win when present (different port than the
           dev server's HTTP port for many configurations).
        2. Main hotfile contents — actual upstream target resolved by the
           frontend side, preserving scheme and normalized host.

    The ``.hmr`` sibling ``Path`` is built once here (not per call). Both candidates are
    re-stat'd at most once per ``_HOTFILE_REVALIDATE_TTL_SECONDS`` -- including when the
    ``.hmr`` sibling is absent (the common case) -- so a missing sibling does not cost a
    stat() on every proxied/HMR-connect request.

    Returns:
        A callable that returns the HMR target URL or None if unavailable.
    """
    if hotfile_path is None:

        def _no_hmr_target_url() -> str | None:
            return None

        return _no_hmr_target_url

    hmr_path = Path(f"{hotfile_path}.hmr")
    cached_mtime_ns: list[int | None] = [None]
    cached_path: list[Path | None] = [None]
    has_cached_result: list[bool] = [False]
    last_checked_at: list[float] = [0.0]

    def _get_hmr_target_url() -> str | None:
        now = time.monotonic()
        if has_cached_result[0] and (now - last_checked_at[0]) < _HOTFILE_REVALIDATE_TTL_SECONDS:
            return cached_hmr_target[0].rstrip("/") if cached_hmr_target[0] else None

        for candidate, label in ((hmr_path, "HMR target"), (hotfile_path, "HMR target fallback")):
            try:
                candidate_stat = candidate.stat()
            except (FileNotFoundError, OSError):
                continue

            if (
                has_cached_result[0]
                and cached_path[0] == candidate
                and cached_mtime_ns[0] == candidate_stat.st_mtime_ns
            ):
                last_checked_at[0] = now
                return cached_hmr_target[0].rstrip("/") if cached_hmr_target[0] else None

            try:
                url = read_hotfile_url(candidate)
            except (FileNotFoundError, OSError):
                continue
            if not url:
                continue

            cached_path[0] = candidate
            cached_mtime_ns[0] = candidate_stat.st_mtime_ns
            cached_hmr_target[0] = url
            has_cached_result[0] = True
            last_checked_at[0] = now
            if is_proxy_debug():
                console.print(f"[dim][ssr-proxy] {label}: {url}[/]")
            return url.rstrip("/")

        cached_path[0] = None
        cached_mtime_ns[0] = None
        cached_hmr_target[0] = None
        has_cached_result[0] = True
        last_checked_at[0] = now
        return None

    return _get_hmr_target_url


async def _handle_ssr_websocket_proxy(
    socket: Any, ws_url: str, headers: list[tuple[str, str]], typed_subprotocols: "list[Subprotocol]"
) -> None:
    """Handle the WebSocket proxy connection to SSR framework.

    Args:
        socket: The client WebSocket connection.
        ws_url: The upstream WebSocket URL.
        headers: Headers to forward.
        typed_subprotocols: WebSocket subprotocols.
    """
    try:
        async with websockets.connect(
            ws_url, additional_headers=headers, open_timeout=10, subprotocols=typed_subprotocols or None
        ) as upstream:
            if is_proxy_debug():
                console.print("[dim][ssr-proxy-ws] ✓ Connected[/]")
            await _run_websocket_proxy(socket, upstream)
    except TimeoutError:
        if is_proxy_debug():
            console.print("[yellow][ssr-proxy-ws] Connection timeout[/]")
        with suppress(anyio.ClosedResourceError, WebSocketDisconnect):
            await socket.close(code=1011, reason="SSR HMR connection timeout")
    except OSError as exc:
        if is_proxy_debug():
            console.print(f"[yellow][ssr-proxy-ws] Connection failed: {exc}[/]")
        with suppress(anyio.ClosedResourceError, WebSocketDisconnect):
            await socket.close(code=1011, reason="SSR HMR connection failed")
    except (WebSocketDisconnect, websockets.ConnectionClosed, anyio.ClosedResourceError):
        pass


async def _proxy_ssr_websocket_from_socket(
    socket: Any, get_target_url: "Callable[[], str | None]", get_hmr_target_url: "Callable[[], str | None]"
) -> None:
    """Resolve and proxy an SSR HMR WebSocket from a Litestar socket."""
    scope_dict = dict(socket.scope)
    if not _is_allowed_websocket_origin(scope_dict):
        await socket.close(code=1008, reason="Origin not allowed")
        return

    target_url = get_hmr_target_url() or get_target_url()
    if target_url is None:
        await socket.close(code=1011, reason="SSR server not running")
        return

    ws_target = target_url.replace("http://", "ws://").replace("https://", "wss://")
    ws_path = str(scope_dict.get("path", "/"))
    query_bytes = cast("bytes", scope_dict.get("query_string", b""))
    ws_url = build_proxy_url(ws_target, ws_path, query_bytes.decode("utf-8") if query_bytes else "")

    if is_proxy_debug():
        console.print(f"[dim][ssr-proxy-ws] {ws_path} → {ws_url}[/]")

    headers = extract_forward_headers(scope_dict)
    subprotocols = extract_subprotocols(scope_dict)
    typed_subprotocols: list[Subprotocol] = [cast("Subprotocol", p) for p in subprotocols]
    accept_subprotocol: str | None = subprotocols[0] if subprotocols else None
    await socket.accept(subprotocols=accept_subprotocol)
    await _handle_ssr_websocket_proxy(socket, ws_url, headers, typed_subprotocols)


class SSRProxyMiddleware(ASGIMiddleware):
    """ASGI middleware that proxies HTTP traffic to an SSR framework dev server.

    Used in framework mode (Astro / Nuxt / SvelteKit / Angular CLI). Any path that does
    not match a Litestar-registered route is proxied to the framework dev server. Litestar
    routes (API endpoints, ``/``, ``/favicon.ico`` defined by the user) are served by Litestar.

    Falls back to the next ASGI app when the framework dev server is unavailable, mirroring
    ``ViteProxyMiddleware`` post-#248 behavior.

    HTTP only. WebSocket HMR proxying is handled by ``create_ssr_ws_proxy_handler``.
    """

    scopes = (ScopeType.HTTP, ScopeType.ASGI)

    def __init__(
        self,
        target: "str | None" = None,
        hotfile_path: "Path | None" = None,
        http2: bool = True,
        plugin: "VitePlugin | None" = None,
        http_backend: "HttpBackend | None" = None,
    ) -> None:
        self._http2 = http2
        self._plugin = plugin
        self._http_backend: HttpBackend | None = (
            resolve_http_backend(http_backend) if http_backend is not None else None
        )
        self._get_target_url = create_target_url_getter(target, hotfile_path, [target])

    def _get_target_base_url(self) -> "str | None":
        """Resolve the framework dev server URL.

        Returns:
            The framework dev server URL, or None when unavailable.
        """
        return self._get_target_url()

    def _should_proxy(self, scope: "Scope") -> bool:
        """Return True when the request should be proxied to the framework dev server.

        Falls through (returns False) when:

        - The path matches any Litestar-registered route (user handler, /schema, /static, ...).
        - Path traversal sequences are present (defensive).

        Returns:
            True when the request should be proxied, otherwise False.
        """
        scope_dict = cast("dict[str, Any]", scope)
        path = cast("str", scope_dict.get("path", ""))

        decoded = unquote(path) if "%" in path else path
        if ".." in decoded or "\\" in decoded:
            return False

        app = scope_dict.get("litestar_app") or scope_dict.get("app")
        if app is None:
            return True

        return not (is_litestar_route(path, app) or is_litestar_route(decoded, app))

    async def handle(self, scope: "Scope", receive: "Receive", send: "Send", next_app: "ASGIApp") -> None:
        """Proxy unmatched HTTP requests to the SSR framework dev server.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive callable.
            send: The ASGI send callable.
            next_app: The next ASGI application in the middleware stack.
        """
        scope_dict = cast("dict[str, Any]", scope)
        if scope_dict.get("type") != ScopeType.HTTP:
            await next_app(scope, receive, send)
            return

        if not self._should_proxy(scope):
            await next_app(scope, receive, send)
            return

        target_base_url = self._get_target_base_url()
        if target_base_url is None:
            await next_app(scope, receive, send)
            return

        await self._proxy_http(scope_dict, receive, send, target_base_url)

    async def _proxy_http(self, scope: dict[str, Any], receive: Any, send: Any, target_base_url: str) -> None:
        resolved_backend: HttpBackend = (
            self._http_backend
            if self._http_backend is not None
            else resolve_http_backend(self._plugin.config.http_backend)
            if self._plugin is not None
            else "httpx"
        )
        await _proxy_http_scope(
            scope=scope,
            receive=receive,
            send=send,
            target_base_url=target_base_url,
            timeout_duration=30.0,
            error_status=503,
            error_message=f"SSR server not running at {target_base_url}",
            client=self._plugin.proxy_client if self._plugin is not None else None,
            http2=self._http2,
            http_backend=resolved_backend,
            debug_prefix="ssr-proxy",
        )


class _ProxyASGIResponse(Response[None]):
    """Slotted Response wrapper returning a raw proxy ASGI callable.

    Avoids annotating ``create_ssr_http_proxy_handler`` with ``-> "ASGIApp"``,
    which triggers Litestar 3's ``return_annotation is ASGIApp`` identity check,
    while accepting both Litestar 2 and Litestar 3 ``to_asgi_response`` call
    signatures.
    """

    __slots__ = ("_asgi_app",)

    def __init__(self, asgi_app: "ASGIApp") -> None:
        super().__init__(content=None)
        self._asgi_app = asgi_app

    def to_asgi_response(self, *args: Any, **kwargs: Any) -> "ASGIResponse":
        del args, kwargs
        return cast("ASGIResponse", self._asgi_app)


def create_ssr_http_proxy_handler(
    target: "str | None" = None,
    hotfile_path: "Path | None" = None,
    http2: bool = True,
    plugin: "VitePlugin | None" = None,
    paths: "list[str] | None" = None,
    http_backend: "HttpBackend | None" = None,
) -> Any:
    """Create an HTTP catch-all route handler that proxies to an SSR framework dev server.

    Used in framework mode (Astro / Nuxt / SvelteKit / Angular CLI). The handler claims
    ``/`` and ``/{path:path}`` for all HTTP methods so any path the user has not registered
    falls through to the framework's dev server. Litestar's routing dispatches the matched
    route directly, avoiding the 405 Method Not Allowed class that would result from a
    WebSocket-only ``/`` registration.

    The ``paths`` argument is the collision-avoidance lever: pass ``["/{path:path}"]``
    when the user has registered a handler at ``/`` so Litestar does not raise
    ``Handler already registered for path '/'`` at app construction.

    Args:
        target: Static target URL (for external dev servers with a known URL).
        hotfile_path: Path to the hotfile for dynamic target discovery.
        http2: Enable HTTP/2 for proxy connections.
        plugin: Optional VitePlugin reference.
        paths: Override the default HTTP paths; defaults to ``["/", "/{path:path}"]``.
        http_backend: Optional HTTP client backend override; defaults to
            ``plugin.config.http_backend`` when ``plugin`` is supplied, else ``"httpx"``.

    Returns:
        A Litestar HTTP route handler decorated with ``@route``.
    """
    from litestar import HttpMethod, route

    explicit_backend = resolve_http_backend(http_backend) if http_backend is not None else None
    if paths is None:
        paths = ["/", "/{path:path}"]

    cached_target: list[str | None] = [target]
    get_target_url = create_target_url_getter(target, hotfile_path, cached_target)

    http_methods: list[HttpMethod] = [
        HttpMethod.GET,
        HttpMethod.POST,
        HttpMethod.PUT,
        HttpMethod.PATCH,
        HttpMethod.DELETE,
        HttpMethod.HEAD,
        HttpMethod.OPTIONS,
    ]
    if (query_method := getattr(HttpMethod, "QUERY", None)) is not None:
        http_methods.append(query_method)

    @route(
        path=paths,
        http_method=http_methods,
        name="ssr_proxy_http",
        include_in_schema=False,
        opt={"exclude_from_auth": True},
    )
    async def http_proxy(request: Request[Any, Any, Any]) -> Response[Any]:
        """Proxy any HTTP request to the SSR framework dev server."""
        target_url = get_target_url()
        if target_url is None:
            return Response(content=b"SSR server not running", status_code=503, media_type="text/plain")

        req_path: str = request.url.path
        url = build_proxy_url(target_url, req_path, request.url.query or "")

        if is_proxy_debug():
            console.print(f"[dim][ssr-proxy] {request.method} {req_path} → {url}[/]")

        headers_to_forward = _extract_request_headers(request.headers.items())
        request_body = request.stream() if request.method in _BODY_METHODS else None
        resolved_backend: HttpBackend = (
            explicit_backend
            if explicit_backend is not None
            else resolve_http_backend(plugin.config.http_backend)
            if plugin is not None
            else "httpx"
        )

        async def asgi_proxy_app(_scope: "Scope", _receive: "Receive", send: "Send") -> None:
            del _scope, _receive
            await _proxy_http_request(
                url=url,
                method=request.method,
                headers=headers_to_forward,
                request_body=request_body,
                send=cast("Callable[[dict[str, Any]], Any]", send),
                timeout_duration=30.0,
                error_status=503,
                error_message=f"SSR server not running at {target_url}",
                client=plugin.proxy_client if plugin is not None else None,
                http2=http2,
                http_backend=resolved_backend,
            )

        return _ProxyASGIResponse(asgi_proxy_app)

    return http_proxy


def create_ssr_ws_proxy_handler(
    target: "str | None" = None, hotfile_path: "Path | None" = None, paths: "Sequence[str] | None" = None
) -> Any:
    """Create a WebSocket route handler that proxies HMR traffic to an SSR framework dev server.

    Used in framework mode for hot-module-reload WebSocket connections. ``paths`` defaults
    to ``["/", "/{path:path}"]`` to catch every HMR endpoint the framework might use; the
    HTTP catch-all from `create_ssr_http_proxy_handler` ensures HTTP requests at the
    same paths are dispatched to a real handler instead of returning 405.

    Args:
        target: Static target URL (for external dev servers with a known URL).
        hotfile_path: Path to the hotfile for dynamic target discovery.
        paths: Override the default WS paths.

    Returns:
        A Litestar WebSocket route handler decorated with ``@websocket``.
    """
    from litestar import websocket

    route_paths = ["/", "/{path:path}"] if paths is None else list(paths)

    cached_target: list[str | None] = [target]
    get_target_url = create_target_url_getter(target, hotfile_path, cached_target)
    get_hmr_target_url = create_hmr_target_getter(hotfile_path, [None])

    @websocket(path=route_paths, name="ssr_proxy_ws", opt={"exclude_from_auth": True})
    async def ws_proxy(socket: WebSocket[Any, Any, Any]) -> None:
        """Proxy WebSocket connections to the SSR framework dev server (HMR)."""
        await _proxy_ssr_websocket_from_socket(socket, get_target_url, get_hmr_target_url)

    return ws_proxy


def normalize_proxy_prefixes(
    base_prefixes: tuple[str, ...],
    asset_url: "str | None" = None,
    resource_dir: "Path | None" = None,
    bundle_dir: "Path | None" = None,
    root_dir: "Path | None" = None,
) -> tuple[str, ...]:
    prefixes: list[str] = list(base_prefixes)

    if asset_url:
        prefixes.append(normalize_prefix(asset_url))

    def _add_path(path: Path | str | None) -> None:
        if path is None:
            return
        p = Path(path)
        if root_dir and p.is_absolute():
            with suppress(ValueError):
                p = p.relative_to(root_dir)
        prefixes.append(normalize_prefix(str(p).replace("\\", "/")))

    _add_path(resource_dir)
    _add_path(bundle_dir)

    seen: set[str] = set()
    unique: list[str] = []
    for p in prefixes:
        if p not in seen:
            unique.append(p)
            seen.add(p)
    return tuple(unique)
