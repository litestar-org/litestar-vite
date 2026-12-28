---
title: Vite Plugin & Core Types
description: TypeScript API reference for litestar-vite-plugin, litestar-vite-plugin/inertia, and litestar-vite-plugin/virtual.
---

# Vite Plugin & Core Types

The `litestar-vite-plugin` npm package ships 18 typed ESM entrypoints covering the Vite 7+ plugin, runtime helpers, framework bindings, meta-framework integrations, and server/island fragment adapters. This page documents the root Vite plugin (`litestar-vite-plugin`), base Inertia ambient types (`litestar-vite-plugin/inertia`), and the `virtual:litestar-static-props` ambient module (`litestar-vite-plugin/virtual`).

| Subpath | Import Specifier | Source Entrypoint | Exports |
| :--- | :--- | :--- | :--- |
| `.` | `litestar-vite-plugin` | `src/js/src/index.ts` | `PluginConfig`, `RefreshConfig`, `ResolvedPluginConfig`, `TypesConfig`, `DevServerUrl`, `ParsedHtmlTag`, +5 more |
| `./inertia` | `litestar-vite-plugin/inertia` | `src/js/src/inertia-types.ts` | `User`, `AuthData`, `FlashMessages`, `SharedProps`, `GeneratedSharedProps`, `PageProps`, +4 more |
| `./virtual` | `litestar-vite-plugin/virtual` | `src/js/src/virtual.d.ts` | `StaticProps`, `virtual:litestar-static-props` |

## `litestar-vite-plugin`

**Package Subpath**: `.` · **Types**: `./dist/js/index.d.ts` · **Source**: `src/js/src/index.ts`

| Export | Kind | Description |
| :--- | :--- | :--- |
| `PluginConfig` | `interface` | Exported `interface` from `src/js/src/index.ts`. |
| `RefreshConfig` | `interface` | Exported `interface` from `src/js/src/index.ts`. |
| `ResolvedPluginConfig` | `interface` | Resolved plugin configuration with all defaults applied. Note: `types` is resolved to <code>RequiredTypeGenConfig &#124; false</code> instead of <code>boolean &#124; TypesConfig</code> Note: `executor` remains optional - undefined means auto-detect from env Note: `inertiaMode` is resolved to boolean (auto-detected from .litestar.json Inertia metadata) |
| `TypesConfig` | `type` | Configuration for TypeScript type generation. |
| `DevServerUrl` | `type` | Exported `type` from `src/js/src/index.ts`. |
| `ParsedHtmlTag` | `type` | Exported `type` from `src/js/src/index.ts`. |
| `litestar` | `default function` | Litestar plugin for Vite. |
| `litestarViteSsrPlugin` | `function` | Exported `function` from `src/js/src/dev-ssr.ts`. |
| `DevSsrOptions` | `interface` | Exported `interface` from `src/js/src/shared/ssr-types.ts`. |
| `SsrRenderRequest` | `interface` | Exported `interface` from `src/js/src/shared/ssr-types.ts`. |
| `SsrRenderResponse` | `interface` | Exported `interface` from `src/js/src/shared/ssr-types.ts`. |

#### `PluginConfig`

```ts
export interface PluginConfig
```

| Property | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `input` | <code>string &#124; string[]</code> | — | The path or paths of the entry points to compile. |
| `assetUrl?` | `string` | `'/static/'` | The base path to use for all asset URLs. |
| `deployAssetUrl?` | `string` | — | Optional asset URL to use only during production builds. |
| `bundleDir?` | `string` | `'public'` | The public directory where all compiled/bundled assets should be written. |
| `staticDir?` | `string` | <code>&#96;${resourceDir}/public&#96;</code> | Directory for static, unprocessed assets. |
| `resourceDir?` | `string` | `'src'` | Litestar's public assets directory.  These are the assets that Vite will serve when developing. |
| `hotFile?` | `string` | <code>&#96;${bundleDir}/hot&#96;</code> | The path to the "hot" file. |
| `ssr?` | <code>string &#124; string[]</code> | — | The path of the SSR entry point. |
| `devSsr?` | `DevSsrOptions` | — | Configure backend-only development SSR and opt in to fragment component directories. |
| `ssrOutDir?` | `string` | <code>&#96;${resourceDir}/bootstrap/ssr&#96;</code> | The directory where the SSR bundle should be written. |
| `refresh?` | <code>boolean &#124; string &#124; string[] &#124; RefreshConfig &#124; RefreshConfig[]</code> | `false` | Configuration for performing full page refresh on python (or other) file changes. |
| `detectTls?` | <code>string &#124; boolean &#124; null</code> | `false` | Utilize TLS certificates. |
| `autoDetectIndex?` | `boolean` | `true` | Automatically detect the index.html file. |
| `inertiaMode?` | `boolean` | `false (auto-detected from .litestar.json)` | Enable Inertia mode. |
| `transformOnServe?` | `(code: string, url: DevServerUrl) => string` | — | Transform the code while serving. |
| `types?` | <code>boolean &#124; "auto" &#124; TypesConfig</code> | `undefined (auto-detect from .litestar.json)` | Enable and configure TypeScript type generation. |
| `executor?` | <code>"node" &#124; "bun" &#124; "deno" &#124; "yarn" &#124; "pnpm"</code> | `undefined (uses LITESTAR_VITE_RUNTIME env or 'node')` | JavaScript runtime executor for package commands. Used when running tools like @hey-api/openapi-ts. |
| `host?` | `string` | `undefined (uses VITE_HOST, .litestar.json host, or '127.0.0.1')` | Hostname or IP address for the Vite development server. |

