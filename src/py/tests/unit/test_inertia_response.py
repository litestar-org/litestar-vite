"""Unit tests for Link preload headers and 103 Early Hints in AppHandler and InertiaResponse."""

from pathlib import Path
from typing import Any

from litestar import Litestar, get
from litestar.plugins.jinja import JinjaTemplateEngine
from litestar.template.config import TemplateConfig
from litestar.testing import create_test_client

from litestar_vite.config import InertiaConfig, PathConfig, RuntimeConfig, ViteConfig
from litestar_vite.inertia import InertiaHeaders
from litestar_vite.plugin import VitePlugin


def _write_production_bundle(bundle_dir: Path) -> None:
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True)
    (bundle_dir / "manifest.json").write_text(
        '{"src/main.ts": {"file": "assets/main-abc12345.js", "src": "src/main.ts", "isEntry": true, "css": ["assets/main-def67890.css"]}}',
        encoding="utf-8",
    )
    (bundle_dir / "index.html").write_text(
        '<!doctype html><html><head><script type="module" src="/src/main.ts"></script></head><body><div id="app"></div></body></html>',
        encoding="utf-8",
    )
    (assets_dir / "main-abc12345.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "main-def67890.css").write_text("body { margin: 0; }", encoding="utf-8")


def test_app_handler_attaches_link_preload_headers_in_production(tmp_path: Path) -> None:
    """Verify AppHandler attaches RFC 8288 Link preload headers on production HTML responses."""
    bundle_dir = tmp_path / "public"
    _write_production_bundle(bundle_dir)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True),
    )

    with create_test_client(route_handlers=[], plugins=[VitePlugin(config=config)]) as client:
        response = client.get("/")
        assert response.status_code == 200
        link_header = response.headers.get("link") or ""
        assert "</static/assets/main-abc12345.js>; rel=modulepreload; as=script; crossorigin" in link_header
        assert "</static/assets/main-def67890.css>; rel=preload; as=style" in link_header


def test_inertia_response_attaches_link_preload_headers_on_html_bootstrap_only(tmp_path: Path) -> None:
    """Verify InertiaResponse attaches Link preload headers on HTML responses and not X-Inertia JSON responses."""
    bundle_dir = tmp_path / "public"
    _write_production_bundle(bundle_dir)

    @get("/dashboard", component="Dashboard")
    async def dashboard() -> dict[str, Any]:
        return {"user": "Ada"}

    config = ViteConfig(
        mode="hybrid",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True),
        inertia=InertiaConfig(root_template="index.html"),
    )

    with create_test_client(route_handlers=[dashboard], plugins=[VitePlugin(config=config)]) as client:
        html_resp = client.get("/dashboard")
        assert html_resp.status_code == 200
        link_header = html_resp.headers.get("link") or ""
        assert "</static/assets/main-abc12345.js>; rel=modulepreload; as=script; crossorigin" in link_header
        assert "</static/assets/main-def67890.css>; rel=preload; as=style" in link_header

        json_resp = client.get("/dashboard", headers={InertiaHeaders.ENABLED.value: "true"})
        assert json_resp.status_code == 200
        assert "link" not in json_resp.headers


async def test_early_hints_sent_when_enabled_and_supported_by_scope(tmp_path: Path) -> None:
    """Verify 103 Early Hints (http.response.early_hint) are sent before 200 OK when early_hints=True."""
    bundle_dir = tmp_path / "public"
    _write_production_bundle(bundle_dir)

    @get("/dashboard", component="Dashboard")
    async def dashboard() -> dict[str, Any]:
        return {"user": "Ada"}

    config = ViteConfig(
        mode="hybrid",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True, early_hints=True),
        inertia=InertiaConfig(root_template="index.html"),
    )
    plugin = VitePlugin(config=config)
    app = Litestar(route_handlers=[dashboard], plugins=[plugin])
    if plugin.spa_handler is not None:
        await plugin.spa_handler.initialize_async()

    sent_messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent_messages.append(message)

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "2",
        "method": "GET",
        "scheme": "https",
        "path": "/dashboard",
        "raw_path": b"/dashboard",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver.local", 443),
        "state": {},
        "extensions": {"http.response.early_hint": {}},
    }

    async with app.lifespan():
        await app(scope, receive, send)  # type: ignore[arg-type]

    early_hints = [m for m in sent_messages if m.get("type") == "http.response.early_hint"]
    assert len(early_hints) == 1
    assert "status" not in early_hints[0]
    early_links = [val.decode("latin-1") for val in early_hints[0]["links"]]
    assert "</static/assets/main-abc12345.js>; rel=modulepreload; as=script; crossorigin" in early_links
    assert "</static/assets/main-def67890.css>; rel=preload; as=style" in early_links

    start_idx = next(i for i, m in enumerate(sent_messages) if m.get("type") == "http.response.start")
    info_idx = next(i for i, m in enumerate(sent_messages) if m.get("type") == "http.response.early_hint")
    assert info_idx < start_idx


