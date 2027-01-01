# Changelog

Notable changes to this project are documented in this file.

## 0.39.0 - 2027-01-01

### Added

- Added opt-in selectable HTTP client backends (`litestar-vite[httpx]` default and `litestar-vite[httpx2]` opt-in) via `RuntimeConfig.http_backend` (`ViteConfig.http_backend`, `VITE_HTTP_BACKEND`) and `litestar_vite._http`, removing the required runtime `httpx2` dependency so production static serving needs no HTTP client installed. ([#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Added `VitePlugin.populate_repl_namespace()` exposing `vite_plugin`, `vite_config`, and `vite_asset_loader` to Litestar 3's `litestar shell` command. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Added `RouteInventory`, `collect_route_inventory()`, and `create_static_files_router_compat()` to `litestar_vite._compat` for Litestar 2/3 route collision checks and `allow_symlinks_outside_directory=False` support. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Added `InertiaConfig.redirect_cookie_secret` to persist Inertia redirect state (`flash`, `errors`, `clear_history`, and JSON-serializable `share()` props) in an HMAC-SHA256 signed, 60-second `HttpOnly; SameSite=Lax` cookie (`_inertia_state`) without requiring Litestar session middleware or a server-side store; when configured, redirect writes use the cookie instead of `request.session` while still reading `request.session["_messages"]` when present. ([#470](https://github.com/litestar-org/litestar-vite/pull/470))

### Changed

- **Breaking:** Removed deprecated `nodeenv` provisioning (`litestar-vite[nodeenv]`, `NodeenvExecutor`, `RuntimeConfig.detect_nodeenv`, and `provisioning_mode="nodeenv"`), deprecated `"direct"` proxy mode across Python (`VITE_PROXY_MODE`) and TypeScript (`.litestar.json` `BridgeProxyMode`), overdue `materialize_shared_props_to_session()`, legacy `VITE_EXECUTOR` env fallback, unused `read_text_file()`, `check_http2_support()`, `resolvePackageExecutor()`, and per-framework `*TypesConfig` aliases (`AstroTypesConfig`, `NuxtTypesConfig`, `SvelteKitTypesConfig`). ([#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Declared `is_cacheable = False` explicitly on `InertiaResponse`, `ComponentResponse`, and `_PreloadHTMLResponse` for Litestar 3 response caching, and configured `[tool.slotscheck]` for Litestar 3's unslotted `CLIPlugin`. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Consolidated single-class module helpers onto `ViteConfig`, `ViteDoctor`, `InertiaResponse`, and `ScrollPagination`, removed no-op `_check_plugin_spread()`, and simplified internal header and dataclass factory helpers. ([#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Replaced `mypy` and `pyright` with strict `zuban` type checking, aligned `[tool.ruff]` with `ban-relative-imports`, banned `from __future__ import annotations`, and tightened lint rules, and switched Litestar 3 CI jobs from `--prerelease=allow` to `--prerelease=if-necessary`. ([#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Removed import-time `BaseRouteHandler.merge` monkey-patching (`install_inherited_opt_tracking()` and `_TrackedOptDict`) from `litestar_vite._compat`; on Litestar 3, `litestar_vite_route` declarations on a `Router` or `Controller` that match a hidden handler's name now export that route (while `app.opt` declarations remain ignored and Litestar 2 keeps handler-only `ownership_layers` checks). ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#466](https://github.com/litestar-org/litestar-vite/pull/466))
- Declared direct runtime dependencies `anyio>=4.0` and `msgspec>=0.18.0` in `pyproject.toml` and removed unused `typing_extensions`. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#466](https://github.com/litestar-org/litestar-vite/pull/466))
- Removed the committed root `llms-full.txt` so the full documentation corpus is generated fresh during documentation builds (`site/llms-full.txt`), refreshed the curated root `llms.txt` (tracked by `bump-my-version`), and updated `docs/architecture/codegen-pipeline.md` to reflect current dependencies, `litestar.plugins.jinja` / `litestar_htmx` imports, and `codegen/_openapi.py` exports. ([#466](https://github.com/litestar-org/litestar-vite/pull/466), [#467](https://github.com/litestar-org/litestar-vite/pull/467), [#473](https://github.com/litestar-org/litestar-vite/pull/473))
- Preferred `AsyncAPIPlugin.get_asyncapi_document()` (`litestar-asyncapi>=0.5.0`, falling back to `get_asyncapi_schema()`), switched runtime plugin lookups in `loader`, `plugin`, `fragments`, `inertia`, and `codegen` to `isinstance`-based `get_plugin()`, detected `ChannelsPlugin` WebSocket handlers by identity rather than handler name, and validated hot-file targets strictly as bare HTTP(S) origins in `ViteAssetLoader._read_hot_target()`. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#467](https://github.com/litestar-org/litestar-vite/pull/467))
- Attached Litestar 3 `MiddlewareConstraints` to `ProxyHeadersMiddleware` (before `ViteProxyMiddleware`) and added async base HTML helpers (`needs_async_html_load()`, `get_base_html()`, and `render_with_base_html()`) to `AppHandler`. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#467](https://github.com/litestar-org/litestar-vite/pull/467))
- Moved Inertia transient shared state and per-request prop evaluation caches in `litestar_vite.inertia.state` under `scope["state"]` (also visible via `request.state`) instead of custom top-level ASGI scope keys. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#468](https://github.com/litestar-org/litestar-vite/pull/468))
- Updated `InertiaPlugin.on_app_init()` to preserve user-configured `request_class`, `response_class`, and `exception_handlers` instead of overwriting them (user exception handlers now take precedence over `exception_to_http_response`, `precognition=True` wraps an existing `ValidationException` handler as its fallback, and plugin registration order determines `request_class` when multiple plugins set one). ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#468](https://github.com/litestar-org/litestar-vite/pull/468))
- Changed missing-plugin errors in `redirect_on_asset_version_mismatch()` and `InertiaResponse.to_asgi_response()` from `KeyError` to `ImproperlyConfiguredException`. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#468](https://github.com/litestar-org/litestar-vite/pull/468))
- Refreshed Python (`uv.lock`) and JavaScript (`package-lock.json`) lockfiles, including `litestar-asyncapi` `0.5.0`, `litestar-granian` `0.19.1`, `bump-my-version` `1.9.2`, `pydantic-settings` `2.17.0`, `vue` `3.5.49`, `svelte` `5.64.0`, and `enhanced-resolve` `5.28.0`. ([#473](https://github.com/litestar-org/litestar-vite/pull/473))

### Fixed

- Updated `register_typed_provider()` in `litestar_vite._compat` to prefer the `"app"` dependency scope whenever present in `app_config.dependency_scopes` before falling back to `dependency_scopes[0]`. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Updated `try_create_openapi_context()`, `resolve_page_props_field_definition()`, `sanitize_ts_identifier()`, and Inertia page-props codegen in `litestar_vite.codegen` to resolve Litestar 3 `TypePlugin` instances via `app.plugins.get_configurable(TypePlugin)`, forward `schema_mode="encode"`, `plugin_configs` (`plugin_configs_number`), `handler_type_encoders`, and `signature_namespace` on Litestar 3, and handle hyphenated `-Input`/`-Output` component `$ref` names. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Updated `VitePlugin.on_app_init()`, `_configure_ssr_proxy()`, `create_ssr_ws_proxy_handler()`, `AppHandler`, and `spa_handler_prod()` to avoid duplicate `:path` static/catch-all mounts when `asset_url="/"` (serving matching production root assets inline with metadata and symlink-escape guards inside `spa_handler_prod()`) and respect per-method HTTP and WebSocket root routes on Litestar 3. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Updated `litestar_vite.cli` to use public `plugin.config`, drop private `litestar.cli._utils` type imports, and raise `LitestarCLIException` when `VitePlugin` is not registered, and updated `strip_rich_markup()` to preserve escaped brackets. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#474](https://github.com/litestar-org/litestar-vite/pull/474))
- Prefetched SPA base HTML asynchronously in `InertiaResponse.resolve_async_props()` and `_AsyncInertiaSSRResponse` so dev-mode `get_html_sync()` does not block the event loop inside `to_asgi_response()` (unwrapped dev SPA responses now return `_AsyncInertiaSSRResponse` from `to_asgi_response()`). ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#468](https://github.com/litestar-org/litestar-vite/pull/468))
- Fixed `InertiaResponse._build_page_props()` and `exception_to_http_response()` so custom non-`InertiaRequest` classes resolve `route_component` on both Inertia XHR and initial page loads without raising `AttributeError`, and ensured non-mapping `component=` returns keep their Inertia envelope when a custom `response_class` is configured. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#468](https://github.com/litestar-org/litestar-vite/pull/468))
- Updated Inertia and `@precognition` request resolution (`find_request_in_args()`) to find `Request` arguments under any parameter name. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#468](https://github.com/litestar-org/litestar-vite/pull/468))
- Fixed `_get_vite_plugin()` in `litestar_vite.loader` to return `None` via `get_plugin()` instead of raising `KeyError` when `VitePlugin` is not registered. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#467](https://github.com/litestar-org/litestar-vite/pull/467))
- Updated `VitePlugin.on_app_init()` and `InertiaPlugin.on_app_init()` to use `signature_namespace.setdefault(...)` and dropped the redundant `Request` entry so user-provided signature namespace entries are preserved. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#467](https://github.com/litestar-org/litestar-vite/pull/467))
- Updated `load_click_primitives()` in `litestar_vite._cli_compat` and `load_litestar_cli_primitives()` in `litestar_vite._compat` to raise `litestar_vite.exceptions.MissingDependencyError` naming `litestar-vite[cli]` instead of `litestar[cli]`. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#466](https://github.com/litestar-org/litestar-vite/pull/466))
- Normalized `encoded_headers` into `headers` unconditionally in `to_asgi_response()` and `create_asgi_response()` in `litestar_vite._compat`, eliminating Litestar 2.25 deprecation warnings (duplicate header names in `encoded_headers` fold to the first value on `to_asgi_response()`). ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#466](https://github.com/litestar-org/litestar-vite/pull/466))
- Encoded incoming Inertia redirect cookie signatures as ASCII bytes before `hmac.compare_digest()` in `_decode_redirect_cookie()` so non-ASCII percent-decoded cookie values fail verification and clear the cookie instead of raising `TypeError`. ([#471](https://github.com/litestar-org/litestar-vite/pull/471))
- Updated `_infer_bind_from_click_context()`, `_resolve_litestar_bind()`, `_derive_bridge_app_url()`, and `_derive_bridge_litestar_port()` in `litestar_vite.plugin._utils` to detect active TLS flags (`--ssl-certfile`, `--ssl-certificate`, `--create-self-signed-cert`) for default `https://` `APP_URL`, fall back to `LitestarEnv` host/port on `context.obj`, and prevent Vite's `PORT` from being treated as `LITESTAR_PORT` on repeated `set_environment()` calls. ([#472](https://github.com/litestar-org/litestar-vite/pull/472))

## 0.38.0 - 2026-12-30

### Added

- Added Litestar 3.0 compatibility alongside Litestar 2.25+ via the feature-detected `litestar_vite._compat` module, covering `Response.to_asgi_response()`, `ASGIResponse` header merging, handler function and response-converter hooks, inherited route `opt` tracking via `_TrackedOptDict`, DTO OpenAPI schema generation, and Litestar 3 OpenAPI schema registration. ([#406](https://github.com/litestar-org/litestar-vite/issues/406), [#461](https://github.com/litestar-org/litestar-vite/pull/461))
- Registered typed Litestar 3 `litestar.di.Provider` entries for `ViteConfig`, `ViteAssetLoader`, `FragmentEngine` (when enabled), and `InertiaConfig` in `register_typed_provider()` using the outermost configured scope in `app_config.dependency_scopes` (falling back to `"app"`), without overwriting user-supplied providers. ([#461](https://github.com/litestar-org/litestar-vite/pull/461))
- Added the `cli` optional extra (`click`), deferred `rich` and `click` runtime imports via `_LazyConsole`, and added graceful `rich-click` -> `click` and `rich` -> plain-text selection in `litestar_vite._cli_compat`, `litestar_vite.cli`, and `litestar_vite.doctor` (with public-first `litestar.cli` lookup). ([#461](https://github.com/litestar-org/litestar-vite/pull/461), [#465](https://github.com/litestar-org/litestar-vite/pull/465))

### Changed

- Raised the minimum Python version to 3.11 and dropped Python 3.10 from the package metadata and CI matrix. ([#461](https://github.com/litestar-org/litestar-vite/pull/461))
- Scoped the Hatchling custom build hook in `tools/hatch_build.py` to standard builds, moved `server-starting.html` inclusion into the build hook so editable installs and `LITESTAR_VITE_SKIP_JS_BUILD=1` builds skip npm cleanly, and deprecated `nodeenv` provisioning (`litestar-vite[nodeenv]`, `NodeenvExecutor`, `RuntimeConfig.detect_nodeenv`, and `provisioning_mode="nodeenv"`) in favor of the `node`, `bun`, and `deno` wheel extras. ([#462](https://github.com/litestar-org/litestar-vite/pull/462))
- Removed `app.debug = True` mutations in `litestar_vite.cli` for read-only `Litestar.debug` compatibility and replaced removed `litestar.pagination` examples in Inertia docs with structural `msgspec.Struct` containers. ([#461](https://github.com/litestar-org/litestar-vite/pull/461))
- Bumped `codecov/codecov-action` from `7.1.1` to `7.2.0` in `.github/workflows/ci.yml`. ([#452](https://github.com/litestar-org/litestar-vite/pull/452))
- Refreshed Python (`uv.lock`), JavaScript (`package-lock.json`), and pre-commit lockfiles (including `anyio` `4.17.0`, `granian` `3.0.0`, `httpx2` `2.18.4`, `litestar-granian` `0.19.0`, `polyfactory` `3.5.1`, `oxfmt` `^0.85.0`, `oxlint` `1.100.0`, and `svelte` `5.63.1`), and aligned `CURRENT_NPM_VERSION_RANGES` and example `package.json` manifests to updated Vite (`8.4.6`), Angular (`22.3.4`), Astro (`7.5.5`), Autoprefixer (`10.7.1`), Inertia (`3.12.0`), Nitropack (`2.14.0`), Svelte (`5.63.1` / SvelteKit `3.7.0`), Vue (`3.5.48` / `vue-tsc` `3.4.5`), React plugin (`6.4.0`), and TanStack Router (`1.172.1`) releases. ([#459](https://github.com/litestar-org/litestar-vite/pull/459))

### Fixed

- Updated `normalize_validation_errors()` in `litestar_vite.inertia.precognition` to normalize `Enum` error codes, `ValidationException.extra`, and bracketed array-index keys. ([#461](https://github.com/litestar-org/litestar-vite/pull/461))
- Replaced the bare `ASGIApp` return annotation in `create_ssr_http_proxy_handler()` with slotted `_ProxyASGIResponse` and checked `scope.get("litestar_app")` before `scope.get("app")` in proxy middleware. ([#461](https://github.com/litestar-org/litestar-vite/pull/461))
- Updated `tools/check_docs_examples.py` to invoke `node` and `node_modules/typescript/bin/tsc` directly and skip TypeScript blocks when `node_modules` is absent unless `DOCS_EXAMPLES_STRICT=1` is set. ([#462](https://github.com/litestar-org/litestar-vite/pull/462))
- Updated `registerPreloadErrorHandler()` in `litestar-vite-plugin/helpers` to store a bounded, timestamped map of attempted chunk keys (64 active entries) with an overflow pause instead of a single `sessionStorage` string, stopping infinite reload loops when two or more distinct chunks persistently fail. Added `cooldownMs` (default 30 seconds, exported as `DEFAULT_PRELOAD_ERROR_COOLDOWN_MS`, or `Infinity` for full-session suppression) so URL-less errors such as Safari's dynamic import failure can recover on later deploys, guarded against repeated `onReload()` and `reload()` calls within the same page load, skipped events with `event.defaultPrevented`, moved `event.preventDefault()` after `onReload()` and `reload()` succeed, and migrated legacy single-string entries on read. ([#458](https://github.com/litestar-org/litestar-vite/pull/458))
- Fixed `tools/docs/generate_ts_docs.py` to parse indented interface property JSDoc comments and `@default` tags, handle empty `/**/` comments and multi-line member nesting without leaking comments or parameters, and escape backticks inside generated `<code>` cells. Updated four stale `@default` tags (`PluginConfig.bundleDir`, `PluginConfig.detectTls`, `TypesConfigShape.enabled`, and `LitestarIntegrationConfig.types`) to match runtime defaults and regenerated the TypeScript API reference pages. ([#458](https://github.com/litestar-org/litestar-vite/pull/458))

## 0.37.0 - 2026-12-28

### Added

- Exported `registerPreloadErrorHandler()`, `clearPreloadErrorState()`, `getPreloadErrorChunkKey()`, and `DEFAULT_PRELOAD_ERROR_STORAGE_KEY` from `litestar-vite-plugin/helpers` to recover from Vite `vite:preloadError` stale-chunk failures after deployments with once-per-chunk `sessionStorage` reload guards, and wired `registerPreloadErrorHandler()` into the standalone SPA scaffolding templates (`react`, `react-router`, `react-tanstack`, `vue`, `svelte`, and `angular`). ([#455](https://github.com/litestar-org/litestar-vite/issues/455))

### Changed

- Refreshed Python (`uv.lock`), JavaScript (`package-lock.json`), and pre-commit (`ruff-pre-commit` `v0.17.8`) lockfiles, including updated `httpx2` (`2.18.2`), `zensical` (`0.1.8`), and `ruff` (`0.17.8`) releases.

## 0.36.3 - 2026-12-23

### Fixed

- Removed the global `NotFoundException` override (`vite_not_found_handler`) from `VitePlugin.on_app_init()` so misses under `RuntimeConfig.extra_route_prefixes`, unmatched routes, and route-raised `NotFoundException` responses resolve through Litestar's default JSON 404 handler, `ProblemDetailsPlugin`, or `InertiaPlugin`. Set `MediaType.TEXT` on router-scoped `static_not_found_handler()` so empty static 404 responses emit `text/plain; charset=utf-8` instead of `application/json`. ([#449](https://github.com/litestar-org/litestar-vite/issues/449))
- Updated `_resolve_spa_route()` in `litestar_vite.handler._routing` to check the request `Accept` header via `request_accepts_html()` (handling RFC 9110 specificity and `q=0` rejections while allowing missing or wildcard headers), emit `Vary: Accept`, and pass `spa_cache_key_builder` to cached production SPA routes in `AppHandler.create_route_handler()` so cached HTML is never returned to non-HTML clients. ([#449](https://github.com/litestar-org/litestar-vite/issues/449))
- Switched `spa_handler_dev()` and `spa_handler_prod()` to pass `MediaType.HTML` instead of `"text/html; charset=utf-8"` so Litestar emits `Content-Type: text/html; charset=utf-8` once without a duplicate `charset` parameter. ([#449](https://github.com/litestar-org/litestar-vite/issues/449))

## 0.36.2 - 2026-12-16

### Fixed

- Aligned stylesheet RFC 8288 `Link` preload headers and ASGI `103 Early Hints` with the `crossorigin` mode of served HTML stylesheet tags in `ViteAssetLoader.render_preload_headers()`, `AppHandler.get_preload_headers()`, and `_resolve_inertia_preload_headers()`. Stylesheet preload headers now inspect served HTML tags via `extract_asset_crossorigin_modes()` with manifest SRI `integrity` and `.html` entry fallbacks, prioritize `AppHandler` preload headers for `spa` and `hybrid` Inertia responses, invalidate cached preload headers when `index.html` reloads, and avoid duplicating `crossorigin` attributes in `transform_asset_urls()`. ([#444](https://github.com/litestar-org/litestar-vite/issues/444))
- Extended `generateChannelsTs()` in `emit-channels-types.ts` to emit TypeScript types for JSON Schema Draft07 `type` arrays, `const`, positional tuple `items` (`maxItems` and `additionalItems`), `MultiFormatSchema` wrappers, boolean schemas (`true` / `false`), empty objects with `additionalProperties: false`, `operation.reply` directions (same-channel, cross-channel, and component replies), `#/components/messages/*` references, and RFC 6901 JSON-Pointer-escaped refs. ([#439](https://github.com/litestar-org/litestar-vite/issues/439))
- Updated `normalize_asyncapi_document()` to default missing `asyncapi` versions to `"3.1.0"`, RFC 6901-escape rewritten message pointers, and rewrite `#/channels/*` pointers inside channel messages, payloads, and `components`; updated `_invalidate_missing_asyncapi_outputs()` to detect `media_type="text/event-stream"` routes and union/generic `ServerSentEvent` return annotations; and updated `export_asyncapi()` to apply `app.type_encoders` when `serializer` is omitted. ([#439](https://github.com/litestar-org/litestar-vite/issues/439))
- Updated `createTypedChannels()` in `litestar-vite-plugin/helpers` to accept generated `CHANNEL_METADATA` directly or inside `{ basePath, metadata }`, strip Litestar path parameter converters (`{room_id:str}`), resolve full URLs and absolute `basePath` origins without losing the base host or prefix, and keep leading-slash route paths intact for `channels`-protocol addresses. ([#439](https://github.com/litestar-org/litestar-vite/issues/439))

### Changed

- Bumped `github/codeql-action/init` and `github/codeql-action/analyze` to `v4.39.6` in `.github/workflows/codeql.yml`, bumped `oxfmt` to `^0.82.0`, refreshed Python (`uv.lock`), JavaScript (`package-lock.json`), and pre-commit hook locks, and aligned `CURRENT_NPM_VERSION_RANGES` and all 21 `examples/*/package.json` manifests to updated Vite (`8.4.2`), Angular (`22.3.3`), Svelte (`5.60.2` / SvelteKit `3.5.2`), Vue (`3.5.47` / `vue-tsc` `3.4.1`), React types (`19.3.3`), and Astro (`7.4.14`) releases.

## 0.36.1 - 2026-12-11

### Fixed

- Resolved workspace-hoisted `node_modules` and `.bin` executables across `_resolve_js_cli()`, `_get_local_binary_cmd()`, `_get_local_js_cli_cmd()`, `_prepare_and_build()`, and `ViteDoctor` (`_check_node_modules()`, `_check_dist_files()`, `_check_typegen_package_dependencies()`) using `find_workspace_search_dirs()` and `find_node_modules_dirs()`, stopping at the nearest workspace root (`package.json` `workspaces`, `pnpm-workspace.yaml`, or `deno.json` `workspace`) or VCS root while preserving `bun` and `deno` direct-JS runtime prefixing. ([#436](https://github.com/litestar-org/litestar-vite/issues/436), [#438](https://github.com/litestar-org/litestar-vite/pull/438))

## 0.36.0 - 2026-12-08

### Added

- Added HTTP `QUERY` (RFC 10008) request-body forwarding in `ViteProxyMiddleware`, `SSRProxyMiddleware`, and `create_ssr_http_proxy_handler()`, and registered `HttpMethod.QUERY` on `create_ssr_http_proxy_handler()` when provided by the installed Litestar version. ([#434](https://github.com/litestar-org/litestar-vite/issues/434), [#435](https://github.com/litestar-org/litestar-vite/pull/435))

### Changed

- **Breaking**: Migrated `InertiaMiddleware`, `ProxyHeadersMiddleware`, `ViteProxyMiddleware`, and `SSRProxyMiddleware` from deprecated `litestar.middleware.AbstractMiddleware` to `litestar.middleware.ASGIMiddleware`, replacing `DefineMiddleware` and bare class registration in `VitePlugin` and `InertiaPlugin` with middleware instances. Applications wiring these classes manually should pass configured instances directly (for example, `ProxyHeadersMiddleware(trusted_hosts="127.0.0.1")` or `InertiaMiddleware()`) instead of `DefineMiddleware(...)`. ([#434](https://github.com/litestar-org/litestar-vite/issues/434), [#435](https://github.com/litestar-org/litestar-vite/pull/435))
- Raised the minimum `litestar` dependency floor to `litestar>=2.25.0` and updated documentation examples and tests to use explicit Litestar 2.25 parameter and body markers (`FromPath`, `FromQuery`, `JSONBody`, `MultipartBody`) and current plugin module imports (`litestar.plugins.jinja`, `litestar_htmx`). ([#434](https://github.com/litestar-org/litestar-vite/issues/434), [#435](https://github.com/litestar-org/litestar-vite/pull/435))

## 0.35.1 - 2026-12-08

### Fixed

- Restored `debug=True` auto-`dev_mode` in `litestar assets serve` and switched its dev/production check to `ViteConfig.is_dev_mode` so `debug=True`, `RuntimeConfig(dev_mode=True)`, and `VITE_DEV_MODE=true` all launch the Vite dev server without mutating declared host or port. ([#432](https://github.com/litestar-org/litestar-vite/pull/432))
- Cleared ambient `LITESTAR_VITE_TAURI` during web `assets build`, `assets serve`, and `assets deploy` invocations so explicit web runs do not inherit Tauri target settings. ([#432](https://github.com/litestar-org/litestar-vite/pull/432))
- Validated route names and exported metadata before `set_environment()` writes `.litestar.json` in `litestar assets build`, matching `litestar assets generate-types`. ([#432](https://github.com/litestar-org/litestar-vite/pull/432))
- Matched the configured OpenAPI schema mount prefix on a segment boundary in `extract_route_metadata()` so schema-visible user routes such as `/schemas` and `/schema-status` remain exported. ([#432](https://github.com/litestar-org/litestar-vite/pull/432))
- Validated JSON and non-empty `root`/`outDir` strings in `readTauriTarget()`, ignored `ENOENT` in Tauri build lock cleanup so original build failures are preserved, reset `configuredWebDirectories` across reused plugin instances, and parsed `tauri.conf.json` with `litestar.serialization.decode_json` for RFC 8259 JSON compliance. ([#432](https://github.com/litestar-org/litestar-vite/pull/432))

### Changed

- Re-exported `RouteNameCollisionError` from `litestar_vite.codegen` and documented it in the codegen API reference. ([#432](https://github.com/litestar-org/litestar-vite/pull/432))

## 0.35.0 - 2026-12-07

### Added

- Added an opt-in Tauri SPA target with dedicated frontend output, strict dev URL validation, and generated `createRoutes()` for an explicit API origin. ([#427](https://github.com/litestar-org/litestar-vite/pull/427))
- Added a named handler opt-in to export schema-hidden route URLs and Inertia page props while preserving OpenAPI visibility. ([#424](https://github.com/litestar-org/litestar-vite/pull/424))

### Fixed

- Generated `routes.ts` compiles with `noUncheckedIndexedAccess`, including when no routes are exported. ([#424](https://github.com/litestar-org/litestar-vite/pull/424))
- Bun SDK generation uses project-local Hey API tooling and prints the pinned install command when the tooling is missing. ([#425](https://github.com/litestar-org/litestar-vite/pull/425))
- Raised `IPCWorkerCrashError` in `WasmIPCTransport._dispatch_sync()` when an async SSR `Promise` fails to settle so exhausted QuickJS contexts are torn down and rebuilt on the next request. ([#428](https://github.com/litestar-org/litestar-vite/pull/428), [#431](https://github.com/litestar-org/litestar-vite/issues/431))

### Changed

- **Breaking**: Route generation rejects ambiguous route names and preserves existing artifacts. Give the conflicting handlers explicit, unique `name=` values before regenerating. ([#424](https://github.com/litestar-org/litestar-vite/pull/424))
- Updated pinned GitHub Actions SHAs (`actions/setup-node`, `astral-sh/setup-uv`, `github/codeql-action`), bumped `oxfmt` to `^0.81.0`, aligned `CURRENT_NPM_VERSION_RANGES` and example manifests (Vite 8.4.1, Nuxt 4.7.1, Vue, Angular, `@types/node`, and PostCSS), refreshed the Python and JavaScript dependency locks, and updated the release target to build artifacts after bumping the package version. ([#412](https://github.com/litestar-org/litestar-vite/pull/412), [#428](https://github.com/litestar-org/litestar-vite/pull/428))

## 0.34.0 - 2026-11-19

### Added

- Added `escape_json_for_html()` in `litestar_vite.html_transform`, the `inertia_page` `Markup` template context variable in `InertiaResponse.create_template_context()`, `TypeGenConfig.only_routes` and `TypeGenConfig.exclude_routes` for filtering exported routes and Inertia pages, `DeployConfig.include_sourcemaps` (`--include-sourcemaps` CLI flag), and configurable QuickJS memory and stack limits on `RuntimeConfig` / `WasmIPCTransport`. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- Added `SECURITY.md` and maintainer-scoped `.github/CODEOWNERS` rules for workflow and package manifests. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))

### Fixed

- Standardized HTML-safe JSON serialization across `inject_page_script()`, `ViteAssetLoader.render_routes()`, `AppHandler._transform_html()`, and `InertiaResponse.create_template_context()`, escaped fragment CSS links and Jinja CSRF inputs, replaced regex string interpolation in `set_data_attribute()`, and moved SPA HTML shell caching ahead of per-request CSRF injection. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- Scoped Inertia prop evaluation caches (`DeferredProp`, `OnceProp`, `OptionalProp`) to the active request instead of mutating shared prop instances, bounded partial-reload headers and unconsumed session flash queues, and masked 5xx exception details when `app.debug` is `False`. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- Replaced regex tag stripping in `sanitizeHtml()` with an element and attribute allowlist (with `<form>` DOM-clobbering guards), isolated `ls-html`/`ls-text` swaps from nested directive execution, restricted `expression.ts` primitive calls to an explicit allowlist, encoded path parameters and rejected `.`/`..` segments in `formatRouteUrl()` and generated `routes.ts`, and restricted `csrfFetch()` and HTMX CSRF headers to same-origin (`document.baseURI`) or explicit `trustedOrigins` targets. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- Aligned `ProxyHeadersMiddleware` with RFC 9110 repeated forwarded headers and strict authority validation, validated development WebSocket `Origin` headers and hotfile bare origins, normalized static metadata filtering (including symlinked subdirectories), and preserved explicit `dev_mode=False`. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- Standardized TypeScript and Python codegen literal escaping and identifier/reserved-word validation, excluded `include_in_schema=False` routes from codegen exports, and aligned scaffold and example defaults to loopback dev servers and environment-driven debug/session settings. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))

### Changed

- **Breaking**: Vite development server binding now defaults to `127.0.0.1` instead of `0.0.0.0`, and `VITE_ALLOW_REMOTE` is no longer set by default. Docker or remote development setups must set `VITE_ALLOW_REMOTE=1` or configure `server.host` explicitly. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- **Breaking**: CLI type generation (`litestar assets generate-types`) now resolves `litestar-vite-typegen` from local `node_modules/.bin` and no longer falls back to `npx` when the binary is absent. Install `litestar-vite-plugin` in project `devDependencies` or ensure the binary is on `PATH`. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- **Breaking**: Inertia redirect resolution (`_get_redirect_url()`) now accepts only leading-slash relative paths or same-origin HTTP(S) URLs, falling back to the configured redirect target for cross-origin or protocol-relative `Referer` headers. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- **Breaking**: `VitePlugin.get_static_server_config()` narrows Granian's `StaticPlacement.NATIVE` mount to `<asset_url>/assets` when `bundle_dir` contains build metadata (such as `manifest.json` or `.vite/manifest.json`), serving top-level `bundle_dir` files through Litestar's ASGI static router with `404` responses for metadata files and dotfiles; non-dev static serving also no longer mounts `resource_dir` under `asset_url`. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- Raised the `jinja` extra floor to `jinja2>=3.1.6` and updated the `vite` peer dependency range in `package.json` to `^7.3.7 || >=8.3.3`. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- Defaulted `VITE_AUTO_DEV_MODE`, `DeployConfig.delete_orphaned`, and `DeployConfig.include_sourcemaps` to `False`, moved Nuxt `apiProxy` into server-only `runtimeConfig.litestar`, and enabled per-run bridge token verification and `server.fs.deny` rules for `.litestar.json` and hotfiles in development mode. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))
- Split `.github/workflows/publish.yml` into isolated build and tag-guarded release jobs, added least-privilege `contents: read` permissions, pinned external GitHub Actions across `.github/workflows/*.yml` to full commit SHAs, and refreshed Python, JavaScript, and pre-commit dependencies. ([#407](https://github.com/litestar-org/litestar-vite/pull/407))

## 0.33.1 - 2026-11-16

### Fixed

- Fixed AsyncAPI normalization in `normalize_asyncapi_document()` and `_rewrite_operation_references()` so `operation.reply.channel.$ref` and `operation.reply.messages[].$ref` rewrite to re-keyed channel keys alongside `operation.channel` and `operation.messages`, while keeping component-level `$ref` replies intact. ([#395](https://github.com/litestar-org/litestar-vite/issues/395), [#404](https://github.com/litestar-org/litestar-vite/pull/404))

### Changed

- Updated `litestar-vite-plugin` optional peer dependency `@hey-api/openapi-ts` to `^0.99.0` with `typescript` pinned below `7.0.0` in Dependabot, updated `sveltekit` scaffolding templates to SvelteKit 3 / `@sveltejs/adapter-node` 6 (`#lib/*` imports and inline `sveltekit()` options in `vite.config.ts` without `svelte.config.js`), updated `astro` scaffolding templates to Astro 7 (`@tailwindcss/vite`), and aligned all example `package.json` manifests. ([#404](https://github.com/litestar-org/litestar-vite/pull/404))
- Updated `.github/workflows/e2e-examples.yml` to run on Node 24 for Astro 7 compatibility and refreshed Python, JavaScript, and pre-commit dependencies (`uv.lock`, `package-lock.json`, `.pre-commit-config.yaml`). ([#404](https://github.com/litestar-org/litestar-vite/pull/404))

## 0.33.0 - 2026-11-03

### Added

- Added first-class Deno 2.x and Bun runtime support: `RuntimeConfig.executor` is detected from
  `bun.lock`/`bun.lockb`, `deno.lock`/`deno.json`/`deno.jsonc`, `pnpm-lock.yaml`,
  `yarn.lock`, `package-lock.json`, or `package.json#packageManager`; `DenoExecutor` uses
  `deno task`/`deno install`/`deno outdated --update`; type generation emits Deno/Bun-compatible
  module specifiers; `litestar assets doctor` warns on executor/lockfile mismatches. New optional
  extras `litestar-vite[node]`, `[bun]`, and `[deno]` install PEP 425 runtime wheels and
  `RuntimeConfig.provisioning_mode` (`auto`/`wheel`/`nodeenv`/`system`) controls where
  binaries are resolved from. ([#390](https://github.com/litestar-org/litestar-vite/pull/390))
- Added Vite backend-integration and ASGI modernization: recursive `<link rel="modulepreload">` and
  transitive CSS injection from the manifest graph, CSP `nonce` and SRI `integrity` propagation,
  RFC 8288 `Link` preload headers (`RuntimeConfig.link_preload_headers`), opt-in `103 Early Hints`
  via the ASGI `http.response.early_hint` extension (`RuntimeConfig.early_hints`), immutable
  `Cache-Control` for hashed files under the Vite `assets` directory
  (`RuntimeConfig.immutable_cache_headers`), `404` for `manifest.json`/`.vite/manifest.json`/
  `ssr-manifest.json`/`.litestar.json`/`hot` on the static route, and binary WebSocket frame
  forwarding in the HMR proxy. Static hooks are router-level and keep Granian
  `StaticPlacement.NATIVE` eligibility; they do not apply to Granian-native file hits. ([#390](https://github.com/litestar-org/litestar-vite/pull/390))
- Added self-contained production SSR: the npm plugin now defaults `ssr.noExternal: true` for
  production SSR builds and `litestar-vite-plugin/ssr-worker` no longer imports `node:readline`,
  so the same `ssr.js` runs under Node, Bun, Deno, and QuickJS. The worker exits on
  `stdin` EOF after draining in-flight requests. **Breaking:** projects that relied on SSR bundles
  resolving packages from `node_modules` at runtime must opt out with `ssr: { noExternal: [] }`
  (or a package allow-list) in `vite.config.ts`; see [Migrating to v0.33](learn/migration-0-33.md). ([#390](https://github.com/litestar-org/litestar-vite/pull/390))
- Added experimental in-process `WasmIPCTransport` (`litestar-vite[wasm]`, QuickJS) with ES-module
  bundle loading, a global shim (`TextEncoder`/`TextDecoder`, `queueMicrotask`, `setTimeout`),
  per-request engine time limits, and automatic context rebuild after a timeout.
  `RuntimeConfig.ssr_transport` (`auto`/`stdio`/`wasm`) and `resolve_ssr_transport` select the
  production transport. ([#390](https://github.com/litestar-org/litestar-vite/pull/390))
- Added WebSocket route metadata extraction (`WebSocketRoute` with `protocol="websocket"` and
  AsyncAPI `channel_key` alignment) and type-safe `wsRoute()` / `route.ws()` helpers in generated
  `routes.ts` and `litestar-vite-plugin/helpers`. ([#390](https://github.com/litestar-org/litestar-vite/pull/390))
- Added Python 3.15 classifier and CI test matrix coverage (`allow-failure` input in `.github/workflows/test.yml`). ([#381](https://github.com/litestar-org/litestar-vite/pull/381))

### Fixed

- Fixed `process_session_props()` and `process_shared_prop_types()` in `litestar_vite.codegen` emitting raw Python built-in type names (`str`, `int`, `float`, `bool`, `dict`, `list`) into `page-props.ts` instead of mapping them through `python_type_to_typescript()`. ([#389](https://github.com/litestar-org/litestar-vite/issues/389), [#394](https://github.com/litestar-org/litestar-vite/pull/394))

### Changed

- Redesigned the documentation with modular framework and Inertia.js guides, interactive SVG architecture diagrams, runnable standalone examples, and automated Python/TypeScript/CLI reference generation. ([#390](https://github.com/litestar-org/litestar-vite/pull/390), [#394](https://github.com/litestar-org/litestar-vite/pull/394))
- Updated `_configure_static_files()` documentation and static router handler tests to reflect handler-level `opt` scoping without stale `litestar-security` parent-layer exclusion comments. ([#356](https://github.com/litestar-org/litestar-vite/issues/356))

## 0.32.0 - 2026-09-28

- Added AsyncAPI export and TypeScript channel type generation from a registered
  `litestar-asyncapi.AsyncAPIPlugin`. Applications without that plugin no longer receive
  inferred realtime schemas. ([#368](https://github.com/litestar-org/litestar-vite/pull/368))
- Added IPC subsystem (`litestar_vite.ipc`) using `StdioIPCTransport` for production `stdio` workers and `TCPStreamIPCTransport` for development Vite `ModuleRunner` SSR, with circuit breaking (`SSRCircuitBreaker`) and client-side hydration fallback. ([#369](https://github.com/litestar-org/litestar-vite/pull/369))
- Replaced `httpx` with `httpx2` as the runtime HTTP client for pooled asset and framework HTTP proxying;
  development SSR RPC also uses a managed `httpx2` pool inside `TCPStreamIPCTransport`,
  while production SSR keeps the stdio IPC protocol. ([#369](https://github.com/litestar-org/litestar-vite/pull/369))
- Declared `markupsafe` as a runtime dependency so a minimal installation can import the
  asset loader without installing the optional Jinja template engine.
- Added Vite `ModuleRunner` dev SSR plugin (`RunnableDevEnvironment.runner`) and recursive importer cache
  invalidation for in-memory SSR during development. ([#369](https://github.com/litestar-org/litestar-vite/pull/369))
- Restricted development SSR to configured entrypoints and component roots, rejecting
  browser-origin RPC requests and paths outside those roots.
- Added server-side UI component fragment rendering (`ComponentResponse`, Jinja `vite_fragment`
  global, and `<litestar-island>` custom element) with scoped CSS chunk injection from `manifest.json`
  for HTMX partial swaps and Jinja templates. ([#369](https://github.com/litestar-org/litestar-vite/pull/369))
- Updated Inertia HTML transform to use slot/token replacement (`<!--inertia-head-->` and
  `<!--inertia-body-->`) with fallback to `#app` selector replacement, and routed SSR requests
  through the IPC transport layer. ([#369](https://github.com/litestar-org/litestar-vite/pull/369))
- Enforced Vite 7+ minimum runtime baseline (`>=7.0.0`), updated scaffolding templates for Vite 8 and
  `rolldownOptions`, and bundled dev SSR, worker, and fragment entrypoints in the JS package. ([#369](https://github.com/litestar-org/litestar-vite/pull/369))
- Fixed SSR token replacement preserving user data, strict failure behavior when the circuit
  breaker is open, and Jinja fragment rendering with dependency injection and response caching.
  Bounded worker startup/write deadlines and cancellation-safe cleanup prevent stranded
  requests and processes. Added compiled component registries and framework-specific island
  hydration, and corrected generated scaffold builds.
- Upgraded Python and JavaScript dependencies and updated the Makefile upgrade workflow to use `prek update`.
- Replaced HTTP Inertia SSR configuration with development ModuleRunner and production stdio
  workers. Removed `url`, `auto_start`, `health_check`, and `health_check_timeout`;
  SSR failures now fall back to client rendering by default. See [v0.32 Migration Guide](learn/migration-0-32.md)
  for dependency, configuration, and generated-artifact migration steps.

## 0.31.0 - 2026-08-17

- Emitted configured CSRF cookie and header names (`CSRF_COOKIE_NAME` and `CSRF_HEADER_NAME`)
  as static constants in generated TypeScript route definitions (`routes.ts`) sourced from
  `app.csrf_config`. ([#353](https://github.com/litestar-org/litestar-vite/issues/353))
- Added static fallback support to frontend CSRF helpers (`getCsrfHeaderName`, `getCookieToken`,
  `getCsrfToken`, `csrfHeaders`, and `csrfFetch`) so generated constants can be passed in
  non-server-rendered contexts (e.g. standalone SPA dev servers, unit tests, and API clients)
  while preserving runtime window global precedence. ([#353](https://github.com/litestar-org/litestar-vite/issues/353))
- Updated dependencies and version metadata for 0.31.0.

## 0.30.1 - 2026-08-15

- Fixed static route authentication metadata emission at handler level and decoupled native static
  serving eligibility. ([#349](https://github.com/litestar-org/litestar-vite/issues/349),
  [#350](https://github.com/litestar-org/litestar-vite/issues/350),
  [#351](https://github.com/litestar-org/litestar-vite/pull/351))

## 0.30.0 - 2026-08-11

- Fixed direct `msgspec.Struct` Inertia handler returns to use serialized top-level field names,
  including struct `rename=` rules and explicit `msgspec.field(name=...)` aliases.
  ([#345](https://github.com/litestar-org/litestar-vite/issues/345))
- Added async and synchronous `ViteAssetLoader` APIs for resolving exact secondary Vite HTML
  entries in development and their explicit artifacts in production. The paired npm endpoint safely
  reads entries beneath the configured Vite root, and optional absolute development asset URLs support
  documents opened outside the application origin. ([#346](https://github.com/litestar-org/litestar-vite/issues/346))

## 0.29.1 - 2026-08-04

- Fixed relative hot-file paths being rebased against the Vite root when `bundleDir` is absolute.
  The core plugin and framework integrations now share the same resolver, so the hot file is written
  directly beneath the configured bundle directory. ([#341](https://github.com/litestar-org/litestar-vite/issues/341),
  [#343](https://github.com/litestar-org/litestar-vite/pull/343))
- Fixed Vite 8.1 and newer compatibility proxies erasing HMR defaults with enumerable `undefined`
  values. HMR options now merge only defined values, explicit overrides and disable flags are preserved,
  and proxy mode lets Vite infer the browser client port from `@vite/client` instead of synthesizing a
  potentially stale Litestar port. ([#342](https://github.com/litestar-org/litestar-vite/issues/342),
  [#343](https://github.com/litestar-org/litestar-vite/pull/343))
- Changed the internal Vite build and test configurations to use `import.meta.dirname` so they work
  with Vite's native config loader without compatibility warnings.
- Updated the release metadata to 0.29.1 and refreshed the Python and JavaScript dependency locks,
  including `bump-my-version` 1.5.0 and `fsspec` 2026.7.0. ([#340](https://github.com/litestar-org/litestar-vite/pull/340))

## 0.29.0 - 2026-07-27

- Added `InertiaConfig.shared_page_prop_types` for typing props pushed at request time with
  `share()`. Guards and middleware have no naming site the generator can read, so `auth` and
  similar props previously fell back to a synthesized `AuthData` shape. Declared annotations are
  registered against the same OpenAPI schema registry as route props, so nested models resolve to the
  identical generated TypeScript type instead of a hand-maintained duplicate. Plain models, containers,
  and unions are all accepted. The field holds types only and never values.
- Added a generated `inertia.d.ts` that fills Inertia's `flashDataType` configuration slot with the
  generated `FlashMessages` interface, making `page.flash.success` a `string[]` rather than
  `unknown`. It is referenced from `page-props.ts` so it still applies when a `tsconfig.json`
  excludes the generated directory. `include_default_flash=False` skips it and removes any stale copy.
- Added `csrfCookieName` and `csrfHeaderName` to the `.litestar.json` bridge and injected browser
  state. `getCsrfToken()`, `getCsrfHeaderName()`, `csrfHeaders()`, `csrfFetch()`, and the HTMX
  extension now follow custom `CSRFConfig(cookie_name=..., header_name=...)` values automatically.
- Fixed `litestar assets init` failing with a bare `ModuleNotFoundError` when the `jinja` extra was
  not installed. Scaffolding now raises `MissingDependencyError` with install instructions from every
  entry point, and writes no files before failing.
- Fixed the install hints in `MissingDependencyError`. The direct-install hint named the extra instead
  of the distribution (`pip install jinja` rather than `pip install jinja2`), and storage backends
  suggested a `litestar-vite[gcsfs]`-style extra that does not exist.
- Fixed the empty generated `static-props.ts` describing itself as "currently empty" while pointing at
  `ViteConfig.static_props`. Inertia applications typically use the unrelated
  `InertiaConfig.extra_static_page_props`, so an empty file read like a generation failure.
- Fixed the Astro integration silently ignoring a user-supplied `executor`; the Nuxt and SvelteKit
  integrations already honored it. `LitestarAstroConfig` now accepts `executor` like the others.
- Fixed `AssetNotFoundError` and `ManifestNotFoundError` discarding the paths passed to them. The
  messages still omit filesystem paths, which are now available as `file_path` and `manifest_path`
  attributes.
- Changed SPA/proxy route derivation so `/api` and `/schema` are reserved only when registered
  Litestar routes, OpenAPI configuration, or `RuntimeConfig.extra_route_prefixes` claim them. Add
  `extra_route_prefixes=("/api",)` if an application relied on the old guessed fallback.
- Changed Inertia `share()` so top-level `defer()`, `optional()`, `once()`, and `always()`
  callables run only when the current response renders them or when a redirect needs to persist
  them. The `True`/`False` return contract is unchanged, and async special props still return
  `False` because they cannot be persisted synchronously across redirects.
- Changed Inertia transient state to stay request-local when the current response can consume it
  and to use the configured session automatically when state must survive a redirect. Existing
  session-backed application setup remains compatible.
- Changed `mode="external"` back to a fully supported alias of `mode="framework"`. It no longer emits
  a `DeprecationWarning`, and still requires `runtime.external_dev_server`. All five mode aliases
  (`inertia`, `htmx`, `ssr`, `ssg`, `external`) are permanent and silent.
- Changed `litestar assets doctor` to isolate each diagnostic check. A check that fails is reported as
  a warning instead of aborting the whole run.
- Changed the SPA development handler to send `text/html; charset=utf-8`, matching what the production
  handler already sent.
- Changed the per-framework `AstroTypesConfig`, `NuxtTypesConfig`, `SvelteKitTypesConfig`, and
  `TypesConfig` types into aliases of one shared definition. The names and accepted fields are
  unchanged; the integrations can no longer drift apart.
- Deprecated `materialize_shared_props_to_session()` for removal in v0.30.0; Inertia redirect
  responses now perform the compatible session handoff automatically.
- Replaced HTMX JSON-template expression evaluation with a CSP-safe allowlist interpreter. Assignment,
  `new`, functions/arrows, computed indexing, array literals, and globals other than `JSON` and
  `Math` are no longer supported. Reserved data-field names include `constructor`, `__proto__`,
  `prototype`, `apply`, `call`, `bind`, `arguments`, `callee`, `caller`, and the
  `__define*`/`__lookup*` names; rename those fields before using them in expressions.
  `@event` now exposes a sanitized `$event` wrapper instead of the raw DOM event. Applications may
  remove CSP `script-src 'unsafe-eval'` when no other code requires it.
- **Breaking**: `MissingDependencyError` takes `extra` in place of `install_package`. `extra` names
  a `litestar-vite` extra and may be omitted for dependencies that are not exposed as one.
- **Breaking**: Removed `litestar_vite.commands` and `init_vite()`. Use `litestar_vite.scaffolding`
  (`TemplateContext` plus `generate_project()`), which is what `litestar assets init` calls and
  which supports Tailwind, subdirectory output, and client/Zod generation that `init_vite()` did not.
- **Breaking**: Removed `create_ssr_proxy_controller()` and `create_ssr_websocket_handler()`,
  deprecated since 0.23.0. Use `SSRProxyMiddleware` for HTTP and `create_ssr_ws_proxy_handler()` for
  WebSocket HMR.
- **Breaking**: Removed `inject_body_content()`, `inject_json_script()`, and
  `set_element_inner_html()` from `litestar_vite.html_transform`, along with the unused
  `InertiaProps` type. `html_transform` now declares an explicit `__all__`.
- **Breaking**: `flash` and `errors` are no longer generated into `GeneratedSharedProps`. Inertia
  carries both on the page object, and the runtime has always sent them that way, so the generated types
  were the only thing that disagreed. `page.props.flash` never held a value at runtime and now fails to
  compile; read `page.flash` instead. `page.props.errors` keeps working because Inertia declares it,
  and gains the accurate `string` value type in place of the `string[]` that was generated before.
- **Breaking**: `include_default_flash` no longer emits an `auth` prop as a side effect. Applications
  running `include_default_auth=False` with `include_default_flash=True` previously received a
  generated `auth` entry anyway; set `include_default_auth=True` to keep it.

## 0.28.0 - 2026-07-25

- Added zero-dependency browser stream helpers for generic WebSocket/SSE routes,
  regular Litestar Channels routes, and Litestar Queues routes, including
  reconnect backoff, health, heartbeat filtering, deduplication, and gap
  warnings.
- Added the light-DOM `<litestar-stream>` custom element with optional JSON
  template swapping. For JSON streams it replaces `htmx-ext-ws` and
  `htmx-ext-sse` rather than layering a second reconnect policy.
- Added optional `litestar-vite-plugin/react`, `/vue`, and `/svelte`
  adapters with both generic and queue-specific bindings.
- Added a server-neutral production static-provider contract for optional Granian 0.16+ native serving while retaining Litestar's static route on every ASGI server.
- Added an explicit native/ASGI placement result with a diagnostic reason for development, framework/SSR, protected or customized assets, unsafe routes, and invalid production builds.
- Fixed Vite and Inertia SSR sidecar ownership so the Litestar server lifespan performs graceful process-group cleanup without installing competing global signal handlers.
- Fixed Vite's run-environment handling so built-in Uvicorn and Granian-backed `litestar run` commands expose the same effective host and port to frontend sidecars and the `.litestar.json` bridge.
- Changed Vite hotfile readiness so the JS plugin writes the hotfile only after the dev server is listening.
  Python now pre-writes only user-asserted `ExternalDevServer` targets, so requests arriving during Vite
  startup fall through to built assets instead of proxying to an unbound socket and returning `502`.
- Hardened Vite 8.1 HMR compatibility by emitting network options under `server.ws.*` on Vite 8.1+,
  retaining `server.hmr.*` emission for Vite 7 / 8.0, and continuing to read either shape from user
  configuration.

## 0.26.1 - 2026-07-06

- Fixed `litestar assets build` so `.litestar.json` is written before pre-build code generators and the JS typegen CLI read the Vite bridge.

## 0.26.0 - 2026-07-05

### Migration notes

- Inertia asset-version mismatches now follow the protocol more strictly: stale `GET` visits receive the `409` refresh response, while stale non-`GET` submissions continue to their handlers. Review handlers that relied on non-`GET` mismatch short-circuiting.
- Inertia infinite-scroll metadata is now emitted as `scrollProps` keyed by data prop name. Frontend code that read a single flat scroll config should read `scrollProps.<propName>` instead.
- Type generation now fails production builds by default when generation fails. Set `TypeGenConfig(fail_on_error=False)` or `types.failOnError = false` to keep warn-only build behavior.
- `litestar assets init --no-prompt` now defaults TypeScript type generation and API client generation ON (previously off). Pass the new `--no-enable-types` or `--no-generate-client` flags to restore the previous behavior non-interactively.
- `litestar assets init --no-prompt` now aborts with exit code `2` when scaffold files (e.g. `package.json`, `vite.config.ts`) already exist, instead of proceeding and skipping them. Pass `--overwrite` to proceed non-interactively.

- Fixed Inertia asset-version mismatch handling so only `GET` requests can return the protocol `409` refresh response; non-GET submissions now continue to their handlers instead of being downgraded and losing the request body. (#306)
- Fixed `share()` with Inertia redirects so top-level sync special props are materialized before session storage and async special props are skipped instead of crashing session serialization. (#306)
- Fixed request-scope Inertia shared props so they are still rendered on routes without session middleware.
- Fixed Inertia infinite-scroll `scrollProps` to emit a record keyed by data prop name, matching the official client protocol. (#306)
- Fixed explicit Inertia `scroll_props=` responses so metadata is keyed by the returned data prop when there is a single route prop.
- Fixed auto-wrapped Inertia responses so non-Inertia JSON handlers preserve Litestar's resolved `201`/`204` status codes while user-created `InertiaResponse` statuses still win. (#306)
- Fixed Precognition validation success handling for handlers without an explicit `request` parameter by using the middleware request context. (#306)
- Fixed Inertia SSR serialization so app, handler, and response type encoders are honored for custom page prop values. (#306)
- Fixed Inertia partial reloads so `deferredProps` metadata is omitted on partial responses while initial responses still advertise deferred props. (#306)
- Fixed Inertia partial reloads so plain dict route props honor `X-Inertia-Partial-Data` and `X-Inertia-Partial-Except` independently.
- Fixed `litestar assets init` so generated `package.json` files no longer emit duplicate dependency keys. (#302, #303)
- Fixed type generation so the JS plugin resolves local `@hey-api/openapi-ts` installs first, uses a pinned package-manager fallback when needed, fails production builds loudly by default, and lets `TypeGenConfig(fail_on_error=False)` or `types.failOnError = false` opt out. (#311, #314)
- Fixed Deno type-generation fallback execution when the providing npm package exposes a binary with a different name.
- Fixed type generation reliability for generated outputs by preserving queued dev regenerations, checking that expected output files exist before reusing caches, watching `routes.json`, emitting `static-props.ts` from the shared CLI path, and handling semantic aliases and nested hey-api operation types. (#311, #314)
- Fixed Vite dev-server resilience by revalidating hotfile targets by mtime, recovering after missing or replaced hotfiles, tolerating additive/corrupt bridge config files, aligning TLS certificate env vars, and preserving static-files defaults when user overrides leave fields unset. (#312, #314)
- Fixed `litestar assets init` scaffold correctness for framework variants without dedicated directories, Tailwind CSS/PostCSS dependencies and entry inputs, current hey-api/TanStack/Vite template APIs, transactional writes, and non-interactive collision handling. (#313, #314)
- Updated npm publishing to use trusted publishing with provenance and no npm token. (#314)
- Fixed Vite dev-server lifecycle handling so unexpected exits are restarted with capped backoff and intentional shutdowns do not trigger restarts. (#317)
- Fixed Vite dev-server auto-restart so each recovered crash gets a fresh retry budget instead of exhausting the lifetime budget.
- Changed SPA/proxy route-prefix fallbacks so `/docs` is no longer reserved unless Litestar actually registers docs there or `RuntimeConfig.extra_route_prefixes` includes it. (#317)
- Added `ViteConfig(enabled=...)` and `VITE_ENABLED` so Vite routes and lifespans can be disabled in CLI, worker, and test contexts while keeping asset CLI commands available. (#301, #310)
- Added `RuntimeConfig.extra_route_prefixes` for deliberately reserving custom backend prefixes from SPA/proxy fallbacks. (#317)
- Added `--no-enable-types` and `--no-generate-client` opt-out flags to `litestar assets init` so `--no-prompt` runs can disable TypeScript type generation and API client generation non-interactively.
- Fixed `getCsrfToken()` so SPA and HTMX helpers can fall back to the `csrftoken` or `XSRF-TOKEN` cookie when injected page-state sources are absent. (#299, #310)
- Hardened HTMX helper handling so dynamic `href`, `src`, and `action` attributes reject dangerous protocols and expression checks catch denied globals reconstructed through string concatenation. (#316)
- Simplified Vite integration internals by consolidating type-config resolution, hotfile handling, proxy helpers, Inertia prop wrappers, and typing-only helper paths without removing public exports. (#316)
- Reduced duplicate work in type generation, route metadata extraction, proxy header filtering, deploy diffing, bridge reads, placeholder probing, and Inertia response wrapping while preserving generated output paths and public behavior. (#315)
- Fixed SPA startup so async lifespan initialization uses the async handler path and custom Inertia component option keys are preserved when startup wrappers are installed. (#315)
- Fixed production SPA manifest resolution for Vite's default `.vite/manifest.json` path and recursive deploy change detection for nested bundle assets. (#315)
- Updated Python dependencies: `typing-extensions` 4.16.0, `prek` 0.4.8, `slotscheck` 0.20.1, and `coverage` 7.15.0. (#309)

## 0.25.0 - 2026-06-25

- Fixed Vite 8.1 HMR compatibility by moving network overrides to `server.ws.*` (#292, #293).

## 0.24.1 - 2026-06-07

- Fixed structured handler returns so Inertia bootstrap responses expose them as HTML props (#272, #277).

## 0.24.0 - 2026-06-03

- Excluded the SPA handler's own routes from the Litestar route prefix list so SPA fallbacks no longer mask real backend routes (#264).
- Added Python 3.14 to the CI test matrix (#263).
- Fixed Inertia partial reloads so resolved keys are removed from `deferredProps` and non-requested properties are not included in the response (#265).
- Replaced Biome with Oxlint and Oxfmt for JavaScript linting and formatting (#232).
- Prepared the integration for Litestar 3 deprecations and tightened Inertia bootstrap behavior (#269).

## 0.23.4 - 2026-05-06

- Fixed Inertia bootstrap responses to always use the HTML content type (#256).

## 0.23.3 - 2026-05-04

- Normalized browser app URLs (#255).
- Honored RuntimeConfig.executor for local typegen binary on bun/deno (#253).

## 0.23.2 - 2026-05-04

- Preserved resolved Vite hotfile targets (#252).

## 0.23.1 - 2026-05-03

- Fixed the asset loader so it re-reads the hotfile on demand (#251).

## 0.23.0 - 2026-05-03

- Fixed VitePlugin startup so it eagerly invokes `InertiaPlugin.on_app_init` (#249).
- Cleaned up dev proxy and config (#250).

## 0.22.2 - 2026-05-03

- Fixed proxy requests so `GET`, `HEAD`, and `OPTIONS` requests do not send request bodies (#242, #246).
- Fixed Inertia async prop callbacks by pre-resolving `optional()`, `defer()`, `lazy()`, and `once()` callbacks on the request event loop, avoiding asyncpg/aiosqlite/sqlspec cross-loop failures (#244, #245).
- Fixed Inertia page remounts during navigation and partial reloads by memoizing `resolvePageComponent` wrappers with a `WeakMap` (#245).
- Removed the internal `BlockingPortal` path from Inertia prop rendering; direct unresolved async prop rendering now raises `RuntimeError` because async callbacks are resolved during response dispatch (#245).
- Fixed dev-proxy and Inertia fallback regressions (#248).

## 0.22.1 - 2026-04-19

- Fixed metadata extraction for Inertia deferred props before initial and partial response filtering (#236, #241).
- Updated the documentation build so `llms.txt` and `llms-full.txt` are published at the site root (#240, #241).
- Isolated TanStack Router generated assets into `src/generated/` in the examples and scaffolding templates (#241).
- Changed non-Inertia scaffold defaults to use `src` as `resource_dir` while keeping Inertia templates on `resources` (#241).
- Updated CLI and documentation wording to consistently use `litestar assets` and document `--frontend-dir` (#241).
- Added Node 24 to CI (#234).

## 0.22.0 - 2026-03-30

- Updated LLM guidance text (#230).
- Added `extra_commands` to `TypeGenConfig` for frontend code-generation CLIs (#231).

## 0.21.1 - 2026-03-29

- Fixed `resolvePageComponent` types for compatibility with the Inertia v3 `ComponentResolver` (#229).

## 0.21.0 - 2026-03-29

- Fixed type-generation builds and enabled Inertia 3.0 support (#227).

## 0.20.0 - 2026-03-23

- Added Vite 8 support (#217).
- Normalized resolved command binaries (#218).
- Hardened the bridge schema and added config validation (#219).
- Updated Angular packages to latest in examples (#220).

## 0.19.0 - 2026-03-09

- Aligned stable inertia contract and bootstrap guidance (#209).

## 0.18.4 - 2026-03-05

- Prevented proxy bypasses for dev CSS assets and hardened diagnostics (#208).

## 0.18.3 - 2026-03-03

- Aligned proxy/static and inertia script payload handling (#205).
- Synced `llms.txt` and `llms-full.txt` to the v0.18.3 codebase (#206).

## 0.18.2 - 2026-02-23

- Fixed CLI file-existence checks so they respect `--frontend-dir` (#190).
- Allowed numeric framework selection in assets init prompt (#197).
- Fixed CLI next-step output so it includes the `--frontend-dir` path (#191).
- Fixed the docs logo target and removed stale `watch_patterns` documentation (#199).
- Fixed module-prefixed enum type resolution and updated docs (#200).

## 0.18.1 - 2026-02-04

- Fixed CLI initialization so it respects the configured `--frontend-dir` path (#186).
- Improved openapi-ts error handling and included `LICENSE` in the npm package (#187).

## 0.18.0 - 2026-01-29

- Fixed proxy handling for `node_modules` paths and made SPA caching configurable (#184).

## 0.17.0 - 2026-01-19

- Changed the restricted test port from 5061 to 5050 (#177).
- Added the static-props bridge and fixed the HTMX template (#178, #179).

## 0.16.4 - 2026-01-07

- Updated path validation logic to reduce spurious warnings (#175).

## 0.16.3 - 2026-01-06

- Removed outdated context files for Litestar, React, Svelte, Vue, Vite, and Testing (#174).

## 0.16.2 - 2026-01-05

- Fixed PyPI publishing by building Python distributions into `dist/py` so JavaScript build output is not uploaded as a Python package (#173).

## 0.16.1 - 2026-01-05

- Fixed source distributions by including `package.json` and `package-lock.json` for the build hook (#172).

## 0.16.0 - 2026-01-05

- Cleaned up and updated console format (#171).

## 0.15.0 - 2025-12-22

- Finalized the 0.15.0 overhaul after the prerelease series, including single-port Vite integration, framework-mode docs, Inertia protocol improvements, stronger type generation, route helpers, and Precognition support.
- This release is a migration point; users should review the updated docs before upgrading from 0.14.x.

## 0.15.0-rc.5 - 2025-12-21

- Added ProxyHeadersMiddleware for secure reverse proxy support (#168).
- Added Precognition support (#169).

## 0.15.0-rc.4 - 2025-12-20

- Fixed session helpers to return `bool` and added a query-parameter fallback for flash messages (#165).

## 0.15.0-rc.3 - 2025-12-19

- Fixed page-prop type resolution and deployment configuration (#161).
- Fixed deterministic build output and write-on-change (#162).
- Split large modules into packages (#163).

## 0.15.0-rc.2 - 2025-12-16

- Detected Inertia mode from `hybrid` in `.litestar.json` (#158).
- Restored route helpers for runtime navigation (#159).

## 0.15.0-rc.1 - 2025-12-15

- Added auto-install during builds (#152).

## 0.15.0-beta.6 - 2025-12-13

- Cleaned up routing internals (#151).

## 0.15.0-beta.5 - 2025-12-11

- Cleaned up external handler (#148).
- Enhanced body parameter detection for route handlers (#149).

## 0.15.0-beta.4 - 2025-12-10

- Improved pagination support (#146).

## 0.15.0-beta.3 - 2025-12-09

- Updated CI to bypass checks for GIF generation (#143).
- Prevented vite proxy from shadowing litestar routes (#144).

## 0.15.0-beta.2 - 2025-12-09

- Fixed Litestar route handling (#138).
- Fixed the Vue Inertia favicon (#140).
- Added the litestar-fullstack reference link (#142).

## 0.15.0-beta.1 - 2025-12-08

- Added animated console gifs (#130).
- Improved Inertia configuration and integration behavior (#131).
- Fixed proxy handling (#132).

## 0.15.0-alpha.7 - 2025-12-07

- Hardened Inertia security and quality behavior (#127).

## 0.15.0-alpha.6 - 2025-12-06

- Enhanced type generation from OpenAPI schemas (#120).

## 0.15.0-alpha.5 - 2025-12-05

- Added end-to-end tests for examples (#119).

## 0.15.0-alpha.4 - 2025-12-01

- Removed Vite 5 support and fixed production-mode behavior (#118).

## 0.15.0-alpha.3 - 2025-12-01

- Implemented lazy initialization for ViteSPAHandler (#111).
- Cleaned up path info (#112).

## 0.15.0-alpha.2 - 2025-11-30

- Overhauled the documentation (#108).
- Updated the README (#109).
- Corrected index auto-detection and port proxying (#110).

## 0.15.0-alpha.1 - 2025-11-29

- **Breaking**: Added single-port Vite integration (#104).

## 0.14.0 - 2025-08-21

- Corrected a README typo (#88).
- Added Vite 7 support and made Jinja2 optional (#93).

## 0.13.2 - 2025-05-05

- Fixed `initialize_loader` errors in the loader asset plugin (#80, #78).
- Updated the example app to use Jinja templating (#79).
- Fixed plugin `index.html` detection (#86).

## 0.13.1 - 2025-03-27

- **Breaking**: Dropped Python 3.8 support and added Python 3.13 tests (#70).
- Detected and served `index.html` automatically (#75).

## 0.13.0 - 2025-01-04

- Allowed static file config options (#65).
- Corrected issues related to hatchling (#67).

## 0.12.1 - 2024-12-30

- Updated `lazy` handling (#64).
- Allowed no template_config, enabling you to use litestar-vite with html frameworks other than Jinja2 (#63).

## 0.12.0 - 2024-12-23

- Added experimental Inertia `lazy()` support for deferring prop rendering until a partial reload requests the data (#61).

## 0.11.1 - 2024-12-09

- Used subprocess directly.

## 0.11.0 - 2024-12-09

- Improved process management (#59).

## 0.10.0 - 2024-12-08

- **Breaking**: Removed the custom `JinjaTemplateEngine` integration and switched to patching Litestar's built-in `TemplateConfig` instead (#58).
- Applications should configure Litestar templates through `template_config=TemplateConfig(...)` and keep `VitePlugin` focused on Vite assets.

## 0.9.0 - 2024-12-07

- Reformatted the `Makefile` (#56).
- Added SPA `index.html` auto-detection (#57).

## 0.8.3 - 2024-12-06

- Fixed remaining npm-package publishing issues after the 0.8.x build pipeline updates.

## 0.8.2 - 2024-12-06

- Fixed `--root-path` option behavior during CLI initialization (#48).

## 0.8.1 - 2024-12-01

- Fixed the generated wheel so the `litestar_vite` Python module is included.

## 0.8.0 - 2024-12-01

- Added 404 redirect option (#46).

## 0.7.1 - 2024-11-30

- Updated `build_docs.py` (#54).
- Updated release process (#55).

## 0.7.0 - 2024-11-30

- Synchronized the Python `litestar-vite` package and TypeScript `vite-plugin` package versions after earlier version drift.
- Updated the example app with JavaScript route helpers (#43).
- Added API documentation, introduced the Vite plugin package, and moved project tooling to `uv` (#53).

## 0.2.9 - 2024-08-04

- Updated exception handler (#42).

## 0.2.8 - 2024-07-30

- Fixed external redirect (#41).

## 0.2.7 - 2024-07-28

- Added `ImproperConfig` to exception handler (#40).

## 0.2.6 - 2024-07-28

- Fixed URL reconstruction with `urlunparse`.

## 0.2.5 - 2024-07-28

- Used the referer scheme for redirects (#39).

## 0.2.4 - 2024-07-27

- Improved invalid-session error handling (#38).

## 0.2.3 - 2024-07-27

- Added automatic session props (#36).
- Improved error handling (#37).

## 0.2.2 - 2024-07-22

- Updated `referer` handling (#35).

## 0.2.1 - 2024-07-21

- Fixed flash handling so it only runs when a session exists (#34).

## 0.2.0 - 2024-07-21

- Improved integration with the `flash` plugin (#21).
- Fixed Python 3.8 compatibility by avoiding `removesuffix` (#28).
- Added the base Inertia.js integration (#5).
- Enhanced Inertia.js support (#33).

## 0.1.22 - 2024-03-23

- Fixed template initialization (#19).

## 0.1.21 - 2024-03-20

- Removed `cli` from the required `litestar` optional features (#18).

## 0.1.20 - 2024-03-17

- Fixed serving `public_dir` when it exists (#17).

## 0.1.19 - 2024-02-20

- Replaced deprecated static-file integration (#15).

## 0.1.18 - 2024-02-04

- Set the engine instance during configuration and adjusted the default manifest path (#14).

## 0.1.17 - 2024-01-02

- Added automatic Litestar static-file configuration for Vite assets.

## 0.1.16 - 2023-12-30

- Improved CLI console output, simplified Jinja templates, and added environment-variable configuration support.

## 0.1.15 - 2023-12-19

- Fixed websocket-client rendering when dev mode is disabled.

## 0.1.14 - 2023-12-19

- Fixed HMR rendering so it follows dev-mode status and HMR configuration.

## 0.1.13 - 2023-12-19

- Fixed `hot_file` location loading when `DEV_MODE` is enabled.

## 0.1.12 - 2023-12-19

- Added the `set_environment` call to server lifespan handling.

## 0.1.11 - 2023-12-19

- Fixed startup before frontend assets have been built.

## 0.1.10 - 2023-12-17

- Cleaned up templates and added default entry points (#13).

## 0.1.9 - 2023-12-13

- Removed stale `asset_path` references (#12).

## 0.1.8 - 2023-12-13

- Removed `asset_dir` and allowed paths to be passed as strings (#11).

## 0.1.7 - 2023-12-11

- Added `build --watch` option and updated `README` (#10).

## 0.1.6 - 2023-12-10

- Updated default manifest location (#9).

## 0.1.5 - 2023-12-10

- Optimized imports (#8).

## 0.1.4 - 2023-12-10

- Added project templating and the JavaScript plugin (#4).
- Added additional Vite install templates (#6).

## 0.1.3 - 2023-10-08

- Added `py.typed` to the package (#3).

## 0.1.2 - 2023-10-05

- Corrected a typo (#2).

## 0.1.1 - 2023-10-05

- Corrected imports (#1).

## 0.1.0 - 2023-10-04

- Initial release of the Litestar Vite plugin.
