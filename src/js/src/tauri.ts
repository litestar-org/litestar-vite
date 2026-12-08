import fs from "node:fs/promises"
import path from "node:path"
import type { Plugin, ResolvedConfig } from "vite"
import { buildInputOptions, hasBundlerOutputOverride, resolveUserBuildInput } from "./shared/vite-compat.js"

interface TauriTarget {
  root: string
  outDir: string
  protectedPaths: string[]
  publicDir?: string | null
  devUrl?: string | null
}

const INVALID_TAURI_TARGET_MESSAGE = "litestar-vite: invalid Tauri target. Invoke litestar assets build/serve --target tauri."

export function readTauriTarget(): TauriTarget | null {
  const value = process.env.LITESTAR_VITE_TAURI
  if (!value) return null
  let target: Partial<TauriTarget> | null
  try {
    target = JSON.parse(value) as Partial<TauriTarget> | null
  } catch (error) {
    throw new Error(INVALID_TAURI_TARGET_MESSAGE, { cause: error })
  }
  if (
    !target ||
    typeof target.root !== "string" ||
    !target.root ||
    typeof target.outDir !== "string" ||
    !target.outDir ||
    !Array.isArray(target.protectedPaths) ||
    !target.protectedPaths.every((directory) => typeof directory === "string") ||
    (target.publicDir != null && typeof target.publicDir !== "string") ||
    (target.devUrl != null && typeof target.devUrl !== "string")
  ) {
    throw new Error(INVALID_TAURI_TARGET_MESSAGE)
  }
  return target as TauriTarget
}

function contains(directory: string, child: string): boolean {
  const relative = path.relative(directory, child)
  return relative === "" || (!path.isAbsolute(relative) && relative !== ".." && !relative.startsWith(`..${path.sep}`))
}