async def test_early_hints_skipped_when_scope_lacks_extension(tmp_path: Path) -> None:
    """Verify no 103 frame is emitted when the server scope does not advertise http.response.early_hint."""
    bundle_dir = tmp_path / "public"
    _write_production_bundle(bundle_dir)

    @get("/dashboard", component="Dashboard")
    async def dashboard() -> dict[str, Any]:
        return {"user": "Ada"}

    config = ViteConfig(
        mode="hybrid",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True, early_hints=True),
        inertia=InertiaConfig(root_template="index.html"),
    )
    plugin = VitePlugin(config=config)
    app = Litestar(route_handlers=[dashboard], plugins=[plugin])
    if plugin.spa_handler is not None:
        await plugin.spa_handler.initialize_async()

    sent_messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent_messages.append(message)

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/dashboard",
        "raw_path": b"/dashboard",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver.local", 80),
        "state": {},
        "extensions": {"http.response.informational": {}},
    }

    async with app.lifespan():
        await app(scope, receive, send)  # type: ignore[arg-type]

    assert not [
        m for m in sent_messages if m.get("type") in {"http.response.early_hint", "http.response.informational"}
    ]
    assert sent_messages[0]["type"] == "http.response.start"


def _write_vite_built_spa_bundle(bundle_dir: Path, *, css_crossorigin: str = " crossorigin") -> None:
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "manifest.json").write_text(
        '{"index.html": {"file": "assets/main-abc12345.js", "src": "index.html", "isEntry": true, "css": ["assets/main-def67890.css"]}}',
        encoding="utf-8",
    )
    (bundle_dir / "index.html").write_text(
        "<!doctype html><html><head>"
        '<script type="module" crossorigin src="/static/assets/main-abc12345.js"></script>'
        f'<link rel="stylesheet"{css_crossorigin} href="/static/assets/main-def67890.css">'
        '</head><body><div id="app"></div></body></html>',
        encoding="utf-8",
    )
    (assets_dir / "main-abc12345.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "main-def67890.css").write_text("body { margin: 0; }", encoding="utf-8")


async def test_spa_built_index_html_css_preload_matches_crossorigin_and_early_hints(tmp_path: Path) -> None:
    """Verify Vite-built SPA index.html emits matching crossorigin on Link headers and 103 Early Hints."""
    bundle_dir = tmp_path / "public"
    _write_vite_built_spa_bundle(bundle_dir)

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True, early_hints=True),
    )
    plugin = VitePlugin(config=config)
    app = Litestar(route_handlers=[], plugins=[plugin])
    if plugin.spa_handler is not None:
        await plugin.spa_handler.initialize_async()

    sent_messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent_messages.append(message)

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "2",
        "method": "GET",
        "scheme": "https",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver.local", 443),
        "state": {},
        "extensions": {"http.response.early_hint": {}},
    }

    async with app.lifespan():
        await app(scope, receive, send)  # type: ignore[arg-type]

    early_hints = [m for m in sent_messages if m.get("type") == "http.response.early_hint"]
    assert len(early_hints) == 1
    early_links = [val.decode("latin-1") for val in early_hints[0]["links"]]
    assert "</static/assets/main-abc12345.js>; rel=modulepreload; as=script; crossorigin" in early_links
    assert "</static/assets/main-def67890.css>; rel=preload; as=style; crossorigin" in early_links

    start_msg = next(m for m in sent_messages if m.get("type") == "http.response.start")
    link_values = [v.decode("latin-1") for k, v in start_msg["headers"] if k.lower() == b"link"]
    assert len(link_values) == 1
    assert "</static/assets/main-def67890.css>; rel=preload; as=style; crossorigin" in link_values[0]


def test_spa_transformed_sri_css_preload_matches_crossorigin(tmp_path: Path) -> None:
    """Verify transform_asset_urls with SRI integrity aligns stylesheet tags and Link preload headers."""
    bundle_dir = tmp_path / "public"
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True)
    (bundle_dir / "manifest.json").write_text(
        '{"src/main.ts": {"file": "assets/main-abc12345.js", "src": "src/main.ts", "isEntry": true, '
        '"css": ["assets/main-def67890.css"], "integrity": "sha384-js"}, '
        '"src/main.css": {"file": "assets/main-def67890.css", "integrity": "sha384-css"}}',
        encoding="utf-8",
    )
    (bundle_dir / "index.html").write_text(
        '<!doctype html><html><head><script type="module" src="/src/main.ts"></script></head>'
        '<body><div id="app"></div></body></html>',
        encoding="utf-8",
    )
    (assets_dir / "main-abc12345.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "main-def67890.css").write_text("body { margin: 0; }", encoding="utf-8")

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True),
    )
    with create_test_client(route_handlers=[], plugins=[VitePlugin(config=config)]) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert 'integrity="sha384-css" crossorigin="anonymous"' in response.text
        link_header = response.headers.get("link") or ""
        assert "</static/assets/main-def67890.css>; rel=preload; as=style; crossorigin" in link_header


