# Production Builds, Granian Native Static & CDN Deployment

Moving a Litestar Vite application from development to production swaps the live Vite dev proxy for pre-compiled, content-hashed bundles (`manifest.json`), optional Rust-level static serving with Granian (`StaticPlacement.NATIVE`), and one-command cloud storage uploads (`litestar assets deploy`).

--8<-- "tools/docs/includes/diagram-dev-vs-prod.html"

---

## Building Production Bundles

Run `litestar assets build` during your container or CI build stage:

```console
$ litestar assets build
✓ Exported .litestar.json, openapi.json, and routes.json
✓ Running vite build...
public/.vite/manifest.json                0.42 kB
public/assets/main-D4f1A9.css            12.84 kB │ gzip:  3.12 kB
public/assets/main-B9x8K2.js            148.20 kB │ gzip: 46.50 kB
✓ Built in 1.42s
```

This command:

1. Exports `.litestar.json`, `openapi.json`, `routes.json`, and `inertia-pages.json` so TypeScript types are up to date before bundling.
2. Runs `vite build` (and `vite build --ssr` when SSR is enabled) using your configured `RuntimeConfig.executor` (`node`, `bun`, `deno`, `pnpm`, `yarn`).
3. Emits hashed assets (`assets/main-B9x8K2.js`, `assets/main-D4f1A9.css`) and `<bundle_dir>/.vite/manifest.json` (or `manifest.json`).

## Package an SPA with Tauri v2

Use one SPA source tree with a separate Tauri build. Place a static `index.html` at the project root and load the frontend entry point with a Vite module script. Choose a dedicated directory for the native bundle, separate from the web bundle and source directories.

```python
from litestar_vite import RuntimeConfig, TauriConfig, ViteConfig

config = ViteConfig(
    mode="spa",
    runtime=RuntimeConfig(host="127.0.0.1", port=1420),
    tauri=TauriConfig(
        conf_path="src-tauri/tauri.conf.json",
        frontend_dist="native-dist",
    ),
    types=True,
)
```

Set these properties under `build` in `src-tauri/tauri.conf.json`. Tauri resolves `frontendDist` relative to its configuration file and runs the hooks from the frontend project.

```json
{
  "build": {
    "beforeBuildCommand": "litestar assets build --target tauri",
    "beforeDevCommand": "litestar assets serve --target tauri",
    "devUrl": "http://127.0.0.1:1420",
    "frontendDist": "../native-dist"
  }
}
```

The build uses relative asset URLs. Choose a new or empty output directory for the first build. Subsequent builds refresh the owned directory, identified by a sibling ownership file. Its HTML entry is independent of Litestar templating, and the package excludes the web manifest and runtime bridge. The native target skips Vite's web public directory. Set `TauriConfig(public_dir=...)` to copy files from a dedicated directory you intend to distribute. Keep its contents public.

Leave `base`, `build.outDir`, and the HTML entry for the native target to resolve. Run the API separately for native development and disable its managed Vite process while Tauri owns the frontend dev server. Development uses a fixed Vite port, so a port conflict stops startup. Set both `build.devUrl` and the Litestar runtime host and port to the actual development address for a remote WebView. If Vite configures HTTPS, use HTTPS in both places. `litestar assets doctor --check` checks the declared settings and native serve checks Vite's resolved settings. [Tauri Vite configuration](https://v2.tauri.app/start/frontend/vite/)

### Native API requests

Generated `createRoutes()` binds HTTP and WebSocket routes to one validated API origin per client. Use a production HTTPS origin without credentials, a path prefix, queries, or fragments. Enable `allowInsecureLoopback` explicitly for HTTP on `localhost`, `127.0.0.1`, or `[::1]` during development. The bound WebSocket helper derives the corresponding `wss:` or `ws:` URL.

