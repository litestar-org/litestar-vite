"""Unit tests for UI component fragment engine, ComponentResponse, and Jinja2 integration."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from litestar import Litestar, get
from litestar.exceptions import ImproperlyConfiguredException
from litestar.params import FromPath
from litestar.testing import create_test_client

from litestar_vite.config import PathConfig, RuntimeConfig, ViteConfig
from litestar_vite.fragments import ComponentResponse, FragmentEngine, vite_fragment
from litestar_vite.ipc import BaseIPCTransport
from litestar_vite.plugin import VitePlugin


class _StubFragmentTransport(BaseIPCTransport):
    """In-memory IPC transport stub for testing fragment rendering."""

    def __init__(self, response: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self._response = response or {"result": {"html": '<div class="card">Hello</div>'}}
        self._error = error
        self.requests: list[dict[str, Any]] = []

    @property
    def is_running(self) -> bool:
        return True

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def send_request(self, payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
        self.requests.append(payload)
        if self._error is not None:
            raise self._error
        return self._response


def test_fragment_engine_css_extraction_and_cycle_guard(tmp_path: Path) -> None:
    """Verify transitive CSS extraction from manifest.json with cycle detection and Windows path normalization."""
    config = ViteConfig(
        paths=PathConfig(root=tmp_path, resource_dir=Path("resources"), asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False),
    )
    loader = MagicMock()
    loader._is_hot_dev = False
    loader._manifest = {
        "resources/components/UserCard.vue": {
            "file": "assets/UserCard-123.js",
            "css": ["assets/UserCard-123.css"],
            "imports": ["_shared-abc.js"],
        },
        "_shared-abc.js": {
            "file": "assets/shared-abc.js",
            "css": ["assets/shared-abc.css"],
            "imports": ["resources/components/UserCard.vue"],
        },
    }
    del loader.get_component_css_urls
    del loader.generate_component_css_tags

    engine = FragmentEngine(config=config, asset_loader=loader, transport=_StubFragmentTransport())
    urls = engine.get_component_css_urls("components\\UserCard.vue")
    assert urls == ["/static/assets/UserCard-123.css", "/static/assets/shared-abc.css"]

    tags = engine.generate_component_css_tags("components/UserCard.vue", newline="\r\n")
    assert tags == (
        '<link rel="stylesheet" href="/static/assets/UserCard-123.css" />\r\n'
        '<link rel="stylesheet" href="/static/assets/shared-abc.css" />'
    )


def test_fragment_engine_dev_mode_omits_non_stylesheet_links(tmp_path: Path) -> None:
    """Verify dev mode does not emit stylesheet links for .vue/.tsx modules to prevent MIME errors."""
    config = ViteConfig(paths=PathConfig(root=tmp_path, asset_url="/static/"), runtime=RuntimeConfig(dev_mode=True))
    loader = MagicMock()
    loader._is_hot_dev = True
    loader._vite_server_url = lambda p: f"http://127.0.0.1:5173/{p}"
    del loader.get_component_css_urls

    engine = FragmentEngine(config=config, asset_loader=loader, transport=_StubFragmentTransport())
    assert engine.get_component_css_urls("components/Counter.tsx") == []
    assert engine.get_component_css_urls("styles/theme.css") == ["http://127.0.0.1:5173/styles/theme.css"]


@pytest.mark.parametrize(
    ("css_urls", "newline", "expected"),
    [
        pytest.param([], "\n", "", id="empty-css-urls"),
        pytest.param(
            ["/static/assets/Card.css"],
            "\n",
            '<link rel="stylesheet" href="/static/assets/Card.css" />',
            id="standard-css-path",
        ),
        pytest.param(
            ['/static/assets/a"b<c>.css'],
            "\n",
            '<link rel="stylesheet" href="/static/assets/a&quot;b&lt;c&gt;.css" />',
            id="double-quote-and-angle-brackets",
        ),
        pytest.param(
            ["/static/assets/a.css?v=1&k='x'"],
            "\n",
            '<link rel="stylesheet" href="/static/assets/a.css?v=1&amp;k=&#x27;x&#x27;" />',
            id="ampersand-and-single-quote",
        ),
        pytest.param(
            ['/static/assets/a"b<c>.css', "/static/assets/a.css?v=1&k='x'"],
            "\r\n",
            (
                '<link rel="stylesheet" href="/static/assets/a&quot;b&lt;c&gt;.css" />\r\n'
                '<link rel="stylesheet" href="/static/assets/a.css?v=1&amp;k=&#x27;x&#x27;" />'
            ),
            id="multiple-urls-with-crlf",
        ),
    ],
)
def test_fragment_engine_generate_component_css_tags_escapes_urls(
    tmp_path: Path, css_urls: list[str], newline: str, expected: str
) -> None:
    """Verify generate_component_css_tags escapes HTML attribute characters in stylesheet URLs."""
    config = ViteConfig(paths=PathConfig(root=tmp_path, asset_url="/static/"))
    loader = MagicMock()
    loader.get_component_css_urls.return_value = css_urls
    del loader.generate_component_css_tags

    engine = FragmentEngine(config=config, asset_loader=loader, transport=_StubFragmentTransport())
    assert engine.generate_component_css_tags("components/Card.vue", newline=newline) == expected


def test_fragment_engine_generate_component_css_tags_delegates_to_loader(tmp_path: Path) -> None:
    """Verify generate_component_css_tags delegates when the asset loader defines the method."""
    config = ViteConfig(paths=PathConfig(root=tmp_path, asset_url="/static/"))
    loader = MagicMock()
    loader.generate_component_css_tags.return_value = '<link rel="stylesheet" href="/delegated.css" />'

    engine = FragmentEngine(config=config, asset_loader=loader, transport=_StubFragmentTransport())
    assert (
        engine.generate_component_css_tags("components/Card.vue") == '<link rel="stylesheet" href="/delegated.css" />'
    )
    loader.generate_component_css_tags.assert_called_once_with("components/Card.vue")


@pytest.mark.anyio
async def test_fragment_engine_render_async_and_crlf_preservation(tmp_path: Path) -> None:
    """Verify render_fragment prepends scoped CSS and preserves CRLF line endings."""
    config = ViteConfig(paths=PathConfig(root=tmp_path, asset_url="/static/"))
    loader = MagicMock()
    loader.get_component_css_urls.return_value = ["/static/assets/Card.css"]
    del loader.generate_component_css_tags

    transport = _StubFragmentTransport(response={"result": {"html": "<div>\r\n  <span>Hi</span>\r\n</div>"}})
    engine = FragmentEngine(config=config, asset_loader=loader, transport=transport)

    rendered = await engine.render_fragment("components/Card.vue", props={"id": 7}, mode="static")
    assert (
        rendered == '<link rel="stylesheet" href="/static/assets/Card.css" />\r\n<div>\r\n  <span>Hi</span>\r\n</div>'
    )
    assert transport.requests == [
        {
            "method": "render_fragment",
            "params": {"component": "components/Card.vue", "props": {"id": 7}, "mode": "static"},
        }
    ]


@pytest.mark.anyio
async def test_fragment_engine_raises_on_worker_error(tmp_path: Path) -> None:
    """Verify render_fragment raises ImproperlyConfiguredException when IPC worker returns an error."""
    config = ViteConfig(paths=PathConfig(root=tmp_path))
    loader = MagicMock()
    loader.get_component_css_urls.return_value = []
    del loader.generate_component_css_tags

    transport = _StubFragmentTransport(response={"error": "Component not found"})
    engine = FragmentEngine(config=config, asset_loader=loader, transport=transport)

    with pytest.raises(ImproperlyConfiguredException, match="Component not found"):
        await engine.render_fragment("components/Missing.vue")


def test_component_response_static_and_island_modes(tmp_path: Path) -> None:
    """Verify ComponentResponse renders static HTML and interactive <litestar-island> hydration markup."""
    config = ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    plugin = VitePlugin(config=config)
    transport = _StubFragmentTransport(response={"result": {"html": "<button>Click 5</button>"}})
    plugin.fragment_engine._transport = transport

    @get("/static-frag")
    async def get_static() -> ComponentResponse:
        return ComponentResponse(component="components/Btn.tsx", props={"count": 5}, mode="static")

    @get("/island-frag")
    async def get_island() -> ComponentResponse:
        return ComponentResponse(component="components/Btn.tsx", props={"count": 5}, mode="island")

    with create_test_client(route_handlers=[get_static, get_island], plugins=[plugin]) as client:
        resp_static = client.get("/static-frag")
        assert resp_static.status_code == 200
        assert resp_static.text == "<button>Click 5</button>"
        assert "<litestar-island" not in resp_static.text

        island_html = (
            '<litestar-island data-island-component="components/Btn.tsx" '
            'data-island-props="{&quot;count&quot;:5}"><button>Click 5</button></litestar-island>'
            '<script type="module" src="/assets/islands.js"></script>'
        )
        transport._response = {"result": {"html": island_html}}
        resp_island = client.get("/island-frag")
        assert resp_island.status_code == 200
        assert '<litestar-island data-island-component="components/Btn.tsx"' in resp_island.text
        assert 'data-island-props="{' in resp_island.text or "&quot;count&quot;:5" in resp_island.text
        assert "<button>Click 5</button></litestar-island>" in resp_island.text
        assert resp_island.text == island_html


def test_vite_fragment_jinja_callable(tmp_path: Path) -> None:
    """Verify vite_fragment Jinja callable merges props and kwargs and returns Markup."""
    config = ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    plugin = VitePlugin(config=config)
    transport = _StubFragmentTransport(response={"result": {"html": "<p>Jane</p>"}})
    plugin.fragment_engine._transport = transport

    app = Litestar(route_handlers=[], plugins=[plugin])
    request = MagicMock()
    request.app = app

    markup = vite_fragment({"request": request}, "components/User.vue", props={"role": "admin"}, name="Jane")
    assert str(markup) == "<p>Jane</p>"
    assert transport.requests[-1]["params"]["props"] == {"role": "admin", "name": "Jane"}


@pytest.mark.parametrize("encoding", ["utf-8", "iso-8859-1"])
@pytest.mark.parametrize("compress", [False, True])
def test_jinja_fragment_real_request_and_response_cache(tmp_path: Path, encoding: str, compress: bool) -> None:
    """Render on the request loop before compression/cache, preserving response byte lengths."""
    from litestar.config.compression import CompressionConfig
    from litestar.plugins.jinja import JinjaTemplateEngine
    from litestar.response import Template
    from litestar.template.config import TemplateConfig

    plugin = VitePlugin(
        ViteConfig(mode="template", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    )
    transport = _StubFragmentTransport(response={"result": {"html": "<p>café</p>"}})
    plugin.fragment_engine._transport = transport

    (tmp_path / "page.html").write_text('Before {{ vite_fragment("Card.vue") }} after')

    @get("/", cache=True)
    async def index() -> Template:
        return Template(template_name="page.html", encoding=encoding)

    with create_test_client(
        [index],
        plugins=[plugin],
        template_config=TemplateConfig(engine=JinjaTemplateEngine, directory=tmp_path),
        compression_config=CompressionConfig(backend="gzip", minimum_size=1) if compress else None,
    ) as client:
        first = client.get("/")
        second = client.get("/")
        assert first.status_code == second.status_code == 200
        expected = "Before <p>café</p> after".encode(encoding)
        assert first.content == second.content == expected
        assert len(transport.requests) == 1
        if compress:
            assert first.headers["content-encoding"] == "gzip"
        else:
            assert int(first.headers["content-length"]) == len(expected)


def test_jinja_fragment_failure_does_not_start_success_response(tmp_path: Path) -> None:
    """An async render failure remains an ordinary HTTP error, without leaking placeholders."""
    from litestar.plugins.jinja import JinjaTemplateEngine
    from litestar.response import Template
    from litestar.template.config import TemplateConfig

    plugin = VitePlugin(
        ViteConfig(mode="template", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    )
    transport = _StubFragmentTransport(error=RuntimeError("render failed"))
    plugin.fragment_engine._transport = transport

    @get("/")
    async def index() -> Template:
        return Template(template_str='{{ vite_fragment("Card.vue") }}')

    with create_test_client(
        [index], plugins=[plugin], template_config=TemplateConfig(engine=JinjaTemplateEngine, directory=tmp_path)
    ) as client:
        assert client.get("/").status_code == 500
        transport._error = None
        assert client.get("/").text == '<div class="card">Hello</div>'


@pytest.mark.anyio
async def test_fragments_share_configured_transport_without_closing_it(tmp_path: Path) -> None:
    """Fragments reuse the plugin's production command and leave shutdown to its owner."""
    from unittest.mock import AsyncMock, patch

    from litestar_vite.config import InertiaConfig, InertiaSSRConfig
    from litestar_vite.inertia.plugin import InertiaPlugin

    command = ["node", "custom-worker.js"]
    plugin = VitePlugin(
        ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path),
            runtime=RuntimeConfig(dev_mode=False),
            inertia=InertiaConfig(ssr=InertiaSSRConfig(command=command, cwd=tmp_path / "worker")),
        )
    )
    transport = plugin.get_ipc_transport()
    assert transport.command == command
    assert transport.cwd == tmp_path / "worker"
    assert plugin.fragment_engine._get_transport() is transport
    await plugin.fragment_engine.close()
    assert plugin.fragment_engine._get_transport() is transport
    close = AsyncMock()
    stub = _StubFragmentTransport()
    plugin._ipc_transport = stub
    app = Litestar(plugins=[plugin])
    inertia = app.plugins.get(InertiaPlugin)
    with patch.object(stub, "close", close):
        async with inertia.lifespan(app):
            assert inertia.ipc_transport is stub
        close.assert_not_awaited()


