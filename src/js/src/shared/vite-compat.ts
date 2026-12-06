import { version } from "vite"

const [viteMajorRaw, viteMinorRaw] = version.split(".")

/** Parsed major version of the running Vite instance. */
export const viteMajor = Number(viteMajorRaw)
/** Parsed minor version of the running Vite instance. */
export const viteMinor = Number(viteMinorRaw)

/**
 * Whether the running Vite version is 7+ (minimum supported baseline).
 */
export const isVite7Plus: boolean = viteMajor >= 7

/**
 * Throws a descriptive error if the Vite major version is below 7.
 */
export function assertVite7Plus(major: number = viteMajor): void {
  if (major < 7) {
    throw new Error(`litestar-vite-plugin requires Vite >= 7.0.0, but running Vite is ${major}.x. Please upgrade Vite.`)
  }
}

/**
 * Whether the running Vite version is 8+, which uses Rolldown and exposes
 * `build.rolldownOptions` in place of Vite 7's `build.rollupOptions`.
 */
export const isVite8Plus: boolean = viteMajor >= 8

/**
 * Returns the bundler options key for the running Vite version:
 * `rolldownOptions` on Vite 8+, `rollupOptions` on Vite 7.
 */
export function bundlerOptionKey(): "rolldownOptions" | "rollupOptions" {
  return isVite8Plus ? "rolldownOptions" : "rollupOptions"
}

/**
 * Whether the running Vite version is 8.1+, which moved the HMR network options
 * (`host`/`protocol`/`port`/`clientPort`/`path`/`timeout`) from `server.hmr.*`
 * to `server.ws.*`. On 8.1+ `server.hmr` only carries the enable/disable toggle.
 */
export const isVite81Plus: boolean = viteMajor > 8 || (viteMajor === 8 && viteMinor >= 1)

/**
 * Returns a `build` config fragment with the input placed under the bundler key
 * for the running Vite version (`rolldownOptions` on 8+, `rollupOptions` on 7).
 */
export function buildInputOptions(input: string | string[] | undefined): Record<string, unknown> {
  if (input === undefined) return {}
  const key = isVite8Plus ? "rolldownOptions" : "rollupOptions"
  return { [key]: { input } }
}

/**
 * Reads the user-provided build input, preferring the version-appropriate key
 * and falling back to the other so configs migrated across a Vite major still work.
 */
export function resolveUserBuildInput(userBuild: Record<string, any> | undefined): string | string[] | undefined {
  if (!userBuild) return undefined
  return isVite8Plus ? (userBuild.rolldownOptions?.input ?? userBuild.rollupOptions?.input) : (userBuild.rollupOptions?.input ?? userBuild.rolldownOptions?.input)
}

interface BundlerOutputPath {
  dir?: string
  file?: string
}

type BuildWithBundlerOutput = Partial<Record<ReturnType<typeof bundlerOptionKey>, { output?: BundlerOutputPath | BundlerOutputPath[] }>>

/** Check whether the active bundler config can redirect Vite's output. */
export function hasBundlerOutputOverride(build: BuildWithBundlerOutput): boolean {
  const outputs = [build.rolldownOptions?.output, build.rollupOptions?.output].flatMap((output) => (Array.isArray(output) ? output : [output]))
  return outputs.some((entry) => Boolean(entry?.dir || entry?.file))
}

/**
 * Returns a `build` config fragment with arbitrary options placed under the
 * bundler key for the running Vite version.
 */
export function buildBundlerOptions(options: Record<string, unknown>): Record<string, unknown> {
  const key = isVite8Plus ? "rolldownOptions" : "rollupOptions"
  return { [key]: options }
}

/**
 * Wraps HMR network options under the correct server key for the running Vite
 * version: `server.ws` on 8.1+, `server.hmr` on 8.0 / 7. Lets the plugin and
 * integrations emit one shape that is deprecation-free on every supported Vite.
 */
export function hmrServerConfig(network: Record<string, unknown>): Record<string, unknown> {
  return isVite81Plus ? { ws: network } : { hmr: network }
}

/** Merge HMR network options without allowing undefined proxy values to erase defaults. */
export function mergeDefinedHmrOptions(...sources: Array<object | undefined>): Record<string, unknown> {
  const merged: Record<string, unknown> = {}
  for (const source of sources) {
    for (const [key, value] of Object.entries(source ?? {})) {
      if (value !== undefined) merged[key] = value
    }
  }
  return merged
}
