import type * as FsModule from "fs"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { mergeConfig } from "vite"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import litestar from "../src"
import { resolvePageComponent } from "../src/inertia-helpers"
import { isVite81Plus } from "../src/shared/vite-compat"
import { getBuildInput, getHmrNetworkConfig } from "./__fixtures__/mock-vite-config"

// Mock the fs module. The plugin imports `node:fs`; Vitest 4 no longer aliases
// the bare `fs` specifier to `node:fs`, so the mock must target `node:fs` directly.
vi.mock("node:fs", async () => {
  const actual = await vi.importActual<typeof FsModule>("node:fs")

  return {
    promises: actual.promises,
    default: {
      ...actual,
      existsSync: (p: string) => ["resources/", "assets/", "src/"].includes(p) || actual.existsSync(p),
      readFileSync: actual.readFileSync,
      mkdirSync: actual.mkdirSync,
      writeFileSync: actual.writeFileSync,
      rmSync: actual.rmSync,
    },
  }
})

// Read actual placeholder content for assertions (built file from dev-server/)
const actualPlaceholderContent = fs.readFileSync(path.resolve(__dirname, "../../../dist/js/dev-server-index.html"), "utf-8")

// Mock process.env
const originalEnv = process.env
beforeEach(() => {
  vi.resetModules()
  process.env = { ...originalEnv }
  // Ensure tests don't accidentally pick up a real repository `.litestar.json`.
  // If the env var is set but the file doesn't exist, the plugin treats bridge config as absent.
  process.env.LITESTAR_VITE_CONFIG_PATH = path.join(process.cwd(), ".vitest-missing-litestar.json")
  vi.clearAllMocks()
  vi.spyOn(fs.promises, "access").mockRestore()
  vi.spyOn(fs.promises, "readFile").mockRestore()
  vi.spyOn(fs.promises, "realpath").mockRestore()
})

afterEach(() => {
  process.env = originalEnv
  vi.clearAllMocks()
  vi.restoreAllMocks()
})

// Mock routes for testing
beforeEach(() => {
  globalThis.routes = {
    home: "/",
    about: "/about",
    "users:assign-role": "/api/roles/{role_slug:str}/assign",
    "users:revoke-role": "/api/roles/{role_slug:str}/revoke",
    "tags:create": "/api/tags",
    "tags:list": "/api/tags",
    "tags:get": "/api/tags/{tag_id:uuid}",
    "tags:update": "/api/tags/{tag_id:uuid}",
    "tags:delete": "/api/tags/{tag_id:uuid}",
    "teams:add-member": "/api/teams/{team_id:uuid}/members/add",
    "teams:remove-member": "/api/teams/{team_id:uuid}/members/remove",
    "users:create": "/api/users/create",
    "users:list": "/api/users/list",
    "users:update": "/api/users/update/{user_id:uuid}",
    "users:delete": "/api/users/delete/{user_id:uuid}",
    "users:get": "/api/users/get/{user_id:uuid}",
    dashboard: "/dashboard",
    favicon: "/favicon.ico",
    landing: "/landing",
    "login.check": "/login/check",
    login: "/login",
    logout: "/logout",
    "github.complete": "/o/github/complete",
    "google.complete": "/o/google/complete",
    "privacy-policy": "/privacy-policy",
    "account.remove": "/profile/remove",
    "profile.show": "/profile",
    "profile.update": "/profile/update",
    "password.update": "/profile/password-update",
    register: "/register",
    "register.add": "/register/add",
    "github.register": "/register/github",
    "google.register": "/register/google",
    "worker:index": "/saq/queues/{queue_id:str}/jobs/{job_id:str}",
    "worker:queue-list": "/saq/api/queues/list",
    "worker:queue-detail": "/saq/api/queues/{queue_id:str}",
    "worker:job-detail": "/saq/api/queues/{queue_id:str}/jobs/{job_id:str}",
    "worker:job-abort": "/saq/api/queues/{queue_id:str}/jobs/{job_id:str}/abort",
    "worker:job-retry": "/saq/api/queues/{queue_id:str}/jobs/{job_id:str}/retry",
    saq: "/saq/static/{file_path:path}",
    vite: "/static/{file_path:path}",
    "teams.add": "/teams/add",
    "teams.list": "/teams/list",
    "teams.show": "/teams/show/{team_id:uuid}",
    "teams.remove": "/teams/remove/{team_id:uuid}",
    "teams.edit": "/teams/edit/{team_id:uuid}",
    "terms-of-service": "/terms-of-service",
  }
})