Configure the native HTTP client separately from the web client. The application owns token acquisition and storage. This example uses the generated Fetch SDK and takes an app-owned token callback. Pass the returned `sdkClient` as the `client` option to generated operations. Use `apiFetch` to request a named route directly. [Hey API custom clients](https://heyapi.dev/docs/openapi/typescript/clients/fetch#createclient)

```ts
import { createClient } from "./generated/api/client"
import { createRoutes } from "./generated/routes"

export function createNativeApi(serverUrl: string, getBearerToken: () => Promise<string>) {
  const routes = createRoutes({ serverUrl })
  const origin = new URL(serverUrl).origin

  const apiFetch: typeof fetch = async (input, init) => {
    const request = new Request(input instanceof Request ? input : new URL(input, origin), init)
    const url = new URL(request.url)
    if (url.origin !== origin || url.username || url.password) {
      throw new Error("Native API request must target its configured origin")
    }
    const headers = new Headers(request.headers)
    headers.delete("Cookie")
    headers.set("Authorization", `Bearer ${await getBearerToken()}`)
    return fetch(new Request(request, { headers, credentials: "omit", redirect: "error" }))
  }

  return { ...routes, apiFetch, sdkClient: createClient({ baseUrl: origin, fetch: apiFetch }) }
}
```

- Keep the web client's cookie and CSRF flow. Native endpoints authenticate the bearer credential and enforce the same authorization requirements as any other client.
- Match the packaged WebView's observed Origin header in the API's CORS allowlist. The origin can depend on the platform and Tauri configuration. Allow the required methods and the `Authorization` header. For a platform that sends an opaque origin, use an app-owned transport such as the Tauri HTTP plugin scoped to the API origin. Keep Tauri capabilities limited to the intended windows and API addresses. [Tauri WebView origin settings](https://v2.tauri.app/reference/config/#usehttpsscheme) · [Tauri HTTP client permissions](https://v2.tauri.app/plugin/http-client/#javascript)
- Set Tauri's CSP `connect-src` to the exact HTTPS API origin and, when needed, the corresponding WSS origin. Browser WebSockets cannot attach an arbitrary `Authorization` header. Use the application's WebSocket authentication policy. [Tauri CSP](https://v2.tauri.app/security/csp/)
- Keep service worker registration under app control. A shared frontend can guard web registration with `import.meta.env.LITESTAR_TARGET !== "tauri"`.
- Test the packaged app on each target WebView. Check that the HTML and assets load, the actual origin passes CORS, an authorized request succeeds, a redirect fails, and the normal web client's CSRF behavior still works.

---

## Production Configuration & Granian Static Serving

In production (`dev_mode=False`), `ViteAssetLoader` reads `manifest.json` once at startup and resolves asset tags with O(1) dictionary lookups.

When paired with [`litestar-granian`](https://github.com/litestar-org/litestar-granian) (`GranianPlugin(static="auto")`), `VitePlugin` exposes a [`StaticServerConfig`](../reference/runtime-and-assets.md#litestar_vite.plugin.StaticServerConfig) contract (`StaticPlacement.NATIVE`) so Granian's Rust HTTP worker serves hashed bundle files directly before the request ever enters Python or ASGI:

```python title="docs/examples/learn/production_deploy.py"
--8<-- "docs/examples/learn/production_deploy.py"
```

### Server & Static Placement Matrix

| ASGI Server | Static Serving Mechanism | Metadata Blocking (`manifest.json`, `.vite/*`, `hot`, dotfiles) | Immutable Cache Headers |
| --- | --- | --- | --- |
| **Granian (`StaticPlacement.NATIVE`)** | Rust HTTP worker serves clean `bundle_dir` at `<asset_url>`, or `bundle_dir/assets` under `<asset_url>/assets` when root contains build metadata | Root files and internal metadata stay on Litestar's ASGI route (`_StaticBeforeRequestHook` returns `404`); falls back to `StaticPlacement.ASGI` when no clean `assets/` directory exists | Configure at server/CDN layer for native hits |
| **Uvicorn / Hypercorn (`StaticPlacement.ASGI`)** | Litestar `create_static_files_router` | Enforced via `_StaticBeforeRequestHook` (`404 Not Found` for metadata and dotfiles) | Enforced via `_StaticAfterRequestHook` |

---

## Asset Headers, Preloading, SRI, and CSP

Production HTML and asset responses served by Litestar apply browser-facing performance and security optimizations controlled by [`RuntimeConfig`](../reference/plugin-and-config.md#litestar_vite.config.RuntimeConfig) and [`ViteAssetLoader`](../reference/runtime-and-assets.md#litestar_vite.loader.ViteAssetLoader):

| Setting | Behavior |
| --- | --- |
| `immutable_cache_headers=True` | Files under the Vite `assets` directory whose names carry a Rollup content hash (`index-D8x9kL2p.js`) receive `Cache-Control: public, max-age=31536000, immutable`. Unhashed files (`favicon.ico`, `icon-192x192.png`) are untouched. |
| `link_preload_headers=True` | HTML responses include an RFC 8288 `Link` header with `rel=modulepreload` for the served entry and its transitive chunks and `rel=preload; as=style` for their stylesheets, automatically matching each stylesheet tag's `crossorigin` mode (including Vite-built `index.html` and SRI `integrity` entries). Computed once per process from `manifest.json` and the served shell. |
| `early_hints=True` (opt-in) | Sends the same preload links as a `103 Early Hints` frame when the ASGI server advertises `http.response.early_hint` in `scope["extensions"]` (for example Hypercorn). Servers without the extension receive only the `Link` header. |
| `csp_nonce="..."` | Inline and entry scripts carry `nonce="..."`. Inertia and template responses also honor a per-request `request.scope["state"]["csp_nonce"]` set by middleware. |
| Manifest `integrity` (SRI) | When your Vite build populates `integrity` hashes in `manifest.json` (e.g. via `vite-plugin-manifest-sri`), `ViteAssetLoader` automatically propagates `integrity="sha384-..."` and `crossorigin="anonymous"` onto `<script>`, `<link rel="stylesheet">`, and `<link rel="modulepreload">` tags. |

Internal build metadata (`manifest.json`, `.vite/*`, `ssr-manifest.json`, `.litestar.json`, `hot`) and dotfile path segments return `404` from the Litestar static route regardless of these settings.

### Recovering from Stale Chunks Across Deploys

Browser tabs left open across a deploy still reference the previous hashed chunk filenames. When a lazy route fails and Vite emits `vite:preloadError`, register `registerPreloadErrorHandler()` from `litestar-vite-plugin/helpers` in your SPA entrypoint. It reloads once per page load and at most once per failing chunk within the cooldown window (30 seconds by default):

```ts
import { registerPreloadErrorHandler } from "litestar-vite-plugin/helpers"

registerPreloadErrorHandler()
```

The handler tracks a bounded set of timestamped chunk keys in `sessionStorage` and ignores events already canceled by `event.preventDefault()`. Extra failures emitted before the reload finishes are also recorded, so multiple missing chunks do not trigger a loop. New chunk URLs from a later deploy reload right away on the next load. Errors without a chunk URL, such as Safari's generic dynamic import error, reload again after `cooldownMs` expires or after calling `clearPreloadErrorState()`. Standalone SPA templates generated by `litestar assets init` include this registration by default.

!!! note "Granian Native Static Placement (`StaticPlacement.NATIVE`)"
    When `bundle_dir` contains no internal build metadata or dotfiles, `VitePlugin.get_static_server_config()` exposes a native mount at `<asset_url>`. When `bundle_dir` contains internal build metadata (`manifest.json`, `.vite/*`, `ssr-manifest.json`, `.litestar.json`, `hot`) or dotfiles, `VitePlugin` mounts only the clean `bundle_dir/assets` subdirectory natively under `<asset_url>/assets` so Litestar continues serving root files and filtering internal metadata and dotfiles through `_StaticBeforeRequestHook` (`404 Not Found`). If no clean non-empty `assets/` subdirectory exists, `get_static_server_config()` falls back to `StaticPlacement.ASGI` with a diagnostic reason. Because router hooks (`_StaticAfterRequestHook`) do not execute on Granian-native hits, configure `Cache-Control: public, max-age=31536000, immutable` at the reverse proxy or CDN layer for native `/assets` responses.

---

## Deploying Bundles to S3, GCS, or Cloudflare R2

When [`DeployConfig`](../reference/plugin-and-config.md#litestar_vite.config.DeployConfig) is configured (or `--storage` / `VITE_DEPLOY_STORAGE` is set), `litestar assets deploy` runs `vite build` (unless `--no-build` is passed) and uploads built assets from `bundle_dir` to any [`fsspec`](https://filesystem-spec.readthedocs.io/) storage backend:

```bash
litestar assets deploy --storage s3://my-app-assets-prod/assets --storage-option region_name=us-east-1
```

By default, [`DeployConfig`](../reference/plugin-and-config.md#litestar_vite.config.DeployConfig) keeps remote uploads non-destructive and excludes internal build artifacts:

- `delete_orphaned=False` — remote files not present in the local bundle are kept unless you opt in with `DeployConfig(delete_orphaned=True)` or `VITE_DEPLOY_DELETE=true` (pass `--no-delete` to disable pruning for a single run).
- `include_manifest=False` — internal build metadata (`manifest.json`, `.vite/*`, `ssr-manifest.json`, `.litestar.json`, `hot`) and dotfiles are excluded by default.
- `include_sourcemaps=False` — `.map` source map files are excluded unless you opt in with `DeployConfig(include_sourcemaps=True)` or pass `--include-sourcemaps` to `litestar assets deploy`.

Use `--dry-run` in CI pull requests to preview which hashed files would be uploaded or deleted without mutating remote storage:

```bash
litestar assets deploy --dry-run
```
