import fs from "node:fs"
import type { AddressInfo } from "node:net"
import path from "node:path"
import { fileURLToPath } from "node:url"
import colors from "picocolors"
import { loadEnv, type Plugin, type PluginOption, type ProxyOptions, type ResolvedConfig, type SSROptions, type UserConfig, type ViteDevServer } from "vite"
import fullReload, { type Config as FullReloadConfig } from "vite-plugin-full-reload"

import { litestarViteSsrPlugin } from "./dev-ssr.js"
import { checkBackendAvailability, type LitestarMeta, loadLitestarMeta } from "./litestar-meta.js"
import { type BridgeSchema, readBridgeConfig, verifyBridgeRequest } from "./shared/bridge-schema.js"
import { createLogger } from "./shared/logger.js"
import { installManagedShutdown } from "./shared/managed-shutdown.js"
import { resolveHotFilePath } from "./shared/network.js"
import type { DevSsrOptions, SsrRenderRequest, SsrRenderResponse } from "./shared/ssr-types.js"
import { resolveDefaultSdkClientPlugin } from "./shared/typegen-core.js"
import { createLitestarTypeGenPlugin, type RequiredTypeGenConfig, resolveTypesConfig, type TypesConfigShape } from "./shared/typegen-plugin.js"
import { assertVite7Plus, buildInputOptions, hmrServerConfig, mergeDefinedHmrOptions, resolveUserBuildInput } from "./shared/vite-compat.js"

import { createTauriPlugin, readTauriTarget } from "./tauri.js"

export { litestarViteSsrPlugin }
export type { DevSsrOptions, SsrRenderRequest, SsrRenderResponse }

/**
 * Configuration for TypeScript type generation.
 *
 * Alias of the shared {@link TypesConfigShape}, which every framework integration also
 * re-exports, so the `types` option is identical everywhere. Retained as a named export.
 */
export type TypesConfig = TypesConfigShape

export interface PluginConfig {
  /**
   * The path or paths of the entry points to compile.
   */
  input: string | string[]
  /**
   * The base path to use for all asset URLs.
   *
   * @default '/static/'
   */
  assetUrl?: string
  /**
   * Optional asset URL to use only during production builds.
   *
   * This is typically derived from Python DeployConfig.asset_url and written into `.litestar.json`
   * as `deployAssetUrl`. It is only used when `command === "build"`.
   */
  deployAssetUrl?: string
  /**
   * The public directory where all compiled/bundled assets should be written.
   *
   * @default 'public/dist'
   */
  bundleDir?: string
  /**
   * Directory for static, unprocessed assets.
   *
   * This maps to Vite's `publicDir` option, but is named `staticDir` in this
   * plugin to avoid confusion with Litestar's `bundleDir` (often `public`).
   *
   * Note: The Litestar plugin defaults this to `${resourceDir}/public` to avoid
   * Vite's `publicDir` colliding with Litestar's `bundleDir`.
   *
   * @default `${resourceDir}/public`
   */
  staticDir?: string
  /**
   * Litestar's public assets directory.  These are the assets that Vite will serve when developing.
   *
   * @default 'src'
   */
  resourceDir?: string

  /**
   * The path to the "hot" file.
   *
   * @default `${bundleDir}/hot`
   */
  hotFile?: string

  /**
   * The path of the SSR entry point.
   */
  ssr?: string | string[]

  /** Configure backend-only development SSR and opt in to fragment component directories. */
  devSsr?: DevSsrOptions

  /**
   * The directory where the SSR bundle should be written.
   *
   * @default `${resourceDir}/bootstrap/ssr`
   */
  ssrOutDir?: string

  /**
   * Configuration for performing full page refresh on python (or other) file changes.
   *
   * {@link https://github.com/ElMassimo/vite-plugin-full-reload}
   * @default false
   */
  refresh?: boolean | string | string[] | RefreshConfig | RefreshConfig[]

  /**
   * Utilize TLS certificates.
   *
   * @default null
   */
  detectTls?: string | boolean | null
  /**
   * Automatically detect the index.html file.
   *
   * @default true
   */
  autoDetectIndex?: boolean
  /**
   * Enable Inertia mode.
   *
   * In Inertia apps, the backend (Litestar) serves all HTML responses.
   * When enabled, direct access to the Vite dev server will show a placeholder
   * page directing users to access the app through the backend (even if an
   * index.html exists for the backend to render).
   *
   * Auto-detected from `.litestar.json` when Inertia is configured.
   *
   * @default false (auto-detected from .litestar.json)
   */
  inertiaMode?: boolean
  /**
   * Transform the code while serving.
   */
  transformOnServe?: (code: string, url: DevServerUrl) => string
  /**
   * Enable and configure TypeScript type generation.
   *
   * Configuration priority (highest to lowest):
   * 1. Explicit vite.config.ts value - ALWAYS wins
   * 2. .litestar.json value - used if no explicit config
   * 3. Hardcoded defaults - fallback if nothing else
   *
   * When set to `"auto"` (recommended): reads all config from `.litestar.json`.
   * If `.litestar.json` is missing, type generation is disabled.
   *
   * When set to `true`: enables type generation with hardcoded defaults.
   * When set to `false`: disables type generation entirely.
   * When set to a TypesConfig object: uses your explicit settings.
   *
   * When not specified (undefined): behaves like `"auto"` - reads from
   * `.litestar.json` if present, otherwise disabled.
   *
   * @example
   * ```ts
   * // Recommended: auto-read from .litestar.json (simplest)
   * litestar({ input: 'src/main.ts' })
   *
   * // Explicit auto mode
   * litestar({ input: 'src/main.ts', types: 'auto' })
   *
   * // Force enable with hardcoded defaults (ignores .litestar.json)
   * litestar({ input: 'src/main.ts', types: true })
   *
   * // Force disable
   * litestar({ input: 'src/main.ts', types: false })
   *
   * // Manual override (ignores .litestar.json for types)
   * litestar({
   *   input: 'src/main.ts',
   *   types: {
   *     enabled: true,
   *     output: 'src/api/types',
   *     generateZod: true
   *   }
   * })
   * ```
   *
   * @default undefined (auto-detect from .litestar.json)
   */
  types?: boolean | "auto" | TypesConfig
  /**
   * JavaScript runtime executor for package commands.
   * Used when running tools like @hey-api/openapi-ts.
   *
   * This is typically auto-detected from Python config via LITESTAR_VITE_RUNTIME env var,
   * but can be overridden here for JS-only projects or specific needs.
   *
   * @default undefined (uses LITESTAR_VITE_RUNTIME env or 'node')
   */
  executor?: "node" | "bun" | "deno" | "yarn" | "pnpm"
  /**
   * Hostname or IP address for the Vite development server.
   *
   * @default undefined (uses VITE_HOST, .litestar.json host, or '127.0.0.1')
   */
  host?: string
}

interface RefreshConfig {
  paths: string[]
  config?: FullReloadConfig
}

/**
 * Resolved plugin configuration with all defaults applied.
 * Note: `types` is resolved to `RequiredTypeGenConfig | false` instead of `boolean | TypesConfig`
 * Note: `executor` remains optional - undefined means auto-detect from env
 * Note: `inertiaMode` is resolved to boolean (auto-detected from .litestar.json Inertia metadata)
 */
interface ResolvedPluginConfig extends Omit<Required<PluginConfig>, "types" | "executor" | "inertiaMode" | "deployAssetUrl" | "host"> {
  types: RequiredTypeGenConfig | false
  executor?: "node" | "bun" | "deno" | "yarn" | "pnpm"
  host?: string
  /** Optional asset URL to use for production builds (overrides assetUrl during build) */
  deployAssetUrl?: string
  /** Whether in Inertia mode (backend serves HTML, not Vite) */
  inertiaMode: boolean
  /** Whether .litestar.json was found (used for validation warnings) */
  hasPythonConfig: boolean
}

// Bridge schema is defined in ./shared/bridge-schema.ts

// Note: We intentionally avoid exporting Vite types to prevent version conflicts.
// The plugin returns Plugin[] internally but uses `any[]` in the public API to avoid
// type leakage across different Vite versions (7.x, 8.x). This follows the pragmatic
// approach used by other multi-version plugins.

type DevServerUrl = `${"http" | "https"}://${string}:${number}`

let exitHandlersBound = false
let warnedMissingRuntimeConfig = false

const MAX_TRANSFORM_PAYLOAD_BYTES = 1_000_000
const REMOTE_ACCESS_TRUE_VALUES: ReadonlySet<string> = new Set(["1", "true", "yes", "y", "t"])
const VITE_DEFAULT_FS_DENY: readonly string[] = [".env", ".env.*", "*.{crt,pem}", "**/.git/**"]

const HTML_NAMED_ENTITIES = new Map<string, string>([
  ["amp", "&"],
  ["lt", "<"],
  ["gt", ">"],
  ["quot", '"'],
  ["apos", "'"],
  ["commat", "@"],
  ["sol", "/"],
  ["bsol", "\\"],
  ["colon", ":"],
  ["semi", ";"],
  ["lpar", "("],
  ["rpar", ")"],
  ["lcub", "{"],
  ["rcub", "}"],
  ["lsqb", "["],
  ["rsqb", "]"],
  ["Tab", "\t"],
  ["NewLine", "\n"],
  ["nbsp", "\u00a0"],
  ["equals", "="],
  ["plus", "+"],
  ["minus", "-"],
  ["lowbar", "_"],
  ["period", "."],
  ["comma", ","],
  ["excl", "!"],
  ["num", "#"],
  ["dollar", "$"],
  ["percnt", "%"],
  ["ast", "*"],
  ["hat", "^"],
  ["grave", "`"],
  ["verbar", "|"],
  ["tilde", "~"],
  ["quest", "?"],
  ["AMP", "&"],
  ["LT", "<"],
  ["GT", ">"],
  ["QUOT", '"'],
])

function isRemoteAccessEnabled(raw = process.env.VITE_ALLOW_REMOTE): boolean {
  return raw !== undefined && REMOTE_ACCESS_TRUE_VALUES.has(raw.trim().toLowerCase())
}