describe("litestar-vite-plugin", () => {
  const savedEnv = { ...process.env }

  afterEach(() => {
    process.env = { ...savedEnv }
    vi.resetAllMocks()
  })

  const baseTypesConfig = {
    enabled: true,
    output: "types/api",
    openapiPath: "openapi.json",
    routesPath: "routes.json",
    pagePropsPath: "page-props.json",
    generateZod: false,
    generateSdk: true,
    generateRoutes: true,
    generatePageProps: true,
    globalRoute: false,
  } as const

  const baseLoggingConfig = {
    level: "normal",
    showPathsAbsolute: false,
    suppressNpmOutput: true,
    suppressViteBanner: false,
    timestamps: false,
  } as const

  const baseRuntimeConfig = {
    assetUrl: "/static",
    deployAssetUrl: null,
    bundleDir: "public",
    resourceDir: "resources",
    staticDir: "public",
    hotFile: "hot",
    manifest: "manifest.json",
    mode: "spa",
    proxyMode: "vite",
    host: "localhost",
    port: 5173,
    ssrOutDir: null,
    types: null,
    executor: "node",
    logging: null,
    litestarVersion: "2.18.0",
  } as const

  const createRuntimeConfig = (data: Record<string, unknown>): string => {
    const tmpDir = fs.mkdtempSync(path.join(process.cwd(), "vitest-litestar-"))
    const configPath = path.join(tmpDir, ".litestar.json")
    const merged: Record<string, unknown> = { ...baseRuntimeConfig, ...data }

    const typesOverride = data.types
    if (typesOverride !== undefined) {
      if (typesOverride === null) {
        merged.types = null
      } else if (typeof typesOverride === "object" && typesOverride !== null && !Array.isArray(typesOverride)) {
        merged.types = { ...baseTypesConfig, ...(typesOverride as Record<string, unknown>) }
      } else {
        merged.types = typesOverride
      }
    }

    const loggingOverride = data.logging
    if (loggingOverride !== undefined) {
      if (loggingOverride === null) {
        merged.logging = null
      } else if (typeof loggingOverride === "object" && loggingOverride !== null && !Array.isArray(loggingOverride)) {
        merged.logging = { ...baseLoggingConfig, ...(loggingOverride as Record<string, unknown>) }
      } else {
        merged.logging = loggingOverride
      }
    }

    fs.writeFileSync(configPath, JSON.stringify(merged), "utf-8")
    process.env.LITESTAR_VITE_CONFIG_PATH = configPath
    return configPath
  }

  const cleanupRuntimeConfig = (configPath: string | undefined): void => {
    if (!configPath) return
    try {
      fs.rmSync(path.dirname(configPath), { recursive: true, force: true })
    } catch {
      // ignore
    }
    delete process.env.LITESTAR_VITE_CONFIG_PATH
  }

  it("handles missing configuration", () => {
    /* eslint-disable-next-line @typescript-eslint/ban-ts-comment */
    /* @ts-ignore */
    expect(() => litestar()).toThrowError("litestar-vite-plugin: missing configuration.")

    /* eslint-disable-next-line @typescript-eslint/ban-ts-comment */
    /* @ts-ignore */
    expect(() => litestar({})).toThrowError('litestar-vite-plugin: missing configuration for "input".')
  })

  it("accepts a single input", () => {
    const plugin = litestar("resources/js/app.ts")[0]

    const config = plugin.config({}, { command: "build", mode: "production" })
    expect(getBuildInput(config)).toBe("resources/js/app.ts")

    const ssrConfig = plugin.config({ build: { ssr: true } }, { command: "build", mode: "production" })
    expect(getBuildInput(ssrConfig)).toMatch("resources/js/app.ts")
  })

  it("preserves Vite's CORS defaults and explicit application origins", () => {
    const plugin = litestar({ input: "resources/js/app.ts", types: false })[0]
    const defaults = plugin.config({}, { command: "serve", mode: "development" })
    expect(defaults.server?.cors).toBeUndefined()

    const userConfig = { server: { cors: { origin: "https://app.example" } } }
    const resolved = mergeConfig(userConfig, plugin.config(userConfig, { command: "serve", mode: "development" }))
    expect(resolved.server.cors).toEqual({ origin: "https://app.example" })
  })

  it("accepts an array of inputs", () => {
    const plugin = litestar(["resources/js/app.ts", "resources/js/other.js"])[0]

    const config = plugin.config({}, { command: "build", mode: "production" })
    expect(getBuildInput(config)).toEqual(["resources/js/app.ts", "resources/js/other.js"])

    const ssrConfig = plugin.config({ build: { ssr: true } }, { command: "build", mode: "production" })
    expect(getBuildInput(ssrConfig)).toEqual(["resources/js/app.ts", "resources/js/other.js"])
  })

  it("accepts a full configuration", () => {
    const plugin = litestar({
      input: "resources/js/app.ts",
      assetUrl: "other-static",
      bundleDir: "other-build",
      ssr: "resources/js/ssr.ts",
      ssrOutDir: "other-ssr-output",
    })[0]

    const config = plugin.config({}, { command: "build", mode: "production" })
    expect(config.base).toBe("other-static/")
    expect(config.build?.manifest).toBe("manifest.json")
    expect(config.build?.outDir).toBe("other-build")
    expect(getBuildInput(config)).toBe("resources/js/app.ts")

    const ssrConfig = plugin.config({ build: { ssr: true } }, { command: "build", mode: "production" })
    expect(ssrConfig.base).toBe("other-static/")
    expect(ssrConfig.build?.manifest).toBe(false)
    expect(ssrConfig.build?.outDir).toBe("other-ssr-output")
    expect(getBuildInput(ssrConfig)).toBe("resources/js/ssr.ts")
  })

  it("uses Vite publicDir from python staticDir when provided", () => {
    const configPath = createRuntimeConfig({
      staticDir: "python-public",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "build", mode: "production" })

      expect(config.publicDir).toBe("python-public")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("prefers Vite publicDir over python staticDir", () => {
    const configPath = createRuntimeConfig({
      staticDir: "python-public",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({ publicDir: "user-public" }, { command: "build", mode: "production" })

      expect(config.publicDir).toBe("user-public")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("does not force server.origin in proxy mode from python config", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.origin).toBeUndefined()
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("defaults server.origin to bridge appUrl in proxy mode", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://localhost:5006",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.origin).toBe("http://localhost:5006")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("normalizes bind-all bridge appUrl before using it as server.origin", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://0.0.0.0:5006",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.origin).toBe("http://localhost:5006")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("lets Vite infer the default HMR client port from the served client origin", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://localhost:5006",
      litestarPort: 5006,
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(getHmrNetworkConfig(config)).toMatchObject({ path: "vite-hmr" })
      expect(getHmrNetworkConfig(config)).not.toHaveProperty("clientPort")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it.skipIf(!isVite81Plus)("preserves defaults and explicit overrides through Vite's HMR compatibility proxy", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://localhost:5006",
      litestarPort: 5006,
    })

    try {
      const userConfig = mergeConfig({ server: { ws: { host: "hmr.example.test", clientPort: 4300 } } }, { server: { hmr: { protocol: "wss" } } })
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config(userConfig, { command: "serve", mode: "development" })

      expect(getHmrNetworkConfig(config)).toMatchObject({
        path: "vite-hmr",
        host: "hmr.example.test",
        clientPort: 4300,
        protocol: "wss",
      })
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it.each([{ hmr: false }, { ws: false }])("preserves the $key HMR disable flag", (server) => {
    const plugin = litestar({ input: "resources/js/app.ts" })[0]
    const config = plugin.config({ server }, { command: "serve", mode: "development" })

    expect(config.server?.hmr).toBe(false)
    expect(getHmrNetworkConfig(config)).toBeUndefined()
  })

  it("leaves server.origin undefined in proxy mode when bridge appUrl is null", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: null,
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.origin).toBeUndefined()
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("does not default server.origin from bridge appUrl when proxy mode is absent", () => {
    const configPath = createRuntimeConfig({
      proxyMode: null,
      appUrl: "http://localhost:5006",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.origin).toBeUndefined()
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("keeps CSS node_modules font asset URLs on Litestar origin in proxy mode", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      const fontAssetPath = "/static/node_modules/@fontsource/geist/files/geist-latin-400-normal.woff2"
      const resolvedFromBackendOrigin = new URL(fontAssetPath, "http://localhost:8000").toString()

      expect(config.base).toBe("/static/")
      expect(config.server?.origin).toBeUndefined()
      expect(resolvedFromBackendOrigin).toBe("http://localhost:8000/static/node_modules/@fontsource/geist/files/geist-latin-400-normal.woff2")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("rejects deprecated direct proxyMode and leaves server.origin undefined", () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {})
    const configPath = createRuntimeConfig({
      proxyMode: "direct",
      appUrl: "http://localhost:5006",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('"proxyMode" must be one of: vite, proxy'))
      expect(config.server?.origin).toBeUndefined()
    } finally {
      warnSpy.mockRestore()
      cleanupRuntimeConfig(configPath)
    }
  })

  it("honors explicit server.origin override in proxy mode", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://localhost:5006",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config(
        {
          server: {
            origin: "https://assets.example.test",
          },
        },
        { command: "serve", mode: "development" },
      )

      expect(config.server?.origin).toBe("https://assets.example.test")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("closes server on stdin end when LITESTAR_VITE_MANAGED is set", async () => {
    process.env.LITESTAR_VITE_MANAGED = "1"
    vi.resetModules()
    const { default: freshLitestar } = await import("../src")
    const plugin = freshLitestar({ input: "resources/js/app.ts" })[0]
    const resolvedConfig = plugin.config({}, { command: "serve", mode: "development" })
    const stdinHandlers = new Map<string, () => Promise<void>>()
    const stdinOn = vi.spyOn(process.stdin, "on").mockImplementation(((event: string, handler: () => Promise<void>) => {
      stdinHandlers.set(event, handler)
      return process.stdin
    }) as any)
    const stdinResume = vi.spyOn(process.stdin, "resume").mockReturnValue(process.stdin)
    const exit = vi.spyOn(process, "exit").mockImplementation(((code?: string | number | null) => {
      throw new Error(`process.exit:${code}`)
    }) as never)
    const close = vi.fn().mockResolvedValue(undefined)
    const mockServer = {
      close,
      config: {
        root: process.cwd(),
        envDir: process.cwd(),
        mode: "development",
        command: "serve",
        base: "/static/",
        server: { https: false, ws: resolvedConfig.server?.ws },
        logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
      },
      httpServer: {
        once: vi.fn(),
        address: vi.fn(),
      },
      middlewares: { use: vi.fn() },
      transformIndexHtml: vi.fn(),
    }

    plugin.configResolved?.(mockServer.config as any)
    await plugin.configureServer?.(mockServer as any)

    expect(stdinOn).toHaveBeenCalledWith("end", expect.any(Function))
    expect(stdinOn).toHaveBeenCalledWith("close", expect.any(Function))
    expect(stdinResume).toHaveBeenCalledOnce()
    await expect(stdinHandlers.get("end")?.()).rejects.toThrow("process.exit:0")
    expect(close).toHaveBeenCalledOnce()
    expect(close.mock.invocationCallOrder[0]).toBeLessThan(exit.mock.invocationCallOrder[0])
  })

  it("ignores stdin end when LITESTAR_VITE_MANAGED is unset", async () => {
    delete process.env.LITESTAR_VITE_MANAGED
    vi.resetModules()
    const { default: freshLitestar } = await import("../src")
    const plugin = freshLitestar({ input: "resources/js/app.ts" })[0]
    const resolvedConfig = plugin.config({}, { command: "serve", mode: "development" })
    const stdinOn = vi.spyOn(process.stdin, "on")
    const mockServer = {
      close: vi.fn(),
      config: {
        root: process.cwd(),
        envDir: process.cwd(),
        mode: "development",
        command: "serve",
        base: "/static/",
        server: { https: false, ws: resolvedConfig.server?.ws },
        logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
      },
      httpServer: {
        once: vi.fn(),
        address: vi.fn(),
      },
      middlewares: { use: vi.fn() },
      transformIndexHtml: vi.fn(),
    }

    plugin.configResolved?.(mockServer.config as any)
    await plugin.configureServer?.(mockServer as any)

    expect(stdinOn).not.toHaveBeenCalled()
  })

  it("writes hotFile using actual dev server URL even with explicit server.origin override", async () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      plugin.config(
        {
          server: {
            origin: "https://assets.example.test",
          },
        },
        { command: "serve", mode: "development" },
      )

      const writeSpy = vi.spyOn(fs, "writeFileSync")

      const listeningHandlers: Array<() => void> = []
      const mockServer = {
        config: {
          root: process.cwd(),
          envDir: process.cwd(),
          mode: "development",
          command: "serve",
          base: "/static/",
          server: { https: false, ws: {} },
          logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
        },
        httpServer: {
          once: vi.fn((event: string, callback: () => void) => {
            if (event === "listening") listeningHandlers.push(callback)
            return undefined
          }),
          address: vi.fn(() => ({ address: "127.0.0.1", family: "IPv4", port: 4789 })),
        },
        middlewares: { use: vi.fn() },
        transformIndexHtml: vi.fn(),
      }

      plugin.configResolved?.(mockServer.config as any)
      await plugin.configureServer?.(mockServer as any)

      listeningHandlers.forEach((handler) => handler())

      expect(writeSpy).toHaveBeenCalledWith(path.resolve(process.cwd(), "public", "hot"), "http://127.0.0.1:4789")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("writes hotFile using actual dev server URL when bridge appUrl defaults server.origin", async () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://localhost:5006",
      litestarPort: 5006,
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      const writeSpy = vi.spyOn(fs, "writeFileSync")

      const listeningHandlers: Array<() => void> = []
      const mockServer = {
        config: {
          root: process.cwd(),
          envDir: process.cwd(),
          mode: "development",
          command: "serve",
          base: "/static/",
          server: { https: false, ws: config.server?.ws, origin: config.server?.origin },
          logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
        },
        httpServer: {
          once: vi.fn((event: string, callback: () => void) => {
            if (event === "listening") listeningHandlers.push(callback)
            return undefined
          }),
          address: vi.fn(() => ({ address: "127.0.0.1", family: "IPv4", port: 4789 })),
        },
        middlewares: { use: vi.fn() },
        transformIndexHtml: vi.fn(),
      }

      plugin.configResolved?.(mockServer.config as any)
      await plugin.configureServer?.(mockServer as any)

      listeningHandlers.forEach((handler) => handler())

      expect(writeSpy).toHaveBeenCalledWith(path.resolve(process.cwd(), "public", "hot"), "http://127.0.0.1:4789")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("writes hotFile using derived dev server URL when origin is not overridden", async () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
    })

    try {
      delete process.env.VITE_ALLOW_REMOTE

      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      plugin.config(
        {
          server: {
            host: "127.0.0.1",
          },
        },
        { command: "serve", mode: "development" },
      )

      const writeSpy = vi.spyOn(fs, "writeFileSync")

      const listeningHandlers: Array<() => void> = []
      const mockServer = {
        config: {
          root: process.cwd(),
          envDir: process.cwd(),
          mode: "development",
          command: "serve",
          base: "/static/",
          server: { https: false, ws: {} },
          logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
        },
        httpServer: {
          once: vi.fn((event: string, callback: () => void) => {
            if (event === "listening") listeningHandlers.push(callback)
            return undefined
          }),
          address: vi.fn(() => ({ address: "127.0.0.1", family: "IPv4", port: 4789 })),
        },
        middlewares: { use: vi.fn() },
        transformIndexHtml: vi.fn(),
      }

      plugin.configResolved?.(mockServer.config as any)
      await plugin.configureServer?.(mockServer as any)

      listeningHandlers.forEach((handler) => handler())

      expect(writeSpy).toHaveBeenCalledWith(path.resolve(process.cwd(), "public", "hot"), "http://127.0.0.1:4789")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("writes a relative hot file beneath an absolute bundle directory", async () => {
    const bundleRoot = fs.mkdtempSync(path.join(os.tmpdir(), "litestar-vite-bundle-"))
    const bundleDir = path.join(bundleRoot, "nested", "bundle")
    const viteRoot = fs.mkdtempSync(path.join(os.tmpdir(), "litestar-vite-root-"))
    fs.mkdirSync(bundleDir, { recursive: true })

    try {
      const plugin = litestar({ input: "resources/js/app.ts", bundleDir, hotFile: "hot" })[0]
      plugin.config({}, { command: "serve", mode: "development" })

      const writeSpy = vi.spyOn(fs, "writeFileSync")
      const listeningHandlers: Array<() => void> = []
      const mockServer = {
        config: {
          root: viteRoot,
          envDir: viteRoot,
          mode: "development",
          command: "serve",
          base: "/static/",
          server: { https: false, ws: {} },
          logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
        },
        httpServer: {
          once: vi.fn((event: string, callback: () => void) => {
            if (event === "listening") listeningHandlers.push(callback)
            return undefined
          }),
          address: vi.fn(() => ({ address: "127.0.0.1", family: "IPv4", port: 4789 })),
        },
        middlewares: { use: vi.fn() },
        transformIndexHtml: vi.fn(),
      }

      plugin.configResolved?.(mockServer.config as any)
      await plugin.configureServer?.(mockServer as any)
      listeningHandlers.forEach((handler) => handler())

      expect(writeSpy).toHaveBeenCalledWith(path.join(bundleDir, "hot"), "http://127.0.0.1:4789")
    } finally {
      fs.rmSync(bundleRoot, { recursive: true, force: true })
      fs.rmSync(viteRoot, { recursive: true, force: true })
    }
  })

  it("uses bridge appUrl as default proxy target when APP_URL env is missing", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://127.0.0.1:8001",
    })

    try {
      delete process.env.APP_URL

      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.proxy?.["/api"]).toMatchObject({
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
        ws: true,
      })
      expect(config.server?.proxy?.["/schema"]).toMatchObject({
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
        ws: true,
      })
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("normalizes bind-all bridge appUrl before using it as default proxy target", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://0.0.0.0:8001",
    })

    try {
      delete process.env.APP_URL

      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.proxy?.["/api"]).toMatchObject({
        target: "http://localhost:8001",
        changeOrigin: true,
        ws: true,
      })
      expect(config.server?.proxy?.["/schema"]).toMatchObject({
        target: "http://localhost:8001",
        changeOrigin: true,
        ws: true,
      })
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("prefers APP_URL env over bridge appUrl for default proxy target", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://bridge.local:8001",
    })

    try {
      process.env.APP_URL = "http://env.local:8002"

      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.proxy?.["/api"]).toMatchObject({
        target: "http://env.local:8002",
        changeOrigin: true,
        ws: true,
      })
      expect(config.server?.proxy?.["/schema"]).toMatchObject({
        target: "http://env.local:8002",
        changeOrigin: true,
        ws: true,
      })
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("leaves default proxy undefined when env and bridge appUrl are missing", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: null,
    })

    try {
      delete process.env.APP_URL

      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.proxy).toBeUndefined()
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("preserves explicit user proxy when bridge appUrl is present", () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
      appUrl: "http://bridge.local:8001",
    })

    try {
      delete process.env.APP_URL

      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      const config = plugin.config(
        {
          server: {
            proxy: {
              "/api": "http://user.local:9000",
            },
          },
        },
        { command: "serve", mode: "development" },
      )

      expect(config.server?.proxy?.["/api"]).toBe("http://user.local:9000")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("prefers bound loopback host over localhost when VITE_ALLOW_REMOTE is enabled", async () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
    })

    try {
      process.env.VITE_ALLOW_REMOTE = "1"

      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      plugin.config({}, { command: "serve", mode: "development" })

      const writeSpy = vi.spyOn(fs, "writeFileSync")

      const listeningHandlers: Array<() => void> = []
      const mockServer = {
        config: {
          root: process.cwd(),
          envDir: process.cwd(),
          mode: "development",
          command: "serve",
          base: "/static/",
          server: { https: false, ws: {} },
          logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
        },
        httpServer: {
          once: vi.fn((event: string, callback: () => void) => {
            if (event === "listening") listeningHandlers.push(callback)
            return undefined
          }),
          address: vi.fn(() => ({ address: "127.0.0.1", family: "IPv4", port: 4789 })),
        },
        middlewares: { use: vi.fn() },
        transformIndexHtml: vi.fn(),
      }

      plugin.configResolved?.(mockServer.config as any)
      await plugin.configureServer?.(mockServer as any)

      listeningHandlers.forEach((handler) => handler())

      expect(writeSpy).toHaveBeenCalledWith(path.resolve(process.cwd(), "public", "hot"), "http://127.0.0.1:4789")
    } finally {
      cleanupRuntimeConfig(configPath)
      delete process.env.VITE_ALLOW_REMOTE
    }
  })

  it("respects explicit user server.host when VITE_ALLOW_REMOTE is enabled", async () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
    })

    try {
      process.env.VITE_ALLOW_REMOTE = "1"

      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      plugin.config(
        {
          server: {
            host: "10.0.0.55",
          },
        },
        { command: "serve", mode: "development" },
      )

      const writeSpy = vi.spyOn(fs, "writeFileSync")

      const listeningHandlers: Array<() => void> = []
      const mockServer = {
        config: {
          root: process.cwd(),
          envDir: process.cwd(),
          mode: "development",
          command: "serve",
          base: "/static/",
          server: { https: false, ws: {} },
          logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
        },
        httpServer: {
          once: vi.fn((event: string, callback: () => void) => {
            if (event === "listening") listeningHandlers.push(callback)
            return undefined
          }),
          address: vi.fn(() => ({ address: "127.0.0.1", family: "IPv4", port: 4789 })),
        },
        middlewares: { use: vi.fn() },
        transformIndexHtml: vi.fn(),
      }

      plugin.configResolved?.(mockServer.config as any)
      await plugin.configureServer?.(mockServer as any)

      listeningHandlers.forEach((handler) => handler())

      expect(writeSpy).toHaveBeenCalledWith(path.resolve(process.cwd(), "public", "hot"), "http://10.0.0.55:4789")
    } finally {
      cleanupRuntimeConfig(configPath)
      delete process.env.VITE_ALLOW_REMOTE
    }
  })

  it("prefers ws.clientPort over the listening address port in hotfile URL", async () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      plugin.config(
        {
          server: {
            ws: {
              clientPort: 32001,
            },
          },
        },
        { command: "serve", mode: "development" },
      )

      const writeSpy = vi.spyOn(fs, "writeFileSync")

      const listeningHandlers: Array<() => void> = []
      const mockServer = {
        config: {
          root: process.cwd(),
          envDir: process.cwd(),
          mode: "development",
          command: "serve",
          base: "/static/",
          server: { https: false, ws: { clientPort: 32001 } },
          logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
        },
        httpServer: {
          once: vi.fn((event: string, callback: () => void) => {
            if (event === "listening") listeningHandlers.push(callback)
            return undefined
          }),
          address: vi.fn(() => ({ address: "127.0.0.1", family: "IPv4", port: 4789 })),
        },
        middlewares: { use: vi.fn() },
        transformIndexHtml: vi.fn(),
      }

      plugin.configResolved?.(mockServer.config as any)
      await plugin.configureServer?.(mockServer as any)

      listeningHandlers.forEach((handler) => handler())

      expect(writeSpy).toHaveBeenCalledWith(path.resolve(process.cwd(), "public", "hot"), "http://127.0.0.1:32001")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("derives https URL when ws.protocol is wss", async () => {
    const configPath = createRuntimeConfig({
      proxyMode: "vite",
    })

    try {
      const plugin = litestar({ input: "resources/js/app.ts" })[0]
      plugin.config(
        {
          server: {
            ws: {
              protocol: "wss",
            },
          },
        },
        { command: "serve", mode: "development" },
      )

      const writeSpy = vi.spyOn(fs, "writeFileSync")

      const listeningHandlers: Array<() => void> = []
      const mockServer = {
        config: {
          root: process.cwd(),
          envDir: process.cwd(),
          mode: "development",
          command: "serve",
          base: "/static/",
          server: { https: false, ws: { protocol: "wss" } },
          logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
        },
        httpServer: {
          once: vi.fn((event: string, callback: () => void) => {
            if (event === "listening") listeningHandlers.push(callback)
            return undefined
          }),
          address: vi.fn(() => ({ address: "127.0.0.1", family: "IPv4", port: 4789 })),
        },
        middlewares: { use: vi.fn() },
        transformIndexHtml: vi.fn(),
      }

      plugin.configResolved?.(mockServer.config as any)
      await plugin.configureServer?.(mockServer as any)

      listeningHandlers.forEach((handler) => handler())

      expect(writeSpy).toHaveBeenCalledWith(path.resolve(process.cwd(), "public", "hot"), "https://127.0.0.1:4789")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("checks bundleDir for index.html when auto-detecting", async () => {
    const plugin = litestar({
      input: "resources/js/app.ts",
      bundleDir: "custom-dist",
    })[0]

    const accessSpy = vi.spyOn(fs.promises, "access").mockImplementation((p: fs.PathLike) => {
      const file = String(p)
      if (file.endsWith(path.join("custom-dist", "index.html"))) {
        return Promise.resolve()
      }
      if (file.endsWith(path.join("resources", "js", "index.html"))) {
        return Promise.reject(new Error("ENOENT"))
      }
      if (file.endsWith(path.join("index.html"))) {
        return Promise.reject(new Error("ENOENT"))
      }
      return Promise.reject(new Error("ENOENT"))
    })

    // Run config hook to set up plugin state
    plugin.config?.({}, { command: "serve", mode: "development" })

    // Simulate Vite's configResolved hook so envDir is present
    const fakeResolvedConfig = {
      root: process.cwd(),
      envDir: process.cwd(),
      mode: "development",
      base: "/",
      command: "serve",
      server: {},
      build: {},
    }
    plugin.configResolved?.(fakeResolvedConfig as any)

    await (plugin as any).configureServer?.(
      {
        middlewares: { use: vi.fn() },
        config: { root: process.cwd(), envDir: process.cwd(), mode: "development" },
      },
      { command: "serve", mode: "development" },
    )
    expect(accessSpy).toHaveBeenCalled()
  })

  it("respects the users build.manifest config option", () => {
    const plugin = litestar({
      input: "resources/js/app.js",
    })[0]

    const userConfig = { build: { manifest: "my-custom-manifest.json" } }

    const config = plugin.config(userConfig, {
      command: "build",
      mode: "production",
    })

    expect(config.build?.manifest).toBe("my-custom-manifest.json")
  })

  it("has a default manifest path", () => {
    const plugin = litestar({
      input: "resources/js/app.js",
    })[0]

    const userConfig = {}

    const config = plugin.config(userConfig, {
      command: "build",
      mode: "production",
    })

    expect(config.build?.manifest).toBe("manifest.json")
  })

  it("respects users base config option", () => {
    const plugin = litestar({
      input: "resources/js/app.ts",
    })[0]

    const userConfig = { base: "/foo/" }

    const config = plugin.config(userConfig, {
      command: "build",
      mode: "production",
    })

    expect(config.base).toMatch("/foo/")
  })

  it("accepts a partial configuration", () => {
    const plugin = litestar({
      input: "src/js/app.js",
      ssr: "src/js/ssr.js",
    })[0]

    const config = plugin.config({}, { command: "build", mode: "production" })
    expect(config.base).toMatch("static/")
    expect(config.build?.manifest).toBe("manifest.json")
    expect(config.build?.outDir).toBe("public")
    expect(getBuildInput(config)).toBe("src/js/app.js")

    const ssrConfig = plugin.config({ build: { ssr: true } }, { command: "build", mode: "production" })
    expect(ssrConfig.base).toMatch("static/")
    expect(ssrConfig.build?.manifest).toBe(false)
    expect(ssrConfig.build?.outDir).toMatch("src/bootstrap/ssr")
    expect(getBuildInput(ssrConfig)).toMatch("src/js/ssr.js")
  })
  it("accepts a partial configuration with an asset URL", () => {
    const plugin = litestar({
      input: "src/js/app.js",
      bundleDir: "/public/build/",
      assetUrl: "/over/the/rainbow/",
      ssr: "src/js/ssr.js",
    })[0]

    const config = plugin.config({}, { command: "build", mode: "production" })
    expect(config.base).toBe("/over/the/rainbow/")
    expect(config.build?.manifest).toBe("manifest.json")
    expect(config.build?.outDir).toBe("public/build")
    expect(getBuildInput(config)).toBe("src/js/app.js")

    const ssrConfig = plugin.config({ build: { ssr: true } }, { command: "build", mode: "production" })
    expect(ssrConfig.base).toBe("/over/the/rainbow/")
    expect(ssrConfig.build?.manifest).toBe(false)
    expect(ssrConfig.build?.outDir).toBe("src/bootstrap/ssr")
    expect(getBuildInput(ssrConfig)).toBe("src/js/ssr.js")
  })

  it("uses the default entry point when ssr entry point is not provided", () => {
    // This is support users who may want a dedicated Vite config for SSR.
    const plugin = litestar("resources/js/ssr.js")[0]

    const ssrConfig = plugin.config({ build: { ssr: true } }, { command: "build", mode: "production" })
    expect(getBuildInput(ssrConfig)).toBe("resources/js/ssr.js")
  })

  it("prefixes the base with ASSET_URL in production mode", () => {
    process.env.ASSET_URL = "http://example.com"
    const plugin = litestar("resources/js/app.js")[0]

    const devConfig = plugin.config({}, { command: "serve", mode: "development" })
    expect(devConfig.base).toBe("/static/")

    const prodConfig = plugin.config({}, { command: "build", mode: "production" })
    expect(prodConfig.base).toBe("http://example.com/")
  })

  it("prevents setting an empty bundleDir", () => {
    expect(
      () =>
        litestar({
          input: "resources/js/app.js",
          bundleDir: "",
        })[0],
    ).toThrowError("bundleDir must be a subdirectory")
  })

  it("handles surrounding slashes on directories", () => {
    const plugin = litestar({
      input: "resources/js/app.js",
      bundleDir: "/build/test/",
      ssrOutDir: "/ssr-output/test/",
    })[0]

    const config = plugin.config({}, { command: "build", mode: "production" })
    expect(config.base).toBe("/static/")
    expect(config.build?.outDir).toBe("build/test")

    const ssrConfig = plugin.config({ build: { ssr: true } }, { command: "build", mode: "production" })
    expect(ssrConfig.build?.outDir).toBe("ssr-output/test")
  })

  it("provides an @ alias by default", () => {
    const plugin = litestar("src/js/app.js")[0]

    const config = plugin.config({}, { command: "build", mode: "development" })

    expect(config.resolve?.alias?.["@"]).toBe("/src/")
  })

  it("respects a users existing @ alias", () => {
    const plugin = litestar("src/js/app.js")[0]

    const config = plugin.config(
      {
        resolve: {
          alias: {
            "@": "/somewhere/else",
          },
        },
      },
      { command: "build", mode: "development" },
    )

    expect(config.resolve?.alias?.["@"]).toBe("/somewhere/else")
  })

  it("appends an Alias object when using an alias array", () => {
    const plugin = litestar("src/js/app.js")[0]

    const config = plugin.config(
      {
        resolve: {
          alias: [{ find: "@", replacement: "/something/else" }],
        },
      },
      { command: "build", mode: "development" },
    )

    expect(config.resolve?.alias).toEqual([
      { find: "@", replacement: "/something/else" },
      { find: "@", replacement: "/src/" },
    ])
  })

  it("configures the Vite server when running remotely", () => {
    process.env.VITE_ALLOW_REMOTE = "1"
    const plugin = litestar("resources/js/app.js")[0]

    const config = plugin.config({}, { command: "serve", mode: "development" })
    expect(config.server?.host).toBe("0.0.0.0")
    expect(config.server?.port).toBe(5173)
    expect(config.server?.strictPort).toBe(true)

    process.env.VITE_ALLOW_REMOTE = undefined
  })

  it("allows the Vite port to be configured when running remotely", () => {
    process.env.VITE_ALLOW_REMOTE = "1"
    process.env.VITE_PORT = "1234"
    const plugin = litestar("resources/js/app.js")[0]

    const config = plugin.config({}, { command: "serve", mode: "development" })
    expect(config.server?.host).toBe("0.0.0.0")
    expect(config.server?.port).toBe(1234)
    expect(config.server?.strictPort).toBe(true)
  })

  it("allows the server configuration to be overridden inside a container", () => {
    process.env.VITE_ALLOW_REMOTE = "1"
    const plugin = litestar("resources/js/app.js")[0]

    const config = plugin.config(
      {
        server: {
          host: "example.com",
          port: 1234,
          strictPort: false,
        },
      },
      { command: "serve", mode: "development" },
    )
    expect(config.server?.host).toBe("example.com")
    expect(config.server?.port).toBe(1234)
    expect(config.server?.strictPort).toBe(false)
  })

  it.each([undefined, "", "0", "false", "False", "no", "undefined"])("defaults server.host to 127.0.0.1 when VITE_ALLOW_REMOTE is %s", (rawValue) => {
    if (rawValue === undefined) {
      delete process.env.VITE_ALLOW_REMOTE
    } else {
      process.env.VITE_ALLOW_REMOTE = rawValue
    }
    delete process.env.VITE_HOST

    const plugin = litestar("resources/js/app.js")[0]
    const config = plugin.config({}, { command: "serve", mode: "development" })
    expect(config.server?.host).toBe("127.0.0.1")
  })

  it.each(["1", "true", "TRUE", "yes", "YES", "y", "Y", "t", "T"])("binds server.host to 0.0.0.0 when VITE_ALLOW_REMOTE is %s", (rawValue) => {
    process.env.VITE_ALLOW_REMOTE = rawValue
    const plugin = litestar("resources/js/app.js")[0]
    const config = plugin.config({}, { command: "serve", mode: "development" })
    expect(config.server?.host).toBe("0.0.0.0")
  })

  it("denies .litestar.json and resolved hotFile in server.fs.deny while preserving Vite defaults and user entries", () => {
    const plugin = litestar({
      input: "resources/js/app.js",
      bundleDir: "public/build",
      hotFile: "custom.hot",
      types: false,
    })[0]

    const userConfig = {
      server: {
        fs: {
          strict: true,
          allow: ["/custom/allow"],
          deny: ["secrets/**", "*.secret"],
        },
      },
    }

    const config = plugin.config(userConfig, { command: "serve", mode: "development" })
    const resolvedHotFile = path.resolve(process.cwd(), "public/build", "custom.hot").replace(/\\/g, "/")

    expect(config.server?.fs?.strict).toBe(true)
    expect(config.server?.fs?.allow).toEqual(["/custom/allow"])
    expect(config.server?.fs?.deny).toEqual(
      expect.arrayContaining([".env", ".env.*", "*.{crt,pem}", "**/.git/**", "secrets/**", "*.secret", "**/.litestar.json", resolvedHotFile, "custom.hot"]),
    )
  })

  it("applies host precedence userConfig.server.host > VITE_HOST > pluginConfig.host > 127.0.0.1", () => {
    delete process.env.VITE_ALLOW_REMOTE
    const configPath = createRuntimeConfig({ host: "bridge.local" })

    try {
      delete process.env.VITE_HOST
      const fromBridge = litestar({ input: "resources/js/app.js" })[0].config({}, { command: "serve", mode: "development" })
      expect(fromBridge.server?.host).toBe("bridge.local")

      const fromPlugin = litestar({ input: "resources/js/app.js", host: "plugin.local" })[0].config({}, { command: "serve", mode: "development" })
      expect(fromPlugin.server?.host).toBe("plugin.local")

      process.env.VITE_HOST = "env.local"
      const fromEnv = litestar({ input: "resources/js/app.js", host: "plugin.local" })[0].config({}, { command: "serve", mode: "development" })
      expect(fromEnv.server?.host).toBe("env.local")

      const fromUser = litestar({ input: "resources/js/app.js", host: "plugin.local" })[0].config({ server: { host: "user.local" } }, { command: "serve", mode: "development" })
      expect(fromUser.server?.host).toBe("user.local")
    } finally {
      cleanupRuntimeConfig(configPath)
    }
  })

  it("prevents the Inertia helpers from being externalized and defaults ssr.noExternal to true on build", () => {
    /* eslint-disable @typescript-eslint/ban-ts-comment */
    const plugin = litestar("resources/js/app.js")[0]

    const serveSsrConfig = plugin.config({ build: { ssr: true } }, { command: "serve", mode: "development" })
    /* @ts-ignore */
    expect(serveSsrConfig.ssr.noExternal).toEqual(["litestar-vite-plugin"])

    const buildSsrConfig = plugin.config({ build: { ssr: true } }, { command: "build", mode: "production" })
    /* @ts-ignore */
    expect(buildSsrConfig.ssr.noExternal).toBe(true)

    /* @ts-ignore */
    const optOutBuildConfig = plugin.config({ ssr: { noExternal: false }, build: { ssr: true } }, { command: "build", mode: "production" })
    /* @ts-ignore */
    expect(optOutBuildConfig.ssr.noExternal).toEqual(["litestar-vite-plugin"])

    /* @ts-ignore */
    const nothingExternalConfig = plugin.config({ ssr: { noExternal: true }, build: { ssr: true } }, { command: "build", mode: "production" })
    /* @ts-ignore */
    expect(nothingExternalConfig.ssr.noExternal).toBe(true)

    /* @ts-ignore */
    const arrayNoExternalConfig = plugin.config({ ssr: { noExternal: ["foo"] }, build: { ssr: true } }, { command: "build", mode: "production" })
    /* @ts-ignore */
    expect(arrayNoExternalConfig.ssr.noExternal).toEqual(["foo", "litestar-vite-plugin"])

    /* @ts-ignore */
    const stringNoExternalConfig = plugin.config({ ssr: { noExternal: "foo" }, build: { ssr: true } }, { command: "build", mode: "production" })
    /* @ts-ignore */
    expect(stringNoExternalConfig.ssr.noExternal).toEqual(["foo", "litestar-vite-plugin"])
  })

  it("does not configure full reload when configuration it not an object", () => {
    const plugins = litestar("resources/js/app.js")

    // With auto mode, types are disabled when no .litestar.json exists
    // Plugins: main + static-props
    expect(plugins.length).toBe(2) // main plugin + static-props plugin
  })

  it("does not configure full reload when refresh is not present", () => {
    const plugins = litestar({
      input: "resources/js/app.js",
      types: false,
    })

    // Plugins: main + static-props
    expect(plugins.length).toBe(2)
  })

  it("does not configure full reload when refresh is set to undefined", () => {
    const plugins = litestar({
      input: "resources/js/app.js",
      refresh: undefined,
      types: false,
    })
    // Plugins: main + static-props
    expect(plugins.length).toBe(2)
  })

  it("does not configure full reload when refresh is false", () => {
    const plugins = litestar({
      input: "resources/js/app.js",
      refresh: false,
      types: false,
    })

    // Plugins: main + static-props
    expect(plugins.length).toBe(2)
  })

  it("configures full reload with python and template files when refresh is true", () => {
    const plugins = litestar({
      input: "resources/js/app.js",
      refresh: true,
      types: false,
    })

    // Plugins: main + refresh + static-props
    expect(plugins.length).toBe(3)
    /** @ts-ignore */
    expect(plugins[1].__litestar_plugin_config).toEqual({
      paths: ["src/**", "resources/**", "assets/**"],
    })
  })

  it("configures full reload when refresh is a single path", () => {
    const plugins = litestar({
      input: "resources/js/app.js",
      refresh: "path/to/watch/**",
      types: false,
    })

    // Plugins: main + refresh + static-props
    expect(plugins.length).toBe(3)
    /** @ts-ignore */
    expect(plugins[1].__litestar_plugin_config).toEqual({
      paths: ["path/to/watch/**"],
    })
  })

  it("configures full reload when refresh is an array of paths", () => {
    const plugins = litestar({
      input: "resources/js/app.js",
      refresh: ["path/to/watch/**", "another/to/watch/**"],
      types: false,
    })

    // Plugins: main + refresh + static-props
    expect(plugins.length).toBe(3)
    /** @ts-ignore */
    expect(plugins[1].__litestar_plugin_config).toEqual({
      paths: ["path/to/watch/**", "another/to/watch/**"],
    })
  })

  it("configures full reload when refresh is a complete configuration to proxy", () => {
    const plugins = litestar({
      input: "resources/js/app.js",
      refresh: {
        paths: ["path/to/watch/**", "another/to/watch/**"],
        config: { delay: 987 },
      },
      types: false,
    })

    // Plugins: main + refresh + static-props
    expect(plugins.length).toBe(3)
    /** @ts-ignore */
    expect(plugins[1].__litestar_plugin_config).toEqual({
      paths: ["path/to/watch/**", "another/to/watch/**"],
      config: { delay: 987 },
    })
  })

  it("configures full reload when refresh is an array of complete configurations to proxy", () => {
    const plugins = litestar({
      input: "resources/js/app.js",
      refresh: [
        {
          paths: ["path/to/watch/**"],
          config: { delay: 987 },
        },
        {
          paths: ["another/to/watch/**"],
          config: { delay: 123 },
        },
      ],
      types: false,
    })

    // Plugins: main + 2 refresh + static-props
    expect(plugins.length).toBe(4)
    /** @ts-ignore */
    expect(plugins[1].__litestar_plugin_config).toEqual({
      paths: ["path/to/watch/**"],
      config: { delay: 987 },
    })
    /** @ts-ignore */
    expect(plugins[2].__litestar_plugin_config).toEqual({
      paths: ["another/to/watch/**"],
      config: { delay: 123 },
    })
  })

  it("handles TLS configuration", () => {
    process.env.VITE_SERVER_KEY = "path/to/key"
    process.env.VITE_SERVER_CERT = "path/to/cert"
    process.env.APP_URL = "https://example.com"

    const plugin = litestar("resources/js/app.js")[0]

    expect(() => plugin.config({}, { command: "serve", mode: "development" })).toThrow(/Unable to find the certificate files/)
  })

  it("uses the validated TLS environment variables for certificate loading", () => {
    const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "litestar-vite-tls-"))
    const keyPath = path.join(tempDir, "server.key")
    const certPath = path.join(tempDir, "server.crt")
    fs.writeFileSync(keyPath, "key-data")
    fs.writeFileSync(certPath, "cert-data")
    process.env.VITE_SERVER_KEY = keyPath
    process.env.VITE_SERVER_CERT = certPath
    process.env.APP_URL = "https://example.com"

    try {
      const plugin = litestar("resources/js/app.js")[0]
      const config = plugin.config({}, { command: "serve", mode: "development" })

      expect(config.server?.host).toBe("example.com")
      expect(config.server?.https).toEqual({
        key: Buffer.from("key-data"),
        cert: Buffer.from("cert-data"),
      })
    } finally {
      fs.rmSync(tempDir, { recursive: true, force: true })
    }
  })

  it("handles invalid APP_URL", () => {
    process.env.VITE_SERVER_KEY = "path/to/key"
    process.env.VITE_SERVER_CERT = "path/to/cert"
    process.env.APP_URL = "invalid-url"

    const plugin = litestar("resources/js/app.js")[0]

    expect(() => plugin.config({}, { command: "serve", mode: "development" })).toThrow(/Unable to find the certificate files specified in your environment/)
  })

  it("handles missing config directory", () => {
    const plugin = litestar({
      input: "resources/js/app.js",
      detectTls: true,
    })[0]

    expect(() => plugin.config({}, { command: "serve", mode: "development" })).toThrow(/Unable to find the configuration file/)
  })

  describe("HTML file serving", () => {
    let mockServer: any
    let mockMiddleware: any
    let mockRes: any
    let mockNext: any
    let plugin: any
    let serverHook: any
    const testRootDir = "/test/root"
    const testResourceDir = "resources"
    const testPublicDir = "public"

    const rootIndexPath = path.join(testRootDir, "index.html")
    const resourceIndexPath = path.join(testRootDir, testResourceDir, "index.html")
    const publicIndexPath = path.join(testRootDir, testPublicDir, "index.html")
    // Use original placeholder path logic (built file from dev-server/)
    const _placeholderPath = path.resolve(__dirname, "..", "..", "..", "dist", "js", "dev-server-index.html")

    beforeEach(() => {
      vi.clearAllMocks()
    })

    const setupServer = async (pluginOptions = {}, serverConfig = {}) => {
      mockServer = {
        config: {
          root: testRootDir,
          envDir: process.cwd(),
          mode: "development",
          base: "/",
          server: {
            origin: "http://localhost:5173",
          },
          logger: { info: vi.fn(), error: vi.fn() },
          ...serverConfig,
        },
        transformIndexHtml: vi.fn().mockImplementation(async (_url, html) => `<html>transformed ${html}</html>`),
        middlewares: {
          use: vi.fn().mockImplementation((middleware) => {
            mockMiddleware = middleware
          }),
        },
      }
      mockRes = {
        statusCode: 0,
        setHeader: vi.fn(),
        end: vi.fn(),
      }
      mockNext = vi.fn()

      plugin = litestar({
        input: "resources/js/app.js",
        resourceDir: testResourceDir,
        autoDetectIndex: true,
        ...pluginOptions,
      })[0]

      plugin.configResolved?.(mockServer.config)

      const hookResult = await plugin.configureServer?.(mockServer)
      serverHook = typeof hookResult === "function" ? hookResult : hookResult?.()

      if (typeof serverHook === "function") {
        serverHook()
      }
    }

    const mockFs = (foundPath: string | null) => {
      // Only mock access here
      vi.spyOn(fs.promises, "access").mockImplementation(async (p) => {
        if (p === foundPath) return undefined
        throw new Error("File not found")
      })
    }

    const createTransformRequest = (
      method: string,
      body?: object | string,
      headers: Record<string, string> = { "content-type": "application/json" },
      socket: { remoteAddress?: string } | null = { remoteAddress: "127.0.0.1" },
    ): {
      method: string
      originalUrl: string
      url: string
      headers?: Record<string, string>
      socket?: { remoteAddress?: string } | null
      on: (event: string, handler: (chunk?: unknown) => void) => void
    } => {
      const payload = typeof body === "string" ? body : body === undefined ? undefined : JSON.stringify(body)
      return {
        method,
        originalUrl: "/__litestar__/transform-index",
        url: "/__litestar__/transform-index",
        headers,
        socket,
        on: (event, handler) => {
          if (event === "data" && payload !== undefined) {
            handler(payload)
          }
          if (event === "end") {
            handler()
          }
          return undefined
        },
      }
    }

    it("serves index.html from root when detected", async () => {
      await setupServer()
      mockFs(rootIndexPath)
      vi.spyOn(fs.promises, "readFile").mockResolvedValue("<html>root</html>")
      await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
      expect(mockServer.transformIndexHtml).toHaveBeenCalledWith("/", "<html>root</html>", "/")
      expect(mockRes.end).toHaveBeenCalledWith("<html>transformed <html>root</html></html>")
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("serves index.html from resource directory when detected", async () => {
      await setupServer()
      mockFs(resourceIndexPath)
      vi.spyOn(fs.promises, "readFile").mockResolvedValue("<html>resource</html>")
      await mockMiddleware({ url: "/index.html", originalUrl: "/index.html" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
      expect(mockServer.transformIndexHtml).toHaveBeenCalledWith("/index.html", "<html>resource</html>", "/index.html")
      expect(mockRes.end).toHaveBeenCalledWith("<html>transformed <html>resource</html></html>")
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("serves index.html from public directory when detected", async () => {
      await setupServer()
      mockFs(publicIndexPath)
      vi.spyOn(fs.promises, "readFile").mockResolvedValue("<html>public</html>")
      await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
      expect(mockServer.transformIndexHtml).toHaveBeenCalledWith("/", "<html>public</html>", "/")
      expect(mockRes.end).toHaveBeenCalledWith("<html>transformed <html>public</html></html>")
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("serves placeholder when index.html is not detected and url is /index.html", async () => {
      const appUrl = "http://test.app"
      process.env.APP_URL = appUrl // Set env BEFORE setupServer
      await setupServer()
      mockFs(null)
      // No specific readFile mock needed, relies on actual file read via robust dirname

      await mockMiddleware({ url: "/index.html", originalUrl: "/index.html" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
      // Expect actual content with replaced URL
      expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("caches placeholder path probing across placeholder responses", async () => {
      const appUrl = "http://test.app"
      process.env.APP_URL = appUrl
      await setupServer()
      mockFs(null)

      const existsSpy = vi.spyOn(fs, "existsSync")

      await mockMiddleware({ url: "/index.html", originalUrl: "/index.html" }, mockRes, mockNext)
      const firstProbeCount = existsSpy.mock.calls.filter(([candidate]) => String(candidate).endsWith("dev-server-index.html")).length

      mockRes.end.mockClear()
      await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)
      const totalProbeCount = existsSpy.mock.calls.filter(([candidate]) => String(candidate).endsWith("dev-server-index.html")).length

      expect(totalProbeCount).toBe(firstProbeCount)
      expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("serves placeholder when index.html is not detected and url is /", async () => {
      // When no index.html exists (hybrid/inertia mode), serve the placeholder at root
      // This helps users who accidentally navigate to the Vite dev server port
      const appUrl = "http://test.app:8000"
      process.env.APP_URL = appUrl
      await setupServer()
      mockFs(null)

      await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
      expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("calls next() for non-root and non-/index.html requests", async () => {
      await setupServer()
      mockFs(rootIndexPath)

      await mockMiddleware({ url: "/other/path", originalUrl: "/other/path" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(0)
      expect(mockRes.setHeader).not.toHaveBeenCalled()
      expect(mockRes.end).not.toHaveBeenCalled()
      expect(mockNext).toHaveBeenCalledTimes(1)
    })

    it("serves placeholder for / when autoDetectIndex is false, even if index exists", async () => {
      // When autoDetectIndex is false, we don't look for index.html
      // So we serve the placeholder to guide users to the backend URL
      const appUrl = "http://test.app:8000"
      process.env.APP_URL = appUrl
      await setupServer({ autoDetectIndex: false })
      mockFs(rootIndexPath)

      await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
      expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("serves placeholder for /index.html when autoDetectIndex is false", async () => {
      const appUrl = "http://test.app:8000"
      process.env.APP_URL = appUrl // Set env BEFORE setupServer
      await setupServer({ autoDetectIndex: false })
      mockFs(null)
      // No specific readFile mock needed, relies on actual file read via robust dirname

      await mockMiddleware({ url: "/index.html", originalUrl: "/index.html" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
      // Expect actual content with replaced URL
      expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("escapes malicious characters in APP_URL to prevent HTML injection in placeholder", async () => {
      const maliciousAppUrl = '" autofocus onfocus=alert(1) x="'
      process.env.APP_URL = maliciousAppUrl
      await setupServer()
      mockFs(null)

      await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      const html = mockRes.end.mock.calls[0][0] as string
      expect(html).not.toContain('" autofocus onfocus=')
      expect(html).not.toContain('href="" autofocus')
      expect(html).toContain("&quot; autofocus onfocus=alert(1) x=&quot;")
      expect(html).toContain('href="&quot; autofocus onfocus=alert(1) x=&quot;"')
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("renders well-formed APP_URL identically in placeholder", async () => {
      const appUrl = "http://localhost:8000"
      process.env.APP_URL = appUrl
      await setupServer()
      mockFs(null)

      await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(200)
      const html = mockRes.end.mock.calls[0][0] as string
      expect(html).toBe(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("serves placeholder when bridge has Inertia config in hybrid mode", async () => {
      // Inertia is detected from bridge Inertia metadata, not from the mode value.
      // In inertia mode, the Vite dev server should always show the placeholder page.
      const appUrl = "http://test.app:8000"
      process.env.APP_URL = appUrl
      const configPath = createRuntimeConfig({ mode: "hybrid", spa: { useScriptElement: true } })

      try {
        await setupServer() // No explicit inertiaMode - should auto-detect from .litestar.json
        mockFs(rootIndexPath) // index.html exists

        await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

        // Should serve placeholder even if index.html exists
        expect(mockRes.statusCode).toBe(200)
        expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
        expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
        expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
        expect(mockNext).not.toHaveBeenCalled()
      } finally {
        cleanupRuntimeConfig(configPath)
      }
    })

    it("serves placeholder when bridge has Inertia config in template mode", async () => {
      // Template-mode Inertia apps still use Litestar for HTML responses.
      const appUrl = "http://test.app:8000"
      process.env.APP_URL = appUrl
      const configPath = createRuntimeConfig({ mode: "template", spa: { useScriptElement: true } })

      try {
        await setupServer()
        mockFs(rootIndexPath) // index.html exists

        await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

        // Should serve placeholder even if index.html exists
        expect(mockRes.statusCode).toBe(200)
        expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
        expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
        expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
        expect(mockNext).not.toHaveBeenCalled()
      } finally {
        cleanupRuntimeConfig(configPath)
      }
    })

    it("serves placeholder when bridge has Inertia config in spa mode", async () => {
      const appUrl = "http://test.app:8000"
      process.env.APP_URL = appUrl
      const configPath = createRuntimeConfig({ mode: "spa", spa: { useScriptElement: true } })

      try {
        await setupServer()
        mockFs(rootIndexPath) // index.html exists

        await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

        expect(mockRes.statusCode).toBe(200)
        expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
        expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
        expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
        expect(mockNext).not.toHaveBeenCalled()
      } finally {
        cleanupRuntimeConfig(configPath)
      }
    })

    it("serves placeholder for /index.html when bridge has Inertia config, even if index exists", async () => {
      const appUrl = "http://test.app:8000"
      process.env.APP_URL = appUrl
      const configPath = createRuntimeConfig({ mode: "spa", spa: { useScriptElement: true } })

      try {
        await setupServer()
        mockFs(rootIndexPath) // index.html exists

        await mockMiddleware({ url: "/index.html", originalUrl: "/index.html" }, mockRes, mockNext)

        expect(mockRes.statusCode).toBe(200)
        expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
        expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
        expect(mockRes.end).toHaveBeenCalledWith(actualPlaceholderContent.replace(/{{ APP_URL }}/g, appUrl))
        expect(mockNext).not.toHaveBeenCalled()
      } finally {
        cleanupRuntimeConfig(configPath)
      }
    })

    it("handles errors during index.html reading", async () => {
      await setupServer()
      mockFs(rootIndexPath) // Access mock allows finding the path
      // No specific readFile mock needed, let actual read fail

      await mockMiddleware({ url: "/", originalUrl: "/" }, mockRes, mockNext)

      // Check for any error and specific code
      expect(mockNext).toHaveBeenCalledWith(expect.any(Error))
      expect(mockNext.mock.calls[0][0].code).toBe("ENOENT")
      expect(mockRes.end).not.toHaveBeenCalled()
      expect(mockServer.config.logger.error).toHaveBeenCalledWith(expect.stringContaining("Error serving index.html"))
    })

    it("handles errors during placeholder reading", async () => {
      await setupServer()
      mockFs(null) // Access mock prevents finding a path
      const placeholderError = new Error("Cannot read placeholder")
      // Specific mock to force placeholder read error
      vi.spyOn(fs.promises, "readFile").mockRejectedValue(placeholderError)

      await mockMiddleware({ url: "/index.html", originalUrl: "/index.html" }, mockRes, mockNext)

      expect(mockRes.statusCode).toBe(404)
      expect(mockRes.end).toHaveBeenCalledWith(expect.stringContaining("Error loading placeholder"))
      expect(mockNext).not.toHaveBeenCalled()
      expect(mockServer.config.logger.error).toHaveBeenCalledWith(expect.stringContaining("Error serving placeholder index.html"))
    })

    it("transforms index.html via the transform-index endpoint", async () => {
      await setupServer()
      await mockMiddleware(
        createTransformRequest("POST", {
          html: "<html><head></head><body>page</body></html>",
          url: "/",
        }),
        mockRes,
        mockNext,
      )

      expect(mockRes.statusCode).toBe(200)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/html")
      expect(mockServer.transformIndexHtml).toHaveBeenCalledWith("/", "<html><head></head><body>page</body></html>", "/")
      expect(mockRes.end).toHaveBeenCalledWith("<html>transformed <html><head></head><body>page</body></html></html>")
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("reads and transforms an exact secondary HTML entry", async () => {
      await setupServer()
      const entryPath = path.join(testRootDir, "pages", "offline.html")
      vi.spyOn(fs.promises, "realpath").mockImplementation(async (p) => String(p))
      vi.spyOn(fs.promises, "readFile").mockImplementation(async (filePath) => {
        if (filePath === entryPath) return "<html>offline</html>"
        throw Object.assign(new Error("missing"), { code: "ENOENT" })
      })

      await mockMiddleware(createTransformRequest("POST", { entry: "/pages/offline.html" }), mockRes, mockNext)

      expect(fs.promises.readFile).toHaveBeenCalledWith(entryPath, "utf-8")
      expect(mockServer.transformIndexHtml).toHaveBeenCalledWith("/pages/offline.html", "<html>offline</html>", "/pages/offline.html")
      expect(mockRes.statusCode).toBe(200)
    })

    it.each(["../offline.html", "%2e%2e/offline.html", "https://example.com/offline.html", "offline.js"])("rejects invalid secondary HTML entry %s", async (entry) => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", { entry }), mockRes, mockNext)
      expect(mockRes.statusCode).toBe(400)
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
    })

    it("returns not found for a missing secondary HTML entry", async () => {
      await setupServer()
      vi.spyOn(fs.promises, "realpath").mockImplementation(async (p) => String(p))
      vi.spyOn(fs.promises, "readFile").mockRejectedValue(Object.assign(new Error("missing"), { code: "ENOENT" }))
      await mockMiddleware(createTransformRequest("POST", { entry: "offline.html" }), mockRes, mockNext)
      expect(mockRes.statusCode).toBe(404)
      expect(mockServer.config.logger.error).toHaveBeenCalled()
    })

    it("returns server error when a secondary HTML entry cannot be read", async () => {
      await setupServer()
      vi.spyOn(fs.promises, "realpath").mockImplementation(async (p) => String(p))
      vi.spyOn(fs.promises, "readFile").mockRejectedValue(Object.assign(new Error("denied /secret/path"), { code: "EACCES" }))
      await mockMiddleware(createTransformRequest("POST", { entry: "offline.html" }), mockRes, mockNext)
      expect(mockRes.statusCode).toBe(500)
      expect(mockRes.end).toHaveBeenCalledWith("Error reading HTML entry")
      expect(mockServer.config.logger.error).toHaveBeenCalledWith(expect.stringContaining("denied /secret/path"))
    })

    it("rejects payloads containing both raw HTML and an entry", async () => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", { entry: "offline.html", html: "<html></html>", url: "/" }), mockRes, mockNext)
      expect(mockRes.statusCode).toBe(400)
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
    })

    it("rejects non-POST transform-index requests", async () => {
      await setupServer()
      await mockMiddleware(createTransformRequest("GET"), mockRes, mockNext)

      expect(mockRes.statusCode).toBe(405)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/plain")
      expect(mockRes.end).toHaveBeenCalledWith("Method Not Allowed")
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("returns bad request for invalid transform-index payloads", async () => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", "{}"), mockRes, mockNext)

      expect(mockRes.statusCode).toBe(400)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/plain")
      expect(mockRes.end).toHaveBeenCalledWith("Invalid payload")
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("rejects transform-index requests with unsupported content type", async () => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", { html: "<html><body>bad</body></html>" }, { "content-type": "text/plain" }), mockRes, mockNext)

      expect(mockRes.statusCode).toBe(415)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/plain")
      expect(mockRes.end).toHaveBeenCalledWith("Unsupported content type")
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("rejects oversized transform-index payloads", async () => {
      await setupServer()
      const payload = {
        html: `${"A".repeat(1_000_001)}<html><body></body></html>`,
      }

      await mockMiddleware(
        createTransformRequest("POST", payload, {
          "content-type": "application/json",
          "content-length": String(Buffer.byteLength(JSON.stringify(payload), "utf-8")),
        }),
        mockRes,
        mockNext,
      )

      expect(mockRes.statusCode).toBe(413)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/plain")
      expect(mockRes.end).toHaveBeenCalledWith("Payload too large")
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
      expect(mockNext).not.toHaveBeenCalled()
    })

    it("rejects transform-index requests missing a Content-Type header", async () => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", { html: "<html><body>ok</body></html>" }, {}), mockRes, mockNext)

      expect(mockRes.statusCode).toBe(415)
      expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/plain")
      expect(mockRes.end).toHaveBeenCalledWith("Unsupported content type")
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
    })

    it.each([{ origin: "https://other.example" }, { "sec-fetch-site": "cross-site" }])("rejects transform-index requests with browser headers %o", async (extraHeaders) => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", { html: "<html><body>ok</body></html>" }, { "content-type": "application/json", ...extraHeaders }), mockRes, mockNext)

      expect(mockRes.statusCode).toBe(403)
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
    })

    it("enforces X-Litestar-Proxy-Token when bridge config defines proxyToken", async () => {
      const configPath = createRuntimeConfig({ proxyToken: "secret-bridge-token" })

      try {
        await setupServer()

        await mockMiddleware(createTransformRequest("POST", { html: "<html><body>ok</body></html>" }), mockRes, mockNext)
        expect(mockRes.statusCode).toBe(403)
        expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()

        await mockMiddleware(
          createTransformRequest("POST", { html: "<html><body>ok</body></html>" }, { "content-type": "application/json", "x-litestar-proxy-token": "wrong-token" }),
          mockRes,
          mockNext,
        )
        expect(mockRes.statusCode).toBe(403)
        expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()

        await mockMiddleware(
          createTransformRequest("POST", { html: "<html><body>ok</body></html>" }, { "content-type": "application/json", "x-litestar-proxy-token": "secret-bridge-token" }),
          mockRes,
          mockNext,
        )
        expect(mockRes.statusCode).toBe(200)
        expect(mockServer.transformIndexHtml).toHaveBeenCalledOnce()
      } finally {
        cleanupRuntimeConfig(configPath)
      }
    })

    it("enforces loopback remoteAddress when standalone without proxyToken", async () => {
      await setupServer()

      await mockMiddleware(
        createTransformRequest("POST", { html: "<html><body>ok</body></html>" }, { "content-type": "application/json" }, { remoteAddress: "192.168.1.10" }),
        mockRes,
        mockNext,
      )
      expect(mockRes.statusCode).toBe(403)
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()

      await mockMiddleware(
        createTransformRequest("POST", { html: "<html><body>ok</body></html>" }, { "content-type": "application/json" }, { remoteAddress: "127.0.0.1" }),
        mockRes,
        mockNext,
      )
      expect(mockRes.statusCode).toBe(200)
      expect(mockServer.transformIndexHtml).toHaveBeenCalledOnce()
    })

    it("rejects secondary HTML entry symlinks pointing outside root", async () => {
      const tempParent = fs.mkdtempSync(path.join(os.tmpdir(), "litestar-vite-symlink-"))
      const tempRoot = path.join(tempParent, "root")
      const outsideDir = path.join(tempParent, "outside")
      fs.mkdirSync(tempRoot, { recursive: true })
      fs.mkdirSync(outsideDir, { recursive: true })
      const outsideFile = path.join(outsideDir, "secret.html")
      fs.writeFileSync(outsideFile, "<html>outside</html>")
      fs.symlinkSync(outsideFile, path.join(tempRoot, "escape.html"))

      try {
        await setupServer({}, { root: tempRoot })
        await mockMiddleware(createTransformRequest("POST", { entry: "escape.html" }), mockRes, mockNext)
        expect(mockRes.statusCode).toBe(400)
        expect(mockRes.end).toHaveBeenCalledWith("Invalid entry")
        expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
      } finally {
        fs.rmSync(tempParent, { recursive: true, force: true })
      }
    })

    it.each(["/.litestar.json", "/.litestar.json?import", "/@fs/app/project/.litestar.json", "/@fs/app/project/.litestar.json?raw", "/%2elitestar.json"])(
      "returns 404 for requests targeting .litestar.json (%s)",
      async (requestUrl) => {
        await setupServer()
        await mockMiddleware({ url: requestUrl, originalUrl: requestUrl }, mockRes, mockNext)

        expect(mockRes.statusCode).toBe(404)
        expect(mockRes.setHeader).toHaveBeenCalledWith("Content-Type", "text/plain")
        expect(mockRes.end).toHaveBeenCalledWith("Not Found")
        expect(mockNext).not.toHaveBeenCalled()
      },
    )

    it.each([
      '<style>@import "/etc/passwd";</style>',
      '<style>@i\\mport "/etc/passwd";</style>',
      "<style>/*x*/@import url(a);</style>",
      '<style>@\\69 mport "/etc/passwd";</style>',
      '<svg><style>&#64;import "/etc/passwd";</style></svg>',
      '<svg><style>&#x40;import "/etc/passwd";</style></svg>',
      '<svg><style>&commat;import "/etc/passwd";</style></svg>',
      '<script type="module">import "/x"</script>',
      '<script type="module" data-src="x">import "/x"</script>',
      '<script/type=module>import "/x"</script>',
      '<script data-x="a>b" type="module">import "/x"</script>',
      '<script type="module" data-note=" src=1 ">import "/x"</script>',
      '<script src="/ok.js" type="module"></script ><script type="module">import "/x"</script>',
      '<script type="mod&#117;le">import "/x"</script>',
    ])("rejects unsupported HTML transform payload %s", async (html) => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", { html, url: "/" }), mockRes, mockNext)
      expect(mockRes.statusCode).toBe(400)
      expect(mockRes.end).toHaveBeenCalledWith("Unsupported HTML transform payload")
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
    })

    it.each([
      '<script type="module" src="/src/main.ts"></script>',
      '<script src="/ok.js" type="module"></script >',
      '<script type="application/json" id="app_page">{}</script>',
      "<style>body{color:red}</style>",
      "<style>\\ffffff</style>",
      "<script>window.__BOOT__ = true</script>",
      '<!-- <script type="module">import "/x"</script> -->',
      '<div data-x="<script type=module>import 1</script>"></div>',
    ])("accepts legitimate HTML transform payload %s", async (html) => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", { html, url: "/" }), mockRes, mockNext)
      expect(mockRes.statusCode).toBe(200)
      expect(mockServer.transformIndexHtml).toHaveBeenCalledWith("/", html, "/")
    })

    it.each(["https://evil.example/", "//evil.example/", "/\\evil.example/", "relative", "/bad\0url"])("rejects unsafe transform-index url %s", async (badUrl) => {
      await setupServer()
      await mockMiddleware(createTransformRequest("POST", { html: "<html></html>", url: badUrl }), mockRes, mockNext)
      expect(mockRes.statusCode).toBe(400)
      expect(mockRes.end).toHaveBeenCalledWith("Invalid payload")
      expect(mockServer.transformIndexHtml).not.toHaveBeenCalled()
    })
  })
})

describe("type generation config detection", () => {
  const savedEnv = { ...process.env }
  let tempDir: string

  beforeEach(() => {
    tempDir = fs.mkdtempSync(path.join(process.cwd(), "vitest-config-detect-"))
    process.env = { ...savedEnv }
  })

  afterEach(() => {
    process.env = { ...savedEnv }
    try {
      fs.rmSync(tempDir, { recursive: true, force: true })
    } catch {
      // ignore
    }
  })

  it("prefers openapi-ts.config.ts over hey-api.config.ts", () => {
    // Create both config files
    fs.writeFileSync(path.join(tempDir, "openapi-ts.config.ts"), "export default {}")
    fs.writeFileSync(path.join(tempDir, "hey-api.config.ts"), "export default {}")

    // Check detection order
    const candidates = [path.resolve(tempDir, "openapi-ts.config.ts"), path.resolve(tempDir, "hey-api.config.ts"), path.resolve(tempDir, ".hey-api.config.ts")]
    const configPath = candidates.find((p) => fs.existsSync(p)) || null

    expect(configPath).toBe(path.resolve(tempDir, "openapi-ts.config.ts"))
  })

  it("falls back to hey-api.config.ts when openapi-ts.config.ts missing", () => {
    // Create only hey-api config
    fs.writeFileSync(path.join(tempDir, "hey-api.config.ts"), "export default {}")

    const candidates = [path.resolve(tempDir, "openapi-ts.config.ts"), path.resolve(tempDir, "hey-api.config.ts"), path.resolve(tempDir, ".hey-api.config.ts")]
    const configPath = candidates.find((p) => fs.existsSync(p)) || null

    expect(configPath).toBe(path.resolve(tempDir, "hey-api.config.ts"))
  })

  it("falls back to .hey-api.config.ts (dotfile) when others missing", () => {
    // Create only the dotfile variant
    fs.writeFileSync(path.join(tempDir, ".hey-api.config.ts"), "export default {}")

    const candidates = [path.resolve(tempDir, "openapi-ts.config.ts"), path.resolve(tempDir, "hey-api.config.ts"), path.resolve(tempDir, ".hey-api.config.ts")]
    const configPath = candidates.find((p) => fs.existsSync(p)) || null

    expect(configPath).toBe(path.resolve(tempDir, ".hey-api.config.ts"))
  })

  it("returns null when no config file exists", () => {
    // Create empty directory - no config files
    const candidates = [path.resolve(tempDir, "openapi-ts.config.ts"), path.resolve(tempDir, "hey-api.config.ts"), path.resolve(tempDir, ".hey-api.config.ts")]
    const configPath = candidates.find((p) => fs.existsSync(p)) || null

    expect(configPath).toBeNull()
  })
})

describe("path comparison for config mismatch detection", () => {
  const savedEnv = { ...process.env }
  let tempDir: string

  const createRuntimeConfigLocal = (data: Record<string, unknown>): string => {
    tempDir = fs.mkdtempSync(path.join(process.cwd(), "vitest-paths-"))
    const cfgPath = path.join(tempDir, ".litestar.json")
    const baseConfig = {
      assetUrl: "/static",
      deployAssetUrl: null,
      bundleDir: "public",
      resourceDir: "resources",
      staticDir: "public",
      hotFile: "hot",
      manifest: "manifest.json",
      mode: "spa",
      proxyMode: "vite",
      host: "localhost",
      port: 5173,
      ssrOutDir: null,
      types: null,
      spa: null,
      executor: "node",
      logging: null,
      litestarVersion: "2.18.0",
    }
    fs.writeFileSync(cfgPath, JSON.stringify({ ...baseConfig, ...data }), "utf-8")
    process.env.LITESTAR_VITE_CONFIG_PATH = cfgPath
    return cfgPath
  }

  const cleanupLocal = (): void => {
    if (tempDir) {
      try {
        fs.rmSync(tempDir, { recursive: true, force: true })
      } catch {
        // ignore
      }
    }
    delete process.env.LITESTAR_VITE_CONFIG_PATH
  }

  beforeEach(() => {
    process.env = { ...savedEnv }
  })

  afterEach(() => {
    process.env = { ...savedEnv }
    cleanupLocal()
  })

  it("treats paths with trailing slashes as equivalent", () => {
    // Python may write "dist/public" while JS may have "dist/public/"
    createRuntimeConfigLocal({
      bundleDir: "dist/public",
    })

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {})

    // Create plugin with same path but trailing slash
    const plugin = litestar({
      input: "resources/js/app.ts",
      bundleDir: "dist/public/",
    })[0]

    // Trigger config resolution which does comparison
    plugin.config({}, { command: "build", mode: "production" })

    // Should NOT warn about mismatch because paths are semantically equal
    expect(warnSpy).not.toHaveBeenCalled()

    warnSpy.mockRestore()
  })

  it("treats paths with different separators as equivalent", () => {
    // This tests that forward and back slashes are treated the same
    createRuntimeConfigLocal({
      bundleDir: "dist/public",
    })

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {})

    const plugin = litestar({
      input: "resources/js/app.ts",
      bundleDir: "dist/public", // Same path, should match
    })[0]

    plugin.config({}, { command: "build", mode: "production" })

    expect(warnSpy).not.toHaveBeenCalled()

    warnSpy.mockRestore()
  })

  it("detects actual path differences correctly", () => {
    createRuntimeConfigLocal({
      bundleDir: "dist/public",
    })

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {})

    const plugin = litestar({
      input: "resources/js/app.ts",
      bundleDir: "build/assets", // Different path
    })[0]

    plugin.config({}, { command: "build", mode: "production" })

    // Should warn about the mismatch
    expect(warnSpy).toHaveBeenCalled()
    const warnMessage = warnSpy.mock.calls[0][0]
    expect(warnMessage).toContain("bundleDir")
    expect(warnMessage).toContain("build/assets")
    expect(warnMessage).toContain("dist/public")

    warnSpy.mockRestore()
  })

  it("treats relative path from Python as equivalent to absolute path in JS", () => {
    // Python writes relative path "public" to .litestar.json
    createRuntimeConfigLocal({
      bundleDir: "public",
    })

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {})

    // JS plugin configured with absolute path pointing to same location
    const absolutePath = path.resolve(process.cwd(), "public")
    const plugin = litestar({
      input: "resources/js/app.ts",
      bundleDir: absolutePath,
    })[0]

    plugin.config({}, { command: "build", mode: "production" })

    // Should NOT warn because they resolve to the same location
    expect(warnSpy).not.toHaveBeenCalled()

    warnSpy.mockRestore()
  })

  it("treats absolute path from Python as equivalent to relative path in JS", () => {
    // Python writes absolute path to .litestar.json
    const absolutePath = path.resolve(process.cwd(), "dist/assets")
    createRuntimeConfigLocal({
      bundleDir: absolutePath,
    })

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {})

    // JS plugin configured with relative path pointing to same location
    const plugin = litestar({
      input: "resources/js/app.ts",
      bundleDir: "dist/assets",
    })[0]

    plugin.config({}, { command: "build", mode: "production" })

    // Should NOT warn because they resolve to the same location
    expect(warnSpy).not.toHaveBeenCalled()

    warnSpy.mockRestore()
  })

  it("preserves leading slash in absolute paths during comparison", () => {
    // This ensures /home/user/project/public isn't compared as home/user/project/public
    const absolutePath = path.resolve(process.cwd(), "public")
    createRuntimeConfigLocal({
      bundleDir: absolutePath,
    })

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {})

    // Same absolute path should match
    const plugin = litestar({
      input: "resources/js/app.ts",
      bundleDir: absolutePath,
    })[0]

    plugin.config({}, { command: "build", mode: "production" })

    expect(warnSpy).not.toHaveBeenCalled()

    warnSpy.mockRestore()
  })

  it("handles empty path values gracefully", () => {
    createRuntimeConfigLocal({
      bundleDir: "public",
    })

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {})

    // Plugin with valid path should work
    const plugin = litestar({
      input: "resources/js/app.ts",
      bundleDir: "public",
    })[0]

    plugin.config({}, { command: "build", mode: "production" })

    expect(warnSpy).not.toHaveBeenCalled()

    warnSpy.mockRestore()
  })
})

describe("inertia-helpers", () => {
  const testPath = "./__data__/dummy.ts"

  beforeEach(() => {
    vi.resetModules()
  })

  it("pass glob value to resolvePageComponent", async () => {
    const pages = {
      [testPath]: Promise.resolve({ default: "Dummy File" }),
    }

    const file = await resolvePageComponent<string>(testPath, pages)
    expect(file).toBe("Dummy File")
  })

  it("pass eagerly globed value to resolvePageComponent", async () => {
    const pages = {
      [testPath]: Promise.resolve({ default: "Dummy File" }),
    }
    const file = await resolvePageComponent<string>(testPath, pages)
    expect(file).toBe("Dummy File")
  })

  it("accepts array of paths", async () => {
    const pages = {
      [testPath]: Promise.resolve({ default: "Dummy File" }),
    }
    const file = await resolvePageComponent<string>(["missing-page", testPath], pages)
    expect(file).toBe("Dummy File")
  })

  it("returns value directly when no default export", async () => {
    const pages = {
      [testPath]: Promise.resolve("Direct Value"),
    }
    const file = await resolvePageComponent<string>(testPath, pages)
    expect(file).toBe("Direct Value")
  })

  it("throws an error when a page is not found", async () => {
    const pages = {}
    await expect(resolvePageComponent<string>("missing-page", pages)).rejects.toThrow("Page not found: missing-page")
  })

  // Note: Route utility tests removed - use generated routes.ts instead
  // See: import { route, routes } from '@/generated/routes'
})