def test_fragment_transport_tracks_hotfile_port_changes(tmp_path: Path) -> None:
    """A fragment engine created before Vite starts resolves its current hotfile at render time."""
    plugin = VitePlugin(ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=True)))
    engine = plugin.fragment_engine
    hotfile = plugin._resolve_hotfile_path()
    hotfile.parent.mkdir(parents=True, exist_ok=True)
    hotfile.write_text("http://127.0.0.1:5511")
    first = engine._get_transport()
    assert first.port == 5511
    assert engine._get_transport() is first
    hotfile.write_text("http://127.0.0.1:5512")
    assert engine._get_transport().port == 5512
    hotfile.write_text("https://localhost:5513")
    secure = engine._get_transport()
    assert secure.host == "localhost"
    assert secure.scheme == "https"
    hotfile.write_text("http://127.0.0.1:5511")
    assert engine._get_transport() is first


def test_fragment_template_preserves_sync_offload_and_response_metadata(tmp_path: Path) -> None:
    """Threaded handlers stay threaded and wrapping retains response headers/cookies/hooks."""
    import threading

    from litestar.background_tasks import BackgroundTask
    from litestar.plugins.jinja import JinjaTemplateEngine
    from litestar.response import Response, Template
    from litestar.template.config import TemplateConfig

    plugin = VitePlugin(
        ViteConfig(mode="template", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    )
    transport = _StubFragmentTransport()
    plugin.fragment_engine._transport = transport
    threads: dict[str, int] = {}
    background_calls: list[str] = []

    async def after_request(response: Response[Any]) -> Response[Any]:
        threads["loop"] = threading.get_ident()
        response.headers["x-after-request"] = "preserved"
        return response

    @get("/", sync_to_thread=True, after_request=after_request)
    def index() -> Template:
        threads["handler"] = threading.get_ident()
        response = Template(
            template_str='{{ vite_fragment("Card.vue") }}',
            status_code=202,
            headers={"cache-control": "private, max-age=15", "x-custom": "kept"},
            cookies={"fragment": "yes"},
            background=BackgroundTask(background_calls.append, "done"),
        )
        response.set_etag('"revision-1"')
        return response

    @get("/plain", sync_to_thread=True)
    def plain() -> dict[str, bool]:
        threads["plain"] = threading.get_ident()
        return {"ok": True}

    with create_test_client(
        [index, plain], plugins=[plugin], template_config=TemplateConfig(engine=JinjaTemplateEngine, directory=tmp_path)
    ) as client:
        response = client.get("/")
        assert response.status_code == 202
        assert response.headers["etag"] == '"revision-1"'
        assert response.headers["cache-control"] == "private, max-age=15"
        assert response.headers["x-custom"] == "kept"
        assert response.headers["x-after-request"] == "preserved"
        assert response.cookies["fragment"] == "yes"
        assert response.text == '<div class="card">Hello</div>'
        assert client.get("/plain").json() == {"ok": True}
        assert threads["handler"] != threads["loop"]
        assert threads["plain"] != threads["loop"]
        assert background_calls == ["done"]


def test_jinja_reuses_stdio_worker_across_requests(tmp_path: Path) -> None:
    """Threaded template rendering returns to the same loop and managed subprocess."""
    import sys

    from litestar.plugins.jinja import JinjaTemplateEngine
    from litestar.response import Template
    from litestar.template.config import TemplateConfig

    from litestar_vite.config import InertiaConfig, InertiaSSRConfig

    worker = (
        "import sys,json\n"
        "for line in sys.stdin:\n"
        " request=json.loads(line)\n"
        " html='<p>'+request['params']['props']['name']+'</p>'\n"
        " print(json.dumps({'id':request['id'],'result':{'html':html}}),flush=True)\n"
    )
    plugin = VitePlugin(
        ViteConfig(
            mode="template",
            paths=PathConfig(root=tmp_path),
            runtime=RuntimeConfig(dev_mode=False),
            inertia=InertiaConfig(ssr=InertiaSSRConfig(command=[sys.executable, "-u", "-c", worker])),
        )
    )
    transport = plugin.get_ipc_transport()

    @get("/{name:str}")
    async def index(name: FromPath[str]) -> Template:
        return Template(template_str='{{ vite_fragment("Card.vue", name=name) }}', context={"name": name})

    with create_test_client(
        [index], plugins=[plugin], template_config=TemplateConfig(engine=JinjaTemplateEngine, directory=tmp_path)
    ) as client:
        assert client.get("/Alice").text == "<p>Alice</p>"
        assert client.get("/Bob").text == "<p>Bob</p>"
        assert transport.is_running
    assert not transport.is_running


def test_jinja_fragment_renders_before_dependency_cleanup(tmp_path: Path) -> None:
    """Template helpers and their fragment props still see live yielded dependencies."""
    from collections.abc import AsyncGenerator

    from litestar.di import NamedDependency
    from litestar.plugins.jinja import JinjaTemplateEngine
    from litestar.response import Template
    from litestar.template.config import TemplateConfig

    from tests.conftest import provide_dependency

    resource = {"open": False}

    async def provide_resource() -> AsyncGenerator[dict[str, bool], None]:
        resource["open"] = True
        yield resource
        resource["open"] = False

    def read_resource(value: dict[str, bool]) -> str:
        assert value["open"], "Template rendered after dependency cleanup"
        return "alive"

    plugin = VitePlugin(
        ViteConfig(mode="template", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    )
    transport = _StubFragmentTransport()
    plugin.fragment_engine._transport = transport

    @get("/", dependencies={"resource": provide_dependency("resource", provide_resource)})
    async def index(resource: NamedDependency[dict[str, bool]]) -> Template:
        return Template(
            template_str='{{ vite_fragment("Card.vue", name=read_resource(resource)) }}',
            context={"resource": resource, "read_resource": read_resource},
        )

    with create_test_client(
        [index], plugins=[plugin], template_config=TemplateConfig(engine=JinjaTemplateEngine, directory=tmp_path)
    ) as client:
        assert client.get("/").status_code == 200
        assert not resource["open"]
        assert transport.requests[0]["params"]["props"] == {"name": "alive"}


def test_jinja_fragment_in_before_request_response(tmp_path: Path) -> None:
    """Short-circuit Template responses use the same async converter as handler results."""
    from litestar import Request
    from litestar.plugins.jinja import JinjaTemplateEngine
    from litestar.response import Template
    from litestar.template.config import TemplateConfig

    plugin = VitePlugin(
        ViteConfig(mode="template", paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    )
    plugin.fragment_engine._transport = _StubFragmentTransport()

    async def before_request(request: Request[Any, Any, Any]) -> Template:
        return Template(template_str='{{ vite_fragment("Card.vue") }}')

    @get("/", before_request=before_request)
    async def index() -> str:
        raise AssertionError("Before-request response should bypass the handler")

    with create_test_client(
        [index], plugins=[plugin], template_config=TemplateConfig(engine=JinjaTemplateEngine, directory=tmp_path)
    ) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert response.text == '<div class="card">Hello</div>'


def test_component_response_preserves_htmx_headers(tmp_path: Path) -> None:
    """Verify ComponentResponse passes custom HTMX response headers through to the HTTP response."""
    config = ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False))
    plugin = VitePlugin(config=config)
    plugin.fragment_engine._transport = _StubFragmentTransport(response={"result": {"html": "<div>Saved</div>"}})

    @get("/htmx-frag")
    async def get_htmx_frag() -> ComponentResponse:
        return ComponentResponse(
            component="components/Toast.tsx",
            props={"message": "Saved"},
            headers={"HX-Trigger": "itemSaved", "HX-Push-Url": "/items", "HX-Reswap": "outerHTML"},
        )

    with create_test_client(route_handlers=[get_htmx_frag], plugins=[plugin]) as client:
        resp = client.get("/htmx-frag")
        assert resp.status_code == 200
        assert resp.text == "<div>Saved</div>"
        assert resp.headers["hx-trigger"] == "itemSaved"
        assert resp.headers["hx-push-url"] == "/items"
        assert resp.headers["hx-reswap"] == "outerHTML"


@pytest.mark.anyio
@pytest.mark.parametrize("call_shape", ["v2_positional", "v3_positional", "v3_keyword"])
@pytest.mark.parametrize("has_encoded_headers", [True, False])
async def test_component_response_to_asgi_response_v2_and_v3_call_shapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call_shape: str, has_encoded_headers: bool
) -> None:
    """ComponentResponse accepts v2 and v3 call shapes and avoids encoded_headers on v3."""
    from litestar.datastructures import Cookie
    from litestar.response.base import ASGIResponse
    from litestar.testing import RequestFactory

    from litestar_vite import _compat

    plugin = VitePlugin(ViteConfig(paths=PathConfig(root=tmp_path), runtime=RuntimeConfig(dev_mode=False)))
    plugin.fragment_engine._transport = _StubFragmentTransport(response={"result": {"html": "<div>Dual</div>"}})
    app = Litestar(route_handlers=[], plugins=[plugin])
    request = RequestFactory(app=app).get("/frag")
    real_asgi_response = ASGIResponse

    def v3_only_asgi_response(*args: Any, **kwargs: Any) -> ASGIResponse:
        if "encoded_headers" in kwargs:
            msg = "unexpected keyword argument 'encoded_headers'"
            raise TypeError(msg)
        return real_asgi_response(*args, **kwargs)

    real_has_encoded_headers = _compat.HAS_ENCODED_HEADERS
    monkeypatch.setattr(_compat, "HAS_ENCODED_HEADERS", has_encoded_headers)
    if not has_encoded_headers:
        monkeypatch.setattr(_compat, "ASGIResponse", v3_only_asgi_response)
    elif not real_has_encoded_headers:

        def v2_compat_asgi_response(*args: Any, encoded_headers: Any = None, **kwargs: Any) -> ASGIResponse:
            merged: list[tuple[str, str]] = []
            existing = kwargs.pop("headers", None)
            if isinstance(existing, dict):
                merged.extend((str(k), str(v)) for k, v in existing.items())
            elif existing is not None:
                merged.extend((str(k), str(v)) for k, v in existing)
            if encoded_headers:
                merged.extend((k.decode("latin-1"), v.decode("latin-1")) for k, v in encoded_headers)
            return real_asgi_response(*args, headers=merged, **kwargs)

        monkeypatch.setattr(_compat, "ASGIResponse", v2_compat_asgi_response)

    response = ComponentResponse(
        component="components/Card.vue",
        status_code=201,
        headers={"X-Custom": "kept"},
        cookies=[Cookie(key="c", value="1")],
    )
    encoded_headers = [(b"x-encoded", b"yes")]

    if call_shape == "v2_positional":
        asgi_response = response.to_asgi_response(app, request, encoded_headers=encoded_headers)
    elif call_shape == "v3_positional":
        asgi_response = response.to_asgi_response(request, encoded_headers=encoded_headers)
    else:
        asgi_response = response.to_asgi_response(request=request, encoded_headers=encoded_headers)

    messages: list[dict[str, Any]] = []

    async def send(message: Any) -> None:
        messages.append(message)

    await asgi_response(request.scope, request.receive, send)
    start = next(message for message in messages if message["type"] == "http.response.start")
    body = next(message for message in messages if message["type"] == "http.response.body")
    header_pairs = {(name.lower(), value) for name, value in start["headers"]}
    assert start["status"] == 201
    assert (b"x-custom", b"kept") in header_pairs
    assert (b"x-encoded", b"yes") in header_pairs
    assert any(name.lower() == b"set-cookie" and b"c=1" in value for name, value in start["headers"])
    assert body["body"] == b"<div>Dual</div>"

    with pytest.raises(TypeError, match="requires a request argument"):
        response.to_asgi_response()