function isSafeTransformUrl(url: string): boolean {
  return url.startsWith("/") && !url.startsWith("//") && !url.startsWith("/\\") && !url.includes("\0") && !/^[a-z][a-z\d+.-]*:/i.test(url)
}

function isLitestarBridgeConfigRequest(requestUrl: string): boolean {
  let decoded = requestUrl.split(/[?#]/)[0] ?? ""
  for (let i = 0; i < 10; i += 1) {
    try {
      const nextDecoded = decodeURIComponent(decoded)
      if (nextDecoded === decoded) {
        break
      }
      decoded = nextDecoded
    } catch {
      break
    }
  }
  const normalized = decoded.replace(/\\/g, "/")
  return normalized.split("/").some((segment) => segment.toLowerCase() === ".litestar.json")
}

function decodeHtmlCodePoint(codePoint: number): string {
  if (!Number.isFinite(codePoint) || codePoint <= 0 || codePoint > 0x10ffff || (codePoint >= 0xd800 && codePoint <= 0xdfff)) {
    return "\ufffd"
  }
  return String.fromCodePoint(codePoint)
}

function decodeHtmlEntities(value: string): string {
  if (!value.includes("&")) {
    return value
  }
  return value.replace(/&(?:#([0-9]+);?|#[xX]([0-9a-fA-F]+);?|([a-zA-Z][a-zA-Z0-9]*);)/g, (full, dec?: string, hex?: string, named?: string) => {
    if (dec !== undefined) {
      return decodeHtmlCodePoint(Number.parseInt(dec, 10))
    }
    if (hex !== undefined) {
      return decodeHtmlCodePoint(Number.parseInt(hex, 16))
    }
    if (named !== undefined) {
      return HTML_NAMED_ENTITIES.get(named) ?? full
    }
    return full
  })
}

function isHtmlWhitespace(code: number): boolean {
  return code === 0x09 || code === 0x0a || code === 0x0c || code === 0x0d || code === 0x20
}

function isAsciiAlpha(code: number): boolean {
  return (code >= 0x41 && code <= 0x5a) || (code >= 0x61 && code <= 0x7a)
}

type ParsedHtmlTag = {
  tagName: string
  isEndTag: boolean
  selfClosing: boolean
  attrs: Map<string, string>
  nextPos: number
}

function parseHtmlTag(html: string, ltIndex: number): ParsedHtmlTag {
  const len = html.length
  const isEndTag = html[ltIndex + 1] === "/"
  let pos = isEndTag ? ltIndex + 2 : ltIndex + 1
  const nameStart = pos
  while (pos < len) {
    const code = html.charCodeAt(pos)
    if (isHtmlWhitespace(code) || code === 0x2f || code === 0x3e) {
      break
    }
    pos += 1
  }
  const tagName = html.slice(nameStart, pos).toLowerCase()
  const attrs = new Map<string, string>()
  let selfClosing = false

  while (pos < len) {
    while (pos < len && isHtmlWhitespace(html.charCodeAt(pos))) {
      pos += 1
    }
    if (pos >= len) {
      break
    }
    const ch = html[pos]
    if (ch === ">") {
      pos += 1
      break
    }
    if (ch === "/") {
      selfClosing = true
      pos += 1
      continue
    }

    selfClosing = false
    const attrNameStart = pos
    while (pos < len) {
      const code = html.charCodeAt(pos)
      if (isHtmlWhitespace(code) || code === 0x3d || code === 0x3e || code === 0x2f) {
        break
      }
      pos += 1
    }
    const attrName = html.slice(attrNameStart, pos).toLowerCase()

    while (pos < len && isHtmlWhitespace(html.charCodeAt(pos))) {
      pos += 1
    }

    let rawValue = ""
    if (pos < len && html[pos] === "=") {
      pos += 1
      while (pos < len && isHtmlWhitespace(html.charCodeAt(pos))) {
        pos += 1
      }
      if (pos < len) {
        const quote = html[pos]
        if (quote === '"' || quote === "'") {
          pos += 1
          const valStart = pos
          const closeIdx = html.indexOf(quote, pos)
          if (closeIdx === -1) {
            rawValue = html.slice(valStart)
            pos = len
          } else {
            rawValue = html.slice(valStart, closeIdx)
            pos = closeIdx + 1
          }
        } else {
          const valStart = pos
          while (pos < len) {
            const code = html.charCodeAt(pos)
            if (isHtmlWhitespace(code) || code === 0x3e) {
              break
            }
            pos += 1
          }
          rawValue = html.slice(valStart, pos)
        }
      }
    }

    if (!isEndTag && attrName.length > 0 && !attrs.has(attrName)) {
      attrs.set(attrName, decodeHtmlEntities(rawValue))
    }
  }

  return { tagName, isEndTag, selfClosing, attrs, nextPos: pos }
}

function matchesRawEndTag(html: string, ltIndex: number, targetTag: string): boolean {
  if (!html.startsWith("</", ltIndex)) {
    return false
  }
  const end = ltIndex + 2 + targetTag.length
  if (end >= html.length) {
    return false
  }
  if (html.slice(ltIndex + 2, end).toLowerCase() !== targetTag) {
    return false
  }
  const nextCode = html.charCodeAt(end)
  return isHtmlWhitespace(nextCode) || nextCode === 0x2f || nextCode === 0x3e
}

function matchesRawStartTag(html: string, ltIndex: number, targetTag: string): boolean {
  const end = ltIndex + 1 + targetTag.length
  if (end >= html.length) {
    return false
  }
  if (html.slice(ltIndex + 1, end).toLowerCase() !== targetTag) {
    return false
  }
  const nextCode = html.charCodeAt(end)
  return isHtmlWhitespace(nextCode) || nextCode === 0x2f || nextCode === 0x3e
}

function findRawTextElementEnd(html: string, startPos: number, targetTag: string): { body: string; nextPos: number } {
  let cursor = startPos
  while (cursor < html.length) {
    const lt = html.indexOf("</", cursor)
    if (lt === -1) {
      break
    }
    if (matchesRawEndTag(html, lt, targetTag)) {
      const endTag = parseHtmlTag(html, lt)
      return { body: html.slice(startPos, lt), nextPos: endTag.nextPos }
    }
    cursor = lt + 2
  }
  return { body: html.slice(startPos), nextPos: html.length }
}

function findScriptElementEnd(html: string, startPos: number): { body: string; nextPos: number } {
  let state: "data" | "escaped" | "double_escaped" = "data"
  let cursor = startPos

  while (cursor < html.length) {
    const lt = html.indexOf("<", cursor)
    if (state !== "data") {
      const arrow = html.indexOf("-->", cursor)
      if (arrow !== -1 && (lt === -1 || arrow < lt)) {
        state = "data"
        cursor = arrow + 3
        continue
      }
    }
    if (lt === -1) {
      break
    }
    if (state === "data") {
      if (html.startsWith("<!--", lt)) {
        state = "escaped"
        cursor = lt + 4
        continue
      }
      if (matchesRawEndTag(html, lt, "script")) {
        const endTag = parseHtmlTag(html, lt)
        return { body: html.slice(startPos, lt), nextPos: endTag.nextPos }
      }
      cursor = lt + 1
      continue
    }
    if (state === "escaped") {
      if (matchesRawStartTag(html, lt, "script")) {
        state = "double_escaped"
        cursor = lt + 7
        continue
      }
      if (matchesRawEndTag(html, lt, "script")) {
        const endTag = parseHtmlTag(html, lt)
        return { body: html.slice(startPos, lt), nextPos: endTag.nextPos }
      }
      cursor = lt + 1
      continue
    }
    if (matchesRawEndTag(html, lt, "script")) {
      state = "escaped"
      cursor = lt + 8
      continue
    }
    cursor = lt + 1
  }

  return { body: html.slice(startPos), nextPos: html.length }
}

function decodeForeignStyleText(rawBody: string): string {
  return rawBody.replace(/<!\[CDATA\[([\s\S]*?)(?:\]\]>|$)|([^<]+|<)/g, (_m, cdata?: string, text?: string) => {
    if (cdata !== undefined) {
      return cdata
    }
    return decodeHtmlEntities(text ?? "")
  })
}

function hasCssImport(rawCss: string): boolean {
  const normalizedCss = rawCss
    .replace(/\/\*[\s\S]*?(?:\*\/|$)/g, "")
    .replace(/\\(?:\r\n|[\r\n\f])/g, "")
    .replace(/\\([0-9a-fA-F]{1,6})\s?/g, (_m, hex: string) => decodeHtmlCodePoint(Number.parseInt(hex, 16)))
    .replace(/\\([^\r\n\f0-9a-fA-F])/g, "$1")
  return /@import\b/i.test(normalizedCss)
}

function validateTransformHtmlPayload(html: string): boolean {
  const foreignStack: string[] = []
  let pos = 0
  const len = html.length

  while (pos < len) {
    const lt = html.indexOf("<", pos)
    if (lt === -1) {
      break
    }

    if (html.startsWith("<!--", lt)) {
      if (html.startsWith(">", lt + 4)) {
        pos = lt + 5
      } else if (html.startsWith("->", lt + 4)) {
        pos = lt + 6
      } else {
        const commentEnd = html.indexOf("-->", lt + 4)
        pos = commentEnd === -1 ? len : commentEnd + 3
      }
      continue
    }

    if (html.startsWith("<![CDATA[", lt)) {
      const cdataEnd = html.indexOf("]]>", lt + 9)
      pos = cdataEnd === -1 ? len : cdataEnd + 3
      continue
    }

    if (html.startsWith("<!", lt) || html.startsWith("<?", lt)) {
      const gt = html.indexOf(">", lt + 2)
      pos = gt === -1 ? len : gt + 1
      continue
    }

    if (html.startsWith("</", lt)) {
      if (lt + 2 < len && isAsciiAlpha(html.charCodeAt(lt + 2))) {
        const endTag = parseHtmlTag(html, lt)
        if (endTag.tagName === "svg" || endTag.tagName === "math") {
          const stackIdx = foreignStack.lastIndexOf(endTag.tagName)
          if (stackIdx !== -1) {
            foreignStack.length = stackIdx
          }
        }
        pos = endTag.nextPos
      } else {
        const gt = html.indexOf(">", lt + 2)
        pos = gt === -1 ? len : gt + 1
      }
      continue
    }

    if (lt + 1 >= len || !isAsciiAlpha(html.charCodeAt(lt + 1))) {
      pos = lt + 1
      continue
    }

    const tag = parseHtmlTag(html, lt)
    const inForeignContent = foreignStack.length > 0

    if (tag.tagName === "svg" || tag.tagName === "math") {
      if (!tag.selfClosing) {
        foreignStack.push(tag.tagName)
      }
      pos = tag.nextPos
      continue
    }

    if (tag.tagName === "style") {
      if (inForeignContent && tag.selfClosing) {
        pos = tag.nextPos
        continue
      }
      const { body, nextPos } = findRawTextElementEnd(html, tag.nextPos, "style")
      const cssBody = inForeignContent ? decodeForeignStyleText(body) : body
      if (hasCssImport(cssBody)) {
        return false
      }
      pos = nextPos
      continue
    }

    if (tag.tagName === "script") {
      const { body, nextPos } = inForeignContent && tag.selfClosing ? { body: "", nextPos: tag.nextPos } : findScriptElementEnd(html, tag.nextPos)
      const scriptType = (tag.attrs.get("type") ?? "").trim().toLowerCase()
      const srcAttr = tag.attrs.get("src")
      const hasSrc = typeof srcAttr === "string" && srcAttr.trim().length > 0
      if (scriptType === "module" && !hasSrc && body.trim().length > 0) {
        return false
      }
      pos = nextPos
      continue
    }

    if (!inForeignContent && (tag.tagName === "textarea" || tag.tagName === "title")) {
      const { nextPos } = findRawTextElementEnd(html, tag.nextPos, tag.tagName)
      pos = nextPos
      continue
    }

    pos = tag.nextPos
  }

  return true
}

const refreshPaths = ["src/**", "resources/**", "assets/**"].filter((p) => fs.existsSync(p.replace(/\*\*$/, "")))

/**
 * Litestar plugin for Vite.
 *
 * @param config - A config object or relative path(s) of the scripts to be compiled.
 * @returns An array of Vite plugins. Return type is `any[]` to avoid cross-version type conflicts.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export default function litestar(config: string | string[] | PluginConfig): any[] {
  assertVite7Plus()
  const pluginConfig = resolvePluginConfig(config)

  const tauriTarget = readTauriTarget()
  if (tauriTarget && pluginConfig.inertiaMode) {
    throw new Error("litestar-vite: Tauri requires a standalone SPA and cannot use Inertia.")
  }
  const frontend = tauriTarget
    ? createTauriPlugin(tauriTarget, {
        resourceDir: pluginConfig.resourceDir,
        webDirectories: [
          pluginConfig.bundleDir,
          pluginConfig.resourceDir,
          pluginConfig.staticDir,
          pluginConfig.ssrOutDir,
          ...(pluginConfig.types && pluginConfig.types.enabled ? [pluginConfig.types.output] : []),
        ],
        hotFileName: path.basename(pluginConfig.hotFile || "hot"),
        isBridgeRequest: isLitestarBridgeConfigRequest,
        fileDeny: VITE_DEFAULT_FS_DENY,
      })
    : resolveLitestarPlugin(pluginConfig, config)
  const plugins: Plugin[] = [frontend, ...(resolveFullReloadConfig(pluginConfig) as Plugin[])]

  // Add type generation plugin if enabled
  if (pluginConfig.types !== false && pluginConfig.types.enabled) {
    plugins.push(
      createLitestarTypeGenPlugin(pluginConfig.types, {
        pluginName: "litestar-vite-types",
        frameworkName: "litestar-vite",
        sdkClientPlugin: resolveDefaultSdkClientPlugin({ inertiaMode: pluginConfig.inertiaMode }),
        executor: pluginConfig.executor,
        hasPythonConfig: pluginConfig.hasPythonConfig,
      }),
    )
  }

  // Add static props virtual module plugin
  // This allows importing static data from Python config via virtual:litestar-static-props
  if (!tauriTarget) plugins.push(createStaticPropsPlugin())

  return plugins
}

/**
 * Resolve the index.html path to use for the Vite server.
 */
async function findIndexHtmlPath(server: ViteDevServer, pluginConfig: ResolvedPluginConfig): Promise<string | null> {
  // NOTE: We no longer return null for inertiaMode here.
  // Vite needs to see an index.html to register internal virtual modules like @vite/client.
  // The middleware below handles serving the placeholder for inertiaMode instead.
  // See: https://github.com/vitejs/vite/discussions/2418

  if (!pluginConfig.autoDetectIndex) {
    return null
  }

  // Use server.config.root which is the resolved root directory
  const root = server.config.root
  const possiblePaths = [
    path.join(root, "index.html"),
    path.join(root, pluginConfig.resourceDir.replace(/^\//, ""), "index.html"), // Ensure resourceDir path is relative to root
    path.join(root, pluginConfig.staticDir.replace(/^\//, ""), "index.html"),
    path.join(root, pluginConfig.bundleDir.replace(/^\//, ""), "index.html"),
  ]
  // console.log("Checking paths:", possiblePaths); // Debug log

  for (const indexPath of possiblePaths) {
    try {
      // Use async access check
      await fs.promises.access(indexPath)
      // console.log("Found index.html at:", indexPath); // Debug log
      return indexPath
    } catch {
      // File doesn't exist at this path, continue checking
    }
  }
  // console.log("index.html not found in checked paths."); // Debug log
  return null
}

/**
 * Resolve the Litestar Plugin configuration.
 */
function normalizeAppUrl(appUrl: string | undefined, _fallbackPort?: string): { url: string | null; note?: string } {
  if (!appUrl || appUrl === "__litestar_app_url_missing__") {
    return { url: null, note: "APP_URL missing" }
  }
  try {
    const url = new URL(appUrl)
    if (url.hostname === "0.0.0.0" || url.hostname === "[::]") {
      url.hostname = "localhost"
    }

    const rebuilt = url.origin + (url.pathname === "/" ? "" : url.pathname) + (url.search ?? "") + (url.hash ?? "")

    return { url: rebuilt }
  } catch {
    return { url: null, note: "APP_URL invalid" }
  }
}

function resolveLitestarPlugin(pluginConfig: ResolvedPluginConfig, rawConfig?: string | string[] | PluginConfig): Plugin {
  let viteDevServerUrl: DevServerUrl
  let resolvedConfig: ResolvedConfig
  let userConfig: UserConfig
  let litestarMeta: LitestarMeta = {}
  let shuttingDown = false
  const pythonDefaults = loadPythonDefaults()
  const logger = createLogger(pythonDefaults?.logging)
  const devSsrPlugin = litestarViteSsrPlugin({
    ...pluginConfig.devSsr,
    entrypoint: pluginConfig.devSsr?.entrypoint ?? (rawConfig ? resolveSsrEntrypoint(rawConfig) : undefined),
  })
  const defaultAliases: Record<string, string> = {
    "@": `/${pluginConfig.resourceDir.replace(/^\/+/, "").replace(/\/+$/, "")}/`,
  }

  return {
    name: "litestar",
    enforce: "post",
    config: (config, { command, mode }) => {
      userConfig = config
      const ssr = !!userConfig.build?.ssr
      const env = loadEnv(mode, userConfig.envDir || process.cwd(), "")
      const runtimeAssetUrl = normalizeAssetUrl(env.ASSET_URL || pluginConfig.assetUrl)
      const buildAssetUrl = pluginConfig.deployAssetUrl ?? runtimeAssetUrl
      const serverConfig = command === "serve" ? (resolveDevelopmentEnvironmentServerConfig(pluginConfig.detectTls) ?? resolveEnvironmentServerConfig(env)) : undefined
      const effectiveAppUrl = normalizeAppUrl(env.APP_URL || pythonDefaults?.appUrl || undefined).url ?? undefined

      type ServerProxyConfig = NonNullable<NonNullable<UserConfig["server"]>["proxy"]>
      const withProxyErrorSilencer = (proxyConfig: ServerProxyConfig | undefined): ServerProxyConfig | undefined => {
        if (!proxyConfig) return undefined
        const entries: Array<[string, string | ProxyOptions]> = Object.entries(proxyConfig).map(([key, value]) => {
          if (typeof value !== "object" || value === null) {
            return [key, value]
          }
          const existingConfigure = value.configure
          const valueWithWebsocket = Object.hasOwn(value, "ws") ? value : { ...value, ws: true }
          const configure: NonNullable<ProxyOptions["configure"]> = (proxy, opts) => {
            proxy.on("error", (err: Error) => {
              const msg = err.message
              if (shuttingDown || msg.includes("ECONNREFUSED") || msg.includes("ECONNRESET") || msg.includes("socket hang up")) {
                return
              }
            })
            if (typeof existingConfigure === "function") {
              existingConfigure(proxy, opts)
            }
          }
          return [
            key,
            {
              ...valueWithWebsocket,
              configure,
            },
          ]
        })
        return Object.fromEntries(entries) as ServerProxyConfig
      }
      const explicitServerOrigin = typeof userConfig.server?.origin === "string" && userConfig.server.origin.length > 0 ? userConfig.server.origin : undefined
      const shouldForceDirectServerOrigin = explicitServerOrigin !== undefined || pythonDefaults?.proxyMode === "direct"
      const proxyOriginDefault = !explicitServerOrigin && pythonDefaults?.proxyMode === "vite" ? effectiveAppUrl : undefined
      const devBase = pluginConfig.assetUrl.startsWith("/") ? pluginConfig.assetUrl : pluginConfig.assetUrl.replace(/\/+$/, "")

      const hotFileDenyEntries: string[] = []
      if (pluginConfig.hotFile) {
        const rootDir = userConfig.root ? path.resolve(process.cwd(), userConfig.root) : process.cwd()
        const resolvedHotFile = resolveHotFilePath(pluginConfig.bundleDir, pluginConfig.hotFile, rootDir).replace(/\\/g, "/")
        hotFileDenyEntries.push(resolvedHotFile)
        const hotFileBasename = path.basename(resolvedHotFile)
        if (hotFileBasename && hotFileBasename !== "." && hotFileBasename !== "..") {
          hotFileDenyEntries.push(hotFileBasename)
        }
      }
      const fsDeny = [...new Set([...VITE_DEFAULT_FS_DENY, ...(userConfig.server?.fs?.deny ?? []), "**/.litestar.json", ...hotFileDenyEntries])]

      ensureCommandShouldRunInEnvironment(command, env, mode)

      return {
        base: userConfig.base ?? (command === "build" ? resolveBase(pluginConfig, buildAssetUrl) : devBase),
        publicDir: userConfig.publicDir ?? pluginConfig.staticDir ?? false,
        clearScreen: false,
        build: {
          manifest: userConfig.build?.manifest ?? (ssr ? false : "manifest.json"),
          ssrManifest: userConfig.build?.ssrManifest ?? (ssr ? "ssr-manifest.json" : false),
          outDir: userConfig.build?.outDir ?? resolveOutDir(pluginConfig, ssr),
          ...buildInputOptions(resolveUserBuildInput(userConfig.build) ?? resolveInput(pluginConfig, ssr)),
          assetsInlineLimit: userConfig.build?.assetsInlineLimit ?? 0,
        },
        server: {
          fs: {
            ...userConfig.server?.fs,
            deny: fsDeny,
          },
          origin: shouldForceDirectServerOrigin ? (explicitServerOrigin ?? "__litestar_vite_placeholder__") : proxyOriginDefault,
          // Auto-configure the HMR WebSocket to use a path that routes through the Litestar proxy.
          // Auto-configure the HMR WebSocket to route through the Litestar proxy.
          // Vite 8.1 moved the HMR network options (path/host/port/clientPort/protocol/timeout)
          // from `server.hmr.*` to `server.ws.*`; on Vite 7 / 8.0 they stay under `server.hmr.*`.
          // `hmrServerConfig` picks the right key for the running version (deprecation-free on each).
          // Note: Vite prepends `base` to the path, so we use "vite-hmr" => "/static/vite-hmr".
          ...(userConfig.server?.hmr === false || userConfig.server?.ws === false
            ? { hmr: false }
            : hmrServerConfig(
                mergeDefinedHmrOptions(
                  { path: "vite-hmr", host: serverConfig?.host },
                  typeof userConfig.server?.ws === "object" ? userConfig.server.ws : undefined,
                  typeof userConfig.server?.hmr === "object" ? userConfig.server.hmr : undefined,
                ),
              )),
          // Auto-configure proxy to forward API requests to Litestar backend
          // This allows the app to work when accessing Vite directly (not through Litestar proxy)
          // Only proxies /api and /schema routes - everything else is handled by Vite
          proxy: withProxyErrorSilencer(
            userConfig.server?.proxy ??
              (effectiveAppUrl
                ? {
                    "/api": {
                      target: effectiveAppUrl,
                      changeOrigin: true,
                      ws: true,
                    },
                    "/schema": {
                      target: effectiveAppUrl,
                      changeOrigin: true,
                      ws: true,
                    },
                  }
                : undefined),
          ),
          // Always respect VITE_PORT when set by Python (regardless of VITE_ALLOW_REMOTE)
          ...(process.env.VITE_PORT
            ? {
                port: userConfig.server?.port ?? Number.parseInt(process.env.VITE_PORT),
                strictPort: userConfig.server?.strictPort ?? true,
              }
            : undefined),
          // VITE_ALLOW_REMOTE controls host binding (0.0.0.0 for remote access)
          // Also sets port/strictPort for backwards compatibility when VITE_PORT not set
          ...(isRemoteAccessEnabled()
            ? {
                host: userConfig.server?.host ?? "0.0.0.0",
                ...(process.env.VITE_PORT
                  ? {} // port already set above
                  : {
                      port: userConfig.server?.port ?? 5173,
                      strictPort: userConfig.server?.strictPort ?? true,
                    }),
              }
            : {
                host: userConfig.server?.host ?? (process.env.VITE_HOST || undefined) ?? pluginConfig.host ?? "127.0.0.1",
              }),
          ...(serverConfig
            ? {
                host: userConfig.server?.host ?? serverConfig.host,
                https: userConfig.server?.https ?? serverConfig.https,
              }
            : undefined),
        },
        resolve: {
          alias: Array.isArray(userConfig.resolve?.alias)
            ? [
                ...(userConfig.resolve?.alias ?? []),
                ...Object.keys(defaultAliases).map((alias) => ({
                  find: alias,
                  replacement: defaultAliases[alias],
                })),
              ]
            : {
                ...defaultAliases,
                ...userConfig.resolve?.alias,
              },
        },
        ssr: {
          noExternal: noExternalInertiaHelpers(userConfig, command),
        },
        // Explicitly set appType if you know you're serving an SPA index.html
        // appType: 'spa', // Try adding this - might simplify things if appropriate
      }
    },
    async configResolved(config) {
      resolvedConfig = config
      // Ensure base ends with / for dev server if not empty
      if (resolvedConfig.command === "serve" && resolvedConfig.base && !resolvedConfig.base.endsWith("/")) {
        resolvedConfig = {
          ...resolvedConfig,
          base: `${resolvedConfig.base}/`,
        }
      }

      // Early validation: warn if running serve without backend config
      if (resolvedConfig.command === "serve" && !pluginConfig.hasPythonConfig && !warnedMissingRuntimeConfig) {
        warnedMissingRuntimeConfig = true
        if (typeof resolvedConfig.logger?.warn === "function") {
          resolvedConfig.logger.warn(formatMissingConfigWarning())
        }
      }

      // Validate resource directory exists (if explicitly configured)
      const resourceDirPath = path.resolve(resolvedConfig.root, pluginConfig.resourceDir)
      if (!fs.existsSync(resourceDirPath) && typeof resolvedConfig.logger?.warn === "function") {
        resolvedConfig.logger.warn(`${colors.cyan("litestar-vite")} ${colors.yellow("Resource directory not found:")} ${pluginConfig.resourceDir}`)
      }

      const hint = pluginConfig.types !== false ? pluginConfig.types.routesPath : undefined
      litestarMeta = await loadLitestarMeta(resolvedConfig, hint)
    },
    transform(code: string, _id: string): string | undefined {
      // Added '_id' for context
      // Avoid transforming unrelated files during serve if placeholder isn't present
      if (resolvedConfig.command === "serve" && code.includes("__litestar_vite_placeholder__")) {
        // Debug log transformation
        // console.log(`Transforming ${id} with dev server URL: ${viteDevServerUrl}`);
        const transformedCode = code.replace(/__litestar_vite_placeholder__/g, viteDevServerUrl)
        // Apply user transform *only* if the placeholder was found and replaced
        return pluginConfig.transformOnServe(transformedCode, viteDevServerUrl)
      }
      return undefined
    },
    async configureServer(server) {
      const envDir = resolvedConfig.envDir || process.cwd()
      const envWithApp = loadEnv(resolvedConfig.mode, envDir, "APP_URL")
      const rawAppUrl = envWithApp.APP_URL ?? "__litestar_app_url_missing__"
      const normalizedAppUrl = normalizeAppUrl(rawAppUrl, envWithApp.LITESTAR_PORT)
      const appUrl = normalizedAppUrl.url ?? rawAppUrl

      pluginConfig.hotFile = resolveHotFilePath(pluginConfig.bundleDir, pluginConfig.hotFile, server.config.root)

      // Find index.html path *once* when server starts for logging purposes
      const initialIndexPath = await findIndexHtmlPath(server, pluginConfig)

      server.httpServer?.once("listening", () => {
        const address = server.httpServer?.address()

        const isAddressInfo = (x: string | AddressInfo | null | undefined): x is AddressInfo => typeof x === "object"
        if (isAddressInfo(address)) {
          viteDevServerUrl = resolveDevServerUrl(address, server.config, userConfig)
          fs.mkdirSync(path.dirname(pluginConfig.hotFile), { recursive: true })
          fs.writeFileSync(pluginConfig.hotFile, viteDevServerUrl)

          // Check backend availability and log status
          // Delay to allow Litestar to start when launched together via `litestar assets serve`
          setTimeout(async () => {
            // Skip banner in quiet mode
            if (logger.config.level === "quiet") return

            const litestarVersion = litestarMeta.litestarVersion ?? process.env.LITESTAR_VERSION ?? "unknown"

            // Retry backend check a few times when started together with Litestar
            let backendStatus = await checkBackendAvailability(appUrl)
            if (!backendStatus.available) {
              // Wait a bit and retry - Litestar may still be starting
              for (let i = 0; i < 3 && !backendStatus.available; i++) {
                await new Promise((resolve) => setTimeout(resolve, 500))
                backendStatus = await checkBackendAvailability(appUrl)
              }
            }

            // Combined LITESTAR + VITE banner (replaces separate Vite banner)
            resolvedConfig.logger.info(`\n  ${colors.red(`${colors.bold("LITESTAR")} ${litestarVersion}`)}`)
            resolvedConfig.logger.info("")

            // Mode - simplified display
            if (pluginConfig.inertiaMode) {
              resolvedConfig.logger.info(`  ${colors.green("➜")}  ${colors.bold("Mode")}:       Inertia`)
            } else if (initialIndexPath) {
              const relIndexPath = logger.path(initialIndexPath, server.config.root)
              resolvedConfig.logger.info(`  ${colors.green("➜")}  ${colors.bold("Mode")}:       SPA (${colors.cyan(relIndexPath)})`)
            } else {
              resolvedConfig.logger.info(`  ${colors.green("➜")}  ${colors.bold("Mode")}:       Litestar`)
            }

            // App URL with backend status - this is the main URL users care about
            if (backendStatus.available) {
              resolvedConfig.logger.info(
                `  ${colors.green("➜")}  ${colors.bold("App URL")}:    ${colors.cyan(appUrl.replace(/:(\d+)/, (_, port) => `:${colors.bold(port)}`))} ${colors.green("✓")}`,
              )
            } else {
              resolvedConfig.logger.info(
                `  ${colors.yellow("➜")}  ${colors.bold("App URL")}:    ${colors.cyan(appUrl.replace(/:(\d+)/, (_, port) => `:${colors.bold(port)}`))} ${colors.yellow("⚠")}`,
              )
            }

            // Dev server URL (where Vite is actually running)
            resolvedConfig.logger.info(`  ${colors.green("➜")}  ${colors.bold("Dev Server")}: ${colors.cyan(viteDevServerUrl)}`)

            // Type generation status - use relative path
            if (pluginConfig.types !== false && pluginConfig.types.enabled) {
              const openapiExists = fs.existsSync(path.resolve(process.cwd(), pluginConfig.types.openapiPath))
              const routesExists = fs.existsSync(path.resolve(process.cwd(), pluginConfig.types.routesPath))
              const relTypesOutput = logger.path(pluginConfig.types.output, process.cwd())

              if (openapiExists || routesExists) {
                resolvedConfig.logger.info(`  ${colors.green("➜")}  ${colors.bold("Type Gen")}:   ${colors.dim(`${relTypesOutput}/`)}`)
              } else {
                resolvedConfig.logger.info(`  ${colors.yellow("➜")}  ${colors.bold("Type Gen")}:   ${colors.yellow("waiting")} ${colors.dim("(no schema files yet)")}`)
              }
            }

            // Backend status warnings/hints (only when backend is not available)
            if (!backendStatus.available) {
              resolvedConfig.logger.info("")
              resolvedConfig.logger.info(`  ${colors.yellow("⚠")}  ${colors.bold("Backend Status")}`)

              if (backendStatus.error === "APP_URL not configured" || normalizedAppUrl.note) {
                resolvedConfig.logger.info(`     ${colors.dim("APP_URL environment variable is not set.")}`)
                resolvedConfig.logger.info(`     ${colors.dim("Set APP_URL in your .env file or environment.")}`)
                if (normalizedAppUrl.note === "APP_URL invalid") {
                  resolvedConfig.logger.info(`     ${colors.dim(`Current APP_URL is invalid: ${rawAppUrl}`)}`)
                }
              } else {
                resolvedConfig.logger.info(`     ${colors.dim(backendStatus.error ?? "Backend not available")}`)
                resolvedConfig.logger.info("")
                resolvedConfig.logger.info(`     ${colors.bold("To start your Litestar app:")}`)
                resolvedConfig.logger.info(`     ${colors.cyan("litestar run")} ${colors.dim("or")} ${colors.cyan("uvicorn app:app --reload")}`)
              }

              resolvedConfig.logger.info("")
              resolvedConfig.logger.info(`     ${colors.dim("The Vite dev server is running and will serve assets.")}`)
              resolvedConfig.logger.info(`     ${colors.dim("Start your Litestar backend to view the full application.")}`)
            }

            resolvedConfig.logger.info("")
          }, 100)
        }
      })

      // Clean up hot file on exit
      if (!exitHandlersBound) {
        installManagedShutdown(server, () => {
          shuttingDown = true
        })
        const clean = () => {
          if (pluginConfig.hotFile && fs.existsSync(pluginConfig.hotFile)) {
            // Check hotFile exists
            fs.rmSync(pluginConfig.hotFile)
          }
        }
        process.on("exit", clean)
        process.on("SIGINT", () => {
          shuttingDown = true
          process.exit()
        })
        process.on("SIGTERM", () => {
          shuttingDown = true
          process.exit()
        })
        process.on("SIGHUP", () => {
          shuttingDown = true
          process.exit()
        })
        exitHandlersBound = true
      }

      // Add PRE-middleware to intercept requests BEFORE Vite's base redirect
      // This allows serving index.html (or placeholder) at "/" while using a different base for assets.
      server.middlewares.use(async (req, res, next) => {
        const requestUrl = req.originalUrl ?? req.url ?? "/"
        if (isLitestarBridgeConfigRequest(requestUrl)) {
          res.statusCode = 404
          res.setHeader("Content-Type", "text/plain")
          res.end("Not Found")
          return
        }
        const requestPath = requestUrl.split("?")[0]
        const isRootRequest = requestPath === "/" || requestPath === "/index.html"

        const readBody = async (): Promise<string> =>
          new Promise((resolve, reject) => {
            const chunks: Buffer[] = []
            let bytesRead = 0

            req.on("data", (chunk) => {
              const bodyChunk = Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk))
              bytesRead += bodyChunk.length
              if (bytesRead > MAX_TRANSFORM_PAYLOAD_BYTES) {
                req.removeAllListeners()
                reject(new Error("Request payload too large"))
                return
              }
              chunks.push(bodyChunk)
            })
            req.on("error", (error) => reject(error))
            req.on("end", () => resolve(Buffer.concat(chunks).toString("utf-8")))
          })

        if (requestPath === "/__litestar__/transform-index") {
          const reqHeaders = req.headers ?? {}

          if (req.method !== "POST") {
            res.statusCode = 405
            res.setHeader("Content-Type", "text/plain")
            res.end("Method Not Allowed")
            return
          }

          const expectedToken = readBridgeConfig()?.proxyToken ?? null
          const auth = verifyBridgeRequest(req, expectedToken)
          if (!auth.ok) {
            res.statusCode = auth.statusCode
            res.setHeader("Content-Type", "text/plain")
            res.end(auth.message)
            return
          }

          const contentLengthHeader = reqHeaders["content-length"]
          const contentLengthHeaderValue = Array.isArray(contentLengthHeader) ? contentLengthHeader[0] : contentLengthHeader
          const contentLength = typeof contentLengthHeaderValue === "string" ? Number(contentLengthHeaderValue) : Number.NaN
          if (!Number.isNaN(contentLength) && contentLength > MAX_TRANSFORM_PAYLOAD_BYTES) {
            res.statusCode = 413
            res.setHeader("Content-Type", "text/plain")
            res.end("Payload too large")
            return
          }

          try {
            const body = await readBody()
            let payload: { entry?: string; html?: string; url?: string }
            try {
              const parsed = JSON.parse(body) as unknown
              if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
                res.statusCode = 400
                res.setHeader("Content-Type", "text/plain")
                res.end("Invalid payload")
                return
              }
              payload = parsed as { entry?: string; html?: string; url?: string }
            } catch {
              res.statusCode = 400
              res.setHeader("Content-Type", "text/plain")
              res.end("Invalid payload")
              return
            }
            const hasEntry = typeof payload.entry === "string"
            const hasHtml = typeof payload.html === "string" && payload.html.length > 0
            if (hasEntry === hasHtml) {
              res.statusCode = 400
              res.setHeader("Content-Type", "text/plain")
              res.end("Invalid payload")
              return
            }

            let url: string
            let html: string
            if (hasEntry) {
              let decodedEntry = payload.entry as string
              for (let index = 0; index < 10; index += 1) {
                let nextEntry: string
                try {
                  nextEntry = decodeURIComponent(decodedEntry)
                } catch {
                  res.statusCode = 400
                  res.setHeader("Content-Type", "text/plain")
                  res.end("Invalid entry")
                  return
                }
                if (nextEntry === decodedEntry) break
                decodedEntry = nextEntry
              }
              const entry = decodedEntry.replace(/^\/+/, "")
              const parsedEntry = path.posix.normalize(entry)
              if (
                !entry ||
                decodedEntry.startsWith("//") ||
                entry.includes("\\") ||
                entry.includes("\0") ||
                entry.includes("?") ||
                entry.includes("#") ||
                /^[a-z][a-z\d+.-]*:/i.test(entry) ||
                parsedEntry === ".." ||
                parsedEntry.startsWith("../") ||
                !entry.toLowerCase().endsWith(".html")
              ) {
                res.statusCode = 400
                res.setHeader("Content-Type", "text/plain")
                res.end("Invalid entry")
                return
              }
              const root = path.resolve(server.config.root)
              const entryPath = path.resolve(root, parsedEntry)
              if (entryPath !== root && !entryPath.startsWith(`${root}${path.sep}`)) {
                res.statusCode = 400
                res.setHeader("Content-Type", "text/plain")
                res.end("Invalid entry")
                return
              }
              url = `/${parsedEntry.split(path.sep).join("/")}`
              try {
                const realRoot = await fs.promises.realpath(root)
                const realEntry = await fs.promises.realpath(entryPath)
                if (realEntry !== realRoot && !realEntry.startsWith(`${realRoot}${path.sep}`)) {
                  res.statusCode = 400
                  res.setHeader("Content-Type", "text/plain")
                  res.end("Invalid entry")
                  return
                }
                html = await fs.promises.readFile(realEntry, "utf-8")
              } catch (error) {
                const code = error instanceof Error && "code" in error ? (error as NodeJS.ErrnoException).code : undefined
                resolvedConfig.logger.error(`Error reading HTML entry: ${error instanceof Error ? error.message : String(error)}`)
                res.statusCode = code === "ENOENT" ? 404 : 500
                res.setHeader("Content-Type", "text/plain")
                res.end(code === "ENOENT" ? "Not Found" : "Error reading HTML entry")
                return
              }
            } else {
              if (payload.url !== undefined && payload.url !== null && typeof payload.url !== "string") {
                res.statusCode = 400
                res.setHeader("Content-Type", "text/plain")
                res.end("Invalid payload")
                return
              }
              if (typeof payload.url === "string" && payload.url.length > 0 && !isSafeTransformUrl(payload.url)) {
                res.statusCode = 400
                res.setHeader("Content-Type", "text/plain")
                res.end("Invalid payload")
                return
              }
              url = typeof payload.url === "string" && payload.url.length > 0 ? payload.url : "/"
              html = payload.html as string
              if (!validateTransformHtmlPayload(html)) {
                res.statusCode = 400
                res.setHeader("Content-Type", "text/plain")
                res.end("Unsupported HTML transform payload")
                return
              }
            }
            const transformedHtml = await server.transformIndexHtml(url, html, url)
            res.statusCode = 200
            res.setHeader("Content-Type", "text/html")
            res.end(transformedHtml)
          } catch (e) {
            if (e instanceof Error && e.message === "Request payload too large") {
              res.statusCode = 413
              res.setHeader("Content-Type", "text/plain")
              res.end("Payload too large")
              return
            }

            resolvedConfig.logger.error(`Error transforming index.html: ${e instanceof Error ? e.message : e}`)
            res.statusCode = 500
            res.setHeader("Content-Type", "text/plain")
            res.end("Error transforming HTML")
          }
          return
        }

        if (!isRootRequest) {
          next()
          return
        }

        // In Inertia mode, always show the dev-server placeholder on the Vite port.
        if (pluginConfig.inertiaMode) {
          try {
            const placeholderContent = await loadDevServerPlaceholder()
            res.statusCode = 200
            res.setHeader("Content-Type", "text/html")
            res.end(renderDevServerPlaceholder(placeholderContent, appUrl))
          } catch (e) {
            resolvedConfig.logger.error(`Error serving placeholder index.html: ${e instanceof Error ? e.message : e}`)
            res.statusCode = 404
            res.end("Not Found (Error loading placeholder)")
          }
          return
        }

        const indexPath = await findIndexHtmlPath(server, pluginConfig)

        // Serve index.html at root "/" even when base is "/static/"
        // This prevents Vite from redirecting "/" to "/static/"
        if (indexPath) {
          try {
            const htmlContent = await fs.promises.readFile(indexPath, "utf-8")
            // Transform the HTML using Vite's pipeline - this injects the correct base-prefixed paths
            const transformedHtml = await server.transformIndexHtml(requestUrl, htmlContent, requestUrl)
            res.statusCode = 200
            res.setHeader("Content-Type", "text/html")
            res.end(transformedHtml)
            return
          } catch (e) {
            const relIndexPath = path.relative(server.config.root, indexPath)
            resolvedConfig.logger.error(`Error serving index.html from ${relIndexPath}: ${e instanceof Error ? e.message : e}`)
            next(e)
            return
          }
        }

        // Serve placeholder for "/" or "/index.html" when no index.html exists
        // This is useful for modes where there's no index.html at all
        try {
          const placeholderContent = await loadDevServerPlaceholder()
          res.statusCode = 200
          res.setHeader("Content-Type", "text/html")
          res.end(renderDevServerPlaceholder(placeholderContent, appUrl))
        } catch (e) {
          resolvedConfig.logger.error(`Error serving placeholder index.html: ${e instanceof Error ? e.message : e}`)
          res.statusCode = 404
          res.end("Not Found (Error loading placeholder)")
        }
      })

      if (typeof devSsrPlugin.configureServer === "function") {
        await devSsrPlugin.configureServer.call({} as never, server)
      }
    },
    handleHotUpdate(ctx) {
      if (typeof devSsrPlugin.handleHotUpdate === "function") {
        devSsrPlugin.handleHotUpdate.call({} as never, ctx)
      }
    },
  }
}

/**
 * Validate the command can run in the given environment.
 */
function ensureCommandShouldRunInEnvironment(command: "build" | "serve", env: Record<string, string>, mode?: string): void {
  const allowedDevModes = ["dev", "development", "local", "docker"]
  if (command === "build" || env.LITESTAR_BYPASS_ENV_CHECK === "1") {
    return
  }

  if (mode === "test" || env.VITEST || env.VITE_TEST || env.NODE_ENV === "test") {
    return
  }

  if (typeof env.LITESTAR_MODE !== "undefined" && !allowedDevModes.includes(env.LITESTAR_MODE)) {
    throw Error("Run the Vite dev server only in development. Set LITESTAR_MODE=dev/development/local/docker or set LITESTAR_BYPASS_ENV_CHECK=1 to skip this check.")
  }

  if (typeof env.CI !== "undefined") {
    throw Error(
      "You should not run the Vite HMR server in CI environments. You should build your assets for production instead. To disable this ENV check you may set LITESTAR_BYPASS_ENV_CHECK=1",
    )
  }
}

function loadPythonDefaults(): BridgeSchema | null {
  const isTestEnv = Boolean(process.env.VITEST || process.env.VITE_TEST || process.env.NODE_ENV === "test")
  const defaults = readBridgeConfig()
  if (!defaults) {
    warnMissingRuntimeConfig("env", isTestEnv)
    return null
  }
  return defaults
}

/**
 * Format a beautiful startup warning message when .litestar.json is missing.
 * Uses unicode box drawing characters and colors for visual appeal.
 */
function formatMissingConfigWarning(): string {
  const y = colors.yellow
  const c = colors.cyan
  const d = colors.dim
  const b = colors.bold

  const lines = [
    "",
    y("╭─────────────────────────────────────────────────────────────────╮"),
    `${y("│")}                                                                 ${y("│")}`,
    `${y("│")}  ${y("⚠")}  ${b("Litestar backend configuration not found")}                   ${y("│")}`,
    `${y("│")}                                                                 ${y("│")}`,
    `${y("│")}  The plugin couldn't find ${c(".litestar.json")} which is normally     ${y("│")}`,
    `${y("│")}  created when the Litestar backend starts.                     ${y("│")}`,
    `${y("│")}                                                                 ${y("│")}`,
    `${y("│")}  ${b("Quick fix")} - run one of these commands first:                  ${y("│")}`,
    `${y("│")}                                                                 ${y("│")}`,
    `${y("│")}    ${c("$ litestar run")}              ${d("# Start backend only")}            ${y("│")}`,
    `${y("│")}    ${c("$ litestar assets serve")}     ${d("# Start backend + Vite together")} ${y("│")}`,
    `${y("│")}                                                                 ${y("│")}`,
    `${y("│")}  Or manually configure the plugin in ${c("vite.config.ts")}:           ${y("│")}`,
    `${y("│")}                                                                 ${y("│")}`,
    `${y("│")}    ${d("litestar({")}                                                  ${y("│")}`,
    `${y("│")}    ${d('  input: ["src/main.tsx"],')}                                  ${y("│")}`,
    `${y("│")}    ${d('  assetUrl: "/static/",')}                                     ${y("│")}`,
    `${y("│")}    ${d('  bundleDir: "public",')}                                     ${y("│")}`,
    `${y("│")}    ${d("  types: false,")}                                             ${y("│")}`,
    `${y("│")}    ${d("})")}                                                          ${y("│")}`,
    `${y("│")}                                                                 ${y("│")}`,
    `${y("│")}  Docs: ${c("https://litestar-org.github.io/litestar-vite/latest/usage/vite/")} ${y("│")}`,
    `${y("│")}                                                                 ${y("│")}`,
    y("╰─────────────────────────────────────────────────────────────────╯"),
    "",
    d("Continuing with defaults... some features may not work."),
    "",
  ]

  return lines.join("\n")
}

function warnMissingRuntimeConfig(_reason: "env" | "file", suppress: boolean): void {
  if (warnedMissingRuntimeConfig || suppress) return
  warnedMissingRuntimeConfig = true

  // eslint-disable-next-line no-console
  console.warn(formatMissingConfigWarning())
}

/**
 * Convert the users configuration into a standard structure with defaults.
 */
function resolvePluginConfig(config: string | string[] | PluginConfig): ResolvedPluginConfig {
  if (typeof config === "undefined") {
    throw new Error("litestar-vite-plugin: missing configuration.")
  }
  const pythonDefaults = loadPythonDefaults()
  const resolvedConfig = typeof config === "string" || Array.isArray(config) ? { input: config, ssr: config } : config

  if (typeof resolvedConfig.input === "undefined") {
    throw new Error('litestar-vite-plugin: missing configuration for "input".')
  }
  // Helper to normalize directory paths: trim, strip trailing slashes, and
  // strip leading slashes only for relative paths (preserve absolute paths)
  const normalizeDir = (dir: string): string => {
    const trimmed = dir.trim().replace(/\/+$/, "")
    // Strip leading slashes for paths that look like relative paths with accidental leading slash
    // e.g., "/public" → "public", "/public/build" → "public/build"
    // But preserve true absolute paths like "/home/user/project/public"
    if (trimmed.startsWith("/")) {
      const withoutSlash = trimmed.slice(1)
      const segments = withoutSlash.split("/").filter(Boolean)
      // Heuristic: if path has <= 2 segments, it's likely a relative path with accidental leading slash
      // If > 2 segments, it's probably a real absolute filesystem path
      if (segments.length <= 2) {
        return withoutSlash
      }
    }
    return trimmed
  }

  if (typeof resolvedConfig.resourceDir === "string") {
    resolvedConfig.resourceDir = normalizeDir(resolvedConfig.resourceDir)

    if (resolvedConfig.resourceDir === "") {
      throw new Error("litestar-vite-plugin: resourceDir must be a subdirectory. E.g. 'resources'.")
    }
  }

  if (typeof resolvedConfig.bundleDir === "string") {
    resolvedConfig.bundleDir = normalizeDir(resolvedConfig.bundleDir)

    if (resolvedConfig.bundleDir === "") {
      throw new Error("litestar-vite-plugin: bundleDir must be a subdirectory. E.g. 'public'.")
    }
  }

  if (typeof resolvedConfig.staticDir === "string") {
    resolvedConfig.staticDir = normalizeDir(resolvedConfig.staticDir)

    if (resolvedConfig.staticDir === "") {
      throw new Error("litestar-vite-plugin: staticDir must be a subdirectory. E.g. 'src/public'.")
    }
  }

  if (typeof resolvedConfig.ssrOutDir === "string") {
    resolvedConfig.ssrOutDir = normalizeDir(resolvedConfig.ssrOutDir)
  }

  if (resolvedConfig.refresh === true) {
    resolvedConfig.refresh = [{ paths: refreshPaths }]
  }

  // Resolve types configuration. Core plugin behavior preserves explicit JS config
  // as the source of truth; only auto mode reads Python defaults.
  const typesConfig = resolveTypesConfig({
    requested: resolvedConfig.types,
    pythonConfig: pythonDefaults?.types ?? undefined,
    defaultOutput: "src/generated",
  })

  // Auto-detect Inertia from .litestar.json if not explicitly set.
  // Inertia can be used with spa, hybrid, or template mode; bridge spa metadata
  // is present only when Python configured InertiaConfig.
  const bridgeInertiaEnabled = pythonDefaults?.spa !== null && pythonDefaults?.spa !== undefined
  const inertiaMode = resolvedConfig.inertiaMode ?? bridgeInertiaEnabled

  const effectiveResourceDir = resolvedConfig.resourceDir ?? pythonDefaults?.resourceDir ?? "src"
  const resolvedBundleDir = resolvedConfig.bundleDir ?? pythonDefaults?.bundleDir ?? "public"
  const resolvedStaticDir = resolvedConfig.staticDir ?? pythonDefaults?.staticDir ?? path.join(effectiveResourceDir, "public")
  const resolvedHotFile = resolvedConfig.hotFile ?? pythonDefaults?.hotFile ?? path.join(resolvedBundleDir, "hot")

  const deployAssetUrlRaw = resolvedConfig.deployAssetUrl ?? pythonDefaults?.deployAssetUrl ?? undefined

  const result: ResolvedPluginConfig = {
    input: resolvedConfig.input,
    assetUrl: normalizeAssetUrl(resolvedConfig.assetUrl ?? pythonDefaults?.assetUrl ?? "/static/"),
    deployAssetUrl: typeof deployAssetUrlRaw === "string" ? normalizeAssetUrl(deployAssetUrlRaw) : undefined,
    resourceDir: effectiveResourceDir,
    bundleDir: resolvedBundleDir,
    staticDir: resolvedStaticDir,
    ssr: resolvedConfig.ssr ?? resolvedConfig.input,
    devSsr: resolvedConfig.devSsr ?? {},
    ssrOutDir: resolvedConfig.ssrOutDir ?? pythonDefaults?.ssrOutDir ?? path.join(effectiveResourceDir, "bootstrap/ssr"),
    refresh: resolvedConfig.refresh ?? false,
    hotFile: resolvedHotFile,
    detectTls: resolvedConfig.detectTls ?? false,
    autoDetectIndex: resolvedConfig.autoDetectIndex ?? true,
    inertiaMode,
    transformOnServe: resolvedConfig.transformOnServe ?? ((code) => code),
    types: typesConfig,
    executor: resolvedConfig.executor ?? pythonDefaults?.executor,
    host: resolvedConfig.host ?? pythonDefaults?.host,
    hasPythonConfig: pythonDefaults !== null,
  }

  // Validate config against Python defaults and warn on mismatches
  validateAgainstPythonDefaults(result, pythonDefaults, resolvedConfig)

  return result
}

/**
 * Validate resolved config against Python defaults and warn on mismatches.
 *
 * This function implements the "Smart Merge with Validation" pattern:
 * - vite.config.ts values take precedence (as they should)
 * - But we warn when they differ from Python's .litestar.json
 * - This helps catch configuration drift between Python and TypeScript
 *
 * @param resolved - The fully resolved plugin configuration
 * @param pythonDefaults - The defaults read from .litestar.json (if present)
 * @param userConfig - The original user config from vite.config.ts
 */
function validateAgainstPythonDefaults(resolved: ResolvedPluginConfig, pythonDefaults: BridgeSchema | null, userConfig: PluginConfig): void {
  if (!pythonDefaults) return

  const warnings: string[] = []

  // Only warn for fields that were explicitly set in vite.config.ts
  // AND differ from Python defaults. Don't warn when:
  // - Using Python defaults as fallback (user didn't explicitly set the value)
  // - Python defaults don't have a meaningful value for the field (null/undefined)

  // Helper to check if a Python default value is meaningful (not null/undefined)
  const hasPythonValue = (value: unknown): value is string => typeof value === "string" && value.length > 0

  // Helper to compare paths by resolving to absolute - handles "../" relative paths
  // Normalizes trailing slashes and path separators for cross-platform consistency
  const pathsAreSame = (a: string, b: string): boolean => {
    // Handle empty strings explicitly
    if (!a && !b) return true
    if (!a || !b) return false

    // Resolve to absolute, normalize separators to forward slashes, and strip trailing slashes
    const normalize = (p: string): string => path.resolve(process.cwd(), p).replace(/\\/g, "/").replace(/\/+$/, "")

    return normalize(a) === normalize(b)
  }

  if (userConfig.assetUrl !== undefined && hasPythonValue(pythonDefaults.assetUrl) && resolved.assetUrl !== pythonDefaults.assetUrl) {
    warnings.push(`assetUrl: vite.config.ts="${resolved.assetUrl}" differs from Python="${pythonDefaults.assetUrl}"`)
  }

  if (userConfig.bundleDir !== undefined && hasPythonValue(pythonDefaults.bundleDir) && !pathsAreSame(resolved.bundleDir, pythonDefaults.bundleDir)) {
    warnings.push(`bundleDir: vite.config.ts="${resolved.bundleDir}" differs from Python="${pythonDefaults.bundleDir}"`)
  }

  if (userConfig.resourceDir !== undefined && hasPythonValue(pythonDefaults.resourceDir) && !pathsAreSame(resolved.resourceDir, pythonDefaults.resourceDir)) {
    warnings.push(`resourceDir: vite.config.ts="${resolved.resourceDir}" differs from Python="${pythonDefaults.resourceDir}"`)
  }

  if (userConfig.staticDir !== undefined && hasPythonValue(pythonDefaults.staticDir) && !pathsAreSame(resolved.staticDir, pythonDefaults.staticDir)) {
    warnings.push(`staticDir: vite.config.ts="${resolved.staticDir}" differs from Python="${pythonDefaults.staticDir}"`)
  }

  const frameworkMode = pythonDefaults.mode === "framework"
  if (frameworkMode && userConfig.ssrOutDir !== undefined && hasPythonValue(pythonDefaults.ssrOutDir) && !pathsAreSame(resolved.ssrOutDir, pythonDefaults.ssrOutDir)) {
    warnings.push(`ssrOutDir: vite.config.ts="${resolved.ssrOutDir}" differs from Python="${pythonDefaults.ssrOutDir}"`)
  }

  if (warnings.length > 0) {
    // eslint-disable-next-line no-console
    console.warn(
      colors.yellow("[litestar-vite] Configuration mismatch detected:\n") +
        warnings.map((w) => `  ${colors.dim("•")} ${w}`).join("\n") +
        `\n\n${colors.dim("Precedence: vite.config.ts > .litestar.json > defaults")}\n` +
        colors.dim("See: https://litestar-org.github.io/litestar-vite/latest/usage/vite/\n"),
    )
  }
}

/**
 * Resolve the Vite base option from the configuration.
 */
function resolveBase(_config: ResolvedPluginConfig, assetUrl: string): string {
  // In development mode, use the assetUrl directly
  if (process.env.NODE_ENV === "development") {
    return assetUrl
  }
  // In production, use the full assetUrl
  return assetUrl.endsWith("/") ? assetUrl : `${assetUrl}/`
}

/**
 * Resolve the Vite input path from the configuration.
 */
function resolveInput(config: ResolvedPluginConfig, ssr: boolean): string | string[] | undefined {
  if (ssr) {
    return config.ssr
  }

  return config.input
}

/**
 * Resolve the SSR entrypoint path for ModuleRunner dev SSR.
 */
function resolveSsrEntrypoint(rawConfig: string | string[] | PluginConfig): string | undefined {
  const explicitSsr = typeof rawConfig === "object" && !Array.isArray(rawConfig) ? rawConfig.ssr : undefined
  return typeof explicitSsr === "string" ? explicitSsr : explicitSsr?.[0]
}

/**
 * Check if a path is absolute (Unix or Windows).
 */
function isAbsolutePath(filePath: string): boolean {
  // Unix absolute path starts with /
  // Windows absolute path starts with drive letter (C:\, D:\, etc.)
  return filePath.startsWith("/") || /^[a-zA-Z]:[\\/]/.test(filePath)
}

/**
 * Resolve the Vite outDir path from the configuration.
 *
 * For relative paths: strips leading slashes (legacy behavior for Vite resolution).
 * For absolute paths: preserves the path, only strips trailing slashes.
 *
 * This ensures absolute paths like `/home/user/project/public` work correctly
 * instead of being converted to `home/user/project/public`.
 */
function resolveOutDir(config: ResolvedPluginConfig, ssr: boolean): string {
  const dir = ssr ? config.ssrOutDir : config.bundleDir

  // Preserve absolute paths (Unix or Windows)
  if (isAbsolutePath(dir)) {
    return dir.replace(/[\\/]+$/, "") // Only strip trailing slashes
  }

  // For relative paths, strip leading slashes (legacy behavior)
  return dir.replace(/^\/+/, "").replace(/\/+$/, "")
}

function resolveFullReloadConfig({ refresh }: ResolvedPluginConfig): PluginOption[] {
  if (typeof refresh === "boolean") {
    return []
  }

  let config: string | string[] | RefreshConfig | RefreshConfig[] = refresh
  if (typeof config === "string") {
    config = [{ paths: [config] }]
  }

  if (!Array.isArray(config)) {
    config = [config]
  }

  if (config.some((c) => typeof c === "string")) {
    config = [{ paths: config }] as RefreshConfig[]
  }

  return (config as RefreshConfig[]).flatMap((c) => {
    const plugin = fullReload(c.paths, c.config)

    ;(plugin as Plugin & { __litestar_plugin_config?: RefreshConfig }).__litestar_plugin_config = c

    return plugin
  })
}

const STATIC_PROPS_VIRTUAL_MODULE_ID = "virtual:litestar-static-props"
const STATIC_PROPS_RESOLVED_ID = "\0virtual:litestar-static-props"

/**
 * Vite plugin that exposes static props from .litestar.json as a virtual module.
 *
 * Usage in your app:
 * ```ts
 * import props from 'virtual:litestar-static-props'
 * console.log(props.appName) // Your configured static prop
 * ```
 *
 * The props are read at plugin initialization time. Changes to static_props
 * in ViteConfig require a Vite restart to take effect.
 */
function createStaticPropsPlugin(): Plugin {
  const bridgeConfig = readBridgeConfig()
  const staticProps: Record<string, unknown> = bridgeConfig?.staticProps ?? {}

  return {
    name: "litestar-vite-static-props",
    enforce: "pre",

    resolveId(id: string) {
      if (id === STATIC_PROPS_VIRTUAL_MODULE_ID) {
        return STATIC_PROPS_RESOLVED_ID
      }
      return undefined
    },

    load(id: string) {
      if (id === STATIC_PROPS_RESOLVED_ID) {
        // Generate named exports for valid JavaScript identifiers
        const namedExports: string[] = []
        for (const key of Object.keys(staticProps)) {
          // Check if key is a valid JS identifier (skip staticProps to avoid duplicate declaration)
          if (key !== "staticProps" && /^[a-zA-Z_$][a-zA-Z0-9_$]*$/.test(key)) {
            namedExports.push(`export const ${key} = ${JSON.stringify(staticProps[key])};`)
          }
        }

        // Always export all props as staticProps and as default
        const staticPropsExport = `export const staticProps = ${JSON.stringify(staticProps)};`
        const defaultExport = `export default ${JSON.stringify(staticProps)};`

        return [...namedExports, staticPropsExport, defaultExport].join("\n")
      }
      return undefined
    },
  }
}

/**
 * Resolve the dev server URL from the server address and configuration.
 */
function resolveDevServerUrl(address: AddressInfo, config: ResolvedConfig, userConfig: UserConfig): DevServerUrl {
  // Read HMR network options version-agnostically: Vite 8.1+ exposes them under
  // `server.ws.*`, Vite 7 / 8.0 under `server.hmr.*`.
  const configHmrNet = (typeof config.server.ws === "object" ? config.server.ws : null) ?? (typeof config.server.hmr === "object" ? config.server.hmr : null)
  const configWsProtocol = configHmrNet?.protocol ?? null
  const clientProtocol = configWsProtocol ? (configWsProtocol === "wss" ? "https" : "http") : null
  const serverProtocol = config.server.https ? "https" : "http"
  const protocol = clientProtocol ?? serverProtocol

  const configWsHost = configHmrNet?.host ?? null
  const userHost = typeof userConfig.server?.host === "string" ? userConfig.server.host : null
  const configHost = typeof config.server.host === "string" ? config.server.host : null
  const remoteHost = isRemoteAccessEnabled() && !userConfig.server?.host ? (isIpv6(address) ? "[::1]" : "127.0.0.1") : null
  const serverAddress = isIpv6(address) ? `[${address.address}]` : address.address
  let host = configWsHost ?? userHost ?? remoteHost ?? configHost ?? serverAddress

  // Normalize wildcard bind hosts to loopback. Wildcard addresses are bind targets,
  // not connectable client targets for hotfile/proxy consumers.
  if (host === "0.0.0.0") {
    host = "127.0.0.1"
  } else if (host === "::" || host === "[::]") {
    host = "[::1]"
  }

  const userHmrNet = (typeof userConfig.server?.ws === "object" ? userConfig.server.ws : null) ?? (typeof userConfig.server?.hmr === "object" ? userConfig.server.hmr : null)
  const userWsClientPort = userHmrNet?.clientPort ?? null
  const port = userWsClientPort ?? address.port

  return `${protocol}://${host}:${port}`
}

function isIpv6(address: AddressInfo): boolean {
  const family = address.family as string | number
  // In node >=18.0 <18.4 this was an integer value. This was changed in a minor version.
  // See: https://github.com/laravel/vite-plugin/issues/103
  return family === "IPv6" || family === 6
}

/**
 * Add the Inertia helpers to the list of SSR dependencies that aren't externalized.
 *
 * @see https://vite.dev/guide/ssr.html#ssr-externals
 */
function noExternalInertiaHelpers(config: UserConfig, command: "build" | "serve" = "serve"): true | Array<string | RegExp> {
  const ssrConfig = typeof config.ssr === "object" && config.ssr !== null ? (config.ssr as SSROptions) : undefined
  const userNoExternal = ssrConfig?.noExternal
  const pluginNoExternal = ["litestar-vite-plugin"]

  if (userNoExternal === true) {
    return true
  }

  if ((userNoExternal as unknown) === false) {
    return pluginNoExternal
  }

  if (typeof userNoExternal === "undefined") {
    return command === "build" ? true : pluginNoExternal
  }

  return [...(Array.isArray(userNoExternal) ? userNoExternal : [userNoExternal]), ...pluginNoExternal]
}

/**
 * Resolve the server config from the environment.
 */
function resolveEnvironmentServerConfig(env: Record<string, string>):
  | {
      host?: string
      https?: { cert: Buffer; key: Buffer }
    }
  | undefined {
  if (!env.VITE_SERVER_KEY && !env.VITE_SERVER_CERT) {
    return
  }

  if (!fs.existsSync(env.VITE_SERVER_KEY) || !fs.existsSync(env.VITE_SERVER_CERT)) {
    throw Error(
      `Unable to find the certificate files specified in your environment. Ensure you have correctly configured VITE_SERVER_KEY: [${env.VITE_SERVER_KEY}] and VITE_SERVER_CERT: [${env.VITE_SERVER_CERT}].`,
    )
  }

  const host = resolveHostFromEnv(env)

  if (!host) {
    throw Error(`Unable to determine the host from the environment's APP_URL: [${env.APP_URL}].`)
  }

  return {
    host,
    https: {
      key: fs.readFileSync(env.VITE_SERVER_KEY),
      cert: fs.readFileSync(env.VITE_SERVER_CERT),
    },
  }
}

/**
 * Resolve the host name from the environment.
 */
function resolveHostFromEnv(env: Record<string, string>): string | undefined {
  try {
    return new URL(env.APP_URL).host
  } catch {
    return
  }
}

/**
 * Resolve the local development TLS server config for the given host.
 */
function resolveDevelopmentEnvironmentServerConfig(host: string | boolean | null):
  | {
      host?: string
      https?: { cert: string; key: string }
    }
  | undefined {
  if (host === false) {
    return
  }

  const configPath = determineDevelopmentEnvironmentConfigPath()

  if (typeof configPath === "undefined" && host === null) {
    return
  }

  if (typeof configPath === "undefined") {
    throw Error("Unable to find the development TLS configuration directory.")
  }

  const resolvedHost = host === true || host === null ? `${path.basename(process.cwd())}.${resolveDevelopmentEnvironmentTld(configPath)}` : host

  const keyPath = path.resolve(configPath, "certs", `${resolvedHost}.key`)
  const certPath = path.resolve(configPath, "certs", `${resolvedHost}.crt`)

  if ((!fs.existsSync(keyPath) || !fs.existsSync(certPath)) && host === null) {
    throw Error(`Unable to find certificate files for your host [${host}] in the [${configPath}/certs] directory.`)
  }

  return {
    host: resolvedHost,
    https: {
      key: keyPath,
      cert: certPath,
    },
  }
}

/**
 * Resolve the path configuration directory.
 */
function determineDevelopmentEnvironmentConfigPath(): string | undefined {
  const envConfigPath = path.resolve(process.cwd(), ".config")

  if (fs.existsSync(envConfigPath)) {
    return envConfigPath
  }

  return path.resolve(process.cwd(), ".config")
}

/**
 * Resolve the TLD via the config path.
 */
function resolveDevelopmentEnvironmentTld(configPath: string): string {
  const configFile = path.resolve(configPath, "config.json")

  if (!fs.existsSync(configFile)) {
    throw Error(`Unable to find the configuration file [${configFile}].`)
  }

  const config: { tld: string } = JSON.parse(fs.readFileSync(configFile, "utf-8"))

  return config.tld
}

/**
 * The directory of the current file.
 */
function dirname(): string {
  let moduleDir = ""
  try {
    moduleDir = fileURLToPath(new URL(".", import.meta.url))
  } catch {
    moduleDir = path.resolve(process.cwd(), "src", "js", "src")
  }

  const candidates = [path.resolve(moduleDir, "../../../dist/js"), path.resolve(process.cwd(), "../dist/js"), path.resolve(process.cwd(), "dist/js"), moduleDir]

  for (const candidate of candidates) {
    if (fs.existsSync(path.join(candidate, "dev-server-index.html"))) {
      return candidate
    }
  }

  // Fallback to the previous behavior if no candidate exists.
  return path.resolve(process.cwd(), "../dist/js")
}

let cachedDevServerPlaceholderCandidates: string[] | undefined
let cachedDevServerPlaceholderPath: string | undefined

function getDevServerPlaceholderCandidates(): string[] {
  if (cachedDevServerPlaceholderCandidates) {
    return cachedDevServerPlaceholderCandidates
  }

  const distJsRoot = "dist/js"
  const placeholderName = "dev-server-index.html"
  const moduleDir = dirname()

  const candidates = [
    path.join(moduleDir, placeholderName),
    path.join(process.cwd(), distJsRoot, placeholderName),
    path.join(process.cwd(), "src", "js", distJsRoot, placeholderName),
    path.resolve(process.cwd(), "..", distJsRoot, placeholderName),
    path.join(moduleDir, distJsRoot, placeholderName),
  ]

  cachedDevServerPlaceholderCandidates = [...new Set(candidates)]
  return cachedDevServerPlaceholderCandidates
}

async function loadDevServerPlaceholder(): Promise<string> {
  if (cachedDevServerPlaceholderPath) {
    try {
      return await fs.promises.readFile(cachedDevServerPlaceholderPath, "utf-8")
    } catch {
      cachedDevServerPlaceholderPath = undefined
    }
  }

  const candidates = getDevServerPlaceholderCandidates()
  let lastError: unknown = new Error("Failed to load dev server placeholder index.html")

  for (const candidatePath of candidates) {
    try {
      const content = await fs.promises.readFile(candidatePath, "utf-8")
      cachedDevServerPlaceholderPath = candidatePath
      return content
    } catch (error) {
      lastError = error
    }
  }

  throw lastError
}

function normalizeAssetUrl(url: string): string {
  const trimmed = url.trim()

  if (trimmed === "") {
    return "static"
  }

  const isExternal = trimmed.startsWith("http://") || trimmed.startsWith("https://")
  if (isExternal) {
    return trimmed.replace(/\/+$/, "")
  }

  const withLeading = trimmed.startsWith("/") ? `/${trimmed.replace(/^\/+/, "")}` : trimmed
  const withTrailing = withLeading.endsWith("/") ? withLeading : `${withLeading}/`
  return withTrailing
}

function escapeHtml(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;")
}

function renderDevServerPlaceholder(template: string, appUrl: string): string {
  return template.replace(/{{ APP_URL }}/g, escapeHtml(appUrl))
}
