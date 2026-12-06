/**
 * Core type generation logic shared between CLI and Vite plugin.
 *
 * This module contains the pure business logic for type generation,
 * decoupled from execution context (CLI vs Vite plugin).
 *
 * Design principles:
 * - Context-agnostic: No Vite-specific imports
 * - Explicit inputs: All paths and config passed as parameters
 * - Structured output: Returns results for callers to handle
 * - Caching optional: Caller decides whether to use caching
 */
import { execFile } from "node:child_process"
import fs from "node:fs"
import { createRequire } from "node:module"
import path from "node:path"
import { promisify } from "node:util"

import { detectExecutor, resolveInstallHint, resolvePackageExecutorArgv } from "../install-hint.js"
import { HEY_API_PINNED_SPEC, TYPEGEN_FALLBACK_PACKAGE_SPECS, TYPESCRIPT_PINNED_SPEC } from "./constants.js"
import { emitChannelsTypes } from "./emit-channels-types.js"
import { emitPagePropsTypes } from "./emit-page-props-types.js"
import { emitSchemasTypes } from "./emit-schemas-types.js"
import { emitStaticPropsTypes } from "./emit-static-props-types.js"

const execFileAsync = promisify(execFile)
const nodeRequire = createRequire(import.meta.url)

class MissingHeyApiError extends Error {
  constructor(executor: string, generateZod: boolean, options?: ErrorOptions) {
    const packages = generateZod ? [...TYPEGEN_FALLBACK_PACKAGE_SPECS, "zod"] : TYPEGEN_FALLBACK_PACKAGE_SPECS
    super(`@hey-api/openapi-ts not installed - run: ${resolveInstallHint(packages, executor)}`, options)
  }
}

/**
 * Configuration for type generation.
 */
export interface TypeGenCoreConfig {
  /** Project root directory */
  projectRoot: string
  /** Path to openapi.json (relative or absolute) */
  openapiPath: string
  /** Output directory for generated files */
  output: string
  /** Path to inertia-pages.json (relative or absolute) */
  pagePropsPath: string
  /** Path to routes.json (relative or absolute) */
  routesPath: string
  /** Path to asyncapi.json (relative or absolute) */
  asyncapiPath?: string
  /** Path for channels.ts output */
  channelsTsPath?: string
  /** Whether to generate SDK client */
  generateSdk: boolean
  /** Whether to generate Zod schemas */
  generateZod: boolean
  /** Whether to generate page props types */
  generatePageProps: boolean
  /** Whether to generate schema helper types (schemas.ts) */
  generateSchemas: boolean
  /** Whether to generate realtime channel types (channels.ts) */
  generateChannels?: boolean
  /** Optional path for schemas.ts output */
  schemasTsPath?: string
  /** SDK client plugin (e.g., "@hey-api/client-fetch") */
  sdkClientPlugin: string
  /** JS runtime executor (e.g., "bun", "pnpm") */
  executor?: string
}

/**
 * Result of type generation.
 */
export interface TypeGenResult {
  /** Whether any files were generated */
  generated: boolean
  /** Files that were generated/updated */
  generatedFiles: string[]
  /** Files that were skipped (unchanged) */
  skippedFiles: string[]
  /** Total duration in milliseconds */
  durationMs: number
  /** Any warnings to report */
  warnings: string[]
  /** Any errors encountered */
  errors: string[]
}

/**
 * Logger interface for type generation.
 * Allows callers to inject their own logging behavior.
 */
export interface TypeGenLogger {
  info(message: string): void
  warn(message: string): void
  error(message: string): void
}

interface TypeGenCacheHooks {
  shouldRunOpenApiTs(
    openapiPath: string,
    configPath: string | null,
    options: { generateSdk: boolean; generateZod: boolean; plugins: string[]; outputPaths?: string[] },
  ): Promise<boolean>
  updateOpenApiTsCache(
    openapiPath: string,
    configPath: string | null,
    options: { generateSdk: boolean; generateZod: boolean; plugins: string[]; outputPaths?: string[] },
  ): Promise<void>
  shouldRegeneratePageProps(pagePropsPath: string, outputPath?: string): Promise<boolean>
  updatePagePropsCache(pagePropsPath: string): Promise<void>
}