#### `RefreshConfig`

```ts
export interface RefreshConfig
```

| Property | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `paths` | `string[]` | — | — |
| `config?` | `FullReloadConfig` | — | — |

#### `ResolvedPluginConfig`

```ts
export interface ResolvedPluginConfig extends Omit<Required<PluginConfig>, "types" | "executor" | "inertiaMode" | "deployAssetUrl" | "host">
```

Resolved plugin configuration with all defaults applied. Note: `types` is resolved to `RequiredTypeGenConfig | false` instead of `boolean | TypesConfig` Note: `executor` remains optional - undefined means auto-detect from env Note: `inertiaMode` is resolved to boolean (auto-detected from .litestar.json Inertia metadata)

| Property | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `types` | <code>RequiredTypeGenConfig &#124; false</code> | — | — |
| `executor?` | <code>"node" &#124; "bun" &#124; "deno" &#124; "yarn" &#124; "pnpm"</code> | — | — |
| `host?` | `string` | — | — |
| `deployAssetUrl?` | `string` | — | Optional asset URL to use for production builds (overrides assetUrl during build) |
| `inertiaMode` | `boolean` | — | Whether in Inertia mode (backend serves HTML, not Vite) |
| `hasPythonConfig` | `boolean` | — | Whether .litestar.json was found (used for validation warnings) |

#### `TypesConfig`

```ts
export type TypesConfig = TypesConfigShape
```

Configuration for TypeScript type generation.

| Property | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `enabled?` | `boolean` | `true` | Enable type generation. |
| `output?` | `string` | — | Directory for generated TypeScript output. Framework-specific default. |
| `openapiPath?` | `string` | <code>&#96;${output}/openapi.json&#96;</code> | Path where the OpenAPI schema is exported by Litestar. The plugin watches this file and runs @hey-api/openapi-ts when it changes. |
| `routesPath?` | `string` | <code>&#96;${output}/routes.json&#96;</code> | Path where route metadata is exported by Litestar. Watched for route helper generation. |
| `pagePropsPath?` | `string` | <code>&#96;${output}/inertia-pages.json&#96;</code> | Path where Inertia page props metadata is exported by Litestar. |
| `schemasTsPath?` | `string` | <code>&#96;${output}/schemas.ts&#96;</code> | Path for the generated `schemas.ts` helper file. |
| `asyncapiPath?` | `string` | <code>&#96;${output}/asyncapi.json&#96;</code> | Path where the AsyncAPI schema is exported by Litestar. |
| `channelsTsPath?` | `string` | <code>&#96;${output}/channels.ts&#96;</code> | Path for the generated `channels.ts` realtime helper file. |
| `generateZod?` | `boolean` | `false` | Generate Zod schemas in addition to TypeScript types. |
| `generateSdk?` | `boolean` | `true` | Generate a typed SDK client in addition to types. |
| `generateRoutes?` | `boolean` | `true` | Generate typed `routes.ts` from routes.json metadata. Mirrors Python `TypeGenConfig.generate_routes`. |
| `generatePageProps?` | `boolean` | `true` | Generate Inertia page props types from inertia-pages.json metadata. Mirrors Python `TypeGenConfig.generate_page_props`. |
| `generateSchemas?` | `boolean` | `true` | Generate `schemas.ts` with ergonomic form/response type helpers, such as `FormInput<'api:login'>` and `FormResponse<'api:login', 201>`. |
| `generateChannels?` | `boolean` | `true` | Generate `channels.ts` from `asyncapi.json` when present. |
| `globalRoute?` | `boolean` | `false` | Register the generated `route()` function on `window`, similar to Laravel's Ziggy, so it can be used without an import. |
| `failOnError?` | `boolean` | — | Fail Vite when type generation fails. Defaults to `true` during `vite build` and `false` during `vite serve`. |
| `debounce?` | `number` | `300` | Debounce window in milliseconds for regeneration, so a burst of file writes triggers a single run. |

#### `DevServerUrl`

