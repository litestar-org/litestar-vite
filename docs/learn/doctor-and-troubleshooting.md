# Doctor CLI & Troubleshooting

Because a polyglot Python + Vite stack spans `app.py`, `.litestar.json`, `vite.config.ts`, `package.json`, and generated TypeScript artifacts, subtle mismatches in directory paths or environment variables are the most common source of setup friction.

`litestar assets doctor` inspects your live `ViteConfig` alongside your frontend workspace and runs automated health checks across both sides.

---

## Running the Doctor Command

```bash
litestar assets doctor
```

To automatically repair fixable issues (such as stale `.litestar.json` bridges or mismatched `vite.config.ts` settings) without interactive prompts:

```bash
litestar assets doctor --fix --no-prompt
```

For CI pipelines, run `--check` with `--runtime-checks` to exit with status `1` if any health check fails:

```bash
litestar assets doctor --check --runtime-checks
```

---

## Diagnostic Checks

| Check | What It Verifies | Common Fix |
| --- | --- | --- |
| **`vite.config` Presence & Plugin** | `vite.config.ts` / `.js` exists and registers `litestar-vite-plugin` | Run `litestar assets init` or add `litestar({ input: [...] })` to `vite.config.ts` |
| **Path Synchronization** | `bundle_dir`, `resource_dir`, and `asset_url` in `vite.config.ts` do not conflict with `PathConfig` | Remove hardcoded `base` / `build.outDir` overrides in `vite.config.ts` so `.litestar.json` governs them |
| **`.litestar.json` Bridge Freshness** | `.litestar.json` exists and matches the current `ViteConfig` serialization | Run `litestar assets doctor --fix` or start the app once |
| **Package Dependencies** | `package.json` declares `vite >= 7.0.0` and `litestar-vite-plugin` matching the installed Python package version | Run `npm install -D litestar-vite-plugin@latest vite@^7.0.0` |
| **Entrypoints & Root Template** | Configured entrypoints (`src/main.tsx`, `index.html`, or `InertiaConfig.root_template`) exist on disk | Check `PathConfig.resource_dir` and `InertiaConfig.root_template` |
| **Production Manifest & Hotfile** | In `dev_mode=False`, verifies `<bundle_dir>/.vite/manifest.json` exists and no stale `hot` file is left behind | Run `litestar assets build` and remove stale `<bundle_dir>/hot` |
| **TypeGen Artifacts** | When `TypeGenConfig` is enabled, checks `openapi.json`, `routes.json`, and `schemas.ts` exist | Run `litestar assets generate-types` |
| **Inertia Script-Element Alignment** | When `InertiaConfig.use_script_element=True`, checks that Inertia.js client entrypoints enable `useScriptElementForInitialPage: true` | Add `defaults: { future: { useScriptElementForInitialPage: true } }` to `createInertiaApp()` |
| **Runtime & Environment Alignment** | Detects `RuntimeConfig.executor` / lockfile mismatches (`detect_runtime_marker`) and deprecated `VITE_PROXY_MODE=direct` overrides | Omit `RuntimeConfig.executor` to auto-detect from your lockfile and unset `VITE_PROXY_MODE=direct` |
| **Tauri Target Alignment (`tauri_target`)** | When `TauriConfig` is enabled, verifies `build.frontendDist`, `build.devUrl`, and dedicated output isolation without modifying Tauri JSON | Align `tauri.conf.json` with `TauriConfig` and `RuntimeConfig`, then verify resolved settings with `litestar assets serve --target tauri` |

---

## Common Symptoms & Solutions

### Missing Hey API Generator with Bun

Bun projects run OpenAPI type generation from a project-local `@hey-api/openapi-ts` binary. Install the pinned generator and TypeScript from the frontend project root.

```bash
bun add -d @hey-api/openapi-ts@0.99.0 typescript@6.0.3
```

Add `zod` to the install command if Zod generation is enabled. Then rerun `litestar assets generate-types` or retry the build.

### Missing Manifest on Startup

**Cause**: `dev_mode=False` (the default unless Litestar debug mode or `VITE_DEV_MODE=true` is active), and `litestar assets build` has not been run yet.

**Solution**:

- For local development: run `litestar run --debug` (or set `LITESTAR_DEBUG=1`) or set `VITE_DEV_MODE=true` to enable `dev_mode=True`.
- For production: run `litestar assets build` before starting the server.

### Tauri Build Directory or Development URL Mismatch

If `tauri_target` reports an error, check that `build.frontendDist` in the Tauri JSON points to the configured `TauriConfig.frontend_dist` from the JSON file's directory. Use a dedicated project directory outside the web bundle and frontend sources. Check that `build.devUrl` matches the Litestar runtime's scheme, host, and port.

Doctor reads the Tauri JSON and leaves it untouched. A dynamic Vite configuration can override the declared dev server settings. Run `litestar assets serve --target tauri` to verify Vite's resolved scheme, host and strict port. Apply the same settings to the effective Tauri configuration when using platform overrides. If a stopped build leaves a sibling `.<output-name>.litestar-vite-tauri.lock` directory, check that no process is building that output before removing the empty lock directory. [Tauri SPA setup](production-and-deploy.md#package-an-spa-with-tauri-v2)

### Blank Initial Inertia Page

**Cause**: `InertiaConfig.use_script_element` defaults to `True` (emitting `<script type="application/json" data-page="app">`), while `@inertiajs/*` v2 defaults to reading the legacy `data-page` HTML attribute unless `useScriptElementForInitialPage: true` is set.

**Solution**: Pass `defaults: { future: { useScriptElementForInitialPage: true } }` to `createInertiaApp({ ... })` in both your browser entrypoint and SSR entrypoint.

### WebSocket HMR Disconnects Behind Docker or Reverse Proxy

**Cause**: Container port mappings or reverse proxies stripping WebSocket `Upgrade` headers or forwarding untrusted `X-Forwarded-Proto` headers.

**Solution**: Set `LITESTAR_TRUSTED_PROXIES="127.0.0.1,10.0.0.0/8"` (matching your actual loopback address or reverse proxy subnet CIDR) in your container environment and ensure your reverse proxy forwards `Upgrade` and `Connection` headers on `/vite-hmr`.