/**
 * Options for running type generation.
 */
export interface RunTypeGenOptions {
  /** Logger for output (optional - silent if not provided) */
  logger?: TypeGenLogger
  /** Optional cache hooks for Vite dev/build contexts */
  cache?: TypeGenCacheHooks
}

/**
 * Resolve the default hey-api client plugin for the current project mode.
 */
export function resolveDefaultSdkClientPlugin(options: { inertiaMode?: boolean; mode?: string | null | undefined }): string {
  void options
  return "@hey-api/client-fetch"
}

/**
 * Find user's openapi-ts config file.
 */
export function findOpenApiTsConfig(projectRoot: string): string | null {
  const bases = ["openapi-ts.config", "hey-api.config", ".hey-api.config"]
  const extensions = [".ts", ".mjs", ".cjs", ".js"]
  const candidates = bases.flatMap((base) => extensions.map((extension) => path.resolve(projectRoot, `${base}${extension}`)))
  return candidates.find((p) => fs.existsSync(p)) || null
}

/**
 * Build the list of plugins for @hey-api/openapi-ts.
 */
function buildHeyApiPlugins(config: { generateSdk: boolean; generateZod: boolean; sdkClientPlugin: string }): string[] {
  const plugins = ["@hey-api/typescript", "@hey-api/schemas"]
  if (config.generateSdk) {
    plugins.push("@hey-api/sdk", config.sdkClientPlugin)
  }
  if (config.generateZod) {
    plugins.push("zod")
  }
  return plugins
}

function resolveInstalledPackage(specifier: string, projectRoot: string): string | undefined {
  if (process.versions.bun) {
    // Bun's resolver can use its global auto-install cache. Check installed modules,
    // including hoisted workspace dependencies, before choosing a local executable.
    let directory = path.resolve(projectRoot)
    while (true) {
      const candidate = path.join(directory, "node_modules", specifier)
      if (fs.existsSync(candidate)) {
        return candidate
      }
      const parent = path.dirname(directory)
      if (parent === directory) {
        return undefined
      }
      directory = parent
    }
  }

  try {
    return nodeRequire.resolve(specifier, { paths: [projectRoot] })
  } catch {
    return undefined
  }
}

/**
 * Resolve the locally installed @hey-api/openapi-ts executable.
 */
export function resolveHeyApiBin(projectRoot: string): { binPath: string } | null {
  const packageJsonPath = resolveInstalledPackage("@hey-api/openapi-ts/package.json", projectRoot)
  if (!packageJsonPath) {
    return null
  }

  try {
    const packageJson = JSON.parse(fs.readFileSync(packageJsonPath, "utf-8")) as { bin?: string | Record<string, string> }
    const bin = typeof packageJson.bin === "string" ? packageJson.bin : packageJson.bin?.["openapi-ts"]
    if (!bin) {
      return null
    }
    return { binPath: path.resolve(path.dirname(packageJsonPath), bin) }
  } catch {
    return null
  }
}

/**
 * Build argv for executing a local JavaScript CLI script via ``process.execPath``.
 *
 * When ``process.execPath`` points to Deno, ``run -A`` must precede the script path.
 *
 * @param execPath - Runtime executable path (``process.execPath``)
 * @param binPath - Resolved CLI entry script path
 * @param args - CLI arguments to pass to the script
 * @returns Argument array suitable for ``execFile``
 */
export function buildRuntimeExecArgs(execPath: string, binPath: string, args: string[]): string[] {
  if (/(?:^|[\\/])deno(?:\.exe)?$/i.test(execPath)) {
    return ["run", "-A", binPath, ...args]
  }
  return [binPath, ...args]
}

/**
 * Run @hey-api/openapi-ts to generate TypeScript types from OpenAPI spec.
 *
 * @param config - Type generation configuration
 * @param configPath - Path to user's openapi-ts config (or null for default)
 * @param plugins - List of plugins to use
 * @param logger - Optional logger for output
 * @returns Path to output directory
 */