```ts
export type DevServerUrl = `${"http" | "https"}://${string}:${number}`
```

#### `ParsedHtmlTag`

```ts
export type ParsedHtmlTag = {
```

#### `litestar`

```ts
export default function litestar(config: string | string[] | PluginConfig): any[]
```

Litestar plugin for Vite.

#### `litestarViteSsrPlugin`

```ts
export function litestarViteSsrPlugin(options: DevSsrOptions = {}): Plugin
```

#### `DevSsrOptions`

```ts
export interface DevSsrOptions
```

| Property | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `entrypoint?` | `string` | — | — |
| `componentRoots?` | `string[]` | — | Directories containing renderable components, relative to the Vite root. |
| `clientEntry?` | `string` | — | Browser entry module registering island components and framework adapters. |
| `endpoint?` | `string` | — | — |
| `hmr?` | `boolean` | — | — |
| `proxyToken?` | `string` | — | Shared token overriding `.litestar.json` `proxyToken` for bridge authentication. |

#### `SsrRenderRequest`

```ts
export interface SsrRenderRequest
```

| Property | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `id?` | <code>number &#124; string</code> | — | — |
| `method?` | `string` | — | — |
| `type?` | <code>"inertia" &#124; "fragment"</code> | — | — |
| `mode?` | <code>"static" &#124; "island"</code> | — | — |
| `params?` | `Record<string, unknown>` | — | — |
| `page?` | `object` | — | — |
| `component?` | `string` | — | — |
| `props?` | `Record<string, unknown>` | — | — |

#### `SsrRenderResponse`

```ts
export interface SsrRenderResponse
```

| Property | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `id?` | <code>number &#124; string</code> | — | — |
| `result?` | `object` | — | — |
| `error?` | `object` | — | — |

## `litestar-vite-plugin/inertia`

**Package Subpath**: `./inertia` · **Types**: `./dist/js/inertia-types.d.ts` · **Source**: `src/js/src/inertia-types.ts`

Base types for Inertia.js type generation.

| Export | Kind | Description |
| :--- | :--- | :--- |
| `User` | `interface` | User interface - customize in page-props.user.ts |
| `AuthData` | `interface` | Authentication data interface |
| `FlashMessages` | `interface` | Flash messages interface |
| `SharedProps` | `interface` | User-defined shared props - customize in page-props.user.ts |
| `GeneratedSharedProps` | `interface` | Generated shared props (populated by page-props.ts) |
| `PageProps` | `interface` | Page props mapped by component name (populated by page-props.ts) |
| `FullSharedProps` | `type` | Full shared props = generated + user-defined |
| `ComponentName` | `type` | Component name union type |
| `InertiaPageProps` | `type` | Type-safe props for a specific component |
| `PagePropsFor` | `type` | Get props type for a specific page component |

#### `User`

```ts
export interface User
```

User interface - customize in page-props.user.ts

#### `AuthData`

```ts
export interface AuthData
```

Authentication data interface

#### `FlashMessages`

```ts
export interface FlashMessages
```

Flash messages interface

#### `SharedProps`

```ts
export interface SharedProps
```

User-defined shared props - customize in page-props.user.ts

#### `GeneratedSharedProps`

```ts
export interface GeneratedSharedProps
```

Generated shared props (populated by page-props.ts)

#### `PageProps`

```ts
export interface PageProps
```

Page props mapped by component name (populated by page-props.ts)

#### `FullSharedProps`

```ts
export type FullSharedProps = GeneratedSharedProps & SharedProps & { [key: string]: unknown }
```

Full shared props = generated + user-defined

#### `ComponentName`

```ts
export type ComponentName = keyof PageProps
```

Component name union type

#### `InertiaPageProps`

```ts
export type InertiaPageProps<C extends ComponentName> = PageProps[C]
```

Type-safe props for a specific component

#### `PagePropsFor`

```ts
export type PagePropsFor<C extends ComponentName> = PageProps[C]
```

Get props type for a specific page component

## `litestar-vite-plugin/virtual`

**Package Subpath**: `./virtual` · **Types**: `./dist/js/virtual.d.ts` · **Source**: `src/js/src/virtual.d.ts`

Type declarations for litestar-vite virtual modules.

| Export | Kind | Description |
| :--- | :--- | :--- |
| `StaticProps` | `interface` | Static props configured in Python ViteConfig.static_props. |
| `virtual:litestar-static-props` | `module` | Vite virtual module exposing static props configured in Python `ViteConfig.static_props`. |

#### `StaticProps`

```ts
export interface StaticProps
```

Static props configured in Python ViteConfig.static_props.

#### `virtual:litestar-static-props`

```ts
declare module "virtual:litestar-static-props"
```

Vite virtual module exposing static props configured in Python `ViteConfig.static_props`.