def test_hybrid_inertia_uses_spa_handler_preload_crossorigin(tmp_path: Path) -> None:
    """Verify hybrid Inertia HTML responses inherit crossorigin stylesheet preloads from AppHandler."""
    bundle_dir = tmp_path / "public"
    _write_vite_built_spa_bundle(bundle_dir, css_crossorigin=' crossorigin="use-credentials"')

    @get("/dashboard", component="Dashboard")
    async def dashboard() -> dict[str, Any]:
        return {"user": "Ada"}

    config = ViteConfig(
        mode="hybrid",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True),
        inertia=InertiaConfig(root_template="index.html"),
    )
    with create_test_client(route_handlers=[dashboard], plugins=[VitePlugin(config=config)]) as client:
        html_resp = client.get("/dashboard")
        assert html_resp.status_code == 200
        link_header = html_resp.headers.get("link") or ""
        assert "</static/assets/main-def67890.css>; rel=preload; as=style; crossorigin=use-credentials" in link_header

        json_resp = client.get("/dashboard", headers={InertiaHeaders.ENABLED.value: "true"})
        assert json_resp.status_code == 200
        assert "link" not in json_resp.headers


def test_template_inertia_preload_matches_rendered_stylesheet_crossorigin(tmp_path: Path) -> None:
    """Verify template-mode Inertia Link headers match stylesheet crossorigin rendered by Jinja."""
    bundle_dir = tmp_path / "public"
    assets_dir = bundle_dir / "assets"
    assets_dir.mkdir(parents=True)
    templates_dir = tmp_path / "templates"
    templates_dir.mkdir(parents=True)
    (bundle_dir / "manifest.json").write_text(
        '{"src/main.ts": {"file": "assets/main-abc12345.js", "src": "src/main.ts", "isEntry": true, '
        '"css": ["assets/main-def67890.css"]}, '
        '"src/main.css": {"file": "assets/main-def67890.css", "integrity": "sha384-css"}}',
        encoding="utf-8",
    )
    (templates_dir / "index.html").write_text(
        "<!doctype html><html><head>{{ vite('src/main.ts') }}</head><body>{{ inertia_page }}</body></html>",
        encoding="utf-8",
    )
    (assets_dir / "main-abc12345.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "main-def67890.css").write_text("body { margin: 0; }", encoding="utf-8")

    @get("/dashboard", component="Dashboard")
    async def dashboard() -> dict[str, Any]:
        return {"user": "Ada"}

    config = ViteConfig(
        mode="template",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True),
        inertia=InertiaConfig(root_template="index.html"),
    )
    with create_test_client(
        route_handlers=[dashboard],
        template_config=TemplateConfig(directory=templates_dir, engine=JinjaTemplateEngine),
        plugins=[VitePlugin(config=config)],
    ) as client:
        html_resp = client.get("/dashboard")
        assert html_resp.status_code == 200
        assert 'crossorigin="anonymous"' in html_resp.text
        link_header = html_resp.headers.get("link") or ""
        assert "</static/assets/main-def67890.css>; rel=preload; as=style; crossorigin" in link_header


async def test_app_handler_invalidates_preload_cache_on_html_reload(tmp_path: Path) -> None:
    """Verify reloading index.html invalidates cached AppHandler preload headers."""
    bundle_dir = tmp_path / "public"
    _write_vite_built_spa_bundle(bundle_dir, css_crossorigin="")

    config = ViteConfig(
        mode="spa",
        paths=PathConfig(root=tmp_path, bundle_dir=bundle_dir, resource_dir=tmp_path, asset_url="/static/"),
        runtime=RuntimeConfig(dev_mode=False, link_preload_headers=True),
    )
    plugin = VitePlugin(config=config)
    _ = Litestar(route_handlers=[], plugins=[plugin])
    assert plugin.spa_handler is not None
    await plugin.spa_handler.initialize_async()

    initial_links = plugin.spa_handler.get_preload_headers()
    assert "</static/assets/main-def67890.css>; rel=preload; as=style" in initial_links

    _write_vite_built_spa_bundle(bundle_dir, css_crossorigin=" crossorigin")
    await plugin.spa_handler._load_index_html_async()
    refreshed_links = plugin.spa_handler.get_preload_headers()
    assert "</static/assets/main-def67890.css>; rel=preload; as=style; crossorigin" in refreshed_links