export async function runHeyApiGeneration(config: TypeGenCoreConfig, configPath: string | null, plugins: string[], logger?: TypeGenLogger): Promise<string> {
  const { projectRoot, openapiPath, output, executor, generateZod } = config

  // openapi-ts clears its output directory, so we isolate it from our own artifacts
  const sdkOutput = path.join(output, "api")

  let args: string[]
  if (configPath) {
    args = ["--file", configPath]
  } else {
    // Use relative path for -i to match what user would type
    const relativeOpenapiPath = path.relative(projectRoot, path.resolve(projectRoot, openapiPath))
    args = ["-i", relativeOpenapiPath, "-o", sdkOutput]
    if (plugins.length) {
      args.push("--plugins", ...plugins)
    }
  }

  // Check for zod dependency
  if (generateZod && !resolveInstalledPackage("zod", projectRoot)) {
    logger?.warn(`zod not installed - run: ${resolveInstallHint("zod", executor)}`)
  }

  const local = resolveHeyApiBin(projectRoot)
  if (local) {
    await execFileAsync(process.execPath, buildRuntimeExecArgs(process.execPath, local.binPath, args), { cwd: projectRoot })
    return sdkOutput
  }

  const runtime = executor?.trim().toLowerCase() || detectExecutor()
  // bunx cannot make both pinned tools available in one invocation.
  if (runtime === "bun") {
    throw new MissingHeyApiError(runtime, generateZod)
  }

  const [command, ...commandArgs] = resolvePackageExecutorArgv(args, runtime, {
    packageSpec: HEY_API_PINNED_SPEC,
    additionalPackageSpecs: [TYPESCRIPT_PINNED_SPEC],
    binName: "openapi-ts",
  })
  try {
    await execFileAsync(command, commandArgs, { cwd: projectRoot })
  } catch (error) {
    if (error instanceof Error && error.message.includes("not installed")) {
      throw new MissingHeyApiError(runtime, generateZod, { cause: error })
    }
    throw error
  }

  return sdkOutput
}

/**
 * Run the complete type generation pipeline.
 *
 * This is the main entry point for type generation, handling:
 * - OpenAPI type generation via @hey-api/openapi-ts
 * - Page props type generation
 *
 * @param config - Type generation configuration
 * @param options - Runtime options (logger, etc.)
 * @returns Result with generated files and timing info
 */