function parseDevUrl(raw: string): URL {
  if (/[\s?#\\@]/.test(raw)) {
    throw new Error("litestar-vite: Tauri build.devUrl must be an explicit http or https origin.")
  }
  const url = new URL(raw)
  const hostname = url.hostname.toLowerCase().replace(/^\[|\]$/g, "")
  if (
    (url.protocol !== "http:" && url.protocol !== "https:") ||
    url.username ||
    url.password ||
    url.pathname !== "/" ||
    url.search ||
    url.hash ||
    !hostname ||
    hostname === "0.0.0.0" ||
    hostname === "::" ||
    /^(?:0+:)+0+$/.test(hostname)
  ) {
    throw new Error("litestar-vite: Tauri build.devUrl must be an explicit http or https origin.")
  }
  return url
}

function normalizeServerHost(host: string | boolean | undefined): string | boolean | undefined {
  return typeof host === "string" ? host.toLowerCase().replace(/^\[|\]$/g, "") : host
}

function verifyServerOrigin(origin: string | undefined, expectedOrigin: string): boolean {
  if (!origin) return true
  try {
    return new URL(origin).origin === expectedOrigin
  } catch {
    return false
  }
}

async function verifyProjectPath(root: string, candidate: string): Promise<void> {
  if (candidate === root || !contains(root, candidate)) {
    throw new Error("litestar-vite: Tauri paths must be inside the project root.")
  }
  let ancestor = candidate
  while (path.relative(root, ancestor) !== "") {
    let stat: Awaited<ReturnType<typeof fs.lstat>> | undefined
    try {
      stat = await fs.lstat(ancestor)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error
    }
    if (stat !== undefined && !stat.isDirectory()) {
      throw new Error("litestar-vite: Tauri directories may not contain symlinks.")
    }
    const parent = path.dirname(ancestor)
    if (parent === ancestor) break
    ancestor = parent
  }
}

async function claimOutputDirectory(root: string, outDir: string, marker: string, temporaryMarker: string): Promise<void> {
  await verifyProjectPath(root, outDir)
  await fs.mkdir(outDir, { recursive: true })
  const output = await fs.lstat(outDir, { bigint: true })
  if (!output.isDirectory() || output.ino === 0n) {
    throw new Error("litestar-vite: cannot verify the Tauri output directory identity.")
  }
  const identity = `litestar-vite-tauri:1:${output.dev}:${output.ino}\n`
  let previous: string | undefined
  try {
    const markerStat = await fs.lstat(marker)
    if (!markerStat.isFile() || markerStat.size > 96) {
      throw new Error("litestar-vite: invalid Tauri output ownership marker.")
    }
    previous = await fs.readFile(marker, "utf8")
    if (!/^litestar-vite-tauri:1:\d+:\d+\n$/.test(previous)) {
      throw new Error("litestar-vite: invalid Tauri output ownership marker.")
    }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error
  }
  if (previous === identity) return
  if ((await fs.readdir(outDir)).length > 0) {
    throw new Error("litestar-vite: the Tauri output directory is unowned. Choose an empty directory for this build.")
  }
  try {
    await fs.writeFile(temporaryMarker, identity, { flag: "wx" })
    await fs.rename(temporaryMarker, marker)
  } finally {
    await fs.rm(temporaryMarker, { force: true })
  }
}

async function verifyStaticFiles(directory: string, hotFileName: string): Promise<void> {
  for (const entry of await fs.readdir(directory, { withFileTypes: true })) {
    if (
      !(entry.isFile() || entry.isDirectory()) ||
      entry.name === hotFileName ||
      entry.name === "manifest.json" ||
      entry.name === "ssr-manifest.json" ||
      entry.name.startsWith(".") ||
      /\.(?:key|pem|pfx|p12)$/i.test(entry.name)
    ) {
      throw new Error(`litestar-vite: server metadata, private files and symlinks cannot be packaged for Tauri (${entry.name}).`)
    }
    if (entry.isDirectory()) await verifyStaticFiles(path.join(directory, entry.name), hotFileName)
  }
}

function verifyStaticHtml(html: string): void {
  if (/\{\{|\{%|__LITESTAR_(?:CSRF|INERTIA)/i.test(html)) {
    throw new Error("litestar-vite: the Tauri entry must be standalone HTML without Litestar or server template injection.")
  }
}

interface TauriPluginOptions {
  resourceDir: string
  webDirectories: string[]
  hotFileName: string
  isBridgeRequest: (url: string) => boolean
  fileDeny: readonly string[]
}

export function createTauriPlugin(target: TauriTarget, options: TauriPluginOptions): Plugin {
  const { resourceDir, webDirectories, hotFileName, isBridgeRequest, fileDeny } = options
  const root = path.resolve(target.root)
  const outDir = path.resolve(target.outDir)
  const publicDir = target.publicDir ? path.resolve(target.publicDir) : false
  const index = path.join(root, "index.html")
  const devUrl = target.devUrl ? parseDevUrl(target.devUrl) : undefined
  const expectedHost = devUrl?.hostname.toLowerCase().replace(/^\[|\]$/g, "")
  const expectedPort = devUrl ? Number(devUrl.port || (devUrl.protocol === "https:" ? 443 : 80)) : undefined
  let configuredWebDirectories = [...webDirectories]
  const outputMarker = path.join(path.dirname(outDir), `.${path.basename(outDir)}.litestar-vite-tauri`)
  const lockDir = `${outputMarker}.lock`
  const leasedEnvironments = new WeakSet<object>()
  const writtenEnvironments = new WeakSet<object>()

  function verifyBuild(config: Pick<ResolvedConfig, "base" | "build" | "publicDir">): void {
    const { build } = config
    if (
      config.base !== "./" ||
      config.publicDir !== (publicDir || "") ||
      path.resolve(root, build.outDir) !== outDir ||
      hasBundlerOutputOverride(build) ||
      build.ssr ||
      build.lib ||
      build.watch ||
      !build.write ||
      build.manifest ||
      build.ssrManifest ||
      build.emptyOutDir !== true ||
      (publicDir && !build.copyPublicDir) ||
      resolveUserBuildInput(build) !== index
    ) {
      throw new Error("litestar-vite: Tauri builds require the dedicated output directory and standalone HTML entry.")
    }
  }

  async function releaseOutput(environment: object): Promise<void> {
    if (!leasedEnvironments.delete(environment)) return
    try {
      await fs.rmdir(lockDir)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error
    }
  }

  return {
    name: "litestar:tauri",
    enforce: "post",
    config(user, { command }) {
      if ((command === "serve") !== (devUrl !== undefined)) {
        throw new Error("litestar-vite: Tauri command does not match the selected build or development target.")
      }
      configuredWebDirectories = [...webDirectories]
      if (typeof user.build?.outDir === "string" && user.build.outDir) configuredWebDirectories.push(user.build.outDir)
      if (typeof user.publicDir === "string" && user.publicDir) configuredWebDirectories.push(user.publicDir)
      return {
        base: command === "build" ? "./" : "/",
        publicDir,
        appType: "spa",
        define: { "import.meta.env.LITESTAR_TARGET": JSON.stringify("tauri") },
        resolve: {
          alias: Array.isArray(user.resolve?.alias)
            ? [...user.resolve.alias, { find: "@", replacement: path.resolve(root, resourceDir) }]
            : { "@": path.resolve(root, resourceDir), ...user.resolve?.alias },
        },
        build: {
          outDir,
          copyPublicDir: Boolean(publicDir),
          emptyOutDir: true,
          manifest: false,
          ssrManifest: false,
          ...buildInputOptions(index),
        },
        server: {
          fs: { deny: [...new Set([...fileDeny, ...(user.server?.fs?.deny ?? []), "**/.litestar.json", `**/${hotFileName}`])] },
          ...(devUrl
            ? {
                host: user.server?.host ?? expectedHost,
                port: user.server?.port ?? expectedPort,
                strictPort: user.server?.strictPort ?? true,
              }
            : {}),
        },
      }
    },
    async configResolved(config) {
      if ((await fs.realpath(config.root)) !== root) {
        throw new Error("litestar-vite: the Tauri Vite root must match the Litestar project root.")
      }
      const protectedPaths = await Promise.all(
        [...target.protectedPaths, ...configuredWebDirectories.map((directory) => path.resolve(root, directory))].map(async (directory) => {
          try {
            return await fs.realpath(directory)
          } catch (error) {
            if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error
            return directory
          }
        }),
      )
      for (const directory of publicDir ? [outDir, publicDir] : [outDir]) {
        await verifyProjectPath(root, directory)
        if (protectedPaths.some((protectedPath) => contains(protectedPath, directory) || contains(directory, protectedPath))) {
          throw new Error("litestar-vite: Tauri directories must be separate from sources and the web output.")
        }
      }
      const indexFile = await fs.lstat(index).catch(() => null)
      if (!indexFile?.isFile()) {
        throw new Error("litestar-vite: the Tauri target requires an index.html file in the project root.")
      }
      verifyStaticHtml(await fs.readFile(index, "utf8"))
      if (publicDir) {
        if (contains(outDir, publicDir) || contains(publicDir, outDir)) {
          throw new Error("litestar-vite: the Tauri public and output directories must be separate.")
        }
        await verifyStaticFiles(publicDir, hotFileName)
      }
      if (config.publicDir !== (publicDir || "") || config.build.ssr || config.build.lib) {
        throw new Error("litestar-vite: the Tauri target requires a standalone SPA and its configured public directory.")
      }
      if (devUrl) {
        const protocol = config.server.https ? "https:" : "http:"
        if (
          config.server.port !== expectedPort ||
          normalizeServerHost(config.server.host) !== expectedHost ||
          protocol !== devUrl.protocol ||
          !verifyServerOrigin(config.server.origin, devUrl.origin) ||
          !config.server.strictPort
        ) {
          throw new Error("litestar-vite: resolved Vite scheme, host and strict port must match Tauri build.devUrl.")
        }
      } else {
        if (Object.keys(config.environments).some((name) => name !== "client" && name !== "ssr")) {
          throw new Error("litestar-vite: Tauri builds do not support extra Vite build environments.")
        }
        verifyBuild(config)
        verifyBuild({ ...config, build: { ...config.build, ...config.environments.client?.build } })
      }
    },
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        if (!isBridgeRequest(request.originalUrl ?? request.url ?? "/")) return next()
        response.statusCode = 404
        response.setHeader("Content-Type", "text/plain")
        response.end("Not Found")
      })
    },
    async buildStart() {
      if (devUrl) return
      const environment = this.environment
      if (environment.name !== "client" || environment.config.consumer !== "client") {
        throw new Error("litestar-vite: the Tauri target may build only the Vite client environment.")
      }
      verifyBuild(environment.config)
      await verifyProjectPath(root, outDir)
      await fs.mkdir(path.dirname(outDir), { recursive: true })
      try {
        await fs.mkdir(lockDir)
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error
        throw new Error("litestar-vite: already building this Tauri output directory.", { cause: error })
      }
      leasedEnvironments.add(environment)
      try {
        await claimOutputDirectory(root, outDir, outputMarker, path.join(lockDir, "owner"))
      } catch (error) {
        await releaseOutput(environment)
        throw error
      }
    },
    async buildEnd(error) {
      if (error) await releaseOutput(this.environment)
    },
    writeBundle() {
      writtenEnvironments.add(this.environment)
    },
    closeBundle: {
      order: "post",
      sequential: true,
      async handler() {
        const environment = this.environment
        try {
          if (writtenEnvironments.delete(environment)) {
            const html = await fs.readFile(path.join(outDir, "index.html"), "utf8")
            verifyStaticHtml(html)
            await verifyStaticFiles(outDir, hotFileName)
          }
        } finally {
          await releaseOutput(environment)
        }
      },
    },
  }
}