@pytest.mark.anyio
@pytest.mark.parametrize("call_shape", ["v2_positional", "v3_positional", "v3_keyword"])
@pytest.mark.parametrize("has_v3_response", [False, True])
@pytest.mark.parametrize("early_hints", [True, False])
async def test_preload_html_response_to_asgi_response_v2_and_v3_call_shapes(
    monkeypatch: pytest.MonkeyPatch, call_shape: str, has_v3_response: bool, early_hints: bool
) -> None:
    """_PreloadHTMLResponse handles v2 and v3 call shapes and preserves Early Hints wrapping."""
    from litestar.response import Response
    from litestar.response.base import ASGIResponse
    from litestar.testing import RequestFactory

    from litestar_vite import _compat
    from litestar_vite.handler._routing import _PreloadHTMLResponse
    from litestar_vite.loader import EarlyHintsASGIResponse

    app = Litestar(route_handlers=[])
    request = RequestFactory(app=app).get("/")
    real_has_v3_response = _compat.HAS_V3_RESPONSE
    monkeypatch.setattr(_compat, "HAS_V3_RESPONSE", has_v3_response)

    if has_v3_response:

        def v3_super_to_asgi_response(self: Response[bytes], request: Any, **kwargs: Any) -> ASGIResponse:
            if "encoded_headers" in kwargs:
                msg = "unexpected keyword argument 'encoded_headers'"
                raise TypeError(msg)
            assert request is not None
            return ASGIResponse(body=self.content, status_code=self.status_code, headers=kwargs.get("headers"))

        monkeypatch.setattr(Response, "to_asgi_response", v3_super_to_asgi_response)
    elif real_has_v3_response:

        def v2_super_to_asgi_response(
            self: Response[bytes], app: Any, request: Any, encoded_headers: Any = None, **kwargs: Any
        ) -> ASGIResponse:
            assert app is None
            assert request is not None
            merged: list[tuple[str, str]] = []
            existing = kwargs.get("headers")
            if isinstance(existing, dict):
                merged.extend((str(k), str(v)) for k, v in existing.items())
            elif existing is not None:
                merged.extend((str(k), str(v)) for k, v in existing)
            if encoded_headers:
                merged.extend((k.decode("latin-1"), v.decode("latin-1")) for k, v in encoded_headers)
            return ASGIResponse(body=self.content, status_code=self.status_code, headers=merged)

        monkeypatch.setattr(Response, "to_asgi_response", v2_super_to_asgi_response)

    preload_headers = ["</assets/app.js>; rel=preload; as=script"]
    response = _PreloadHTMLResponse(b"<p>hi</p>", preload_headers=preload_headers, early_hints=early_hints)
    encoded_headers = [(b"x-encoded", b"yes")]

    if call_shape == "v2_positional":
        asgi_response = response.to_asgi_response(app, request, encoded_headers=encoded_headers)
    elif call_shape == "v3_positional":
        asgi_response = response.to_asgi_response(request, encoded_headers=encoded_headers)
    else:
        asgi_response = response.to_asgi_response(request=request, encoded_headers=encoded_headers)

    assert isinstance(asgi_response, EarlyHintsASGIResponse) is early_hints

    messages: list[dict[str, Any]] = []

    async def send(message: Any) -> None:
        messages.append(message)

    scope: Any = {**request.scope, "extensions": {"http.response.early_hint": {}}}
    await asgi_response(scope, request.receive, send)
    hint_events = [message for message in messages if message["type"] == "http.response.early_hint"]
    assert len(hint_events) == (1 if early_hints else 0)
    if early_hints:
        assert hint_events[0]["links"] == [b"</assets/app.js>; rel=preload; as=script"]
    start = next(message for message in messages if message["type"] == "http.response.start")
    body = next(message for message in messages if message["type"] == "http.response.body")
    assert start["status"] == 200
    assert (b"x-encoded", b"yes") in {(name.lower(), value) for name, value in start["headers"]}
    assert body["body"] == b"<p>hi</p>"


@pytest.mark.anyio
async def test_wrap_template_converter_uses_compat_and_is_idempotent() -> None:
    """_wrap_template_converter works with v3 _response_type_handler and wraps only once."""
    from litestar.response.base import ASGIResponse

    from litestar_vite.fragments._jinja import _DeferredTemplateResponse, _wrap_template_converter

    calls: list[Any] = []

    class _V3HandlerStub:
        def __init__(self) -> None:
            async def original(data: Any, **kwargs: Any) -> Any:
                calls.append((data, kwargs))
                return _DeferredTemplateResponse(lambda: data_response)

            self._response_type_handler = original

    data_response = ASGIResponse(body=b"ok", status_code=200)
    handler: Any = _V3HandlerStub()
    _wrap_template_converter(handler)
    first_wrapped = handler._response_type_handler
    assert getattr(first_wrapped, "_vite_fragment_template_wrapped", False) is True

    _wrap_template_converter(handler)
    assert handler._response_type_handler is first_wrapped

    result = await first_wrapped(data="payload", marker="yes")
    assert result is data_response
    assert calls == [("payload", {"marker": "yes"})]