export async function runTypeGeneration(config: TypeGenCoreConfig, options: RunTypeGenOptions = {}): Promise<TypeGenResult> {
  const { cache, logger } = options
  const startTime = Date.now()

  const result: TypeGenResult = {
    generated: false,
    generatedFiles: [],
    skippedFiles: [],
    durationMs: 0,
    warnings: [],
    errors: [],
  }

  try {
    const { projectRoot, openapiPath, pagePropsPath, output, generateSdk, generatePageProps } = config

    const absoluteOpenapiPath = path.resolve(projectRoot, openapiPath)
    const absolutePagePropsPath = path.resolve(projectRoot, pagePropsPath)

    // Find user config
    const configPath = findOpenApiTsConfig(projectRoot)
    const shouldGenerateSdk = configPath || generateSdk

    // Generate OpenAPI types
    if (fs.existsSync(absoluteOpenapiPath) && shouldGenerateSdk) {
      const plugins = buildHeyApiPlugins(config)
      const sdkOutput = path.join(output, "api")
      const cacheOptions = {
        generateSdk: config.generateSdk,
        generateZod: config.generateZod,
        plugins,
        outputPaths: [path.resolve(projectRoot, sdkOutput, "types.gen.ts")],
      }
      const shouldRun = cache ? await cache.shouldRunOpenApiTs(absoluteOpenapiPath, configPath, cacheOptions) : true

      if (shouldRun) {
        logger?.info("Generating TypeScript types...")
        if (configPath) {
          const relConfigPath = path.relative(projectRoot, configPath)
          logger?.info(`openapi-ts config: ${relConfigPath}`)
        }

        try {
          const outputPath = await runHeyApiGeneration(config, configPath, plugins, logger)
          await cache?.updateOpenApiTsCache(absoluteOpenapiPath, configPath, cacheOptions)
          result.generatedFiles.push(outputPath)
          result.generated = true
        } catch (error) {
          const message = error instanceof Error ? error.message : String(error)

          if (error instanceof MissingHeyApiError) {
            result.errors.push(message)
            logger?.error(message)
          } else if (message.includes("ENOENT") || (error instanceof Error && "code" in error && (error as NodeJS.ErrnoException).code === "ENOENT")) {
            result.errors.push(`File not found during type generation: ${message}`)
            logger?.error(`Type generation failed (file not found): ${message}`)
          } else {
            result.errors.push(message)
            logger?.error(`Type generation failed: ${message}`)
          }
        }
      } else {
        result.skippedFiles.push(sdkOutput)
      }
    }

    // Generate page props types
    if (generatePageProps && fs.existsSync(absolutePagePropsPath)) {
      try {
        const pagePropsOutput = path.join(output, "page-props.ts")
        const absolutePagePropsOutput = path.resolve(projectRoot, pagePropsOutput)
        const shouldRun = cache ? await cache.shouldRegeneratePageProps(absolutePagePropsPath, absolutePagePropsOutput) : true
        if (shouldRun) {
          const changed = await emitPagePropsTypes(absolutePagePropsPath, output, projectRoot)
          await cache?.updatePagePropsCache(absolutePagePropsPath)
          if (changed) {
            result.generatedFiles.push(pagePropsOutput)
            result.generated = true
          } else {
            result.skippedFiles.push(pagePropsOutput)
          }
        } else {
          result.skippedFiles.push(pagePropsOutput)
        }
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error)
        result.errors.push(`Page props generation failed: ${message}`)
        logger?.error(`Page props generation failed: ${message}`)
      }
    }

    // Generate schema helper types
    const { generateSchemas, routesPath, schemasTsPath } = config
    if (generateSchemas && routesPath) {
      const absoluteRoutesPath = path.resolve(projectRoot, routesPath)
      if (fs.existsSync(absoluteRoutesPath)) {
        try {
          const changed = await emitSchemasTypes(absoluteRoutesPath, output, schemasTsPath, projectRoot)
          const schemasOutput = schemasTsPath ?? path.join(output, "schemas.ts")
          if (changed) {
            result.generatedFiles.push(schemasOutput)
            result.generated = true
          } else {
            result.skippedFiles.push(schemasOutput)
          }
        } catch (error) {
          const message = error instanceof Error ? error.message : String(error)
          result.errors.push(`Schema types generation failed: ${message}`)
          logger?.error(`Schema types generation failed: ${message}`)
        }
      }
    }

    // Generate realtime channel types from AsyncAPI spec
    const { generateChannels = true, asyncapiPath, channelsTsPath } = config
    if (generateChannels && asyncapiPath) {
      const absoluteAsyncApiPath = path.resolve(projectRoot, asyncapiPath)
      if (fs.existsSync(absoluteAsyncApiPath)) {
        try {
          const channelsOutput = channelsTsPath ?? path.join(output, "channels.ts")
          const rawContent = fs.readFileSync(absoluteAsyncApiPath, "utf-8")
          const doc = JSON.parse(rawContent)
          if (Object.keys(doc.channels ?? {}).length === 0) {
            fs.rmSync(path.resolve(projectRoot, channelsOutput), { force: true })
            result.skippedFiles.push(channelsOutput)
          } else {
            const changed = await emitChannelsTypes(absoluteAsyncApiPath, output, channelsTsPath, projectRoot, logger, doc)
            if (changed) {
              result.generatedFiles.push(channelsOutput)
              result.generated = true
            } else {
              result.skippedFiles.push(channelsOutput)
            }
          }
        } catch (error) {
          const message = error instanceof Error ? error.message : String(error)
          result.errors.push(`Channels types generation failed: ${message}`)
          logger?.error(`Channels types generation failed: ${message}`)
        }
      }
    }

    // Generate static props types from .litestar.json
    try {
      const changed = await emitStaticPropsTypes(output, projectRoot)
      const staticPropsOutput = path.join(output, "static-props.ts")
      if (changed) {
        result.generatedFiles.push(staticPropsOutput)
        result.generated = true
      } else {
        result.skippedFiles.push(staticPropsOutput)
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      result.errors.push(`Static props generation failed: ${message}`)
      logger?.error(`Static props generation failed: ${message}`)
    }
  } finally {
    result.durationMs = Date.now() - startTime
  }

  return result
}
